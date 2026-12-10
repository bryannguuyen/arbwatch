"""N-venue, N-outcome odds arbitrage for any sport. Paper only; never bets.

Works on decimal odds (as The Odds API reports them), not on order books.
A market group is one set of mutually exclusive outcomes that together cover
every result: a moneyline (2-way, or 3-way with a draw), one spread line or one
total line. An arb exists when the best fee-adjusted odds across *bettable*
venues imply less than 100% in total.

Fail-closed rules:
- Only configured bet venues can be legs. Signal books (FanDuel, DraftKings)
  are shown for comparison and are never legs.
- Every bet venue needs a known fee model; fees are conservative estimates.
- Stale quotes, a single-venue "arb" or an incomplete outcome set never alert.
"""
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_FLOOR
import hashlib
import json

from .models import money

CENT = Decimal('0.01')


@dataclass(frozen=True)
class FeeModel:
    """`binary`: coefficient * P * (1 - P) per $1 contract bought at price P.
    `winnings`: rate charged on net winnings of a winning bet."""
    kind: str
    pregame: Decimal
    live: Decimal

    def __post_init__(self):
        if self.kind not in ('binary', 'winnings'):
            raise ValueError('Fee kind must be binary or winnings')
        for rate in (self.pregame, self.live):
            if not rate.is_finite() or not 0 <= rate < 1:
                raise ValueError('Fee rate must be from 0 to below 1')

    def effective_odds(self, odds: Decimal, in_play: bool) -> Decimal:
        """Decimal odds after fees: payout per $1 of total outlay (stake + fee)."""
        rate = self.live if in_play else self.pregame
        if self.kind == 'winnings':
            return 1 + (odds - 1) * (1 - rate)
        price = 1 / odds
        return 1 / (price * (1 + rate * (1 - price)))


# Conservative public schedules, checked Dec 2026. Override in config.toml.
# Kalshi: 0.07*P*(1-P) standard series fee. Polymarket US: 0.095 is the
# highest standard tier (see docs/live-tracking.md). Novig: 0.03 pregame,
# 0.06 live takers (support.novig.com "Fees on Novig"). ProphetX: up to 2% of
# net winnings on straight bets.
DEFAULT_FEES = {
    'kalshi': FeeModel('binary', Decimal('0.07'), Decimal('0.07')),
    'polymarket_us': FeeModel('binary', Decimal('0.095'), Decimal('0.095')),
    'novig': FeeModel('binary', Decimal('0.03'), Decimal('0.06')),
    'prophetx': FeeModel('winnings', Decimal('0.02'), Decimal('0.02')),
    # Gemini Predictions taker fee 0.07*C*P*(1-P) (gemini.com/fees/predictions, Dec 2026).
    'gemini': FeeModel('binary', Decimal('0.07'), Decimal('0.07')),
}
BET_VENUES = tuple(DEFAULT_FEES)


@dataclass(frozen=True)
class Quote:
    venue: str
    outcome: str
    odds: Decimal  # Decimal odds as quoted, before fees.
    observed_at: float
    bet_limit: Decimal | None = None
    url: str | None = None

    def __post_init__(self):
        if not self.odds.is_finite() or self.odds <= 1:
            raise ValueError('Decimal odds must be above 1')
        if self.bet_limit is not None and (not self.bet_limit.is_finite() or self.bet_limit < 0):
            raise ValueError('Invalid bet limit')


@dataclass(frozen=True)
class MarketGroup:
    event_id: str
    sport: str
    title: str
    commence_at: float
    market: str  # h2h, spreads or totals
    line: str  # '' for h2h; the home-team spread or the total line
    outcomes: tuple[str, ...]
    quotes: tuple[Quote, ...]
    # False when the outcomes are not a known complete set (Over/Under, Yes/No,
    # both teams, or both teams + Draw), e.g. a scorer list. Never an arb.
    shape_ok: bool = True

    @property
    def label(self):
        names = {'h2h': 'moneyline', 'spreads': 'spread', 'totals': 'total'}
        name = names.get(self.market, self.market.replace('_', ' '))
        return name + (f' {self.line}' if self.line else '')


@dataclass(frozen=True)
class Settings:
    bet_venues: tuple[str, ...] = BET_VENUES
    fees: dict = field(default_factory=lambda: dict(DEFAULT_FEES))
    max_quote_age_seconds: float = 60
    include_live: bool = False
    # Your own per-venue stake ceilings (e.g. an account limit), used alongside
    # any bet limit the feed reports. Venue -> Decimal dollars.
    max_stake: dict = field(default_factory=dict)

    def limit_for(self, quote: 'Quote') -> Decimal | None:
        limits = [x for x in (quote.bet_limit, self.max_stake.get(quote.venue)) if x is not None]
        return min(limits) if limits else None


@dataclass(frozen=True)
class Leg:
    quote: Quote
    effective_odds: Decimal
    stake: Decimal

    @property
    def payout(self):
        return self.stake * self.effective_odds


@dataclass(frozen=True)
class OddsArb:
    group: MarketGroup
    legs: tuple[Leg, ...]
    implied_total: Decimal  # Sum of 1/effective odds; below 1 is an arb.
    max_quote_age_seconds: float
    capped_by: str | None = None  # Venue whose stake limit shrank the split.
    cap_limit: Decimal | None = None

    @property
    def cost(self):
        return sum((leg.stake for leg in self.legs), Decimal(0))

    @property
    def min_payout(self):
        return min(leg.payout for leg in self.legs)

    @property
    def profit(self):
        return self.min_payout - self.cost

    @property
    def roi(self):
        return self.profit / self.cost

    @property
    def key(self):
        g = self.group
        identity = [g.event_id, g.market, g.line,
                    sorted((leg.quote.outcome, leg.quote.venue) for leg in self.legs)]
        return 'odds:' + hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def payload(self):
        g = self.group
        return {
            'kind': 'ODDS_ARB', 'source': 'the_odds_api', 'event_id': g.event_id,
            'sport': g.sport, 'title': g.title, 'commence_at': g.commence_at,
            'market': g.market, 'line': g.line, 'label': g.label,
            'legs': [{
                'venue': leg.quote.venue, 'outcome': leg.quote.outcome,
                'odds': str(leg.quote.odds), 'effective_odds': str(round(leg.effective_odds, 6)),
                'stake': str(leg.stake), 'payout': str(round(leg.payout, 2)),
                'bet_limit': None if leg.quote.bet_limit is None else str(leg.quote.bet_limit),
                'observed_at': leg.quote.observed_at, 'url': leg.quote.url,
            } for leg in self.legs],
            'leg_observed_at': [leg.quote.observed_at for leg in self.legs],
            'max_age_seconds': self.max_quote_age_seconds,
            'implied_total': str(round(self.implied_total, 6)),
            'capped_by': self.capped_by,
            'cap_limit': None if self.cap_limit is None else str(self.cap_limit),
            'total_cost': str(self.cost), 'min_payout': str(round(self.min_payout, 2)),
            'conditional_profit': str(round(self.profit, 2)), 'roi': str(round(self.roi, 6)),
            'assumption': ('Every leg fills at the quoted odds with conservative fee estimates; '
                           'no orders placed'),
        }


@dataclass(frozen=True)
class EvBet:
    """One exchange price better than the no-vig fair price from signal books.
    Not risk-free: it wins money on average, and can lose any single bet."""
    group: MarketGroup
    quote: Quote
    effective_odds: Decimal  # After the venue's fee.
    fair_probability: Decimal
    books: int  # Signal books behind the fair price.
    stake: Decimal
    max_quote_age_seconds: float
    reference: tuple = ()  # Venues behind the fair price.

    @property
    def ev(self):
        """Expected profit per $1 staked, after fees."""
        return self.fair_probability * self.effective_odds - 1

    @property
    def profit(self):  # Expected profit on the stake; used for alert dedup.
        return (self.stake * self.ev).quantize(CENT)

    @property
    def key(self):
        g, q = self.group, self.quote
        identity = ['ev', g.event_id, g.market, g.line, q.outcome, q.venue]
        return 'odds:ev:' + hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def payload(self):
        g, q = self.group, self.quote
        return {
            'kind': 'ODDS_EV', 'source': 'the_odds_api', 'event_id': g.event_id, 'sport': g.sport,
            'title': g.title, 'commence_at': g.commence_at, 'market': g.market, 'line': g.line,
            'label': g.label, 'venue': q.venue, 'outcome': q.outcome, 'odds': str(q.odds),
            'effective_odds': str(round(self.effective_odds, 6)),
            'fair_probability': str(round(self.fair_probability, 6)),
            'fair_odds': str(round(1 / self.fair_probability, 4)), 'books': self.books,
            'reference': list(self.reference),
            'ev': str(round(self.ev, 6)), 'stake': str(self.stake),
            'expected_profit': str(self.profit),
            'bet_limit': None if q.bet_limit is None else str(q.bet_limit), 'url': q.url,
            'leg_observed_at': [q.observed_at], 'max_age_seconds': self.max_quote_age_seconds,
            'assumption': ('Fair price = no-vig average of the reference books; positive expected '
                           'value, NOT a guaranteed profit. No orders placed'),
        }


def find_ev(group: MarketGroup, settings: Settings, fair: dict | None, books: int, max_cost: Decimal,
            now: float, min_ev: Decimal, venues=None, reference=()) -> list[EvBet]:
    """Bet-venue prices whose fee-adjusted odds beat the fair price by min_ev.
    venues limits which bet venues are checked; a venue is never in its own reference."""
    if not fair or books < 1 or blockers(group, settings, now):
        return []
    in_play = now >= group.commence_at
    found = []
    for q in group.quotes:
        if (venues is not None and q.venue not in venues) or q.venue in reference:
            continue
        p = fair.get(q.outcome)
        if p is None or p <= 0 or not usable(q, settings, now):
            continue
        e = settings.fees[q.venue].effective_odds(q.odds, in_play)
        if p * e - 1 < min_ev:
            continue
        stake = max_cost
        limit = settings.limit_for(q)
        if limit is not None:
            stake = min(stake, limit)
        stake = stake.quantize(CENT, ROUND_FLOOR)
        if stake > 0:
            found.append(EvBet(group, q, e, p, books, stake, settings.max_quote_age_seconds,
                               tuple(reference)))
    return sorted(found, key=lambda b: b.ev, reverse=True)


def group_id(group: MarketGroup) -> str:
    """Stable id of one market (game + market + line) across scans."""
    return hashlib.sha256(json.dumps([group.event_id, group.market, group.line]).encode()).hexdigest()[:24]


@dataclass(frozen=True)
class MomentumBet:
    """The reference books moved toward an outcome since the last scan, but a bet
    venue still shows the same price it had before. Bet the stale price before it
    catches up. Like +EV, this is NOT risk-free."""
    group: MarketGroup
    quote: Quote
    effective_odds: Decimal
    fair_before: Decimal
    fair_now: Decimal
    stake: Decimal
    previous_scan_at: float
    max_quote_age_seconds: float

    @property
    def move(self):
        return self.fair_now - self.fair_before

    @property
    def ev(self):
        return self.fair_now * self.effective_odds - 1

    @property
    def profit(self):
        return (self.stake * self.ev).quantize(CENT)

    @property
    def key(self):
        g, q = self.group, self.quote
        identity = ['momentum', g.event_id, g.market, g.line, q.outcome, q.venue, str(q.odds)]
        return 'odds:mom:' + hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def payload(self):
        g, q = self.group, self.quote
        return {
            'kind': 'ODDS_MOMENTUM', 'source': 'the_odds_api', 'event_id': g.event_id, 'sport': g.sport,
            'title': g.title, 'commence_at': g.commence_at, 'market': g.market, 'line': g.line,
            'label': g.label, 'venue': q.venue, 'outcome': q.outcome, 'odds': str(q.odds),
            'effective_odds': str(round(self.effective_odds, 6)),
            'fair_before': str(round(self.fair_before, 6)), 'fair_now': str(round(self.fair_now, 6)),
            'fair_odds': str(round(1 / self.fair_now, 4)), 'move': str(round(self.move, 6)),
            'ev': str(round(self.ev, 6)), 'stake': str(self.stake), 'expected_profit': str(self.profit),
            'previous_scan_at': self.previous_scan_at,
            'bet_limit': None if q.bet_limit is None else str(q.bet_limit), 'url': q.url,
            'leg_observed_at': [q.observed_at], 'max_age_seconds': self.max_quote_age_seconds,
            'assumption': ('Reference books moved since the last scan and this price did not; '
                           'positive expected value, NOT a guaranteed profit. No orders placed'),
        }


def find_momentum(group: MarketGroup, settings: Settings, fair_now: dict | None, fair_before: dict | None,
                  prev_odds: dict, previous_scan_at: float, max_cost: Decimal, now: float,
                  min_move: Decimal, min_ev: Decimal) -> list[MomentumBet]:
    """Stale bet-venue prices after the reference books moved by min_move or more.

    prev_odds maps (venue, outcome) to the odds that venue showed at the last scan."""
    if not fair_now or not fair_before or blockers(group, settings, now):
        return []
    in_play = now >= group.commence_at
    found = []
    for q in group.quotes:
        before, current = fair_before.get(q.outcome), fair_now.get(q.outcome)
        if before is None or current is None or current <= 0 or current - before < min_move:
            continue
        if prev_odds.get((q.venue, q.outcome)) != q.odds or not usable(q, settings, now):
            continue  # The venue already moved (or is new): nothing stale to take.
        e = settings.fees[q.venue].effective_odds(q.odds, in_play)
        if current * e - 1 < min_ev:
            continue
        stake = max_cost
        limit = settings.limit_for(q)
        if limit is not None:
            stake = min(stake, limit)
        stake = stake.quantize(CENT, ROUND_FLOOR)
        if stake > 0:
            found.append(MomentumBet(group, q, e, before, current, stake, previous_scan_at,
                                     settings.max_quote_age_seconds))
    return sorted(found, key=lambda b: b.move, reverse=True)


def signal_books(group: MarketGroup, venues, now: float, max_age: float) -> int:
    """How many signal books priced every outcome of this group (fresh)."""
    per_book = {}
    for q in group.quotes:
        if q.venue in venues and -5 <= now - q.observed_at <= max_age:
            per_book.setdefault(q.venue, set()).add(q.outcome)
    return sum(outs == set(group.outcomes) for outs in per_book.values())


def usable(quote: Quote, settings: Settings, now: float) -> bool:
    # A few seconds of clock difference with the feed is tolerated.
    return (quote.venue in settings.bet_venues and quote.venue in settings.fees
            and -5 <= now - quote.observed_at <= settings.max_quote_age_seconds)


def best_quotes(group: MarketGroup, settings: Settings, now: float) -> dict:
    """Best usable quote per outcome, by fee-adjusted odds."""
    in_play = now >= group.commence_at
    best = {}
    for q in group.quotes:
        if q.outcome not in group.outcomes or not usable(q, settings, now):
            continue
        effective = settings.fees[q.venue].effective_odds(q.odds, in_play)
        if q.outcome not in best or effective > best[q.outcome][1]:
            best[q.outcome] = (q, effective)
    return best


def whole_number_line(line: str) -> bool:
    """True for lines like "220", "-3" or "Jayson Tatum 25" (spreads, totals, alternates
    and props alike). Half-point lines ("Tatum 24.5") can't land exactly."""
    if not line:
        return False
    try:
        value = money(line.rsplit(' ', 1)[-1])
    except ValueError:
        return False
    return value.is_finite() and value % 1 == 0


def blockers(group: MarketGroup, settings: Settings, now: float) -> list[str]:
    found = []
    if len(group.outcomes) < 2:
        found.append('incomplete_outcomes')
    if not group.shape_ok:
        found.append('unsupported_market_shape')
    if (((group.market == 'h2h' and group.sport.startswith('soccer_')) or '3_way' in group.market)
            and 'Draw' not in group.outcomes):
        found.append('three_way_draw_missing')
    if whole_number_line(group.line):
        # A whole-number line can land exactly; venues push/void or settle such a
        # result differently, so the profit is not guaranteed. Half-points only.
        found.append('integer_line_push_risk')
    if now >= group.commence_at and not settings.include_live:
        found.append('in_play')
    return found


def find_arb(group: MarketGroup, settings: Settings, max_cost: Decimal, now: float) -> OddsArb | None:
    """Largest equal-payout split within max_cost and every leg's bet limit."""
    if blockers(group, settings, now):
        return None
    best = best_quotes(group, settings, now)
    if set(best) != set(group.outcomes):
        return None
    if len({q.venue for q, _ in best.values()}) < 2:
        return None  # A one-venue "arb" is a data error, not an opportunity.
    implied = sum((1 / e for _, e in best.values()), Decimal(0))
    if implied >= 1:
        return None
    budget, capped_by, cap_limit = max_cost, None, None
    for q, e in best.values():
        limit = settings.limit_for(q)
        if limit is not None and limit * e * implied < budget:
            # Leg stake is budget * (1/e) / implied; keep it within the limit.
            budget, capped_by, cap_limit = limit * e * implied, q.venue, limit
    legs = tuple(Leg(q, e, (budget / (e * implied)).quantize(CENT, ROUND_FLOOR))
                 for q, e in (best[o] for o in group.outcomes))
    if any(leg.stake <= 0 for leg in legs):
        return None
    return OddsArb(group, legs, implied, settings.max_quote_age_seconds, capped_by, cap_limit)


def qualifies(arb: OddsArb, min_profit: Decimal, min_roi: Decimal) -> bool:
    return arb.profit > 0 and arb.profit >= min_profit and arb.roi >= min_roi


DEVIG_METHODS = ('multiplicative', 'additive', 'power', 'worst')


def _devig_multiplicative(probs: dict) -> dict:
    total = sum(probs.values(), Decimal(0))
    return {o: p / total for o, p in probs.items()}


def _devig_additive(probs: dict) -> dict | None:
    """Each side gives back an equal share of the hold. None when a side would go <= 0."""
    share = (sum(probs.values(), Decimal(0)) - 1) / len(probs)
    fair = {o: p - share for o, p in probs.items()}
    return fair if all(p > 0 for p in fair.values()) else None


def _devig_power(probs: dict) -> dict:
    """p_i ** k with k chosen so the chances add up to 1 (shades long shots more)."""
    lo, hi = Decimal('0.01'), Decimal(100)
    for _ in range(80):
        k = (lo + hi) / 2
        if sum((p ** k for p in probs.values()), Decimal(0)) > 1:
            lo = k
        else:
            hi = k
    k = (lo + hi) / 2
    return _devig_multiplicative({o: p ** k for o, p in probs.items()})


def devig(probs: dict, method: str = 'multiplicative') -> dict | None:
    """Fair chances from one book's implied chances. 'worst' = lowest chance per side
    across the other methods, so EV is only shown when every method agrees."""
    if method == 'multiplicative':
        return _devig_multiplicative(probs)
    if method == 'additive':
        return _devig_additive(probs)
    if method == 'power':
        return _devig_power(probs)
    if method == 'worst':
        each = [devig(probs, m) for m in DEVIG_METHODS[:3]]
        if any(e is None for e in each):
            return None
        return {o: min(e[o] for e in each) for o in probs}
    raise ValueError(f'unknown devig method {method!r}; use one of {", ".join(DEVIG_METHODS)}')


def fair_probabilities(group: MarketGroup, venues, now: float, max_age: float,
                       method: str = 'multiplicative', weights: dict | None = None) -> dict | None:
    """No-vig consensus from reference books (e.g. FanDuel, DraftKings), averaged per book.
    weights (venue -> number) tilts the average toward sharper books, like Upside's
    custom fair-odds weights; a venue not listed counts 1, a weight of 0 drops it."""
    if method not in DEVIG_METHODS:
        raise ValueError(f'unknown devig method {method!r}; use one of {", ".join(DEVIG_METHODS)}')
    weights = weights or {}
    per_book = {}
    for q in group.quotes:
        if q.venue in venues and -5 <= now - q.observed_at <= max_age:
            per_book.setdefault(q.venue, {})[q.outcome] = 1 / q.odds
    complete = [(Decimal(weights.get(v, 1)), devig(p, method)) for v, p in per_book.items()
                if set(p) == set(group.outcomes)]
    # Fail closed: one book that can't be devigged drops the whole fair price.
    if any(f is None for _, f in complete):
        return None
    complete = [(w, f) for w, f in complete if w > 0]
    total = sum((w for w, _ in complete), Decimal(0))
    if not complete or total <= 0:
        return None
    return {o: sum((w * f[o] / total for w, f in complete), Decimal(0)) for o in group.outcomes}


def parse_limit(value) -> Decimal | None:
    return None if value is None else money(value)


# ---------- Middles ----------
# Two bets on different lines of one number (a total, a player stat, or the home
# team's winning margin): Over/home at the lower line and Under/away at the higher
# one. If the result lands between the lines, both bets win.

def _number(text: str) -> Decimal | None:
    try:
        value = money(text.rsplit(' ', 1)[-1])
    except (ValueError, IndexError):
        return None
    return value if value.is_finite() else None


def middle_sides(group: MarketGroup):
    """(subject key, [(direction, threshold, outcome)]) for over/under and spread groups.
    direction '>' wins when the number is above threshold; '<' when below."""
    if 'spreads' in group.market:
        home = group.title.split(' @ ', 1)[-1]
        h = _number(group.line)
        if h is None or h == 0 or len(group.outcomes) != 2:
            return None, []
        sides = []
        for o in group.outcomes:
            # Home at home-line h wins when margin > -h; away wins when margin < -h.
            sides.append(('>' if o.startswith(home + ' ') else '<', -h, o))
        if sorted(s[0] for s in sides) != ['<', '>']:
            return None, []
        base = group.market.replace('alternate_', '').replace('_alternate', '')
        return (group.event_id, base, 'margin'), sides
    sides, subject = [], None
    for o in group.outcomes:
        words = o.split(' ')
        if 'Over' in words or 'Under' in words:
            i = words.index('Over') if 'Over' in words else words.index('Under')
            t = _number(o)
            if t is None:
                return None, []
            sides.append(('>' if words[i] == 'Over' else '<', t, o))
            subject = ' '.join(words[:i])
    if sorted(s[0] for s in sides) != ['<', '>']:
        return None, []
    base = group.market.replace('alternate_', '').replace('_alternate', '')
    return (group.event_id, base, subject), sides


@dataclass(frozen=True)
class Middle:
    group_low: MarketGroup  # Has the '>' leg (Over / home side).
    group_high: MarketGroup  # Has the '<' leg (Under / away side).
    low: Leg
    high: Leg
    low_line: Decimal
    high_line: Decimal
    max_quote_age_seconds: float

    @property
    def cost(self):
        return self.low.stake + self.high.stake

    @property
    def miss(self):
        """Result when only one bet wins (the worse of the two)."""
        return min(self.low.payout, self.high.payout) - self.cost

    @property
    def hit(self):
        return self.low.payout + self.high.payout - self.cost

    @property
    def gap(self):
        return self.high_line - self.low_line

    @property
    def profit(self):  # Used for dedup ordering; the middle's upside.
        return self.hit

    @property
    def key(self):
        identity = ['middle', self.group_low.event_id, self.group_low.market, self.group_low.line,
                    self.group_high.market, self.group_high.line, self.low.quote.venue,
                    self.high.quote.venue, self.low.quote.outcome, self.high.quote.outcome]
        return 'odds:mid:' + hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def window(self):
        g = self.group_low
        if 'spreads' in g.market:
            home = g.title.split(' @ ', 1)[-1]
            return f'{home} margin between {self.low_line} and {self.high_line}'
        return f'result between {self.low_line} and {self.high_line}'

    def payload(self):
        g = self.group_low
        leg = lambda l: {'venue': l.quote.venue, 'outcome': l.quote.outcome, 'odds': str(l.quote.odds),
                         'effective_odds': str(round(l.effective_odds, 6)), 'stake': str(l.stake),
                         'payout': str(l.payout.quantize(CENT)), 'url': l.quote.url}
        return {
            'kind': 'ODDS_MIDDLE', 'source': 'the_odds_api', 'event_id': g.event_id, 'sport': g.sport,
            'title': g.title, 'commence_at': g.commence_at, 'market': g.market,
            'label': g.label.rsplit(' ', 1)[0] if g.line else g.label,
            'low_line': str(self.low_line), 'high_line': str(self.high_line), 'gap': str(self.gap),
            'window': self.window(), 'legs': [leg(self.low), leg(self.high)],
            'cost': str(self.cost), 'miss': str(self.miss.quantize(CENT)), 'hit': str(self.hit.quantize(CENT)),
            'miss_roi': str(round(self.miss / self.cost, 6)), 'guaranteed': self.miss >= 0,
            'push_possible': self.low_line % 1 == 0 or self.high_line % 1 == 0,
            'leg_observed_at': [self.low.quote.observed_at, self.high.quote.observed_at],
            'max_age_seconds': self.max_quote_age_seconds,
            'assumption': ('Both bets fill at these prices. Usually one wins and one loses (the "miss" '
                           'result); both win only if the result lands between the lines. No orders placed'),
        }


def find_middles(groups, settings: Settings, max_cost: Decimal, now: float,
                 max_loss: Decimal = Decimal('0.05'), limit: int = 300) -> list[Middle]:
    """Middles whose miss result loses at most max_loss of the stake (0.05 = 5%)."""
    by_subject = {}
    for g in groups:
        if not g.shape_ok or (now >= g.commence_at and not settings.include_live):
            continue
        subject, sides = middle_sides(g)
        if not subject:
            continue
        best = best_quotes(g, settings, now)
        for direction, threshold, outcome in sides:
            if outcome in best:
                q, e = best[outcome]
                by_subject.setdefault(subject, {'>': [], '<': []})[direction].append((threshold, q, e, g))
    found = []
    for sides in by_subject.values():
        for a, qa, ea, ga in sides['>']:
            for b, qb, eb, gb in sides['<']:
                if b <= a:
                    continue
                implied = 1 / ea + 1 / eb
                budget = max_cost
                for q, e in ((qa, ea), (qb, eb)):
                    lim = settings.limit_for(q)
                    if lim is not None and lim * e * implied < budget:
                        budget = lim * e * implied
                low = Leg(qa, ea, (budget / (ea * implied)).quantize(CENT, ROUND_FLOOR))
                high = Leg(qb, eb, (budget / (eb * implied)).quantize(CENT, ROUND_FLOOR))
                if low.stake <= 0 or high.stake <= 0:
                    continue
                m = Middle(ga, gb, low, high, a, b, settings.max_quote_age_seconds)
                if m.miss >= -max_loss * m.cost:
                    found.append(m)
    found.sort(key=lambda m: (m.miss / m.cost + m.gap / 20), reverse=True)
    return found[:limit]
