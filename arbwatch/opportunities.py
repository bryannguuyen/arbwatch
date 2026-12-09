"""Conditional, manually executed opportunities with explicit price/fee caps."""
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import json

from .fees import fee_ceiling, price_grid
from .discovery import Match
from .models import Book
from .rules import PROFILE


def opportunity_key(match, yes, no):
    return hashlib.sha256(json.dumps(['CONDITIONAL', match.key,
        yes.venue, yes.market_id, no.venue, no.market_id,
        match.rules_fingerprint]).encode()).hexdigest()


@dataclass(frozen=True)
class Opportunity:
    match: Match
    yes: Book
    no: Book
    quantity: int
    yes_limit: Decimal
    no_limit: Decimal
    yes_fee: Decimal
    no_fee: Decimal
    yes_snapshot_at: float
    no_snapshot_at: float
    expires_at: float
    rechecked_at: float | None = None

    @property
    def cost(self):
        return self.quantity * (self.yes_limit + self.no_limit) + self.yes_fee + self.no_fee

    @property
    def profit(self):
        return Decimal(self.quantity) - self.cost

    @property
    def key(self):
        return opportunity_key(self.match, self.yes, self.no)

    def payload(self):
        return {
            'kind': 'CONDITIONAL_OPPORTUNITY', 'settlement_group': self.match.key,
            'title': self.match.title, 'rules_profile': PROFILE,
            'rules_fingerprint': self.match.rules_fingerprint,
            'yes_team': self.match.long_team, 'no_team': self.match.short_team,
            'yes_venue': self.yes.venue, 'yes_market': self.yes.market_id,
            'no_venue': self.no.venue, 'no_market': self.no.market_id,
            'yes_market_url': self.yes.market_url, 'no_market_url': self.no.market_url,
            'quantity': self.quantity, 'yes_limit_price': str(self.yes_limit),
            'no_limit_price': str(self.no_limit), 'yes_fee_ceiling': str(self.yes_fee),
            'no_fee_ceiling': str(self.no_fee), 'total_cost': str(self.cost),
            'conditional_profit': str(self.profit), 'roi': str(self.profit / self.cost),
            'yes_observed_at': self.yes_snapshot_at, 'no_observed_at': self.no_snapshot_at,
            'yes_exchange_changed_at': self.yes.observed_at if self.yes.venue == 'polymarket_us' else None,
            'no_exchange_changed_at': self.no.observed_at if self.no.venue == 'polymarket_us' else None,
            'timestamp_basis': 'bounded_http_snapshot_age', 'expires_at': self.expires_at,
            'rechecked_at': self.rechecked_at, 'fee_profile': 'standard_direct',
            'assumption': 'One order per leg; both fully fill within price caps; standard direct fees; normal game settlement',
            'settlement_risk': 'Cancellation or postponement can settle at different exchange fair prices',
            'live_execution': False,
        }


def caps(book, maximum):
    result = [Decimal(0)]
    for level in book.levels:
        result.extend([level.price] * min(level.quantity, maximum + 1 - len(result)))
    return result


def fills_needed(book, quantity):
    """Upper bound on separate fills: every resting order on each level touched."""
    if book.order_counts is None:
        return None
    total, filled = 0, 0
    for level, orders in zip(book.levels, book.order_counts):
        if filled >= quantity:
            break
        total += orders
        filled += level.quantity
    return total


def size(match, yes, no, coefficients, evidence, limits):
    yc, nc = caps(yes, limits.max_contracts), caps(no, limits.max_contracts)
    grid = price_grid(match.kalshi)
    # Grid changes or unsupported precision invalidate the fee bound.
    for book in (yes, no):
        if book.venue == 'kalshi':
            allowed = set(grid if book.outcome == 'yes' else (1 - p for p in grid))
            if any(level.price not in allowed for level in book.levels):
                raise ValueError('Order book violates the published price grid')
    best = None
    for q in range(1, min(len(yc), len(nc))):
        yf = fee_ceiling(yes.venue, coefficients[yes.venue], yc[q], q, grid=grid, side='yes',
                         fills=fills_needed(yes, q))
        nf = fee_ceiling(no.venue, coefficients[no.venue], nc[q], q, grid=grid, side='no',
                         fills=fills_needed(no, q))
        ytime, ntime = evidence[yes.venue].snapshot_at, evidence[no.venue].snapshot_at
        candidate = Opportunity(match, yes, no, q, yc[q], nc[q], yf, nf, ytime, ntime,
                                min(ytime, ntime) + limits.max_age_seconds)
        if candidate.cost > limits.max_cost:
            break
        if (candidate.profit <= 0 or candidate.profit < limits.min_profit
                or candidate.profit / candidate.cost < limits.min_roi):
            continue
        if best is None or candidate.profit > best.profit:
            best = candidate
    return best
