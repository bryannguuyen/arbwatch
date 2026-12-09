"""Whale watch: large recent trades on Kalshi sports markets (public, no key).

One GET of Kalshi's public trade tape (/markets/trades, up to 1000 latest trades)
plus a few /markets/{ticker} lookups for titles. Read only; places no orders.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal, InvalidOperation
import re
import threading
import time
from urllib.parse import quote, urlencode

from .marketdata import BASES, get_public

# Kalshi sports series start with these (game lines, spreads, totals, props).
SPORT_PREFIXES = ('KXNBA', 'KXNFL', 'KXNHL', 'KXMLB', 'KXWNBA', 'KXNCAAB', 'KXNCAAF', 'KXNCAAMB',
                  'KXUFC', 'KXMLS', 'KXEPL', 'KXUCL', 'KXLALIGA', 'KXSERIEA', 'KXBUNDESLIGA', 'KXPGA',
                  'KXATP', 'KXWTA', 'KXF1')
TICKER = re.compile(r'[A-Z0-9][A-Z0-9._-]{2,120}')
TITLES: dict = {}
_LOCK = threading.Lock()
_CACHE = {'at': 0.0, 'key': None, 'value': None}


def _dec(value) -> Decimal:
    d = Decimal(str(value))
    if not d.is_finite():
        raise InvalidOperation
    return d


def parse_trade(t: dict) -> dict | None:
    ticker = t.get('ticker')
    if not isinstance(ticker, str) or not TICKER.fullmatch(ticker):
        return None
    side = t.get('taker_outcome_side') or t.get('taker_side')
    if side not in ('yes', 'no'):
        return None
    try:
        count = _dec(t.get('count_fp', t.get('count')))
        if 'yes_price_dollars' in t:
            yes = _dec(t['yes_price_dollars'])
            no = _dec(t.get('no_price_dollars', 1 - yes))
        else:  # Older shape: cents.
            yes = _dec(t['yes_price']) / 100
            no = _dec(t.get('no_price', 100 - _dec(t['yes_price']))) / 100
        at = datetime.fromisoformat(str(t['created_time']).replace('Z', '+00:00')).timestamp()
    except (KeyError, ValueError, TypeError, InvalidOperation):
        return None
    price = yes if side == 'yes' else no
    if count <= 0 or not 0 < price < 1:
        return None
    return {'ticker': ticker, 'side': side, 'contracts': str(count), 'price': str(price),
            'dollars': str((count * price).quantize(Decimal('0.01'))),
            'to_win': str((count * (1 - price)).quantize(Decimal('0.01'))), 'at': at,
            'block': bool(t.get('is_block_trade'))}


def title_for(ticker, fetch):
    with _LOCK:
        if ticker in TITLES:
            return TITLES[ticker]
    title = None
    try:
        m = fetch(BASES['kalshi'] + '/markets/' + quote(ticker, safe='')).json().get('market') or {}
        parts = [m.get('title'), m.get('yes_sub_title')]
        title = ' · '.join(str(p) for p in parts if isinstance(p, str) and p)[:200] or None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    with _LOCK:
        TITLES[ticker] = title
    return title


def whales(min_dollars: Decimal = Decimal('1000'), fetch=get_public, clock=time.time, max_titles=15) -> dict:
    """Big sports trades from Kalshi's latest public trades, newest first."""
    now = clock()
    key = str(min_dollars)
    with _LOCK:
        if _CACHE['value'] is not None and _CACHE['key'] == key and now - _CACHE['at'] < 30:
            return _CACHE['value']
    data = fetch(BASES['kalshi'] + '/markets/trades?' + urlencode({'limit': 1000})).json()
    raw = data.get('trades')
    if not isinstance(raw, list):
        raise ValueError('Unexpected trades response')
    sports = [p for p in (parse_trade(t) for t in raw if isinstance(t, dict))
              if p and p['ticker'].startswith(SPORT_PREFIXES)]
    big = sorted((p for p in sports if Decimal(p['dollars']) >= min_dollars), key=lambda p: -p['at'])
    tickers = list(dict.fromkeys(p['ticker'] for p in big))[:max_titles]
    with ThreadPoolExecutor(max_workers=4) as pool:
        names = dict(zip(tickers, pool.map(lambda t: title_for(t, fetch), tickers)))
    flows = {}
    for p in big:
        p['title'] = names.get(p['ticker'])
        f = flows.setdefault(p['ticker'], {'ticker': p['ticker'], 'title': p['title'], 'yes': Decimal(0),
                                           'no': Decimal(0), 'trades': 0, 'last_at': 0.0})
        f[p['side']] += Decimal(p['dollars'])
        f['trades'] += 1
        f['last_at'] = max(f['last_at'], p['at'])
    markets = sorted(flows.values(), key=lambda f: -(f['yes'] + f['no']))
    for f in markets:
        f['yes'], f['no'] = str(f['yes']), str(f['no'])
    value = {'ok': True, 'fetched_at': now, 'min_dollars': str(min_dollars), 'trades_seen': len(raw),
             'sports_trades': len(sports), 'oldest_at': min((p['at'] for p in sports), default=None),
             'whales': big[:200], 'markets': markets[:50], 'live_execution': False}
    with _LOCK:
        _CACHE.update(at=now, key=key, value=value)
    return value
