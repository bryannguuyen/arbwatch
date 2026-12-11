"""A READ-ONLY Novig key for the live price stream (`python -m arbwatch keys --novig-stream-key`).

Novig only opens its websocket for a subaccount key; your management key can't. So this:
1. opens one empty subaccount ("arbwatch-stream") on your real Novig account, signed by
   your management key. Novig makes a subaccount together with its trading key, so we
   hand it a brand-new public key and never keep the private half: nothing on this
   computer can place an order from that subaccount, and no money is moved into it;
2. adds a `trading::read` key to it (it can stream prices, it can't trade) and saves
   that key in data/keys/novig-stream.pem + novig-stream.json.

Only the two routes in ROUTES can be sent, only to api.novig.com. Running it again
reuses what it already made.
"""
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.request

from . import __version__, signing
from .accounts import novig_headers

HOST = 'https://api.novig.com'
UUID_RE = r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
ROUTES = [('POST', r'/v3/account/subaccounts'), ('POST', rf'/v3/account/subaccounts/{UUID_RE}/keys')]
PEM, META = 'novig-stream.pem', 'novig-stream.json'
MAX_BYTES = 100_000


class NovigKeyError(Exception):
    """Safe to print: never holds key material."""

    def __init__(self, text, code=None):
        super().__init__(text)
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def send(key, key_id, method, path, body, opener=None, clock=None):
    import time
    if not any(m == method and re.fullmatch(p, path) for m, p in ROUTES):
        raise NovigKeyError(f'route not allowed: {method} {path}')
    raw = json.dumps(body, separators=(',', ':')).encode()
    ts = str(int((clock or time.time)() * 1000))
    headers = {'Accept': 'application/json', 'Content-Type': 'application/json',
               'User-Agent': f'arbwatch/{__version__}',
               **novig_headers(key, key_id, method, path, raw, ts)}
    req = urllib.request.Request(HOST + path, data=raw, headers=headers, method=method)
    try:
        with (opener or urllib.request.build_opener(_NoRedirect)).open(req, timeout=15) as resp:
            data = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        code = ''
        try:
            code = ' ' + str(json.loads(exc.read(2000).decode()).get('code', ''))
        except (ValueError, OSError, AttributeError, UnicodeDecodeError):
            pass
        raise NovigKeyError(f'Novig said HTTP {exc.code}{code.rstrip()}', exc.code) from None
    except (urllib.error.URLError, OSError) as exc:
        raise NovigKeyError(f'could not reach Novig ({type(exc).__name__})') from None
    try:
        out = json.loads(data[:MAX_BYTES].decode('utf-8') or 'null')
    except (UnicodeDecodeError, ValueError):
        raise NovigKeyError('Novig reply was not JSON') from None
    return out if isinstance(out, dict) else {}


def _key_id(reply):
    k = reply.get('keyId')
    if not isinstance(k, str) or not re.fullmatch(UUID_RE, k):
        raise NovigKeyError('Novig did not return a key id')
    return k


def make_stream_key(mgmt_key, mgmt_key_id, keys_dir: Path, opener=None, clock=None) -> dict:
    keys_dir.mkdir(parents=True, exist_ok=True)
    meta_path, pem_path = keys_dir / META, keys_dir / PEM
    meta = json.loads(meta_path.read_text(encoding='utf-8')) if meta_path.exists() else {}
    if meta.get('keyId') and pem_path.exists():
        return meta  # Already made.
    if not meta.get('subaccountKeyId'):
        _, public = signing.new_ed25519()  # Private half dropped on purpose: no orders possible.
        opened = send(mgmt_key, mgmt_key_id, 'POST', '/v3/account/subaccounts',
                      {'label': 'arbwatch-stream', 'publicKey': public, 'algorithm': 'Ed25519'}, opener, clock)
        meta = {'subaccountKeyId': _key_id(opened), 'label': 'arbwatch-stream'}
        meta_path.write_text(json.dumps(meta), encoding='utf-8')
    private, public = signing.new_ed25519()
    pem_path.unlink(missing_ok=True)
    fd = os.open(pem_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='ascii') as f:
        f.write(private)  # Saved before Novig learns the public half.
    try:
        made = send(mgmt_key, mgmt_key_id, 'POST', f"/v3/account/subaccounts/{meta['subaccountKeyId']}/keys",
                    {'name': 'arbwatch-stream-read', 'publicKey': public, 'algorithm': 'Ed25519',
                     'scope': 'trading::read'}, opener, clock)
    except NovigKeyError as exc:
        if exc.code is not None and exc.code < 500:
            pem_path.unlink(missing_ok=True)  # Refused: nothing uses this key.
        raise
    meta = {**meta, 'keyId': _key_id(made), 'scope': 'trading::read'}
    meta_path.write_text(json.dumps(meta), encoding='utf-8')
    return meta


def load(keys_dir: Path):
    """(key, key id) of the saved read-only stream key, or None."""
    meta_path, pem_path = keys_dir / META, keys_dir / PEM
    try:
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        key = signing.load_private_key(pem_path.read_text(encoding='ascii'))
    except (OSError, ValueError, IndexError):
        return None
    k = meta.get('keyId')
    return (key, k) if isinstance(k, str) and re.fullmatch(UUID_RE, k) else None
