"""The Odds API (the-odds-api.com) v4 feed: every sport, many venues. Paper only.

Opt in with `source = "oddsapi"` and an `[oddsapi]` table in config.toml.

Key handling: the key is read from the ARBWATCH_ODDS_API_KEY environment
variable or config.toml (which is git-ignored). It is sent only in the
`x-api-key` header, never in a URL, and is never written to logs, reports,
status files or error messages.

Credit budget: one odds call costs (markets) x (bookmaker groups of 10) per
sport. The free plan has 500 credits a month. Calls are spaced by
`min_minutes_between_calls`, capped by `max_credits_per_day`, and stop when the
API reports fewer than `min_credits_left`. The budget is saved in the data
folder so restarts cannot burst through it.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
import gzip
import json
import math
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit

from . import __version__
from . import arbscan
from .arbscan import FeeModel, MarketGroup, Quote
from .models import money
from .runtime import write_status

HOST = 'https://api.the-odds-api.com'
KEY_ENV = 'ARBWATCH_ODDS_API_KEY'
MAX_BYTES = 5_000_000
MARKETS = ('h2h', 'spreads', 'totals')
BOOK_KEY = re.compile(r'[a-z0-9_]{2,40}')
SPORT_KEY = re.compile(r'[a-z0-9_]{2,60}')
# Venue websites whose links may appear in alerts (domain or a subdomain).
LINK_DOMAINS = {
    'kalshi': ('kalshi.com',), 'polymarket_us': ('polymarket.us',),
    'novig': ('novig.com', 'novig.us'), 'prophetx': ('prophetx.co',),
    'fanduel': ('fanduel.com',), 'draftkings': ('draftkings.com',),
}
VENUE_NAMES = {'kalshi': 'Kalshi', 'polymarket_us': 'Polymarket US', 'novig': 'Novig',
               'prophetx': 'ProphetX', 'fanduel': 'FanDuel', 'draftkings': 'DraftKings'}


class OddsApiError(Exception):
    """Safe to print: never contains the key."""


@dataclass(frozen=True)
class OddsSettings:
    api_key: str = field(default='', repr=False)
    # CA exchanges price these best. Each costs 1 credit per scan, only when it has games.
    sports: tuple[str, ...] = ('basketball_nba', 'icehockey_nhl', 'americanfootball_nfl')
    markets: tuple[str, ...] = ('h2h',)
    bet_venues: tuple[str, ...] = arbscan.BET_VENUES
    signal_venues: tuple[str, ...] = ('fanduel', 'draftkings')
    min_minutes_between_calls: float = 270  # ~5 scans/day of 3 credits on the free plan.
    max_credits_per_day: int = 16
    min_credits_left: int = 20
    max_quote_age_seconds: float = 60
    include_live: bool = False
    alerts: bool = False
    auto_scan: bool = True  # False: only the dashboard's Scan now spends credits.
    fees: dict = field(default_factory=lambda: dict(arbscan.DEFAULT_FEES))
    max_stake: dict = field(default_factory=dict)  # Venue -> your own Decimal stake ceiling.

    @property
    def bookmakers(self):
        return tuple(dict.fromkeys((*self.bet_venues, *self.signal_venues)))

    @property
    def cost_per_sport(self):
        return len(self.markets) * math.ceil(len(self.bookmakers) / 10)

    @property
    def cost_per_cycle(self):
        return self.cost_per_sport * len(self.sports)

    def scan_settings(self):
        return arbscan.Settings(self.bet_venues, self.fees, self.max_quote_age_seconds,
                                self.include_live, dict(self.max_stake))


def load_settings(raw: dict, *, required: bool) -> OddsSettings:
    if not isinstance(raw, dict):
        raise ValueError('oddsapi must be a TOML table')
    known = {'api_key', 'sports', 'markets', 'bet_venues', 'signal_venues',
             'min_minutes_between_calls', 'max_credits_per_day', 'min_credits_left',
             'max_quote_age_seconds', 'include_live', 'alerts', 'auto_scan', 'fees', 'max_stake'}
    unknown = set(raw) - known
    if unknown:
        raise ValueError('Unknown oddsapi setting: ' + ', '.join(sorted(unknown)))
    key = os.environ.get(KEY_ENV) or raw.get('api_key', '')
    if not isinstance(key, str) or (key and (not key.isascii() or not key.isalnum() or len(key) > 128)):
        raise ValueError('oddsapi.api_key must be the letters-and-digits key from the-odds-api.com')
    if required and not key:
        raise ValueError(f'source = "oddsapi" needs oddsapi.api_key in config.toml (or {KEY_ENV})')

    def keys(name, default, pattern, allow_empty=False):
        value = raw.get(name, list(default))
        if (not isinstance(value, list) or (not value and not allow_empty)
                or any(not isinstance(v, str) or not pattern.fullmatch(v) for v in value)
                or len(set(value)) != len(value)):
            raise ValueError(f'oddsapi.{name} must be a list of distinct lowercase keys')
        return tuple(value)

    defaults = OddsSettings()
    sports = keys('sports', defaults.sports, SPORT_KEY)
    markets = keys('markets', defaults.markets, BOOK_KEY)
    if set(markets) - set(MARKETS):
        raise ValueError('oddsapi.markets supports h2h, spreads and totals')
    bet = keys('bet_venues', defaults.bet_venues, BOOK_KEY)
    if set(bet) - set(arbscan.BET_VENUES):
        # FanDuel/DraftKings sportsbooks are not legal in California.
        raise ValueError('oddsapi.bet_venues may only list kalshi, polymarket_us, novig, prophetx')
    signal = keys('signal_venues', defaults.signal_venues, BOOK_KEY, allow_empty=True)
    if set(bet) & set(signal):
        raise ValueError('A venue cannot be both a bet venue and a signal venue')
    fees = dict(arbscan.DEFAULT_FEES)
    overrides = raw.get('fees', {})
    if not isinstance(overrides, dict):
        raise ValueError('oddsapi.fees must be a table of venue = "rate"')
    for venue, rate in overrides.items():
        if venue not in fees:
            raise ValueError(f'No fee model for {venue}')
        rate = money(rate)
        fees[venue] = FeeModel(fees[venue].kind, rate, rate)
    caps = raw.get('max_stake', {})
    if not isinstance(caps, dict):
        raise ValueError('oddsapi.max_stake must be a table of venue = "dollars"')
    max_stake = {}
    for venue, amount in caps.items():
        if venue not in arbscan.BET_VENUES:
            raise ValueError(f'oddsapi.max_stake: {venue} is not a bet venue')
        amount = money(amount)
        if not amount.is_finite() or amount <= 0:
            raise ValueError('oddsapi.max_stake amounts must be above 0')
        max_stake[venue] = amount

    def number(name, low, high, integer=False):
        value = raw.get(name, getattr(defaults, name))
        if (type(value) not in ((int,) if integer else (int, float))
                or not math.isfinite(value) or not low <= value <= high):
            raise ValueError(f'oddsapi.{name} must be a number from {low} to {high}')
        return value if integer else float(value)

    for flag in ('include_live', 'alerts', 'auto_scan'):
        if flag in raw and type(raw[flag]) is not bool:
            raise ValueError(f'oddsapi.{flag} must be true or false')
    settings = OddsSettings(
        key, sports, markets, bet, signal,
        number('min_minutes_between_calls', 1, 1440),
        number('max_credits_per_day', 1, 100_000, integer=True),
        number('min_credits_left', 0, 1_000_000, integer=True),
        number('max_quote_age_seconds', 10, 600),
        raw.get('include_live', False), raw.get('alerts', False), raw.get('auto_scan', True),
        fees, max_stake)
    if len(settings.bookmakers) > 10:
        raise ValueError('Keep bet_venues + signal_venues to 10 or fewer (one credit group)')
    if settings.cost_per_cycle > settings.max_credits_per_day:
        raise ValueError(f'One scan costs {settings.cost_per_cycle} credits, more than '
                         'oddsapi.max_credits_per_day')
    return settings


def safe_link(venue: str, url) -> str | None:
    """Keep a link only if it is plain HTTPS on that venue's own website."""
    if not isinstance(url, str) or len(url) > 1500 or not url.isascii():
        return None
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c == '\\' for c in url):
        return None
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    host = (parsed.hostname or '').lower()
    domains = LINK_DOMAINS.get(venue, ())
    if (parsed.scheme != 'https' or parsed.username or parsed.password or port not in (None, 443)
            or not any(host == d or host.endswith('.' + d) for d in domains)):
        return None
    return url


def iso_seconds(value) -> float:
    if not isinstance(value, str):
        raise ValueError('Missing timestamp')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('Timestamp must include a timezone')
    return parsed.timestamp()


def groups(events: list, settings: OddsSettings) -> tuple[list[MarketGroup], int]:
    """Normalize /odds events into outcome groups. Returns (groups, skipped quotes)."""
    wanted = set(settings.bookmakers)
    found, skipped = [], 0
    for event in events:
        if not isinstance(event, dict):
            raise ValueError('Malformed event')
        home, away = event.get('home_team'), event.get('away_team')
        event_id, sport = event.get('id'), event.get('sport_key')
        if not all(isinstance(v, str) and v for v in (event_id, sport)):
            raise ValueError('Malformed event identity')
        commence = iso_seconds(event.get('commence_time'))
        title = f'{away} @ {home}' if home and away else str(event.get('sport_title', sport))
        by_group = {}
        for book in event.get('bookmakers') or []:
            venue = book.get('key')
            if venue not in wanted:
                continue
            for market in book.get('markets') or []:
                kind = market.get('key')
                if kind not in settings.markets:
                    continue
                for outcome in market.get('outcomes') or []:
                    try:
                        name, point = outcome['name'], outcome.get('point')
                        if not isinstance(name, str) or not name:
                            raise ValueError('Missing outcome name')
                        if kind == 'h2h':
                            line, label = '', name
                        elif kind == 'totals':
                            line = str(money(point))
                            label = f'{name} {line}'
                        else:  # spreads: group by the home team's line
                            if name not in (home, away):
                                raise ValueError('Unknown spread team')
                            p = money(point)
                            line = str(p if name == home else -p)
                            label = f'{name} {"+" if p > 0 else ""}{p}'
                        quote = Quote(venue, label, money(outcome['price']),
                                      iso_seconds(market.get('last_update') or book.get('last_update')),
                                      arbscan.parse_limit(outcome.get('bet_limit')),
                                      safe_link(venue, outcome.get('link'))
                                      or safe_link(venue, market.get('link'))
                                      or safe_link(venue, book.get('link')))
                    except (KeyError, ValueError, TypeError, ArithmeticError):
                        skipped += 1
                        continue
                    by_group.setdefault((kind, line), []).append(quote)
        for (kind, line), quotes in by_group.items():
            outcomes = tuple(dict.fromkeys(q.outcome for q in quotes))
            found.append(MarketGroup(event_id, sport, title, commence, kind, line, outcomes,
                                     tuple(quotes)))
    return found, skipped


class Client:
    """GETs from api.the-odds-api.com with the key in a header. No retries."""

    def __init__(self, api_key: str, opener=None):
        if not api_key:
            raise OddsApiError('No Odds API key configured')
        self._key = api_key
        self._open = opener or urllib.request.urlopen

    def __repr__(self):
        return 'Client(api_key=<hidden>)'

    def get(self, path: str, params: dict):
        url = HOST + path + ('?' + urlencode(params) if params else '')
        request = urllib.request.Request(url, headers={
            'x-api-key': self._key, 'Accept': 'application/json',
            'Accept-Encoding': 'gzip', 'User-Agent': f'arbwatch/{__version__}',
        }, method='GET')
        started = time.time()
        try:
            with self._open(request, timeout=20) as response:
                body = response.read(MAX_BYTES + 1)
                headers = {k.lower(): v for k, v in response.headers.items()}
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            hint = {401: 'the key was rejected (check oddsapi.api_key)',
                    429: 'rate limited or out of credits', 422: 'a setting was not accepted'}
            raise OddsApiError(f'Odds API HTTP {code}: {hint.get(code, "request failed")}') from None
        except (urllib.error.URLError, OSError) as exc:
            raise OddsApiError(f'Odds API unreachable ({type(exc).__name__})') from None
        try:
            if headers.get('content-encoding') == 'gzip':
                body = gzip.decompress(body)
            if len(body) > MAX_BYTES:
                raise OddsApiError('Odds API response too large')
            data = json.loads(body, parse_float=str, parse_int=str)
        except (OSError, EOFError, ValueError) as exc:
            # Raised as OddsApiError so the caller charges and spaces the call.
            raise OddsApiError(f'Odds API sent a malformed response ({type(exc).__name__})') from None
        quota = {}
        for name in ('x-requests-remaining', 'x-requests-used', 'x-requests-last'):
            try:
                quota[name.removeprefix('x-requests-')] = int(float(headers[name]))
            except (KeyError, ValueError, TypeError):
                pass
        return data, quota, started, time.time()


class Budget:
    """Credit spending saved to disk so a restart cannot overspend."""

    def __init__(self, path: Path, settings: OddsSettings, clock=None):
        self.path, self.settings = path, settings
        self.clock = clock or (lambda: time.time())
        self.state = {'day': '', 'credits_today': 0, 'last_call_at': 0.0,
                      'remaining': None, 'used': None}
        try:
            saved = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(saved, dict):
                self.state.update({k: saved[k] for k in self.state if k in saved})
        except (OSError, ValueError):
            pass

    def today(self):
        return datetime.fromtimestamp(self.clock(), timezone.utc).strftime('%Y-%m-%d')

    def reload(self):
        """Pick up spending by another process (the dashboard's Scan now, or the tracker)."""
        try:
            saved = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(saved, dict):
                self.state.update({k: saved[k] for k in self.state if k in saved})
        except (OSError, ValueError):
            pass

    def wait_reason(self, cost: int, manual: bool = False) -> str | None:
        """None when a call of this cost may go out now. A manual scan skips the
        spacing between scheduled scans but keeps a 60 s gap, the daily cap and the reserve."""
        self.reload()
        now, s = self.clock(), self.state
        if manual:
            if 0 <= now - s['last_call_at'] < 60:
                return 'scanned_under_a_minute_ago'
            spacing_ok = True
        else:
            spacing_ok = False
        credits = s['credits_today'] if s['day'] == self.today() else 0
        if (not spacing_ok and now - s['last_call_at'] < self.settings.min_minutes_between_calls * 60
                and now >= s['last_call_at']):
            return 'waiting_between_calls'
        if credits + cost > self.settings.max_credits_per_day:
            return 'daily_credit_cap'
        if s['remaining'] is not None and s['remaining'] - cost < self.settings.min_credits_left:
            return 'credit_reserve'
        return None

    def claim(self):
        """Mark a scan as started now. Other processes then see the spacing / 60 s gap."""
        self.reload()
        self.state['last_call_at'] = self.clock()
        self.save()

    def next_call_at(self):
        return self.state['last_call_at'] + self.settings.min_minutes_between_calls * 60

    def spend(self, cost: int, quota: dict):
        self.reload()
        day = self.today()
        if self.state['day'] != day:
            self.state.update(day=day, credits_today=0)
        self.state['credits_today'] += quota.get('last', cost)
        self.state['last_call_at'] = self.clock()
        for name in ('remaining', 'used'):
            if name in quota:
                self.state[name] = quota[name]
        self.save()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_status(self.path, self.state)


class OddsTracker:
    """One scan per allowed call window. Writes data/oddsapi.json each scan."""

    def __init__(self, settings: OddsSettings, limits, data_dir: Path, client=None, clock=None):
        self.settings, self.limits, self.data_dir = settings, limits, data_dir
        self.clock = clock or (lambda: time.time())
        self.client = client or Client(settings.api_key)
        self.budget = Budget(data_dir / 'oddsapi-budget.json', settings, clock)
        self.report = {'state': 'idle', 'updated_at': None, 'markets_received': 0,
                       'alert_blockers': {}}
        self.fresh = False

    def poll(self, manual: bool = False) -> list:
        """Scan if the budget allows; returns alert-ready arbs (empty when waiting).
        manual=True is the dashboard's Scan now: it skips the scheduled spacing only."""
        self.fresh = False
        if not manual and not self.settings.auto_scan:
            # Scan now only: the tracker never spends credits on its own.
            self.report = {**self.report, 'waiting': 'scan_now_only', 'next_call_at': None}
            path = self.data_dir / 'oddsapi.json'
            if self.report['state'] == 'idle' and not path.exists():
                write_status(path, self.report)
            return []
        cost = self.settings.cost_per_cycle
        reason = self.budget.wait_reason(cost, manual)
        if reason and manual:
            self.report = {**self.report, 'waiting': reason}
            return []
        if reason:
            self.report = {**self.report, 'waiting': reason,
                           'next_call_at': self.budget.next_call_at(), 'budget': self.budget.state}
            path = self.data_dir / 'oddsapi.json'
            if self.report['state'] == 'idle' and not path.exists():
                # Never replace the last real scan with an empty "waiting" report.
                write_status(path, self.report)
            return []
        # Claim the call slot on disk before any network call, so the tracker and the
        # dashboard's Scan now (separate processes) can't both pass the check above.
        self.budget.claim()
        events, errors, idle = [], {}, []
        for sport in self.settings.sports:
            if sport != 'upcoming':
                try:
                    if not self.has_games(sport):
                        idle.append(sport)  # The events list is free; skip the paid call.
                        continue
                except OddsApiError as exc:
                    errors[sport] = str(exc)
                    continue
            params = {'markets': ','.join(self.settings.markets),
                      'bookmakers': ','.join(self.settings.bookmakers),
                      'oddsFormat': 'decimal', 'dateFormat': 'iso',
                      'includeLinks': 'true', 'includeBetLimits': 'true'}
            try:
                data, quota, _, _ = self.client.get(f'/v4/sports/{sport}/odds/', params)
                self.budget.spend(self.settings.cost_per_sport, quota)
                if not isinstance(data, list):
                    raise ValueError('Expected a list of events')
                events.extend(data)
            except OddsApiError as exc:
                errors[sport] = str(exc)
                # A failed call may still have been charged: count it against the
                # daily cap (conservatively) and never retry at once.
                self.budget.spend(self.settings.cost_per_sport, {})
            except (ValueError, TypeError) as exc:
                errors[sport] = type(exc).__name__
        if manual and errors and not events:
            # A failed Scan now keeps the last good scan on the board.
            self.report = {**self.report, 'waiting': next(iter(errors.values()))}
            return []
        self.fresh = True  # A scan was attempted; its report replaces the last one.
        if len(idle) == len(self.settings.sports):
            self.budget.spend(0, {})  # Space out even free checks.
        arbs = self.evaluate(events, errors, self.clock())
        self.report['sports_without_games'] = idle
        write_status(self.data_dir / 'oddsapi.json', self.report)
        return arbs

    def has_games(self, sport) -> bool:
        """Free /events check: any game not yet started (or any game with include_live)."""
        data, _, _, _ = self.client.get(f'/v4/sports/{sport}/events', {'dateFormat': 'iso'})
        if not isinstance(data, list):
            raise OddsApiError('Unexpected events response')
        now = self.clock()
        for event in data:
            try:
                if self.settings.include_live or iso_seconds(event.get('commence_time')) > now:
                    return True
            except (ValueError, AttributeError):
                return True  # Unclear: let the odds call decide.
        return False

    def evaluate(self, events, errors, now):
        s = self.settings
        try:
            found, skipped = groups(events, s)
        except (KeyError, ValueError, TypeError, ArithmeticError) as exc:
            found, skipped = [], 0
            errors['parse'] = type(exc).__name__
        scan = s.scan_settings()
        arbs, rows = [], []
        for g in found:
            best = arbscan.best_quotes(g, scan, now)
            implied = (sum((1 / e for _, e in best.values()), Decimal(0))
                       if set(best) == set(g.outcomes) else None)
            arb = arbscan.find_arb(g, scan, self.limits.max_cost, now)
            ok = arb is not None and arbscan.qualifies(arb, self.limits.min_profit, self.limits.min_roi)
            block = arbscan.blockers(g, scan, now)
            if arb is not None and not ok:
                block.append('below_min_profit_or_roi')
            if ok and not s.alerts:
                block.append('oddsapi_alerts_disabled')
            if ok and s.alerts:
                arbs.append(arb)
            fair = arbscan.fair_probabilities(g, s.signal_venues, now, s.max_quote_age_seconds)
            rows.append({
                'event_id': g.event_id, 'sport': g.sport, 'title': g.title,
                'commence_at': g.commence_at, 'market': g.label,
                'best': {o: {'venue': q.venue, 'odds': str(q.odds),
                             'after_fees': str(round(e, 4)), 'age_seconds': round(now - q.observed_at, 1),
                             'url': q.url} for o, (q, e) in best.items()},
                'signal': {q.outcome + ' @ ' + q.venue: str(q.odds) for q in g.quotes
                           if q.venue in s.signal_venues},
                # Every quote in the group, for the dashboard's odds-by-venue table.
                'quotes': [{'venue': q.venue, 'outcome': q.outcome, 'odds': str(q.odds),
                            'age_seconds': round(now - q.observed_at, 1),
                            'role': 'bet' if q.venue in s.bet_venues else 'signal',
                            'bet_limit': (None if q.venue not in s.bet_venues or scan.limit_for(q) is None
                                          else str(scan.limit_for(q))),
                            'url': q.url if q.venue in s.bet_venues else None}
                           for q in g.quotes],
                'outcomes': list(g.outcomes),
                'fair_probability': None if fair is None else {o: str(round(p, 4)) for o, p in fair.items()},
                'implied_total_after_fees': None if implied is None else str(round(implied, 4)),
                'arb': None if arb is None else arb.payload(),
                'alert_eligible': ok and s.alerts, 'blockers': sorted(set(block)),
            })
        # Arbs first, then the closest-to-arb clean markets, then blocked ones.
        rows.sort(key=lambda r: (r['arb'] is None, bool(r['blockers']) and r['arb'] is None,
                                 Decimal(r['implied_total_after_fees'] or 9)))
        blockers = {}
        for r in rows:
            for b in r['blockers']:
                blockers[b] = blockers.get(b, 0) + 1
        self.report = {
            'schema_version': 1, 'kind': 'ODDS_API_SCAN', 'source': 'oddsapi',
            'state': 'degraded' if errors else 'ok', 'updated_at': now,
            'sports': list(s.sports), 'markets': list(s.markets),
            'bet_venues': list(s.bet_venues), 'signal_venues': list(s.signal_venues),
            'events': len(events), 'markets_received': len(found), 'skipped_quotes': skipped,
            'errors': errors, 'arbs_found': sum(r['arb'] is not None for r in rows),
            'alerts_enabled': s.alerts, 'alert_blockers': blockers,
            'budget': self.budget.state,
            'next_call_at': self.budget.next_call_at() if s.auto_scan else None,
            'live_execution': False, 'groups': rows[:200],
        }
        write_status(self.data_dir / 'oddsapi.json', self.report)
        return sorted(arbs, key=lambda a: a.profit, reverse=True)


def list_sports(client: Client) -> tuple[list, dict]:
    """In-season sports. Free: costs no credits."""
    data, quota, _, _ = client.get('/v4/sports/', {})
    if not isinstance(data, list):
        raise OddsApiError('Unexpected sports response')
    return data, quota
