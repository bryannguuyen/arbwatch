"""Venue key checks: signing math against published vectors, read-only allowlist, no key leaks."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import urllib.error
import urllib.parse

from arbwatch import accounts, signing

# Novig's published TEST keypair and vectors (docs.novig.com signing-vectors.json).
# Anyone can read this private half; it is never registered anywhere.
NOVIG_TEST_PEM = ('-----BEGIN PRIVATE KEY-----\n'
                  'MC4CAQAwBQYDK2VwBCIEIJvNzamVA44euwrCHa4ZdHbACbiOx+HIYd07z4WUnIL3\n'
                  '-----END PRIVATE KEY-----\n')
NOVIG_TEST_PUBLIC = ('-----BEGIN PUBLIC KEY-----\n'
                     'MCowBQYDK2VwAyEAXs8T0ekGF/etWU01dggL39Ojb0+1YtuTtbNx6gr8K+Q=\n'
                     '-----END PUBLIC KEY-----\n')
VECTORS = [
    ('GET', '/api/orders/all', b'',
     'Joy/3dQBha3GmPeSqlXLvx871R/vRcm6eEJsRja82vzdEyfXulwC15+T+fDwVzvRHnwHJRurOatFQfVpw2M2DA=='),
    ('POST', '/api/orders', b'',
     'HMhMgjvlkg7ftMQeXkct6okH9AaSGdv68hR2NtfW3GTOdFzYGLn7SAlo4Z4Y+JB7yNhR/LTA8MMMk6lkY9wHAA=='),
    ('POST', '/api/orders', b'{"side":"BUY","price":"0.55","size":"100","market_id":"abc123"}',
     '/SIxOTIOTqWTbvU8eREjb6jISel1qGXm8r2tWqtj5VL48vN3wk5jWBmH+xLCCAhsdcnOyKvxFL5uL1n0VWUOAQ=='),
]
# Two fixed 1024-bit primes so the RSA test needs no openssl.
P = int('16214192157876736887545149084694554177310387972656454442824291771535659761886909067627175820935'
        '37498350270856745123115968256606808853773901688781970090682880592486375266799800096476666868456'
        '16221867125309979419558583935825402953515219146757836341443010027969707704267271402415185351868'
        '722601102521869806642271')
Q = int('16602679569698484642571589962980162061444629100831172889650202354432051786285781412846326768684'
        '19241227136084334585940822089992389553623990251450469379165053013818685256468299594536215678300'
        '13366181338380092785570428318238106105325637848184367482076436515947538185329406475457929347683'
        '550855547418479462574727')


def pss_verify(n, e, message, sig):
    """Independent RSA-PSS/SHA-256 check (RFC 8017 9.1.2), salt 32."""
    bits = n.bit_length() - 1
    em_len = (bits + 7) // 8
    em = pow(int.from_bytes(sig, 'big'), e, n).to_bytes(em_len, 'big')
    if em[-1] != 0xbc:
        return False
    masked, h = em[:em_len - 33], em[em_len - 33:-1]
    db = bytes(a ^ b for a, b in zip(masked, signing._mgf1(h, len(masked))))
    db = bytes([db[0] & (0xff >> (8 * em_len - bits))]) + db[1:]
    salt = db[-32:]
    if db[:-33].strip(b'\0') or db[-33] != 1:
        return False
    return hashlib.sha256(b'\0' * 8 + hashlib.sha256(message).digest() + salt).digest() == h


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    def __init__(self, replies, status=None):
        self.replies, self.status, self.requests = replies, status or {}, []

    def open(self, req, timeout=None):
        self.requests.append(req)
        path = urllib.parse.urlsplit(req.full_url).path
        if path in self.status:
            raise urllib.error.HTTPError(req.full_url, self.status[path], 'x', {}, None)
        return Reply(json.dumps(self.replies[path]).encode())


def header(req, name):
    return {k.lower(): v for k, v in req.header_items()}[name.lower()]


class Signing(unittest.TestCase):
    def test_novig_published_vectors(self):
        key = signing.load_private_key(NOVIG_TEST_PEM)
        self.assertEqual(signing.ed25519_pem(key[1])[1], NOVIG_TEST_PUBLIC)
        for method, path, body, expected in VECTORS:
            h = accounts.novig_headers(key, 'id', method, path, body, '1755000000000')
            self.assertEqual(h['Novig-Signature'], expected)

    def test_rsa_pss_verifies(self):
        n, e = P * Q, 65537
        d = pow(e, -1, (P - 1) * (Q - 1))
        sig = signing.rsa_pss_sign((n, d), b'1700000000000GET/trade-api/v2/portfolio/balance')
        self.assertTrue(pss_verify(n, e, b'1700000000000GET/trade-api/v2/portfolio/balance', sig))
        self.assertFalse(pss_verify(n, e, b'tampered', sig))

    def test_new_key_round_trips(self):
        private, public = signing.new_ed25519()
        kind, seed = signing.load_private_key(private)
        self.assertEqual((kind, signing.ed25519_pem(seed)), ('ed25519', (private, public)))

    def test_bad_pem_refused(self):
        with self.assertRaises(ValueError):
            signing.load_private_key('not a key')


class Venues(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pem = Path(self.tmp.name) / 'k.pem'
        self.pem.write_text(NOVIG_TEST_PEM)
        seed = signing.load_private_key(NOVIG_TEST_PEM)[1]
        self.keys = accounts.Keys({
            'kalshi_key_id': 'kid', 'kalshi_private_key_file': str(self.pem),
            'polymarket_key_id': 'pid', 'polymarket_secret_key': base64.b64encode(seed * 2).decode(),
            'novig_key_id': 'nid', 'novig_private_key_file': str(self.pem),
            'gemini_api_key': 'gid', 'gemini_api_secret': 'SECRET-gemini'})
        self.clock = lambda: 1755000000.0

    def tearDown(self):
        self.tmp.cleanup()

    def test_kalshi_signs_path_and_reads_cents(self):
        op = FakeOpener({'/trade-api/v2/portfolio/balance': {'balance': 12345}})
        self.assertEqual(str(accounts.kalshi(self.keys, op, self.clock)), '123.45')
        req = op.requests[0]
        seed = signing.load_private_key(NOVIG_TEST_PEM)[1]
        want = base64.b64encode(signing.ed25519_sign(
            seed, b'1755000000000GET/trade-api/v2/portfolio/balance')).decode()
        self.assertEqual(header(req, 'KALSHI-ACCESS-SIGNATURE'), want)

    def test_polymarket_balance(self):
        op = FakeOpener({'/v1/account/balances': {'balances': [{'currency': 'USD', 'buyingPower': '250.5'}]}})
        self.assertEqual(str(accounts.polymarket(self.keys, op, self.clock)), '250.5')
        self.assertEqual(header(op.requests[0], 'X-PM-Access-Key'), 'pid')

    def test_novig_trading_key_without_balance_access(self):
        op = FakeOpener({'/v3/echo': {'ping': 'arbwatch'}}, {'/v3/account/balance': 403})
        self.assertIsNone(accounts.novig(self.keys, op, self.clock))
        self.assertTrue(op.requests[0].full_url.startswith('https://api.paper.novig.com'))

    def test_gemini_balance_hmac(self):
        op = FakeOpener({'/v1/balances': [{'currency': 'USD', 'available': '80.00'}]})
        self.assertEqual(str(accounts.gemini(self.keys, op, self.clock)), '80.00')
        req = op.requests[0]
        payload = header(req, 'X-GEMINI-PAYLOAD').encode()
        self.assertEqual(header(req, 'X-GEMINI-SIGNATURE'),
                         signing.hmac_sha384_hex('SECRET-gemini', payload))
        self.assertEqual(json.loads(base64.b64decode(payload))['request'], '/v1/balances')
        # Time-based nonce keys (needed for the stream) want Unix SECONDS within 30 s.
        self.assertEqual(json.loads(base64.b64decode(payload))['nonce'], '1755000000')

    def test_gemini_master_key_names_the_primary_account(self):
        op = FakeOpener({'/v1/balances': []})
        keys = accounts.keys_from({'keys': {'gemini_api_key': 'master-abc', 'gemini_api_secret': 'S'}}, {})
        accounts.gemini(keys, op, self.clock)
        body = json.loads(base64.b64decode(header(op.requests[0], 'X-GEMINI-PAYLOAD')))
        self.assertEqual(body['account'], 'primary')
        op = FakeOpener({'/v1/balances': []})
        accounts.gemini(self.keys, op, self.clock)
        body = json.loads(base64.b64decode(header(op.requests[0], 'X-GEMINI-PAYLOAD')))
        self.assertNotIn('account', body)

    def test_order_routes_blocked(self):
        for venue, path in [('kalshi', '/trade-api/v2/portfolio/orders'), ('novig', '/v3/orders'),
                            ('gemini', '/v1/prediction-markets/order'), ('polymarket_us', '/v1/orders')]:
            with self.assertRaises(accounts.KeyCheckError):
                accounts._send(venue, 'https://x', 'POST', path, {}, b'{}', FakeOpener({}))

    def test_failures_never_show_keys(self):
        op = FakeOpener({}, {'/trade-api/v2/portfolio/balance': 401, '/v1/account/balances': 401,
                             '/v3/echo': 401, '/v1/balances': 401})
        rows = accounts.check_all(self.keys, None, op, self.clock)
        text = ' '.join(accounts.describe(r) for r in rows)
        self.assertEqual([r['state'] for r in rows], ['failed'] * 4 + ['not_set'])
        for secret in ('SECRET-gemini', 'MC4CAQ', self.keys.get('polymarket_secret_key')):
            self.assertNotIn(secret, text)
        self.assertIn('HTTP 401', text)
        self.assertNotIn('SECRET', repr(self.keys))

    def test_missing_keys_are_not_set(self):
        rows = accounts.check_all(accounts.Keys(), None, FakeOpener({}))
        self.assertEqual({r['state'] for r in rows}, {'not_set'})


class Settings(unittest.TestCase):
    def test_env_overrides_and_unknown_refused(self):
        keys = accounts.keys_from({'keys': {'gemini_api_key': 'a'}}, {'GEMINI_API_KEY': 'b'})
        self.assertEqual(keys.get('gemini_api_key'), 'b')
        with self.assertRaises(ValueError):
            accounts.keys_from({'keys': {'kalshi_secret': 'x'}}, {})
        with self.assertRaises(ValueError):
            accounts.keys_from({'keys': {'novig_env': 'live'}}, {})

    def test_new_novig_key_is_private(self):
        with tempfile.TemporaryDirectory() as d:
            path, public = accounts.new_novig_key(Path(d))
            self.assertIn('BEGIN PUBLIC KEY', public)
            if os.name == 'posix':
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(ValueError):
                accounts.new_novig_key(Path(d))


if __name__ == '__main__':
    unittest.main()
