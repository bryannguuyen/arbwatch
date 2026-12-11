import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

from arbwatch import novig_keys, signing

SUB = '11111111-2222-3333-4444-555555555555'
READ = '66666666-7777-8888-9999-aaaaaaaaaaaa'


class FakeOpener:
    def __init__(self, replies, pem_dir=None):
        self.replies, self.sent, self.pem_dir = list(replies), [], pem_dir
        self.pem_seen = []

    def open(self, req, timeout=None):
        self.sent.append((req.get_method(), req.full_url, json.loads(req.data), dict(req.header_items())))
        if self.pem_dir is not None:
            self.pem_seen.append((self.pem_dir / novig_keys.PEM).exists())
        r = self.replies.pop(0)
        if isinstance(r, int):
            raise urllib.error.HTTPError(req.full_url, r, 'no', {}, io.BytesIO(b'{"code":"NOPE"}'))
        return io.BytesIO(json.dumps(r).encode())


def mgmt():
    return signing.load_private_key(signing.new_ed25519()[0])


class NovigStreamKeyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / 'keys'

    def tearDown(self):
        self.tmp.cleanup()

    def test_makes_subaccount_then_read_key(self):
        op = FakeOpener([{'keyId': SUB}, {'keyId': READ}], self.dir)
        meta = novig_keys.make_stream_key(mgmt(), 'mgmt-id', self.dir, op, clock=lambda: 1.0)
        self.assertEqual(meta['keyId'], READ)
        (m1, u1, b1, h1), (m2, u2, b2, _) = op.sent
        self.assertEqual((m1, u1), ('POST', 'https://api.novig.com/v3/account/subaccounts'))
        self.assertEqual(u2, f'https://api.novig.com/v3/account/subaccounts/{SUB}/keys')
        self.assertEqual(b2['scope'], 'trading::read')
        self.assertNotIn('scope', b1)
        self.assertEqual(h1['Novig-key-id'], 'mgmt-id')
        self.assertEqual(op.pem_seen, [False, True])  # Read key saved before Novig hears of it.
        key, key_id = novig_keys.load(self.dir)
        self.assertEqual((key[0], key_id), ('ed25519', READ))
        self.assertEqual((self.dir / novig_keys.PEM).stat().st_mode & 0o777, 0o600)
        # Only the read key is kept: the subaccount's trading key private half is gone.
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), [novig_keys.META, novig_keys.PEM])

    def test_rerun_reuses_existing(self):
        novig_keys.make_stream_key(mgmt(), 'm', self.dir, FakeOpener([{'keyId': SUB}, {'keyId': READ}]))
        op = FakeOpener([])
        self.assertEqual(novig_keys.make_stream_key(mgmt(), 'm', self.dir, op)['keyId'], READ)
        self.assertEqual(op.sent, [])

    def test_refused_read_key_deletes_pem_and_keeps_subaccount(self):
        with self.assertRaises(novig_keys.NovigKeyError) as ctx:
            novig_keys.make_stream_key(mgmt(), 'm', self.dir, FakeOpener([{'keyId': SUB}, 403]))
        self.assertIn('403', str(ctx.exception))
        self.assertFalse((self.dir / novig_keys.PEM).exists())
        self.assertIsNone(novig_keys.load(self.dir))
        op = FakeOpener([{'keyId': READ}])
        novig_keys.make_stream_key(mgmt(), 'm', self.dir, op)
        self.assertEqual(len(op.sent), 1)  # Retry skips opening a second subaccount.
        self.assertIn(SUB, op.sent[0][1])

    def test_only_allowed_routes(self):
        with self.assertRaises(novig_keys.NovigKeyError):
            novig_keys.send(mgmt(), 'm', 'POST', '/v3/orders', {}, FakeOpener([]))
        with self.assertRaises(novig_keys.NovigKeyError):
            novig_keys.send(mgmt(), 'm', 'POST', '/v3/account/subaccounts/x/keys', {}, FakeOpener([]))

    def test_bad_key_id_reply_fails(self):
        with self.assertRaises(novig_keys.NovigKeyError):
            novig_keys.make_stream_key(mgmt(), 'm', self.dir, FakeOpener([{'keyId': 'nope'}]))


if __name__ == '__main__':
    unittest.main()
