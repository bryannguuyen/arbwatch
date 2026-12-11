"""Novig public NBA moneyline prices. No credentials and no orders.

Uses Novig's unauthenticated `/v3/public/...` catalog and book routes, which
the official OpenAPI spec (docs.novig.com, checked 2026-12-07) describes as
edge-cached and "a few seconds old". No API key or signing is involved.

Venue facts that this adapter normalizes explicitly:
- The book holds only bids. Buying outcome A means crossing the best bid on
  outcome B, so the ask on A is `1 - bid(B)` with B's resting quantity.
- One Novig contract pays $0.01 (qty is in cents of payout). Quantities are
  divided by 100 and floored to arbwatch's $1 contracts.
- The taker fee is `coefficient * P * (1 - P) * contracts`, given per market.
  Rounding is undocumented, so fees here are estimates only.
- NBA moneylines currently void at fair market value (`voids: FMV`), which can
  settle differently from Kalshi or Polymarket US.

Novig books never reach the pure-arbitrage scanner. With `novig_alerts`, Novig
pairs can produce CONDITIONAL opportunities that inherit every Kalshi/Polymarket
game blocker and are re-read before delivery, like the existing pair.
"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_FLOOR
import hashlib
import json
import re

from .discovery import TEAMS
from .leagues import LEAGUES, NBA
from .links import novig_outcome_url
from .models import Book, Level, money

from .marketdata import NOVIG_BASE as BASE
CODES = {code for code, _ in TEAMS.values()}
UNITS_PER_CONTRACT = 100  # Novig contracts pay 1 cent; arbwatch units pay $1.
UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
# Void terms accepted under the conditional policy, which already assumes normal
# game settlement. Any other value blocks alerts until reviewed.
REVIEWED_VOIDS = ('FMV', 'PUSH')


def eastern_dates(start: float) -> set[str]:
    utc = datetime.fromtimestamp(start, timezone.utc)
    return {(utc - timedelta(hours=h)).date().isoformat() for h in (4, 5)}


def nba_identity(market: dict, event: dict, league=NBA, in_play=False):
    """Return (dates, teams, outcome ids by team, start) for an open moneyline (pregame,
    or in-game too with in_play). Teams are Kalshi codes (Novig's names are mapped per league)."""
    statuses = ('OPEN_PREGAME', 'OPEN_INGAME') if in_play else ('OPEN_PREGAME',)
    if (event.get('league') != league.novig_league or event.get('status') not in statuses
            or event.get('eventId') != market.get('eventId')
            or market.get('marketType') != 'MONEY' or market.get('status') != 'OPEN'
            or market.get('strike', '0') not in ('0', None)):
        raise ValueError('Not an open pregame moneyline')
    if not isinstance(market.get('marketId'), str) or not UUID.fullmatch(market['marketId']):
        raise ValueError('Invalid Novig market id')
    outcomes = market.get('outcomes')
    if not isinstance(outcomes, list) or len(outcomes) != 2:
        raise ValueError('Expected exactly two outcomes')
    by_team = {}
    for o in outcomes:
        name, outcome_id = league.novig_code(o.get('name')), o.get('outcomeId')
        if name is None or not isinstance(outcome_id, str) or not UUID.fullmatch(outcome_id):
            raise ValueError('Unknown team outcome')
        if o.get('status') != 'TBD':
            raise ValueError('Outcome already graded')
        by_team[name] = outcome_id
    if len(by_team) != 2:
        raise ValueError('Same team on both outcomes')
    start = market.get('startsTs')
    if type(start) is not int or start != event.get('startsTs'):
        raise ValueError('Start time missing or disagrees with event')
    start = start / 1000
    return eastern_dates(start), tuple(sorted(by_team)), by_team, start


def index_nba(markets: list[dict], events: list[dict], league=NBA, in_play=False) -> tuple[dict, dict]:
    """Index unambiguous games by (Eastern date, sorted team codes); league-prefixed
    keys for leagues other than the NBA."""
    events_by_id = {e.get('eventId'): e for e in events if isinstance(e, dict)}
    found, rejected = defaultdict(list), 0
    for m in markets:
        try:
            dates, teams, by_team, start = nba_identity(m, events_by_id[m.get('eventId')], league, in_play)
        except (ValueError, KeyError, TypeError, AttributeError):
            rejected += 1
            continue
        for day in dates:
            found[(day, teams) if league is NBA else (league.key, day, teams)].append({'market': m, 'outcomes': by_team, 'start_at': start})
    index = {key: hits[0] for key, hits in found.items() if len(hits) == 1}
    return index, {'novig_markets': len(markets), 'novig_rejected': rejected,
                   'novig_ambiguous': sum(len(h) > 1 for h in found.values())}


def find(index: dict, match) -> dict | None:
    """Novig game for an existing Kalshi/Polymarket match, by date, teams and start."""
    league, day, a, b = match.key.split(':')
    teams = tuple(sorted((a, b)))
    hit = index.get((day, teams) if league == 'nba' else (league, day, teams))
    # Same teams twice in a short window would be ambiguous; require close starts.
    if hit is None or abs(hit['start_at'] - match.start_at) > 3 * 3600:
        return None
    return hit


def asks_from_bids(rows, with_counts=False):
    if not isinstance(rows, list):
        raise ValueError('Missing Novig book side')
    depth, counts = defaultdict(Decimal), defaultdict(int)
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('orderId'), str):
            raise ValueError('Malformed Novig resting order')
        price, qty = money(row.get('price')), row.get('qty')
        if type(qty) is not int or qty <= 0 or not 0 < price < 1 or price % Decimal('0.001'):
            raise ValueError('Unsupported Novig price or quantity')
        depth[Decimal(1) - price] += qty
        counts[Decimal(1) - price] += 1
    kept = [(price, qty) for price, qty in sorted((p, Decimal(q)) for p, q in depth.items())
            if qty >= UNITS_PER_CONTRACT]
    levels = tuple(Level(price, int((qty / UNITS_PER_CONTRACT).to_integral_value(ROUND_FLOOR)))
                   for price, qty in kept)
    return (levels, tuple(counts[p] for p, _ in kept)) if with_counts else levels


def normalize(game: dict, book: dict, long_team: str, short_team: str,
              observed_at: float) -> list[Book]:
    """YES = long_team wins, NO = short_team wins, as in the matched game."""
    market, outcomes = game['market'], game['outcomes']
    if book.get('marketId') != market['marketId'] or not isinstance(book.get('orders'), dict):
        raise ValueError('Novig book identity mismatch')
    if set(outcomes) != {long_team, short_team}:
        raise ValueError('Novig teams disagree with matched game')
    orders = book['orders']
    if not set(orders) <= set(outcomes.values()):
        raise ValueError('Unknown Novig outcome in book')
    long_bids = orders.get(outcomes[long_team], [])
    short_bids = orders.get(outcomes[short_team], [])
    group = f"unreviewed:novig:{market['marketId']}"
    # YES buys the long team's outcome; NO buys the short team's outcome.
    books = []
    for side, bids, team in (('yes', short_bids, long_team), ('no', long_bids, short_team)):
        levels, counts = asks_from_bids(bids, with_counts=True)
        books.append(Book('novig', 'novig', market['marketId'], group, side, observed_at,
                          levels, None, rules_verified=False,
                          tradable=market.get('status') == 'OPEN', healthy=False,
                          market_url=novig_outcome_url(outcomes[team]), order_counts=counts))
    return books


def coefficient(market: dict, live: bool = False) -> Decimal:
    """Taker fee coefficient for the phase a fill would match in (live = in-game rate)."""
    fee, name = market.get('fee'), 'live' if live else 'preGame'
    phase = fee.get(name) if isinstance(fee, dict) else None
    if phase is None:
        # `null` means that phase is not charged, per the MarketFee schema.
        if isinstance(fee, dict) and name in fee:
            return Decimal(0)
        raise ValueError('Missing Novig fee')
    value = money(phase.get('coefficient'))
    if not 0 <= value <= 1:
        raise ValueError('Invalid Novig fee coefficient')
    return value


def estimated_fees(book: Book, coef: Decimal, limit: int) -> list[Decimal]:
    """Exact formula, unrounded. Novig does not document per-fill rounding."""
    fees, exact = [Decimal(0)], Decimal(0)
    for level in book.levels:
        for _ in range(min(level.quantity, limit + 1 - len(fees))):
            exact += coef * level.price * (1 - level.price)
            fees.append(exact)
    return fees


def catalog(fetch, path: str, max_pages: int = 10, league: str = 'NBA', base: str = BASE) -> list[dict]:
    """Bounded complete pagination over `items` / `next` / `after`."""
    from urllib.parse import urlencode
    items, seen, token = [], set(), None
    for _ in range(max_pages):
        params = {'league': league, 'limit': 500}
        if path == '/catalog/markets':
            params['marketType'] = 'MONEY'
        if token:
            params['after'] = token
        data = fetch(base + path + '?' + urlencode(params)).json()
        rows = data.get('items')
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ValueError('Malformed Novig catalog')
        items.extend(rows)
        token = data.get('next')
        if token is None:
            return items
        if not isinstance(token, str) or not token or token in seen:
            raise ValueError('Bad Novig pagination cursor')
        seen.add(token)
    raise ValueError('Novig catalog pagination limit reached')


def fingerprint(base: str, market: dict) -> str:
    """Pair fingerprint: Kalshi/Polymarket rules plus Novig's settlement terms."""
    values = [base, 'novig', market.get('marketId'), market.get('marketType'),
              market.get('strike', '0'), market.get('voids')]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()
