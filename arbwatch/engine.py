from dataclasses import dataclass
from decimal import Decimal
import hashlib
import json

from .models import Book


@dataclass(frozen=True)
class Limits:
    max_contracts: int = 100
    max_cost: Decimal = Decimal("100")
    min_profit: Decimal = Decimal("1")
    min_roi: Decimal = Decimal("0.01")
    max_age_seconds: float = 5
    max_skew_seconds: float = 2


@dataclass(frozen=True)
class Candidate:
    yes: Book
    no: Book
    quantity: int
    yes_cost: Decimal
    no_cost: Decimal
    fees: Decimal

    @property
    def cost(self):
        return self.yes_cost + self.no_cost + self.fees

    @property
    def profit(self):
        return Decimal(self.quantity) - self.cost

    @property
    def roi(self):
        return self.profit / self.cost

    @property
    def key(self):
        identity = [self.yes.settlement_group, self.yes.venue, self.yes.market_id,
                    self.no.venue, self.no.market_id]
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def payload(self):
        return {
            "kind": "PAPER_CANDIDATE", "settlement_group": self.yes.settlement_group,
            "yes_venue": self.yes.venue, "yes_market": self.yes.market_id,
            "no_venue": self.no.venue, "no_market": self.no.market_id,
            "yes_market_url": self.yes.market_url, "no_market_url": self.no.market_url,
            "quantity": self.quantity, "yes_cost": str(self.yes_cost),
            "no_cost": str(self.no_cost), "fees": str(self.fees),
            "total_cost": str(self.cost), "conditional_profit": str(self.profit),
            "roi": str(self.roi), "yes_observed_at": self.yes.observed_at,
            "no_observed_at": self.no.observed_at,
            "assumption": "Both legs fully fill; no realized profit or live order",
        }


def scan(books: list[Book], limits: Limits, now: float) -> list[Candidate]:
    usable = [b for b in books if usable_book(b, limits, now)]
    candidates = []
    for yes in (b for b in usable if b.outcome == "yes"):
        for no in (b for b in usable if b.outcome == "no"):
            if (yes.venue == no.venue or yes.liquidity_pool == no.liquidity_pool
                    or yes.settlement_group != no.settlement_group
                    or abs(yes.observed_at - no.observed_at) > limits.max_skew_seconds):
                continue
            yc, nc = yes.costs(limits.max_contracts), no.costs(limits.max_contracts)
            best = None
            # Exhaustive whole-unit sizing is intentionally simple and exact for
            # this bounded research MVP, including nonuniform depth.
            for q in range(1, min(len(yc), len(nc))):
                fees = (yes.fee_per_contract + no.fee_per_contract) * q
                candidate = Candidate(yes, no, q, yc[q], nc[q], fees)
                if candidate.cost > limits.max_cost:
                    break
                if candidate.profit <= 0 or candidate.profit < limits.min_profit:
                    continue
                if candidate.roi < limits.min_roi:
                    continue
                if best is None or candidate.profit > best.profit:
                    best = candidate
            if best is not None:
                candidates.append(best)
    return sorted(candidates, key=lambda c: c.profit, reverse=True)


def usable_book(book: Book, limits: Limits, now: float) -> bool:
    return bool(book.rules_verified and book.tradable and book.healthy and book.levels
                and book.fee_per_contract is not None
                and 0 <= now - book.observed_at <= limits.max_age_seconds)
