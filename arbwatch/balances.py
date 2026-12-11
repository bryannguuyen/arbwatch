"""Your real cash per app, saved by `python -m arbwatch keys` (read only).

data/balances.json holds only venue names, dollar amounts and when they were read:
never a key. It stays in data/, which is never committed. The board uses it for
"move money" suggestions, and paper trading can start from it.
"""
from decimal import Decimal, InvalidOperation
import json
import time

MAX_AGE = 7 * 86400  # Older balances are ignored: deposits and bets have moved them.
FILE = 'balances.json'


def save(data_dir, rows, now=None):
    cash = {r['venue']: str(r['cash']) for r in rows if r.get('state') == 'ok' and r.get('cash') is not None}
    if not cash:
        return None
    data_dir.mkdir(parents=True, exist_ok=True)
    out = {'checked_at': time.time() if now is None else now, 'cash': cash}
    (data_dir / FILE).write_text(json.dumps(out), encoding='utf-8')
    return out


def load(data_dir, now=None, max_age=MAX_AGE):
    """{'checked_at', 'cash': {venue: Decimal}} or None when missing, broken or old."""
    now = time.time() if now is None else now
    try:
        raw = json.loads((data_dir / FILE).read_text(encoding='utf-8'))
        at = float(raw['checked_at'])
        cash = {str(v): Decimal(str(a)) for v, a in raw['cash'].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation):
        return None
    if not 0 <= now - at <= max_age or any(not a.is_finite() or a < 0 for a in cash.values()):
        return None
    return {'checked_at': at, 'cash': cash}
