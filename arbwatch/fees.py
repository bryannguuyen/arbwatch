"""Public estimates and conservative conditional-opportunity fee allowances.

Kalshi rounding depends on account precision and actual fills. Polymarket's
public coefficient may differ from an account's tier/override. These estimates
and conditional allowances are separate from the scanner's verified-fee gate.
"""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN
from functools import lru_cache

from .marketdata import timestamp
from .models import Book, money


def kalshi_coefficient(series: dict, changes: list[dict], event: str, now: float) -> Decimal:
    if series.get('ticker') != str(event).split('-', 1)[0] or series.get('ticker') not in ('KXNBAGAME', 'KXNHLGAME', 'KXNFLGAME'):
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


def ceil_grid(value: Decimal, quantum: Decimal) -> Decimal:
    return (value / quantum).to_integral_value(rounding=ROUND_CEILING) * quantum


def kalshi_fill_fee(price: Decimal, quantity: Decimal, coefficient: Decimal,
                    precision=Decimal('0.0001'), carry=Decimal(0)):
    """Documented buy/collateral debit fee components, for supplied actual fills.

    This does not assert how a public aggregated book will split into fills.
    Carry is rounding overpayment accumulated for this one order.
    """
    if (not 0 < price < 1 or quantity <= 0 or coefficient < 0 or carry < 0
            or precision not in (Decimal('0.0001'), Decimal('0.01'))):
        raise ValueError('Invalid fee inputs')
    cost = price * quantity
    trade = ceil_grid(coefficient * quantity * price * (1 - price), Decimal('0.000001'))
    rounding = ceil_grid(cost + trade, precision) - cost - trade
    gross = trade + rounding
    accumulator = carry + rounding
    rebate_units = min((accumulator / precision).to_integral_value(rounding=ROUND_FLOOR),
                       (gross / precision).to_integral_value(rounding=ROUND_FLOOR))
    rebate = rebate_units * precision
    return gross - rebate, accumulator - rebate


def price_grid(market: dict) -> tuple[Decimal, ...]:
    """Validate the published Kalshi price grid; never guess a new tick model."""
    ranges = market.get('price_ranges')
    if not isinstance(ranges, list) or not ranges or len(ranges) > 100:
        raise ValueError('Missing price grid')
    prices, end = set(), Decimal(0)
    for row in ranges:
        low, high, step = (money(row[k]) for k in ('start', 'end', 'step'))
        if (low != end or not low < high <= 1 or step < Decimal('.0001')
                or any(v != v.quantize(Decimal('.0001')) for v in (low, high, step))
                or (high - low) % step):
            raise ValueError('Unsupported or discontinuous price grid')
        count = int((high - low) / step)
        prices.update(low + i * step for i in range(count + 1) if 0 < low + i * step < 1)
        end = high
    if end != 1 or not prices or len(prices) > 9999:
        raise ValueError('Incomplete price grid')
    return tuple(sorted(prices))


@lru_cache(maxsize=256)
def kalshi_fee_ceiling_per_contract(coefficient: Decimal, cap: Decimal,
                                    grid: tuple[Decimal, ...], side='yes') -> Decimal:
    """Bound every permitted fill at or below the chosen collateral-price cap.

    Assumes a standard direct Kalshi account (0.0001 USD balance precision) and
    the documented minimum fill quantum of 0.01 contracts. Ceilings are
    subadditive: splitting each fill into minimum units with NO rebates is an
    upper bound for any allowed fragmentation. Max across the price grid also
    covers price improvement, whose fee can exceed the fee at the limit price.
    """
    if coefficient < 0 or side not in ('yes', 'no'):
        raise ValueError('Invalid fee ceiling inputs')
    costs = grid if side == 'yes' else tuple(1 - p for p in grid)
    eligible = [p for p in costs if 0 < p <= cap]
    if cap not in costs or not eligible:
        raise ValueError('Limit price is off the published grid')
    quantum = Decimal('.01')
    return max(kalshi_fill_fee(p, quantum, coefficient)[0] / quantum for p in eligible)


def fee_ceiling(venue: str, coefficient: Decimal, cap: Decimal, quantity: int,
                *, grid=(), side='yes', fills=None) -> Decimal:
    if type(quantity) is not int or quantity <= 0 or not 0 < cap < 1:
        raise ValueError('Invalid size or price cap')
    if venue == 'kalshi':
        value = kalshi_fee_ceiling_per_contract(coefficient, cap, grid, side) * quantity
        return ceil_grid(value, Decimal('.01'))
    if venue == 'polymarket_us':
        # Standard retail tiers cannot exceed the maximum published tier.
        # A higher public market coefficient is respected, never discounted.
        coefficient = max(Decimal('.095'), coefficient)
        if coefficient > 1:
            raise ValueError('Unsupported fee coefficient')
        peak = min(cap, Decimal('.5'))
        return (coefficient * quantity * peak * (1 - peak)).quantize(
            Decimal('.01'), rounding=ROUND_HALF_EVEN)
    if venue == 'novig':
        # Taker fee c * P * (1 - P) per contract at the fill price P <= cap.
        # Rounding is undocumented: take the worst P, and allow up to one cent
        # of round-up for EVERY fill (one per resting order that can be hit).
        if not 0 <= coefficient <= 1:
            raise ValueError('Unsupported fee coefficient')
        if type(fills) is not int or fills < 1:
            raise ValueError('Novig fee ceiling needs the number of possible fills')
        peak = min(cap, Decimal('.5'))
        exact = coefficient * quantity * peak * (1 - peak)
        return ceil_grid(exact, Decimal('.01')) + (Decimal('.01') * (fills - 1) if exact else 0)
    raise ValueError('Unsupported fee venue')
