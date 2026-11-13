"""Offline fill reconciliation for tests/replay. No network or order submission."""
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Fill:
    quantity: int
    cost: Decimal
    fees: Decimal

    def __post_init__(self):
        if type(self.quantity) is not int or self.quantity < 0:
            raise ValueError("Invalid fill quantity")
        if any(not v.is_finite() or v < 0 for v in (self.cost, self.fees)):
            raise ValueError("Invalid fill money")


def reconcile(yes: Fill, no: Fill) -> dict:
    total = yes.cost + no.cost + yes.fees + no.fees
    return {
        "state": "MATCHED" if yes.quantity == no.quantity else "UNHEDGED",
        "unmatched_yes": max(0, yes.quantity - no.quantity),
        "unmatched_no": max(0, no.quantity - yes.quantity),
        "pnl_if_yes": Decimal(yes.quantity) - total,
        "pnl_if_no": Decimal(no.quantity) - total,
        "worst_normal_settlement_pnl": Decimal(min(yes.quantity, no.quantity)) - total,
        "realized": False,
    }
