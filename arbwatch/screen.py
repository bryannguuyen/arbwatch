"""All-sports arbitrage screen across exchanges, fed by The Odds API.

An OddsJam-style screener: group the same game, market and line across
venues, take the best fee-adjusted price for every outcome, and flag groups
whose implied probabilities sum below 1. Prices are provider snapshots
(10-60 s old) without depth, so a hit is a lead to verify in the apps, not a
confirmed arbitrage. Nothing here places orders.

Fee model per venue: a binary contract paying $1 at price p = 1/decimal costs
p + c * p * (1 - p), where c is the venue's taker coefficient. A venue with no
configured coefficient is never used as a leg (unknown fees fail closed).
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_EVEN
import hashlib
import json
import math

from .models import money
from .oddsapi import MARKETS, Quote, credit_cost, parse_odds

EXCHANGES = ('kalshi', 'polymarket_us', 'novig', 'prophetx')
DEFAULT_FEES = {'kalshi': '0.07', 'polymarket_us': '0.095'}
NAMES = {'kalshi': 'Kalshi', 'polymarket_us': 'Polymarket US', 'novig': 'Novig',
         'prophetx': 'ProphetX'}
# Rounding allowance per leg for venue cent rounding of fees and fills.
LEG_BUFFER = Decimal('0.01')


@dataclass(frozen=True)
class ScreenSettings:
    api_key_env: str = 'ARBWATCH_ODDS_API_KEY'
    sports: tuple[str, ...] = ('all',)
    markets: tuple[str, ...] = MARKETS
    venues: tuple[str, ...] = EXCHANGES
    fees: dict = field(default_factory=lambda: {k: Decimal(v) for k, v in DEFAULT_FEES.items()})
    poll_seconds: float = 1800
    horizon_hours: float = 24
    include_live: bool = False
    min_seconds_to_start: float = 300
    max_quote_age_seconds: float = 120
    max_skew_seconds: float = 90
    min_roi: Decimal = Decimal('0.005')
    stake: Decimal = Decimal('100')
    round_to: Decimal = Decimal('1')
    reserve_credits: int = 25
    alerts: bool = False
    timezone: str = 'America/Los_Angeles'

    @property
    def bettable(self):
        return tuple(v for v in self.venues if v in self.fees)


def load_settings(raw) -> ScreenSettings:
    if raw is None:
        return ScreenSettings()
    if not isinstance(raw, dict):
        raise ValueError('[screen] must be a TOML table')

    def strings(name, default, allowed=None):
        value = raw.get(name, list(default))
        if (not isinstance(value, list) or not value
                or any(not isinstance(v, str) or not v.strip() for v in value)):
            raise ValueError(f'screen.{name} must be a nonempty list of strings')
        if allowed and any(v not in allowed for v in value):
            raise ValueError(f'screen.{name} may only contain {", ".join(allowed)}')
        return tuple(dict.fromkeys(value))

    def number(name, default, low, high):
        value = raw.get(name, default)
        if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f'screen.{name} must be a number from {low} to {high}')
        return float(value)

    def flag(name, default):
        value = raw.get(name, default)
        if type(value) is not bool:
            raise ValueError(f'screen.{name} must be true or false')
        return value

    fee_table = raw.get('fees', DEFAULT_FEES)
    if not isinstance(fee_table, dict):
        raise ValueError('[screen.fees] must be a table of venue = "coefficient"')
    fees = {}
    for venue, value in fee_table.items():
        if venue not in EXCHANGES:
            raise ValueError(f'Unknown venue in screen.fees: {venue}')
        if value in ('', None):
            continue  # Blank means unknown: that venue is watched, never a leg.
        if not isinstance(value, str):
            raise ValueError('screen.fees values must be decimal strings like "0.07"')
        coefficient = money(value)
        if not 0 <= coefficient <= 1:
            raise ValueError('screen.fees coefficients must be between 0 and 1')
        fees[venue] = coefficient
    sports = strings('sports', ('all',))
    if 'all' in sports and len(sports) > 1:
        raise ValueError('screen.sports is either ["all"] or a list of sport keys')
    key_env = raw.get('api_key_env', 'ARBWATCH_ODDS_API_KEY')
    tz = raw.get('timezone', 'America/Los_Angeles')
    if not isinstance(key_env, str) or not key_env.strip() or not isinstance(tz, str):
        raise ValueError('screen.api_key_env and screen.timezone must be strings')
    min_roi, stake, round_to = (money(raw.get(k, d)) for k, d in
                                (('min_roi', '0.005'), ('stake', '100'), ('round_to', '1')))
    if not 0 <= min_roi < 1 or not 1 <= stake <= 100000 or not Decimal('0.01') <= round_to <= stake:
        raise ValueError('Invalid screen.min_roi, screen.stake or screen.round_to')
    reserve = raw.get('reserve_credits', 25)
    if type(reserve) is not int or reserve < 0:
        raise ValueError('screen.reserve_credits must be a nonnegative integer')
    return ScreenSettings(
        api_key_env=key_env, sports=sports,
        markets=strings('markets', MARKETS, MARKETS),
        venues=strings('venues', EXCHANGES, EXCHANGES), fees=fees,
        poll_seconds=number('poll_seconds', 1800, 60, 86400),
        horizon_hours=number('horizon_hours', 24, 1, 168),
        include_live=flag('include_live', False),
        min_seconds_to_start=number('min_seconds_to_start', 300, 0, 86400),
        max_quote_age_seconds=number('max_quote_age_seconds', 120, 5, 3600),
        max_skew_seconds=number('max_skew_seconds', 90, 0, 3600),
        min_roi=min_roi, stake=stake, round_to=round_to, reserve_credits=reserve,
        alerts=flag('alerts', False), timezone=tz)


def effective_decimal(quote: Quote, coefficient: Decimal) -> Decimal:
    """Payout per dollar spent after the venue's taker fee."""
    price = 1 / quote.decimal
    return 1 / (price + coefficient * price * (1 - price))


def american(decimal: Decimal) -> str:
    if decimal >= 2:
        return f'+{int(((decimal - 1) * 100).to_integral_value(ROUND_HALF_EVEN))}'
    return f'-{int((100 / (decimal - 1)).to_integral_value(ROUND_HALF_EVEN))}'


def fmt_point(point: Decimal) -> str:
    text = format(point.normalize(), 'f')
    return text if point < 0 else f'+{text}'


@dataclass(frozen=True)
class Leg:
    quote: Quote
    effective: Decimal
    stake: Decimal

    @property
    def payout(self):
        return self.stake * self.effective

    @property
    def label(self):
        q = self.quote
        if q.market == 'spreads':
            return f'{q.outcome} {fmt_point(q.point)}'
        if q.market == 'totals':
            return f'{q.outcome} {format(q.point.normalize(), "f")}'
        return q.outcome


@dataclass(frozen=True)
class Arb:
    group: tuple
    market_label: str
    legs: tuple[Leg, ...]
    implied_sum: Decimal

    @property
    def cost(self):
        return sum(leg.stake for leg in self.legs) + LEG_BUFFER * len(self.legs)

    @property
    def payout(self):
        return min(leg.payout for leg in self.legs)

    @property
    def profit(self):
        return self.payout - self.cost

    @property
    def roi(self):
        return self.profit / self.cost

    @property
    def quote(self):
        return self.legs[0].quote

    @property
    def key(self):
        identity = ['SCREEN', *map(str, self.group),
                    *[(l.quote.venue, l.quote.outcome, str(l.quote.point)) for l in self.legs]]
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def payload(self):
        q = self.quote
        return {
            'kind': 'SCREEN_ARB', 'sport': q.sport, 'sport_title': q.sport_title,
            'event_id': q.event_id, 'title': q.title, 'commence_time': q.commence,
            'market': q.market, 'market_label': self.market_label,
            'implied_sum': str(self.implied_sum), 'total_cost': str(self.cost.quantize(Decimal('.01'))),
            'min_payout': str(self.payout.quantize(Decimal('.01'))),
            'profit': str(self.profit.quantize(Decimal('.01'))),
            'roi': str(self.roi.quantize(Decimal('.0001'))),
            'legs': [{
                'venue': l.quote.venue, 'pick': l.label, 'decimal': str(l.quote.decimal),
                'american': american(l.quote.decimal),
                'price_cents': str((100 / l.quote.decimal).quantize(Decimal('.1'))),
                'stake': str(l.stake), 'payout': str(l.payout.quantize(Decimal('.01'))),
                'observed_at': l.quote.updated_at, 'link': l.quote.link,
            } for l in self.legs],
            'source': 'the-odds-api snapshot (10-60 s delayed, no depth)',
            'assumption': 'Prices still available at these stakes; normal settlement on every venue',
            'live_execution': False,
        }


def group_key(q: Quote):
    """Same game, market and line. Returns (group, outcome-slot) or None."""
    if q.market == 'h2h':
        return (q.event_id, 'h2h', None), q.outcome
    if q.market == 'spreads':
        if q.point is None or q.outcome not in (q.home, q.away):
            return None
        home_point = q.point if q.outcome == q.home else -q.point
        return (q.event_id, 'spreads', home_point), q.outcome
    if q.market == 'totals':
        if q.point is None or q.outcome.lower() not in ('over', 'under'):
            return None
        return (q.event_id, 'totals', q.point), q.outcome.lower()
    return None


def market_label(group, sample: Quote) -> str:
    _, market, line = group
    if market == 'h2h':
        return 'Moneyline'
    if market == 'spreads':
        return f'Spread ({sample.home} {fmt_point(line)})'
    return f'Total {format(line.normalize(), "f")}'


def usable(q: Quote, s: ScreenSettings, now: float) -> bool:
    if q.venue not in s.bettable:
        return False
    if not 0 <= now - q.updated_at <= s.max_quote_age_seconds:
        return False
    return s.include_live or q.commence - now >= s.min_seconds_to_start


def split(total: Decimal, effectives, round_to: Decimal):
    weights = [1 / e for e in effectives]
    whole = sum(weights)
    # Round down so the legs never add up to more than the configured stake.
    return [((total * w / whole) / round_to).to_integral_value(ROUND_FLOOR) * round_to
            for w in weights]


def evaluate(quotes: list[Quote], s: ScreenSettings, now: float):
    """Return (arbs, near_misses). Near misses are the best groups that missed."""
    groups: dict[tuple, dict] = {}
    for q in quotes:
        found = group_key(q)
        if found is None or not usable(q, s, now):
            continue
        group, slot = found
        groups.setdefault(group, {}).setdefault(slot, []).append(q)
    arbs, near = [], []
    for group, slots in groups.items():
        # Venues must agree on the outcome set. A venue listing only part of
        # it (one side of a book) is dropped; conflicting sets skip the group.
        per_venue = {}
        for slot, items in slots.items():
            for q in items:
                per_venue.setdefault(q.venue, set()).add(slot)
        full = max(per_venue.values(), key=len)
        if any(not v <= full for v in per_venue.values()):
            continue
        sport = next(iter(slots.values()))[0].sport
        needed = 3 if group[1] == 'h2h' and sport.startswith('soccer') else 2
        if len(full) != needed:
            continue
        keep = {v for v, outs in per_venue.items() if outs == full}
        slots = {slot: [q for q in items if q.venue in keep] for slot, items in slots.items()}
        best = []
        for slot, items in sorted(slots.items()):
            chosen = max(items, key=lambda q: effective_decimal(q, s.fees[q.venue]))
            best.append((chosen, effective_decimal(chosen, s.fees[chosen.venue])))
        if len({q.venue for q, _ in best}) < 2:
            continue  # One venue's own book never arbs against itself.
        stamps = [q.updated_at for q, _ in best]
        if max(stamps) - min(stamps) > s.max_skew_seconds:
            continue
        implied = sum(1 / e for _, e in best)
        stakes = split(s.stake, [e for _, e in best], s.round_to)
        if any(st <= 0 for st in stakes):
            continue
        arb = Arb(group, market_label(group, best[0][0]),
                  tuple(Leg(q, e, st) for (q, e), st in zip(best, stakes)), implied)
        if implied < 1 and arb.profit > 0 and arb.roi >= s.min_roi:
            arbs.append(arb)
        else:
            near.append(arb)
    arbs.sort(key=lambda a: a.roi, reverse=True)
    near.sort(key=lambda a: a.implied_sum)
    return arbs, near[:5]


def local_time(ts: float, tz_name: str) -> str:
    try:
        from zoneinfo import ZoneInfo
        moment = datetime.fromtimestamp(ts, ZoneInfo(tz_name))
        return moment.strftime('%a %b %d %I:%M %p %Z').replace(' 0', ' ')
    except Exception:  # Missing tz database (some Windows installs): use UTC.
        return datetime.fromtimestamp(ts, timezone.utc).strftime('%a %b %d %H:%M UTC')


def message(payload: dict, tz_name: str):
    """ntfy body and headers. Up to three tap actions, one per leg with a link."""
    roi = Decimal(payload['roi']) * 100
    lines = [f"ARB {roi:.2f}% | {payload['sport_title']}: {payload['title']}",
             f"{payload['market_label']} | starts {local_time(payload['commence_time'], tz_name)}"]
    for leg in payload['legs']:
        lines.append(f"- {leg['pick']} on {NAMES.get(leg['venue'], leg['venue'])}: "
                     f"${leg['stake']} at {leg['price_cents']}c ({leg['american']})")
    lines.append(f"Spend ${payload['total_cost']} -> get back at least ${payload['min_payout']} "
                 f"(profit ${payload['profit']} after est. fees)")
    lines.append('Odds feed lags 10-60 s and shows no depth. Check every price in the apps '
                 'before betting. No bets were placed.')
    actions = [{'action': 'view', 'label': f"Open {NAMES.get(l['venue'], l['venue'])}",
                'url': l['link'], 'clear': False} for l in payload['legs'] if l.get('link')][:3]
    headers = {'Title': f"Arbwatch screen: {roi:.1f}% arb", 'Priority': 'high'}
    if actions:
        headers['Click'] = actions[0]['url']
        headers['Actions'] = json.dumps(actions, ensure_ascii=True)
    return '\n'.join(lines), headers


class Screener:
    """One sweep: free sport/event discovery, then paid odds only where needed."""

    def __init__(self, settings: ScreenSettings, client):
        self.s = settings
        self.client = client

    def sweep(self, now: float):
        s = self.s
        start = now - 6 * 3600 if s.include_live else now
        end = now + s.horizon_hours * 3600
        report = {'sports_checked': 0, 'sports_with_games': 0, 'credits_spent': 0,
                  'credits_remaining': None, 'budget_stopped': False, 'errors': []}
        available = self.client.sports()
        titles = {sp['key']: sp.get('title') or sp['key'] for sp in available}
        wanted = list(titles) if s.sports == ('all',) else [k for k in s.sports if k in titles]
        cost = credit_cost(s.markets, s.venues)
        quotes = []
        for sport in wanted:
            report['sports_checked'] += 1
            remaining = self.client.remaining
            if remaining is not None and remaining - cost < s.reserve_credits:
                report['budget_stopped'] = True
                break
            try:
                if not self.client.events(sport, start, end):
                    continue
                report['sports_with_games'] += 1
                data = self.client.odds(sport, s.venues, s.markets, start, end)
                report['credits_spent'] += self.client.last_cost or 0
                quotes.extend(parse_odds(data, titles))
            except (OSError, ValueError, RuntimeError) as exc:
                report['errors'].append(f'{sport}: {exc}')
                if 'quota' in str(exc) or 'key rejected' in str(exc):
                    break
        report['credits_remaining'] = self.client.remaining
        report['quotes'] = len(quotes)
        report['venues_seen'] = sorted({q.venue for q in quotes})
        return quotes, report
