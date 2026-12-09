"""Normalized binary contracts: USD cost and a $1 winning payout per unit."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import math

from .links import market_url


def money(value: object) -> Decimal:
    if isinstance(value, (float, bool)):
        raise ValueError("Use decimal strings, not floats or booleans, for money")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Invalid decimal money") from exc
    if not result.is_finite():
        raise ValueError("Money must be finite")
    return result


@dataclass(frozen=True)
class Level:
    price: Decimal
    quantity: int

    def __post_init__(self):
        if not self.price.is_finite() or not 0 < self.price < 1:
            raise ValueError("Price must be strictly between 0 and 1")
        if type(self.quantity) is not int or self.quantity <= 0:
            raise ValueError("Only positive whole-contract quantities are supported")


@dataclass(frozen=True)
class Book:
    venue: str
    liquidity_pool: str
    market_id: str
    settlement_group: str
    outcome: str
    observed_at: float
    levels: tuple[Level, ...]
    # Synthetic/replay fee input ONLY; production adapters must supply exact
    # size-dependent fees instead of assuming a constant fee per contract.
    fee_per_contract: Decimal | None
    rules_verified: bool = False
    tradable: bool = True
    healthy: bool = True
    market_url: str | None = None
    # Resting orders behind each ask level, where a venue reports them. Used
    # to bound per-fill fee rounding; None means the venue gives no count.
    order_counts: tuple[int, ...] | None = None

    def __post_init__(self):
        market_url(self.venue, self.market_url)
        if not all(isinstance(v, str) and v.strip() for v in
                   (self.venue, self.liquidity_pool, self.market_id, self.settlement_group)):
            raise ValueError("Missing market identity")
        if self.outcome not in ("yes", "no"):
            raise ValueError("Outcome must be yes or no")
        if type(self.observed_at) not in (int, float) or not math.isfinite(self.observed_at):
            raise ValueError("Invalid timestamp")
        if any(type(v) is not bool for v in (self.rules_verified, self.tradable, self.healthy)):
            raise ValueError("Flags must be JSON booleans")
        if self.fee_per_contract is not None and (
            not self.fee_per_contract.is_finite() or self.fee_per_contract < 0
        ):
            raise ValueError("Invalid fee")
        if self.order_counts is not None and (
                len(self.order_counts) != len(self.levels)
                or any(type(n) is not int or n < 1 for n in self.order_counts)):
            raise ValueError("order_counts must give a positive count per level")
        prices = [level.price for level in self.levels]
        if prices != sorted(set(prices)):
            raise ValueError("Ask levels must be unique and sorted cheapest first")

    def costs(self, limit: int) -> list[Decimal]:
        costs = [Decimal(0)]
        for level in self.levels:
            for _ in range(min(level.quantity, limit + 1 - len(costs))):
                costs.append(costs[-1] + level.price)
        return costs

    @classmethod
    def from_dict(cls, raw: dict):
        if not isinstance(raw, dict):
            raise ValueError("Each book must be an object")
        asks = raw.get("asks")
        if not isinstance(asks, list) or any(
            not isinstance(level, list) or len(level) != 2 for level in asks
        ):
            raise ValueError("asks must contain [price, quantity] arrays")
        return cls(
            venue=raw["venue"], liquidity_pool=raw["liquidity_pool"],
            market_id=raw["market_id"], settlement_group=raw["settlement_group"],
            outcome=raw["outcome"], observed_at=raw["observed_at"],
            levels=tuple(Level(money(p), q) for p, q in asks),
            fee_per_contract=(None if raw.get("fee_per_contract") is None
                              else money(raw["fee_per_contract"])),
            rules_verified=raw.get("rules_verified", False),
            tradable=raw.get("tradable", False), healthy=raw.get("healthy", False),
            market_url=raw.get("market_url"),
        )
