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
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit

from . import gemini, prophetx, __version__
from . import arbscan
from .arbscan import FeeModel, MarketGroup, Quote
from .models import money
from .runtime import write_status

HOST = 'https://api.the-odds-api.com'
KEY_ENV = 'ARBWATCH_ODDS_API_KEY'
MAX_BYTES = 5_000_000
PARALLEL = 5  # Odds API calls in flight at once during a props scan.
MARKETS = ('h2h', 'spreads', 'totals')
DFS_VENUES = ('prizepicks', 'underdog', 'pick6', 'parlayplay', 'dabble_us_dfs')
BOOK_KEY = re.compile(r'[a-z0-9_]{2,60}')
SPORT_KEY = re.compile(r'[a-z0-9_]{2,60}')
# Venue websites whose links may appear in alerts (domain or a subdomain).
LINK_DOMAINS = {
    'kalshi': ('kalshi.com',), 'polymarket_us': ('polymarket.us',),
    'novig': ('novig.com', 'novig.us'), 'prophetx': ('prophetx.co',),
    'fanduel': ('fanduel.com',), 'draftkings': ('draftkings.com',),
}
# Bet venues read straight from the venue, never requested from The Odds API (no credits).
DIRECT_VENUES = ('gemini',)
GEMINI_REST_EVERY = 300  # Between scans, the Gemini game list (not prices) is re-read this often.
DEFAULT_BET_VENUES = ('kalshi', 'polymarket_us', 'novig', 'prophetx')
VENUE_NAMES = {'gemini': 'Gemini', 'kalshi': 'Kalshi', 'polymarket_us': 'Polymarket US', 'novig': 'Novig',
               'prophetx': 'ProphetX', 'fanduel': 'FanDuel', 'draftkings': 'DraftKings',
               'pinnacle': 'Pinnacle', 'betmgm': 'BetMGM', 'betrivers': 'BetRivers',
               'espnbet': 'theScore Bet', 'williamhill_us': 'Caesars', 'fanatics': 'Fanatics',
               'lowvig': 'LowVig', 'betonlineag': 'BetOnline', 'circasports': 'Circa'}


class OddsApiError(Exception):
    """Safe to print: never contains the key."""


# Markets only pick'em apps post that are still worth fetching under extra_markets.
PICKEM_ONLY = frozenset({'player_fantasy_points'})


@dataclass(frozen=True)
class OddsSettings:
    api_key: str = field(default='', repr=False)
    # CA exchanges price these best. Each costs 1 credit per scan, only when it has games.
    sports: tuple[str, ...] = ('basketball_nba', 'icehockey_nhl', 'americanfootball_nfl')
    markets: tuple[str, ...] = ('h2h',)
    bet_venues: tuple[str, ...] = DEFAULT_BET_VENUES
    # Comparison books (not legal to bet in CA; never a bet leg), sharpest first: Upside's
    # CLV study ranks FanDuel then DraftKings top among sportsbooks; OddsJam and most sharp
    # bettors devig against Pinnacle and BetOnline. Soft books that limit winners (BetMGM,
    # BetRivers, Hard Rock) are left out. Circa and Caesars (williamhill_us) need a paid plan.
    signal_venues: tuple[str, ...] = ('fanduel', 'draftkings', 'pinnacle', 'betonlineag')
    # Pick'em (DFS) apps: their props are compared with the fair price, never bet or alerted.
    # They only have player props, so they join prop calls only (see prop_bookmakers).
    dfs_venues: tuple[str, ...] = ('prizepicks', 'underdog', 'pick6', 'parlayplay')
    min_minutes_between_calls: float = 270  # ~5 scans/day of 3 credits on the free plan.
    max_credits_per_day: int = 16
    min_credits_left: int = 20
    max_quote_age_seconds: float = 60
    include_live: bool = False
    alerts: bool = False
    auto_scan: bool = True  # False: only the dashboard's Scan now spends credits.
    # Player props, game props, periods, alternates: fetched one game at a time.
    # ('all',) = every market at least two bet venues offer for that game.
    extra_markets: tuple[str, ...] = ()
    max_events_per_scan: int = 10
    # +EV: exchange prices better than the no-vig FanDuel/DraftKings fair price.
    ev_min: Decimal = Decimal('0.02')  # Expected profit per $1 after fees (2%).
    ev_min_books: int = 1  # Reference books that must price every outcome.
    ev_alerts: bool = False  # Phone alerts for +EV bets (needs alerts = true too).
    # Which venues set the fair price. () = signal_venues (FanDuel/DraftKings). Low-vig
    # exchanges like novig/prophetx can be sharp references too; a venue is never
    # checked against a fair price that includes itself.
    ev_reference: tuple[str, ...] = ()
    # How the vig is removed from reference prices: multiplicative (default),
    # additive, power, or worst (lowest fair chance of the three, most cautious).
    devig: str = 'multiplicative'
    # Custom fair-odds weights (venue -> 0..10), like Upside's "sharp books only /
    # Pinnacle only / custom weights". Unlisted reference venues count 1; 0 drops one.
    fair_weights: dict = field(default_factory=dict)
    # Momentum: reference books moved >= momentum_min (probability points) since the
    # last scan, but a bet venue still shows its old price. Compares scans up to
    # momentum_window_minutes apart.
    momentum_min: Decimal = Decimal('0.03')
    momentum_window_minutes: float = 30
    momentum_alerts: bool = False
    # Middles: Over/home at a lower line + Under/away at a higher line. Shown when the
    # usual result (one wins, one loses) costs at most middle_max_loss of the stake.
    middle_max_loss: Decimal = Decimal('0.05')
    middle_alerts: bool = False
    fees: dict = field(default_factory=lambda: dict(arbscan.DEFAULT_FEES))
    max_stake: dict = field(default_factory=dict)  # Venue -> your own Decimal stake ceiling.
    # ProphetX's own prices (your read-only use of a ProphetX API key) replace the Odds
    # API's ProphetX prices on matching games. Keys: config or PROPHETX_ACCESS_KEY/_SECRET_KEY.
    prophetx_direct: bool = False
    prophetx_access_key: str = field(default='', repr=False)
    prophetx_secret_key: str = field(default='', repr=False)
    prophetx_sandbox: bool = False
    # ProphetX pushes price changes over its WebSocket (needs prophetx_direct).
    prophetx_stream: bool = False
    # Gemini best prices over its WebSocket (needs "gemini" in bet_venues and an account- key
    # with a time based nonce in [keys]); also lets Gemini join in-play arbs.
    gemini_stream: bool = False
    # Auto-scans only inside these local-time windows, as minutes after midnight:
    # ((1035, 1245),) = 5:15 PM to 8:45 PM. Empty = any time. Scan now ignores this.
    scan_windows: tuple = ()

    @property
    def bookmakers(self):
        return tuple(dict.fromkeys((*self.bet_venues, *self.signal_venues, *self.dfs_venues)))

    @property
    def api_bet_venues(self):
        """Bet venues The Odds API carries (Gemini is read directly, for free)."""
        return tuple(v for v in self.bet_venues if v not in DIRECT_VENUES)

    @property
    def line_bookmakers(self):
        """Game-line calls: pick'em apps have no game lines, so they are left out."""
        return tuple(dict.fromkeys((*self.api_bet_venues, *self.signal_venues)))

    @property
    def prop_bookmakers(self):
        """Prop calls: bet venues + pick'em apps, then comparison books (sharpest first)
        until the 10-book credit group is full. More books than that never cost extra here."""
        base = tuple(dict.fromkeys((*self.api_bet_venues, *self.dfs_venues)))
        room = max(0, math.ceil(len(base) / 10) * 10 - len(base))
        signal = [v for v in self.signal_venues if v not in base]
        return base + tuple(signal[:room])

    @property
    def book_groups(self):
        """Credit groups per prop market fetched."""
        return math.ceil(len(self.prop_bookmakers) / 10)

    @property
    def reference(self):
        return self.ev_reference or self.signal_venues

    @property
    def cost_per_sport(self):
        return len(self.markets) * math.ceil(len(self.line_bookmakers) / 10)

    @property
    def cost_per_cycle(self):
        return self.cost_per_sport * len(self.sports)

    def scan_settings(self):
        return arbscan.Settings(self.bet_venues, self.fees, self.max_quote_age_seconds,
                                self.include_live, dict(self.max_stake))


def load_settings(raw: dict, *, required: bool) -> OddsSettings:
    if not isinstance(raw, dict):
        raise ValueError('oddsapi must be a TOML table')
    known = {'api_key', 'sports', 'markets', 'bet_venues', 'signal_venues', 'dfs_venues',
             'min_minutes_between_calls', 'max_credits_per_day', 'min_credits_left',
             'max_quote_age_seconds', 'include_live', 'alerts', 'auto_scan', 'fees', 'max_stake',
             'extra_markets', 'max_events_per_scan', 'ev_min', 'ev_min_books', 'ev_alerts',
             'ev_reference', 'devig', 'fair_weights', 'momentum_min', 'momentum_window_minutes', 'momentum_alerts',
             'middle_max_loss', 'middle_alerts', 'prophetx_direct', 'prophetx_access_key',
             'prophetx_secret_key', 'prophetx_sandbox', 'prophetx_stream', 'gemini_stream', 'scan_windows'}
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
    extra = raw.get('extra_markets', [])
    if extra == 'all':
        extra = ('all',)
    else:
        extra = keys('extra_markets', (), BOOK_KEY, allow_empty=True)
        if 'all' in extra:
            raise ValueError('oddsapi.extra_markets: use "all" on its own, or a list of market keys')
    bet = keys('bet_venues', defaults.bet_venues, BOOK_KEY)
    if set(bet) - set(arbscan.BET_VENUES):
        # FanDuel/DraftKings sportsbooks are not legal in California.
        raise ValueError('oddsapi.bet_venues may only list kalshi, polymarket_us, novig, prophetx, gemini')
    signal = keys('signal_venues', defaults.signal_venues, BOOK_KEY, allow_empty=True)
    if set(bet) & set(signal):
        raise ValueError('A venue cannot be both a bet venue and a signal venue')
    dfs = keys('dfs_venues', defaults.dfs_venues, BOOK_KEY, allow_empty=True)
    if set(dfs) - set(DFS_VENUES):
        raise ValueError('oddsapi.dfs_venues may only list ' + ', '.join(DFS_VENUES))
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

    ev_min = money(raw.get('ev_min', '0.02'))
    if not ev_min.is_finite() or not Decimal('0.001') <= ev_min <= 1:
        raise ValueError('oddsapi.ev_min must be from "0.001" to "1" (0.02 = 2%)')
    momentum_min = money(raw.get('momentum_min', '0.03'))
    if not momentum_min.is_finite() or not Decimal('0.005') <= momentum_min <= Decimal('0.5'):
        raise ValueError('oddsapi.momentum_min must be from "0.005" to "0.5" (0.03 = 3 points)')
    reference = keys('ev_reference', (), BOOK_KEY, allow_empty=True)
    if set(reference) - set(bet) - set(signal):
        raise ValueError('oddsapi.ev_reference may only list venues in bet_venues or signal_venues')
    devig = raw.get('devig', 'multiplicative')
    if devig not in arbscan.DEVIG_METHODS:
        raise ValueError('oddsapi.devig must be one of: ' + ', '.join(arbscan.DEVIG_METHODS))
    weights = raw.get('fair_weights', {})
    if not isinstance(weights, dict):
        raise ValueError('oddsapi.fair_weights must be a table like { pinnacle = 3, fanduel = 1 }')
    fair_weights = {}
    for venue, w in weights.items():
        if venue not in set(bet) | set(signal) | set(dfs) or type(w) not in (int, float) \
                or not math.isfinite(w) or not 0 <= w <= 10:
            raise ValueError('oddsapi.fair_weights: each venue must be one you scan, weight 0 to 10')
        fair_weights[venue] = money(str(w))
    middle_max_loss = money(raw.get('middle_max_loss', '0.05'))
    if not middle_max_loss.is_finite() or not Decimal(0) <= middle_max_loss <= Decimal('0.25'):
        raise ValueError('oddsapi.middle_max_loss must be from "0" to "0.25" (0.05 = 5%)')
    for flag in ('include_live', 'alerts', 'auto_scan', 'ev_alerts', 'momentum_alerts', 'middle_alerts',
                 'prophetx_direct', 'prophetx_sandbox', 'prophetx_stream', 'gemini_stream'):
        if flag in raw and type(raw[flag]) is not bool:
            raise ValueError(f'oddsapi.{flag} must be true or false')
    settings = OddsSettings(
        key, sports, markets, bet, signal, dfs,
        number('min_minutes_between_calls', 1, 1440),
        number('max_credits_per_day', 1, 100_000, integer=True),
        number('min_credits_left', 0, 1_000_000, integer=True),
        number('max_quote_age_seconds', 10, 600),
        raw.get('include_live', False), raw.get('alerts', False), raw.get('auto_scan', True),
        extra_markets=extra, max_events_per_scan=number('max_events_per_scan', 1, 100, integer=True),
        fees=fees, max_stake=max_stake, ev_min=ev_min,
        ev_min_books=number('ev_min_books', 1, 10, integer=True), ev_alerts=raw.get('ev_alerts', False),
        ev_reference=reference, devig=devig, fair_weights=fair_weights, momentum_min=momentum_min,
        momentum_window_minutes=number('momentum_window_minutes', 1, 1440),
        momentum_alerts=raw.get('momentum_alerts', False),
        middle_max_loss=middle_max_loss, middle_alerts=raw.get('middle_alerts', False),
        scan_windows=scan_windows(raw.get('scan_windows', [])),
        **prophetx_settings(raw, bet))
    if len(settings.bookmakers) > 20:
        raise ValueError('Keep bet_venues + signal_venues + dfs_venues to 20 or fewer')
    if settings.cost_per_cycle > settings.max_credits_per_day:
        raise ValueError(f'One scan costs {settings.cost_per_cycle} credits, more than '
                         'oddsapi.max_credits_per_day')
    return settings


WINDOW = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)-([01]?\d|2[0-3]):([0-5]\d)$')


def scan_windows(value) -> tuple:
    """["17:15-20:45", ...] (24-hour, this computer's time zone) -> ((start, end) minutes, ...)."""
    if not isinstance(value, list) or len(value) > 6:
        raise ValueError('oddsapi.scan_windows must be a list like ["17:15-20:45"]')
    out = []
    for text in value:
        m = WINDOW.match(text.replace(' ', '')) if isinstance(text, str) else None
        if not m:
            raise ValueError('oddsapi.scan_windows: use 24-hour "HH:MM-HH:MM", like "17:15-20:45"')
        a, b = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
        if a >= b:
            raise ValueError('oddsapi.scan_windows: each window must end after it starts, same day')
        out.append((a, b))
    return tuple(out)


def in_window(windows, ts) -> bool:
    if not windows:
        return True
    t = datetime.fromtimestamp(ts)  # Local time, like the times in config.toml.
    minute = t.hour * 60 + t.minute
    return any(a <= minute < b for a, b in windows)


def prophetx_settings(raw: dict, bet) -> dict:
    """prophetx_direct + its keys. The keys never leave this machine except to ProphetX."""
    out = {'prophetx_direct': raw.get('prophetx_direct', False),
           'prophetx_sandbox': raw.get('prophetx_sandbox', False),
           'prophetx_stream': raw.get('prophetx_stream', False),
           'gemini_stream': raw.get('gemini_stream', False)}
    if out['prophetx_stream'] and not out['prophetx_direct']:
        raise ValueError('oddsapi.prophetx_stream needs prophetx_direct = true')
    if out['gemini_stream'] and 'gemini' not in bet:
        raise ValueError('oddsapi.gemini_stream needs "gemini" in bet_venues')
    for name, env in (('prophetx_access_key', 'PROPHETX_ACCESS_KEY'), ('prophetx_secret_key', 'PROPHETX_SECRET_KEY')):
        value = os.environ.get(env) or raw.get(name, '')
        if not isinstance(value, str) or len(value) > 512 or (value and (
                not value.isascii() or any(c.isspace() or ord(c) < 33 for c in value))):
            raise ValueError(f'oddsapi.{name} must be the key text from ProphetX (no spaces)')
        out[name] = value
    if out['prophetx_direct']:
        if 'prophetx' not in bet:
            raise ValueError('oddsapi.prophetx_direct needs prophetx in bet_venues')
        if not (out['prophetx_access_key'] and out['prophetx_secret_key']):
            raise ValueError('oddsapi.prophetx_direct needs prophetx_access_key and prophetx_secret_key '
                             '(or PROPHETX_ACCESS_KEY / PROPHETX_SECRET_KEY)')
    return out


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


def wants(settings, kind) -> bool:
    if kind in settings.markets:
        return True
    extra = settings.extra_markets
    return extra == ('all',) or kind in extra


def known_shape(names: set, home, away) -> bool:
    """A complete set of outcomes: only then can best prices across venues form an arb."""
    return (names in ({'Over', 'Under'}, {'Yes', 'No'}, {home, away}, {home, away, 'Draw'})
            and None not in names)


def groups(events: list, settings: OddsSettings) -> tuple[list[MarketGroup], int]:
    """Normalize /odds and /events/{id}/odds events into outcome groups.
    Returns (groups, skipped quotes). Featured markets (h2h, spreads, totals) and
    extra markets (player props, game props, periods, alternates) share one rule:
    outcomes are grouped by market, player/team (description) and line."""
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
        by_group, raw_names = {}, {}
        for book in event.get('bookmakers') or []:
            venue = book.get('key')
            if venue not in wanted:
                continue
            for market in book.get('markets') or []:
                kind = market.get('key')
                if not isinstance(kind, str) or not wants(settings, kind):
                    continue
                for outcome in market.get('outcomes') or []:
                    try:
                        name, point = outcome['name'], outcome.get('point')
                        who = outcome.get('description')
                        if not isinstance(name, str) or not name:
                            raise ValueError('Missing outcome name')
                        if who is not None and (not isinstance(who, str) or not who):
                            raise ValueError('Bad outcome description')
                        if 'spreads' in kind and who is None:
                            # Spreads (incl. alternates, periods): group by the home team's line.
                            if name not in (home, away):
                                raise ValueError('Unknown spread team')
                            p = money(point)
                            line = str(p if name == home else -p)
                            label = f'{name} {"+" if p > 0 else ""}{p}'
                        elif who is not None:
                            # Player/team props: one group per player, stat and line.
                            line = who + ('' if point is None else f' {money(point)}')
                            label = f'{who} {name}' + ('' if point is None else f' {money(point)}')
                        elif point is not None:
                            line = str(money(point))
                            label = f'{name} {line}'
                        else:
                            line, label = '', name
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
                    raw_names.setdefault((kind, line), set()).add(name)
        for (kind, line), quotes in by_group.items():
            outcomes = tuple(dict.fromkeys(q.outcome for q in quotes))
            names = raw_names[(kind, line)]
            ok = known_shape(names, home, away) or kind in MARKETS
            found.append(MarketGroup(event_id, sport, title, commence, kind, line, outcomes,
                                     tuple(quotes), ok))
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

    def allows(self, cost: int) -> bool:
        """Daily cap and reserve only, for the extra per-game calls inside one scan."""
        self.reload()
        s = self.state
        credits = s['credits_today'] if s['day'] == self.today() else 0
        return (credits + cost <= self.settings.max_credits_per_day
                and (s['remaining'] is None or s['remaining'] - cost >= self.settings.min_credits_left))

    def next_call_at(self):
        return self.state['last_call_at'] + self.settings.min_minutes_between_calls * 60

    def spend(self, cost: int, quota: dict, touch: bool = True):
        """touch=False (shadow rechecks) counts credits without pushing back the next scan."""
        self.reload()
        day = self.today()
        if self.state['day'] != day:
            self.state.update(day=day, credits_today=0)
        self.state['credits_today'] += quota.get('last', cost)
        if touch:
            self.state['last_call_at'] = self.clock()
        for name in ('remaining', 'used'):
            if name in quota:
                self.state[name] = quota[name]
        self.save()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_status(self.path, self.state)


def gemini_reviewed(events) -> set:
    """Ids of events whose Gemini game-winner rules are reviewed."""
    return {e.get('id') for e in events if isinstance(e, dict) and e.get(gemini.REVIEWED_FLAG)}


def gemini_blocked(arb, group, reviewed, now) -> bool:
    """An arb with a Gemini leg on a market whose rules aren't reviewed: no phone alert."""
    return (any(leg.quote.venue == 'gemini' for leg in arb.legs)
            and not gemini.alertable(group, reviewed, now))


def _momentum_row(m, prev_at, now) -> dict:
    return {'venue': m.quote.venue, 'outcome': m.quote.outcome, 'odds': str(m.quote.odds),
            'after_fees': str(round(m.effective_odds, 4)),
            'fair_before': str(round(m.fair_before, 4)), 'fair_now': str(round(m.fair_now, 4)),
            'fair_odds': str(round(1 / m.fair_now, 3)), 'move': str(round(m.move, 4)),
            'ev': str(round(m.ev, 4)), 'stake': str(m.stake), 'url': m.quote.url,
            'minutes_since_last_scan': round((now - prev_at) / 60, 1),
            'age_seconds': round(now - m.quote.observed_at, 1)}


class OddsTracker:
    """One scan per allowed call window. Writes data/oddsapi.json each scan."""

    def __init__(self, settings: OddsSettings, limits, data_dir: Path, client=None, clock=None, gemini_fetch=None,
                 prophetx_session=None):
        self.settings, self.limits, self.data_dir = settings, limits, data_dir
        self.gemini_fetch = gemini_fetch or gemini.public_fetch
        self.gemini_stats = None
        self.prophetx_session = prophetx_session
        # source = "all": the direct feed's latest report (Kalshi/Polymarket US/Novig moneylines
        # with order-book depth), set by `run` before each scan.
        self.live_report = None
        self.prophetx_stats = None
        self.prophetx_stream = None  # ProphetXStream, set by `run` when prophetx_stream is on.
        self._px_raw = None  # Last REST snapshot of ProphetX games, reused while the stream is live.
        self.gemini_stream = None  # GeminiStream, set by `run` when [oddsapi] gemini_stream is on.
        self._gm_pages, self._gm_at = None, 0.0  # Last REST pages of Gemini games.
        self.clock = clock or (lambda: time.time())
        self.client = client or Client(settings.api_key)
        self.budget = Budget(data_dir / 'oddsapi-budget.json', settings, clock)
        self.report = {'state': 'idle', 'updated_at': None, 'markets_received': 0,
                       'alert_blockers': {}}
        self.fresh = False
        self.last_events, self.last_scan_at = None, 0.0  # Reused by the free refresh.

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
        if not manual and not in_window(self.settings.scan_windows, self.clock()):
            self.report = {**self.report, 'waiting': 'outside_scan_window', 'next_call_at': None}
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
        before = (self.budget.state.get('day'), self.budget.state.get('credits_today', 0))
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
                      'bookmakers': ','.join(self.settings.line_bookmakers),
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
        if 'gemini' in self.settings.bet_venues and events:
            self.add_gemini(events, errors)
        if self.settings.prophetx_direct and events:
            self.add_prophetx(events, errors)
        extra_skipped = self.extra_markets(events, errors) if self.settings.extra_markets else None
        if manual and errors and not events:
            # A failed Scan now keeps the last good scan on the board.
            self.report = {**self.report, 'waiting': next(iter(errors.values()))}
            return []
        self.fresh = True  # A scan was attempted; its report replaces the last one.
        if events:
            try:  # Local /v4 odds feed history; no extra credits.
                from .oddsfeed import record_oddsapi
                record_oddsapi(self.data_dir, events, self.clock())
            except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, ArithmeticError):
                pass
        if len(idle) == len(self.settings.sports):
            self.budget.spend(0, {})  # Space out even free checks.
        self.add_direct(events, errors)
        arbs = self.evaluate(events, errors, self.clock())
        if events:
            self.last_events, self.last_scan_at = events, self.clock()
        day, today = self.budget.state.get('day'), self.budget.state.get('credits_today', 0)
        self.report['last_scan_credits'] = today - before[1] if day == before[0] else today
        self.report['sports_without_games'] = idle
        if extra_skipped is not None:
            self.report['extra_markets'] = extra_skipped
        write_status(self.data_dir / 'oddsapi.json', self.report)
        return arbs

    def extra_markets(self, events: list, errors: dict) -> dict:
        """Per-game props and other non-featured markets. Appends to events.
        Each game costs 1 credit to list its markets, then 1 per market fetched;
        only markets at least two bet venues offer are fetched (others can't arb).
        Calls run in parallel (PARALLEL at a time); credits are checked before
        each batch, so the daily cap and reserve still hold."""
        s, now = self.settings, self.clock()
        games = {}
        for e in events:
            try:
                start = iso_seconds(e.get('commence_time'))
                if isinstance(e.get('id'), str) and isinstance(e.get('sport_key'), str) \
                        and (s.include_live or start > now):
                    games.setdefault(e['id'], (start, e['sport_key']))
            except (ValueError, AttributeError):
                continue
        order = sorted(games.items(), key=lambda kv: kv[1][0])[:s.max_events_per_scan]
        stats = {'games_checked': 0, 'markets_fetched': 0, 'stopped': None}
        bet, dfs, signal = set(s.bet_venues), set(s.dfs_venues), set(s.signal_venues)
        books, groups_n = ','.join(s.prop_bookmakers), s.book_groups

        def run(calls):
            """[(tag, path, params)] -> {tag: (data, quota) or OddsApiError}"""
            out = {}
            if not calls:
                return out
            with ThreadPoolExecutor(max_workers=min(PARALLEL, len(calls))) as pool:
                futures = {pool.submit(self.client.get, path, params): tag for tag, path, params in calls}
                for f in futures:
                    try:
                        data, quota, _, _ = f.result()
                        out[futures[f]] = (data, quota)
                    except OddsApiError as exc:
                        out[futures[f]] = exc
            return out

        # 1) List each game's markets (1 credit each), as many as the budget allows.
        self.budget.reload()
        affordable = [g for i, g in enumerate(order) if self.budget.allows(i + 1)]
        if len(affordable) < len(order):
            stats['stopped'] = 'credit_cap'
        listings = run([(eid, f'/v4/sports/{sport}/events/{eid}/markets',
                         {'bookmakers': books, 'dateFormat': 'iso'}) for eid, (_, sport) in affordable])
        wanted = []
        for eid, (_, sport) in affordable:
            result = listings.get(eid)
            if isinstance(result, OddsApiError):
                errors[f'{sport} props'] = str(result)
                self.budget.spend(1, {})
                continue
            listing, quota = result
            self.budget.spend(1, quota)
            stats['games_checked'] += 1
            offered = {}
            try:
                for book in (listing or {}).get('bookmakers') or []:
                    if book.get('key') in bet | dfs | signal:
                        for m in book.get('markets') or []:
                            if isinstance(m.get('key'), str):
                                offered.setdefault(m['key'], set()).add(book['key'])
            except (AttributeError, TypeError):
                errors[f'{sport} props'] = 'Unexpected markets response'
                continue
            # Two bet venues (arbs, middles) or a bet/pick'em app plus a reference book (+EV).
            # Pick'em Fantasy Score lines have no sportsbook price, but the board's Fantasy
            # scores tool compares them with the books' props, so they come along (1 credit).
            keys = sorted(k for k, venues in offered.items()
                          if (len(venues & bet) >= 2 or (venues & (bet | dfs) and venues & signal)
                              or (k in PICKEM_ONLY and venues & dfs))
                          and k not in s.markets and BOOK_KEY.fullmatch(k)
                          and (s.extra_markets == ('all',) or k in s.extra_markets))
            if keys:
                wanted.append((eid, sport, keys))
        # 2) Fetch the odds for those markets, again only what the budget allows.
        planned, cost = [], 0
        for eid, sport, keys in wanted:
            if not self.budget.allows(cost + len(keys) * groups_n):
                stats['stopped'] = 'credit_cap'
                break
            planned.append((eid, sport, keys))
            cost += len(keys) * groups_n
        odds = run([(eid, f'/v4/sports/{sport}/events/{eid}/odds', {
            'markets': ','.join(keys), 'bookmakers': books, 'oddsFormat': 'decimal',
            'dateFormat': 'iso', 'includeLinks': 'true', 'includeBetLimits': 'true'})
            for eid, sport, keys in planned])
        for eid, sport, keys in planned:
            result = odds.get(eid)
            if isinstance(result, OddsApiError):
                errors[f'{sport} props'] = str(result)
                self.budget.spend(len(keys) * groups_n, {})  # May have been charged.
                continue
            data, quota = result
            self.budget.spend(len(keys) * groups_n, quota)
            if not isinstance(data, dict):
                errors[f'{sport} props'] = 'Unexpected event odds response'
                continue
            events.append(data)
            stats['markets_fetched'] += len(keys)
        return stats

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

    def load_snapshot(self, now):
        """Last scan's sharp fair prices and bet-venue odds, if recent enough."""
        try:
            data = json.loads((self.data_dir / 'oddsapi-prev.json').read_text(encoding='utf-8'))
            at = float(data['saved_at'])
            groups = data['groups']
            if not isinstance(groups, dict):
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError):
            return {}, 0.0
        if not 0 < now - at <= self.settings.momentum_window_minutes * 60:
            return {}, 0.0
        return groups, at

    def save_snapshot(self, snapshot, now):
        if not snapshot:
            return  # A failed or empty scan keeps the last good one.
        try:
            write_status(self.data_dir / 'oddsapi-prev.json', {'saved_at': now, 'groups': snapshot})
        except (OSError, ValueError):
            pass  # Momentum is best effort; never break a scan over it.

    def add_gemini(self, events, errors, reuse_seconds=0):
        """Free: Gemini's public game-winner prices join the matching games as a book.
        With the Gemini stream on, its live prices replace the REST ones (and allow in-play)."""
        try:
            now = self.clock()
            if self._gm_pages is None or not 0 <= now - self._gm_at < reuse_seconds:
                keys = [e.get('sport_key') for e in events if isinstance(e, dict)]
                self._gm_pages, self._gm_at = gemini.fetch_pages(self.gemini_fetch, keys), now
            stream = self.gemini_stream
            if stream is not None:
                stream.watch(gemini.symbols(self._gm_pages))
            found = gemini.from_pages(self._gm_pages, (lambda sym: stream.quote(sym, now)) if stream else None)
            self.gemini_stats = {'games_found': len(found), 'games_matched': gemini.attach(events, found, now),
                                 'live_games': sum(1 for g in found if g.get('live'))}
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            errors['gemini'] = type(exc).__name__
            self.gemini_stats = {'games_found': 0, 'games_matched': 0}

    def refresh_gemini(self, events, errors):
        """Between scans: put the Gemini stream's live prices back on the games (no credits).
        Re-reads Gemini's REST game list at most every GEMINI_REST_EVERY seconds."""
        if self.gemini_stream is None or 'gemini' not in self.settings.bet_venues or not events:
            return
        for ev in events:
            if isinstance(ev, dict):
                ev['bookmakers'] = [b for b in ev.get('bookmakers') or [] if b.get('key') != 'gemini']
        self.add_gemini(events, errors, reuse_seconds=GEMINI_REST_EVERY)

    def add_direct(self, events, errors):
        """Free: the direct feed's seconds-old Kalshi/Polymarket US/Novig moneylines, with the
        size for sale at that price as each side's bet limit, replace the Odds API's."""
        if not (self.live_report and events):
            return
        from .freerefresh import overlay_direct
        try:
            self.direct_stats = {'games_matched': overlay_direct(events, self.live_report, self.settings.bet_venues)}
        except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError) as exc:
            errors['direct'] = type(exc).__name__

    def add_prophetx(self, events, errors, sport_keys=(), add_missing=False):
        """Free: ProphetX's own (fresher) prices replace the Odds API's on matching games.
        add_missing (free mode) also adds ProphetX games the events don't have yet."""
        s = self.settings
        try:
            session = self.prophetx_session or prophetx.session_for(
                s.prophetx_access_key, s.prophetx_secret_key, s.prophetx_sandbox)
            keys = [e.get('sport_key') for e in events if isinstance(e, dict)] + list(sport_keys)
            found = self._prophetx_games(session, keys)
            if add_missing:
                events.extend(prophetx.missing_events(events, found))
            self.prophetx_stats = {'games_found': len(found),
                                   'games_matched': prophetx.attach(events, found, self.clock())}
        except prophetx.ProphetXError as exc:
            errors['prophetx'] = str(exc)  # Never holds a key or token.
            self.prophetx_stats = {'games_found': 0, 'games_matched': 0}
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            errors['prophetx'] = type(exc).__name__
            self.prophetx_stats = {'games_found': 0, 'games_matched': 0}

    def _prophetx_games(self, session, keys):
        """REST every call without the stream. With it: a REST snapshot every REST_EVERY
        seconds, and pushed price changes laid over it in between."""
        from . import prophetx_stream
        stream, raw, now = self.prophetx_stream, self._px_raw, self.clock()
        if (stream is None or raw is None or not 0 <= now - raw['at'] < prophetx_stream.REST_EVERY
                or not set(k for k in keys if k) <= raw['keys']):
            raw = self._px_raw = prophetx.fetch_raw(session, keys, self.clock)
            if stream is not None:
                stream.watch(e['event_id'] for e, _, _ in raw['rows'])
        return prophetx.build_games(raw, stream, now)

    def _arb_without_gemini(self, group, scan, now) -> list:
        """The best arb that leaves Gemini out, so an unreviewed Gemini leg can't hide a real one."""
        venues = tuple(v for v in scan.bet_venues if v != 'gemini')
        alt = arbscan.find_arb(group, replace(scan, bet_venues=venues), self.limits.max_cost, now)
        good = alt is not None and arbscan.qualifies(alt, self.limits.min_profit, self.limits.min_roi)
        return [alt] if good else []

    def evaluate(self, events, errors, now):
        s = self.settings
        try:
            found, skipped = groups(events, s)
        except (KeyError, ValueError, TypeError, ArithmeticError) as exc:
            found, skipped = [], 0
            errors['parse'] = type(exc).__name__
        scan = s.scan_settings()
        reviewed = gemini_reviewed(events)
        arbs, rows = [], []
        self.paper_candidates = []  # Every qualifying arb, alerts on or off.
        previous, prev_at = self.load_snapshot(now)
        snapshot = {}
        for g in found:
            arb, ok, block, alerts = self._arb_for(g, scan, reviewed, now)
            arbs.extend(alerts)
            ref, age = s.reference, s.max_quote_age_seconds
            fair = arbscan.fair_probabilities(g, ref, now, age, s.devig, s.fair_weights)
            evs = self._ev_for(g, scan, fair, now)
            if s.alerts and s.ev_alerts:
                arbs.extend(b for b in evs if b.quote.venue != 'gemini' or gemini.alertable(g, reviewed, now))
            # Momentum: sharp (signal) books only, compared with the last scan.
            gid = arbscan.group_id(g)
            sharp = arbscan.fair_probabilities(g, s.signal_venues, now, age)
            moms = self._momentum_for(g, scan, sharp, previous.get(gid), prev_at, now)
            if s.alerts and s.momentum_alerts:
                arbs.extend(moms)
            if sharp:
                snapshot[gid] = {'fair': {o: str(p) for o, p in sharp.items()},
                                 'odds': {q.venue + '|' + q.outcome: str(q.odds) for q in g.quotes
                                          if q.venue in s.bet_venues}}
            row = self._row(g, scan, fair, now)
            row.update({'arb': None if arb is None else arb.payload(),
                        'alert_eligible': ok and s.alerts, 'blockers': sorted(set(block)),
                        'ev': [self._ev_row(b, scan, now) for b in evs],
                        'momentum': [_momentum_row(m, prev_at, now) for m in moms]})
            rows.append(row)
        self.save_snapshot(snapshot, now)
        try:  # Line history for the price chart; best effort, no credits.
            from .linewatch import record_lines
            record_lines(self.data_dir / 'lines.db', rows, now)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, ArithmeticError):
            pass
        middles = arbscan.find_middles(found, scan, self.limits.max_cost, now, s.middle_max_loss)
        if s.alerts and s.middle_alerts:
            arbs.extend(middles)
        # Arbs first, then the closest-to-arb clean markets, then blocked ones.
        rows.sort(key=lambda r: (r['arb'] is None, not r['ev'], bool(r['blockers']) and r['arb'] is None,
                                 Decimal(r['implied_total_after_fees'] or 9)))
        self.report = self._report(events, found, skipped, errors, rows, middles, prev_at, now)
        write_status(self.data_dir / 'oddsapi.json', self.report)
        return sorted(arbs, key=lambda a: a.profit, reverse=True)

    def _arb_for(self, g, scan, reviewed, now):
        """(best arb, qualifies, blockers, arbs to alert) for one market."""
        s = self.settings
        arb = arbscan.find_arb(g, scan, self.limits.max_cost, now)
        ok = arb is not None and arbscan.qualifies(arb, self.limits.min_profit, self.limits.min_roi)
        block = arbscan.blockers(g, scan, now)
        if arb is not None and not ok:
            block.append('below_min_profit_or_roi')
        # Gemini legs alert only on reviewed rules (NBA/NHL pregame winners); else paper only.
        gem = arb is not None and gemini_blocked(arb, g, reviewed, now)
        if gem:
            block.append('gemini_rules_unreviewed')
        if ok and not s.alerts:
            block.append('oddsapi_alerts_disabled')
        if ok:
            self.paper_candidates.append(arb)
        alerts = []
        if ok and s.alerts and not gem:
            alerts = [arb]
        elif ok and s.alerts:
            alerts = self._arb_without_gemini(g, scan, now)
        return arb, ok, block, alerts

    def _ev_for(self, g, scan, fair, now) -> list:
        s = self.settings
        ref, age = s.reference, s.max_quote_age_seconds
        if not set(ref) & set(s.bet_venues):
            books = arbscan.signal_books(g, ref, now, age)
            if books < s.ev_min_books:
                return []
            return arbscan.find_ev(g, scan, fair, books, self.limits.max_cost, now, s.ev_min, reference=ref)
        # A bet venue in the reference: price it against the others only.
        evs = []
        for venue in s.bet_venues:
            others = tuple(r for r in ref if r != venue)
            n = arbscan.signal_books(g, others, now, age)
            if others and n >= s.ev_min_books:
                evs += arbscan.find_ev(g, scan, arbscan.fair_probabilities(g, others, now, age, s.devig, s.fair_weights), n,
                                       self.limits.max_cost, now, s.ev_min, (venue,), others)
        evs.sort(key=lambda b: b.ev, reverse=True)
        return evs

    def _momentum_for(self, g, scan, sharp, before, prev_at, now) -> list:
        if not (before and sharp):
            return []
        try:
            return arbscan.find_momentum(
                g, scan, sharp, {o: Decimal(v) for o, v in before['fair'].items()},
                {tuple(k.split('|', 1)): Decimal(v) for k, v in before['odds'].items()},
                prev_at, self.limits.max_cost, now, self.settings.momentum_min, Decimal('0.001'))
        except (ArithmeticError, ValueError, KeyError, TypeError, AttributeError):
            return []  # A damaged snapshot only skips momentum for this market.

    def _row(self, g, scan, fair, now) -> dict:
        """The board's row for one market (arb, EV and momentum are added by the caller)."""
        s = self.settings
        best = arbscan.best_quotes(g, scan, now)
        implied = (sum((1 / e for _, e in best.values()), Decimal(0))
                   if set(best) == set(g.outcomes) else None)
        return {
            'gid': arbscan.group_id(g), 'event_id': g.event_id, 'sport': g.sport, 'title': g.title,
            'commence_at': g.commence_at, 'market': g.label,
            'best': {o: {'venue': q.venue, 'odds': str(q.odds),
                         'after_fees': str(round(e, 4)), 'age_seconds': round(now - q.observed_at, 1),
                         'url': q.url} for o, (q, e) in best.items()},
            'signal': {q.outcome + ' @ ' + q.venue: str(q.odds) for q in g.quotes
                       if q.venue in s.signal_venues},
            # Every quote in the group, for the dashboard's odds-by-venue table.
            'market_key': g.market, 'line': g.line,
            'quotes': [self._quote_row(q, g, scan, now) for q in g.quotes],
            'outcomes': list(g.outcomes),
            'fair_probability': None if fair is None else {o: str(round(p, 4)) for o, p in fair.items()},
            'implied_total_after_fees': None if implied is None else str(round(implied, 4)),
        }

    def _quote_row(self, q, g, scan, now) -> dict:
        s = self.settings
        bet = q.venue in s.bet_venues
        limit = scan.limit_for(q) if bet else None
        return {'venue': q.venue, 'outcome': q.outcome, 'odds': str(q.odds),
                'after_fees': (str(round(scan.fees[q.venue].effective_odds(q.odds, now >= g.commence_at), 4))
                               if bet and q.venue in scan.fees else None),
                'age_seconds': round(now - q.observed_at, 1),
                'role': 'bet' if bet else 'dfs' if q.venue in s.dfs_venues else 'signal',
                'bet_limit': None if limit is None else str(limit),
                'url': q.url if bet else None}

    @staticmethod
    def _ev_row(b, scan, now) -> dict:
        limit = scan.limit_for(b.quote)
        return {'venue': b.quote.venue, 'outcome': b.quote.outcome, 'odds': str(b.quote.odds),
                'after_fees': str(round(b.effective_odds, 4)),
                'fair_probability': str(round(b.fair_probability, 4)),
                'fair_odds': str(round(1 / b.fair_probability, 3)), 'books': b.books,
                'ev': str(round(b.ev, 4)), 'stake': str(b.stake), 'url': b.quote.url,
                'limit': None if limit is None else str(limit),
                'reference': list(b.reference),
                'age_seconds': round(now - b.quote.observed_at, 1)}

    def _report(self, events, found, skipped, errors, rows, middles, prev_at, now) -> dict:
        s = self.settings
        blockers = {}
        for r in rows:
            for b in r['blockers']:
                blockers[b] = blockers.get(b, 0) + 1
        return {
            'schema_version': 1, 'kind': 'ODDS_API_SCAN', 'source': 'oddsapi',
            'state': 'degraded' if errors else 'ok', 'updated_at': now,
            'sports': list(s.sports), 'markets': list(s.markets),
            'bet_venues': list(s.bet_venues), 'signal_venues': list(s.signal_venues),
            'dfs_venues': list(s.dfs_venues),
            'events': len(events), 'markets_received': len(found), 'skipped_quotes': skipped,
            'errors': errors, 'arbs_found': sum(r['arb'] is not None for r in rows),
            'ev_found': sum(len(r['ev']) for r in rows), 'ev_min': str(s.ev_min),
            'ev_reference': list(s.reference),
            'fair_weights': {v: str(w) for v, w in s.fair_weights.items()}, 'devig': s.devig,
            'momentum_found': sum(len(r['momentum']) for r in rows),
            'momentum_min': str(s.momentum_min), 'previous_scan_at': prev_at or None,
            'middles': [m.payload() for m in middles[:200]], 'middle_max_loss': str(s.middle_max_loss),
            'alerts_enabled': s.alerts, 'alert_blockers': blockers, 'gemini': self.gemini_stats,
            'prophetx_direct': self.prophetx_stats,
            'budget': self.budget.state,
            'next_call_at': self.budget.next_call_at() if s.auto_scan else None,
            'live_execution': False, 'groups': rows[:1500],  # Props add hundreds of markets.
        }


def list_sports(client: Client) -> tuple[list, dict]:
    """In-season sports. Free: costs no credits."""
    data, quota, _, _ = client.get('/v4/sports/', {})
    if not isinstance(data, list):
        raise OddsApiError('Unexpected sports response')
    return data, quota
