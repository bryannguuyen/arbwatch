"""Public-schedule research estimates; never mark account fees verified.

Kalshi rounding depends on account precision and actual fills. Polymarket's
public coefficient may differ from an account's tier/override. These estimates
are deliberately separate from the scanner's verified-fee gate.
"""
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_EVEN

from .marketdata import timestamp
from .models import Book, money


def kalshi_coefficient(series: dict, changes: list[dict], event: str, now: float) -> Decimal:
    if series.get('ticker') != 'KXNBAGAME':
        raise ValueError('Wrong fee series')
    fee_type, multiplier = series.get('fee_type'), series.get('fee_multiplier')
    applicable = [c for c in changes if c.get('event_ticker') == event
                  and timestamp(c['scheduled_ts']) <= now]
    applicable.sort(key=lambda c: timestamp(c['scheduled_ts']))
    if applicable:
        latest = applicable[-1]
        if len([c for c in applicable if c['scheduled_ts'] == latest['scheduled_ts']]) > 1:
            raise ValueError('Ambiguous fee overrides')
        override_type, override_mult = latest.get('fee_type_override'), latest.get('fee_multiplier_override')
        if override_type is not None or override_mult is not None:
            fee_type, multiplier = override_type, override_mult
    if fee_type not in ('quadratic', 'quadratic_with_maker_fees'):
        raise ValueError('Unknown Kalshi fee model')
    multiplier = money(multiplier)
    if not 0 <= multiplier <= 100:
        raise ValueError('Invalid fee multiplier')
    return Decimal('0.07') * multiplier


def polymarket_coefficient(market: dict) -> Decimal:
    coefficient = money(market.get('feeCoefficient'))
    if not 0 <= coefficient <= 1:
        raise ValueError('Invalid public fee coefficient')
    return coefficient


def estimated_fees(book: Book, coefficient: Decimal, limit: int) -> list[Decimal]:
    """Size-sensitive curve across depth, with documented rounding conventions.

Kalshi uses cent precision here as an explicitly labeled research assumption.
Polymarket rounds cumulative exact taker commission half-even; this is the
documented order-level cap, not a reconstruction of unknown resting fills.
"""
    if not coefficient.is_finite() or coefficient < 0:
        raise ValueError('Invalid fee coefficient')
    if book.venue not in ('kalshi', 'polymarket_us'):
        raise ValueError('No fee model for venue')
    rounding = ROUND_CEILING if book.venue == 'kalshi' else ROUND_HALF_EVEN
    fees, exact = [Decimal(0)], Decimal(0)
    for level in book.levels:
        for _ in range(min(level.quantity, limit + 1 - len(fees))):
            exact += coefficient * level.price * (1 - level.price)
            fees.append(exact.quantize(Decimal('0.01'), rounding=rounding))
    return fees
