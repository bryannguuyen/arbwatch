"""Novig PAPER exchange client for the auto-arb pilot (play money only).

Every request goes to https://api.paper.novig.com and nowhere else: the host is a
constant, there is no setting for it, and `_send` refuses any other base or route.
Facts below are from docs.novig.com, read 2026-12-11:

- POST /v3/orders {outcomeId, price "0.665", qty, tif, clientId} -> 201 {orderId}.
  201 only means "queued"; GET /v3/orders/{id} can 404 for a moment after it.
- Statuses: PENDING, OPEN, FILLED, CANCELED, REJECTED. A FOK that can't fill in full
  is REJECTED. An IOC that fills in part is CANCELED with `remaining` > 0.
- clientId is NOT an idempotency key: a resent order is a second order. So an order
  is sent once. If its answer is lost, the state is unknown and the pilot stops.
- One contract pays 1 cent. Price grid: 0.001-0.050 and 0.950-0.999 in 0.001 steps,
  0.055-0.945 in 0.005 steps. Taker fee = coefficient * P(1-P) * contracts cents.
- A trading key (one per subaccount) places orders. The management key opens and
  funds subaccounts and can't place orders. Placement needs a Novig app location
  check on your phone in the last 3 days (else HTTP 451).
"""
from decimal import Decimal, ROUND_FLOOR
import json
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import __version__, signing
from .accounts import novig_headers

HOST = 'https://api.paper.novig.com'
PUBLIC = HOST + '/v3/public'
UUID_RE = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
ROUTES = [  # (method, path pattern). Nothing else can be sent.
    ('POST', r'/v3/orders'),
    ('GET', rf'/v3/orders/{UUID_RE}'),
    ('DELETE', rf'/v3/orders/{UUID_RE}'),
    ('POST', r'/v3/account/subaccounts'),
    ('POST', rf'/v3/account/subaccounts/{UUID_RE}/transfer'),
    ('GET', rf'/v3/account/subaccounts/{UUID_RE}/transfers/{UUID_RE}'),
    ('GET', rf'/v3/account/subaccounts/{UUID_RE}/balance'),
]
TERMINAL = ('FILLED', 'CANCELED', 'REJECTED')
STOP_CODES = (401, 403, 423, 451)  # Bad key, scope, locked account, location check.
MAX_BYTES = 2_000_000
TRADING_PEM = 'novig-paper-trading.pem'
TRADING_ID = 'novig-paper-trading.json'


class NovigPaperError(RuntimeError):
    def __init__(self, text, code=None):
        super().__init__(text)
        self.code = code


def allowed(method, path):
    return any(m == method and re.fullmatch(p, path) for m, p in ROUTES)


# ---------- price grid ----------
def on_grid(milli: int) -> bool:
    return 1 <= milli <= 50 or 950 <= milli <= 999 or (55 <= milli <= 945 and milli % 5 == 0)


def snap_down(price: Decimal) -> Decimal | None:
    """Highest grid price at or below `price` (every Novig order buys)."""
    milli = int((price * 1000).to_integral_value(ROUND_FLOOR))
    if 51 <= milli <= 949:
        milli -= milli % 5
    return Decimal(milli) / 1000 if on_grid(milli) else None


def order_price(quoted_odds: Decimal) -> Decimal | None:
    """Limit price for a quote. Decimal odds from a feed are rounded, so 1/odds can
    land a hair under the real ask (0.6649 for 0.665): allow 0.0006 of that."""
    return snap_down(Decimal(1) / quoted_odds + Decimal('0.0006'))


def fee(coef: Decimal, price: Decimal, qty: int) -> Decimal:
    """Dollars. Novig stores money to $0.00001 and rounds a fee up."""
    exact = coef * price * (1 - price) * qty / 100
    return exact.quantize(Decimal('0.00001'), rounding='ROUND_CEILING')


# ---------- signed client ----------
class Client:
    def __init__(self, key, key_id, opener=None, clock=time.time, sleep=time.sleep):
        self.key, self.key_id = key, key_id
        self.opener = opener or urllib.request.build_opener(_NoRedirect)
        self.clock, self.sleep = clock, sleep

    def send(self, method, path, body=None):
        if not allowed(method, path):
            raise NovigPaperError(f'route not allowed: {method} {path}')
        raw = b'' if body is None else json.dumps(body, separators=(',', ':')).encode()
        headers = {'Accept': 'application/json', 'User-Agent': f'arbwatch/{__version__}',
                   **novig_headers(self.key, self.key_id, method, path, raw,
                                   str(int(self.clock() * 1000)))}
        if body is not None:
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(HOST + path, data=raw if body is not None else None,
                                     headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=10) as resp:
                data = resp.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise NovigPaperError(f'{method} {_short(path)}: HTTP {exc.code}{_code(exc)}', exc.code) from None
        except (urllib.error.URLError, OSError) as exc:
            raise NovigPaperError(f'{method} {_short(path)}: {type(exc).__name__}') from None
        if len(data) > MAX_BYTES:
            raise NovigPaperError(f'{_short(path)}: response too large')
        try:
            return json.loads(data.decode('utf-8') or 'null', parse_float=str)
        except (UnicodeDecodeError, ValueError):
            raise NovigPaperError(f'{_short(path)}: not JSON') from None

    # ----- orders -----
    def place(self, outcome_id, price: Decimal, qty: int, tif='FOK') -> dict:
        """Send ONE order and wait for its final state. Never resent."""
        client_id = str(uuid.uuid4())
        body = {'clientId': client_id, 'outcomeId': outcome_id, 'price': f'{price:.3f}',
                'qty': qty, 'tif': tif}
        try:
            placed = self.send('POST', '/v3/orders', body)
        except NovigPaperError as exc:
            if exc.code is None or exc.code >= 500:
                return {'status': 'UNKNOWN', 'filled': 0, 'clientId': client_id, 'detail': str(exc)}
            raise  # A 4xx means the exchange refused it: nothing was placed.
        order_id = placed.get('orderId') if isinstance(placed, dict) else None
        if not isinstance(order_id, str) or not re.fullmatch(UUID_RE, order_id):
            return {'status': 'UNKNOWN', 'filled': 0, 'clientId': client_id, 'detail': 'no order id'}
        try:
            return self.wait(order_id, qty)
        except NovigPaperError as exc:  # The order exists, so a failed read means unknown.
            return {'status': 'UNKNOWN', 'filled': 0, 'orderId': order_id, 'detail': str(exc)}

    def wait(self, order_id, qty, seconds=6.0, step=0.3) -> dict:
        deadline = self.clock() + seconds
        last = None
        while True:
            try:
                last = self.send('GET', f'/v3/orders/{order_id}')
            except NovigPaperError as exc:
                if exc.code != 404:  # 404 = the replica hasn't caught up yet.
                    raise
            if isinstance(last, dict) and last.get('status') in TERMINAL:
                return _result(order_id, qty, last)
            if self.clock() >= deadline:
                break
            self.sleep(step)
        # Still pending: try to pull it, then read it once more.
        try:
            self.send('DELETE', f'/v3/orders/{order_id}')
            self.sleep(step)
            last = self.send('GET', f'/v3/orders/{order_id}')
        except NovigPaperError:
            pass
        if isinstance(last, dict) and last.get('status') in TERMINAL:
            return _result(order_id, qty, last)
        return {'status': 'UNKNOWN', 'filled': 0, 'orderId': order_id, 'detail': 'no final state'}


def _result(order_id, qty, row):
    remaining = row.get('remaining')
    if type(remaining) is not int or not 0 <= remaining <= qty:
        return {'status': 'UNKNOWN', 'filled': 0, 'orderId': order_id, 'detail': 'bad remaining'}
    filled = qty - remaining if row['status'] in ('FILLED', 'CANCELED') else 0
    return {'status': row['status'], 'filled': filled, 'orderId': order_id}


def _short(path):
    return re.sub(UUID_RE, '{id}', path)


def _code(exc):
    try:
        body = json.loads(exc.read(4096).decode('utf-8'))
        return f" {body.get('code')}" if isinstance(body, dict) and body.get('code') else ''
    except (OSError, ValueError, UnicodeDecodeError, AttributeError):
        return ''


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# ---------- public paper catalog (no key) ----------
class _Resp:
    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


def public_fetch(url, opener=None):
    if not url.startswith(PUBLIC + '/'):
        raise NovigPaperError('only the paper public catalog can be read')
    opener = opener or urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={'Accept': 'application/json',
                                               'User-Agent': f'arbwatch/{__version__}'})
    try:
        with opener.open(req, timeout=10) as resp:
            return _Resp(json.loads(resp.read(MAX_BYTES).decode('utf-8'), parse_float=str))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise NovigPaperError(f'paper catalog: {type(exc).__name__}') from None


# ---------- one-time setup: subaccount + trading key + play money ----------
def trading_client(keys_dir: Path, **kw) -> Client | None:
    pem, meta = keys_dir / TRADING_PEM, keys_dir / TRADING_ID
    if not pem.exists() or not meta.exists():
        return None
    key = signing.load_private_key(pem.read_text(encoding='ascii'))
    key_id = json.loads(meta.read_text(encoding='utf-8'))['keyId']
    return Client(key, key_id, **kw)


def setup(mgmt: Client, keys_dir: Path, fund: Decimal, label='arbwatch-pilot') -> dict:
    """Open a paper subaccount with a new trading key and move play money into it."""
    keys_dir.mkdir(parents=True, exist_ok=True)
    pem_path, meta_path = keys_dir / TRADING_PEM, keys_dir / TRADING_ID
    if meta_path.exists():
        key_id = json.loads(meta_path.read_text(encoding='utf-8'))['keyId']
    else:
        private, public = signing.new_ed25519()
        # Save the private key BEFORE Novig learns its public half, so a crash or a full
        # disk can never leave a subaccount whose key is lost.
        pem_path.write_text(private, encoding='ascii')
        pem_path.chmod(0o600)
        try:
            opened = mgmt.send('POST', '/v3/account/subaccounts',
                               {'label': label, 'publicKey': public, 'algorithm': 'Ed25519'})
        except NovigPaperError as exc:
            if exc.code is not None and exc.code < 500:
                pem_path.unlink(missing_ok=True)  # Refused: no subaccount uses this key.
            raise  # A lost answer keeps the key: the subaccount may exist.
        key_id = opened.get('keyId') if isinstance(opened, dict) else None
        if not isinstance(key_id, str) or not re.fullmatch(UUID_RE, key_id):
            raise NovigPaperError('Novig did not return a trading key id')
        meta_path.write_text(json.dumps({'keyId': key_id, 'label': label}), encoding='utf-8')
    status = None
    if fund > 0:
        sent = mgmt.send('POST', f'/v3/account/subaccounts/{key_id}/transfer', {
            'direction': 'fund', 'amount': f'{fund:.5f}',
            'clientTransferId': f'arbwatch-pilot-{key_id[:8]}-{fund:.0f}'})
        transfer_id = sent.get('transferId') if isinstance(sent, dict) else None
        status = sent.get('status') if isinstance(sent, dict) else None
        for _ in range(10):
            if status != 'Requested' or not isinstance(transfer_id, str):
                break
            mgmt.sleep(1)
            row = mgmt.send('GET', f'/v3/account/subaccounts/{key_id}/transfers/{transfer_id}')
            status = row.get('status') if isinstance(row, dict) else None
    bal = mgmt.send('GET', f'/v3/account/subaccounts/{key_id}/balance')
    balance = bal.get('balance') if isinstance(bal, dict) else None
    return {'keyId': key_id, 'transfer': status, 'balance': balance}
