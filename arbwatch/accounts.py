"""Check your venue API keys and read your cash balances (read only).

`python -m arbwatch keys` signs one harmless read request per venue with the keys
in the [keys] table of config.toml (ProphetX keys stay in [oddsapi]) and prints
whether each key works and how much cash the account holds.

Every venue client here goes through READ_ONLY: an allowlist of balance, clock and
echo routes. There is no code path to place, change or cancel an order, and no
withdrawal or transfer route. Errors name the venue, route and HTTP code only,
never a key. Order placement is a separate, later step that needs its own review.
"""
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.request

from . import __version__, signing

KALSHI = 'https://external-api.kalshi.com'
POLYMARKET = 'https://api.polymarket.us'
NOVIG = {'paper': 'https://api.paper.novig.com', 'production': 'https://api.novig.com'}
GEMINI = 'https://api.gemini.com'
READ_ONLY = {
    'kalshi': {('GET', '/trade-api/v2/portfolio/balance')},
    'polymarket_us': {('GET', '/v1/account/balances')},
    'novig': {('POST', '/v3/echo'), ('GET', '/v3/account/balance')},
    'gemini': {('POST', '/v1/balances')},
}
MAX_BYTES = 1_000_000
NAMES = {'kalshi': 'Kalshi', 'polymarket_us': 'Polymarket US', 'novig': 'Novig',
         'gemini': 'Gemini', 'prophetx': 'ProphetX'}
ENV = {'kalshi_key_id': 'KALSHI_KEY_ID', 'kalshi_private_key_file': 'KALSHI_PRIVATE_KEY_FILE',
       'polymarket_key_id': 'POLYMARKET_KEY_ID', 'polymarket_secret_key': 'POLYMARKET_SECRET_KEY',
       'novig_key_id': 'NOVIG_KEY_ID', 'novig_private_key_file': 'NOVIG_PRIVATE_KEY_FILE',
       # Management key made on paper.novig.com, only for `pilot setup-novig` (play money).
       'novig_paper_key_id': 'NOVIG_PAPER_KEY_ID',
       'novig_paper_private_key_file': 'NOVIG_PAPER_PRIVATE_KEY_FILE',
       'gemini_api_key': 'GEMINI_API_KEY', 'gemini_api_secret': 'GEMINI_API_SECRET',
       'gemini_account': 'GEMINI_ACCOUNT'}  # Master keys only; default "primary".


class KeyCheckError(Exception):
    """A key check failed. The message never contains key material."""


@dataclass
class Keys:
    values: dict = field(default_factory=dict, repr=False)
    novig_env: str = 'paper'

    def get(self, name):
        return self.values.get(name) or ''

    def __repr__(self):
        return f'Keys(set={sorted(k for k, v in self.values.items() if v)}, novig_env={self.novig_env!r})'


def keys_from(raw: dict, environ=os.environ) -> Keys:
    table = raw.get('keys', {})
    if not isinstance(table, dict):
        raise ValueError('[keys] must be a TOML table')
    unknown = set(table) - set(ENV) - {'novig_env'}
    if unknown:
        raise ValueError(f'Unknown [keys] setting: {sorted(unknown)[0]}')
    values = {}
    for name, env in ENV.items():
        value = environ.get(env) or table.get(name, '')
        if not isinstance(value, str) or len(value) > 4096 or re.search(r'\s', value.strip()) and 'file' not in name:
            raise ValueError(f'[keys] {name} must be a short text value')
        values[name] = value.strip()
    env = table.get('novig_env', 'paper')
    if env not in NOVIG:
        raise ValueError('[keys] novig_env must be "paper" or "production"')
    return Keys(values, env)


def _read_pem(path_text):
    path = Path(path_text).expanduser()
    try:
        text = path.read_text(encoding='ascii')
    except (OSError, UnicodeDecodeError):
        raise KeyCheckError(f'cannot read key file {path.name}') from None
    try:
        return signing.load_private_key(text)
    except (ValueError, IndexError):
        raise KeyCheckError(f'{path.name} is not an Ed25519 or RSA private key') from None


def _send(venue, base, method, path, headers, body=b'', opener=None):
    if (method, path) not in READ_ONLY[venue]:
        raise KeyCheckError('only read-only routes are allowed')
    opener = opener or urllib.request.build_opener(_NoRedirect)
    headers = {'Accept': 'application/json', 'User-Agent': f'arbwatch/{__version__}', **headers}
    req = urllib.request.Request(base + path, data=body if method == 'POST' else None,
                                 headers=headers, method=method)
    try:
        with opener.open(req, timeout=10) as resp:
            raw = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise KeyCheckError(f'{path}: HTTP {exc.code}{_reason(exc)}{_hint(exc.code)}') from None
    except (urllib.error.URLError, OSError) as exc:
        raise KeyCheckError(f'{path}: {type(exc).__name__}') from None
    if len(raw) > MAX_BYTES:
        raise KeyCheckError(f'{path}: response too large')
    try:
        return json.loads(raw.decode('utf-8'), parse_float=str)
    except (UnicodeDecodeError, ValueError):
        raise KeyCheckError(f'{path}: not JSON') from None


def _reason(exc):
    """The venue's short error code (e.g. Gemini's InvalidSignature). Never echoes a key."""
    try:
        body = json.loads(exc.read(4096).decode('utf-8'))
    except (OSError, ValueError, UnicodeDecodeError, AttributeError, TypeError):
        return ''
    code = body.get('reason') or body.get('code') if isinstance(body, dict) else None
    return f' {code}' if isinstance(code, str) and re.fullmatch(r'[A-Za-z_]{2,40}', code) else ''


def _hint(code):
    return {401: ' (key id, key file or Mac clock is off)', 403: ' (key lacks read permission)',
            429: ' (rate limited, try again in a minute)'}.get(code, '')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # Never send signed headers to another host.


def _ms(clock):
    return str(int(clock() * 1000))


def money(value, scale=1):
    try:
        out = Decimal(str(value)) / scale
    except (InvalidOperation, TypeError, ValueError):
        return None
    return out if out.is_finite() else None


# ---------- one function per venue: returns cash as Decimal (or None if unknown) ----------
def kalshi(keys, opener=None, clock=time.time):
    key = _read_pem(keys.get('kalshi_private_key_file'))
    path, ts = '/trade-api/v2/portfolio/balance', _ms(clock)
    sig = base64.b64encode(signing.sign(key, f'{ts}GET{path}'.encode())).decode()
    data = _send('kalshi', KALSHI, 'GET', path, {
        'KALSHI-ACCESS-KEY': keys.get('kalshi_key_id'), 'KALSHI-ACCESS-TIMESTAMP': ts,
        'KALSHI-ACCESS-SIGNATURE': sig}, opener=opener)
    return money(data.get('balance'), 100)  # Kalshi reports cents.


def polymarket(keys, opener=None, clock=time.time):
    try:
        seed = base64.b64decode(keys.get('polymarket_secret_key'), validate=True)[:32]
    except ValueError:
        raise KeyCheckError('polymarket_secret_key is not base64') from None
    if len(seed) != 32:
        raise KeyCheckError('polymarket_secret_key is too short')
    path, ts = '/v1/account/balances', _ms(clock)
    sig = base64.b64encode(signing.ed25519_sign(seed, f'{ts}GET{path}'.encode())).decode()
    data = _send('polymarket_us', POLYMARKET, 'GET', path, {
        'X-PM-Access-Key': keys.get('polymarket_key_id'), 'X-PM-Timestamp': ts,
        'X-PM-Signature': sig}, opener=opener)
    return _first_money(data, ('buyingPower', 'availableBalance', 'balance', 'cash'))


def _first_money(data, names):
    """Balances replies differ by venue; take the first known cash field, searched shallowly."""
    rows = [data] + [v for v in data.values() if isinstance(v, dict)] \
        + [r for v in data.values() if isinstance(v, list) for r in v if isinstance(r, dict)]
    for row in rows:
        for name in names:
            if name in row:
                value = row[name]
                return money(value.get('value') if isinstance(value, dict) else value)
    return None


def novig_headers(key, key_id, method, path, body, ts, query=''):
    canon = '\n'.join(['NOVIG-V3', ts, method, path, query, hashlib.sha256(body).hexdigest()])
    sig = base64.b64encode(signing.sign(key, canon.encode())).decode()
    return {'Novig-Key-Id': key_id, 'Novig-Timestamp': ts, 'Novig-Signature': sig}


def novig(keys, opener=None, clock=time.time):
    """Echo proves the signature for any key; balance needs a management key."""
    key = _read_pem(keys.get('novig_private_key_file'))
    if key[0] != 'ed25519':
        raise KeyCheckError('Novig key must be Ed25519 (make one with `keys --new-novig`)')
    base, key_id = NOVIG[keys.novig_env], keys.get('novig_key_id')
    body = b'{"ping":"arbwatch"}'
    _send('novig', base, 'POST', '/v3/echo', {
        **novig_headers(key, key_id, 'POST', '/v3/echo', body, _ms(clock)),
        'Content-Type': 'application/json'}, body, opener)
    try:
        data = _send('novig', base, 'GET', '/v3/account/balance',
                     novig_headers(key, key_id, 'GET', '/v3/account/balance', b'', _ms(clock)),
                     opener=opener)
    except KeyCheckError as exc:
        if 'HTTP 403' in str(exc):
            return None  # A trading key signs fine but can't read the main wallet.
        raise
    return _first_money(data, ('balance', 'available'))


def gemini(keys, opener=None, clock=time.time):
    path = '/v1/balances'
    # Seconds: Gemini's time-based nonce keys refuse anything else (InvalidNonce).
    body = {'request': path, 'nonce': str(int(clock()))}
    if str(keys.get('gemini_api_key') or '').startswith('master-'):
        # A master key must name a sub-account, or Gemini answers 400 MissingAccounts.
        body['account'] = keys.get('gemini_account') or 'primary'
    payload = base64.b64encode(json.dumps(body).encode())
    data = _send('gemini', GEMINI, 'POST', path, {
        'Content-Type': 'text/plain', 'Cache-Control': 'no-cache',
        'X-GEMINI-APIKEY': keys.get('gemini_api_key'), 'X-GEMINI-PAYLOAD': payload.decode(),
        'X-GEMINI-SIGNATURE': signing.hmac_sha384_hex(keys.get('gemini_api_secret'), payload)},
        opener=opener)
    rows = data if isinstance(data, list) else []
    usd = [r for r in rows if isinstance(r, dict) and r.get('currency') == 'USD']
    return money(usd[0].get('available')) if usd else Decimal(0)


def prophetx(session):
    data = session.get('/v4/mm/get_balance')
    return money((data.get('data') or {}).get('balance'))


CHECKS = {'kalshi': (kalshi, ('kalshi_key_id', 'kalshi_private_key_file')),
          'polymarket_us': (polymarket, ('polymarket_key_id', 'polymarket_secret_key')),
          'novig': (novig, ('novig_key_id', 'novig_private_key_file')),
          'gemini': (gemini, ('gemini_api_key', 'gemini_api_secret'))}


def check_all(keys, prophetx_session=None, opener=None, clock=time.time) -> list[dict]:
    """One row per venue: state is 'ok', 'not_set' or 'failed'. Never raises."""
    rows = []
    for venue, (fn, needed) in CHECKS.items():
        if not all(keys.get(n) for n in needed):
            rows.append({'venue': venue, 'state': 'not_set'})
            continue
        rows.append(_run(venue, lambda: fn(keys, opener=opener, clock=clock)))
    if prophetx_session is None:
        rows.append({'venue': 'prophetx', 'state': 'not_set'})
    else:
        rows.append(_run('prophetx', lambda: prophetx(prophetx_session)))
    return rows


def _run(venue, call):
    try:
        return {'venue': venue, 'state': 'ok', 'cash': call()}
    except Exception as exc:  # noqa: BLE001 - report every venue, never stop at one
        text = str(exc) if isinstance(exc, KeyCheckError) or type(exc).__name__ == 'ProphetXError' \
            else type(exc).__name__
        return {'venue': venue, 'state': 'failed', 'error': text}


def describe(row) -> str:
    name = NAMES[row['venue']]
    if row['state'] == 'not_set':
        return f'{name:14} not set up'
    if row['state'] == 'failed':
        return f'{name:14} FAILED: {row["error"]}'
    cash = row.get('cash')
    shown = 'key works (balance needs a management key)' if cash is None else f'${cash:,.2f} cash'
    return f'{name:14} OK, {shown}'


def new_novig_key(folder: Path) -> tuple[Path, str]:
    """Make an Ed25519 keypair for Novig. Private half saved 0600; public PEM returned."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'novig-ed25519.pem'
    if path.exists():
        raise ValueError(f'{path} already exists; move it first if you want a new key')
    private, public = signing.new_ed25519()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='ascii') as f:
        f.write(private)
    return path, public
