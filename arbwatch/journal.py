"""User-entered fills. No venue reconciliation or order submission."""
from datetime import datetime
from decimal import Decimal
import time

from .models import money


def validate(raw, now=None):
    now = time.time() if now is None else now
    if not isinstance(raw, dict):
        raise ValueError('Expected a journal entry')
    result = {}
    for key, maximum in (('title', 160), ('notes', 2000)):
        value = raw.get(key, '')
        if not isinstance(value, str) or len(value) > maximum or (key == 'title' and not value.strip()):
            raise ValueError(f'Invalid {key}')
        result[key] = value.strip()
    for key, allowed in (('kind', ('actual', 'simulation')), ('status', ('open', 'closed')),
                         ('yes_venue', ('kalshi', 'polymarket_us')), ('no_venue', ('kalshi', 'polymarket_us'))):
        if raw.get(key) not in allowed:
            raise ValueError(f'Invalid {key}')
        result[key] = raw[key]
    for key in ('yes_quantity', 'no_quantity', 'yes_price', 'no_price', 'fees', 'exit_fees', 'proceeds'):
        value = money(raw.get(key, '0'))
        if value < 0 or value > Decimal('100000000') or value != value.quantize(Decimal('.000001')):
            raise ValueError(f'Invalid {key}')
        if key.endswith('_price') and value > 1:
            raise ValueError('Fill prices must be between $0 and $1')
        result[key] = str(value)
    if money(result['yes_quantity']) + money(result['no_quantity']) <= 0:
        raise ValueError('Enter at least one filled quantity')
    for key in ('opened_at', 'closed_at'):
        value = raw.get(key)
        if key == 'closed_at' and result['status'] == 'open':
            result[key] = None
            continue
        try:
            date = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if date.tzinfo is None:
                raise ValueError('Missing timezone')
            at = date.timestamp()
            if not 0 < at <= now + 300:
                raise ValueError('Future or invalid fill date')
        except (ValueError, TypeError, AttributeError, OverflowError):
            raise ValueError(f'Invalid {key}') from None
        result[key] = date.isoformat()
    if result['status'] == 'closed' and datetime.fromisoformat(result['closed_at']) < datetime.fromisoformat(result['opened_at']):
        raise ValueError('Close date cannot precede open date')
    if result['status'] == 'open' and (money(result['proceeds']) or money(result['exit_fees'])):
        raise ValueError('Closing proceeds and exit fees require a closed entry')
    return result


def metrics(entry):
    cost = sum((money(entry[s + '_quantity']) * money(entry[s + '_price']) for s in ('yes', 'no')), Decimal(0)) + money(entry['fees'])
    profit = money(entry['proceeds']) - cost - money(entry['exit_fees']) if entry['status'] == 'closed' else None
    return {'entry_cost': str(cost), 'realized_pnl': str(profit) if profit is not None else None,
            'unmatched_quantity': str(abs(money(entry['yes_quantity']) - money(entry['no_quantity']))),
            'provenance': 'manual_unreconciled'}
