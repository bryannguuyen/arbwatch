"""Novig and Gemini live price streams (no network)."""
from decimal import Decimal as D
import json
from pathlib import Path
import tempfile
import threading
import unittest

from arbwatch import gemini, gemini_stream as gs, novig_stream as ns, signing
from arbwatch.engine import Limits
from arbwatch.oddsapi import OddsSettings, OddsTracker

from test_gemini import FIXTURE as GEMINI, odds_event
from test_oddsapi import KEY, NOW, FakeClient
from test_streams import FakeWS

M = '6f9619ff-8b86-d011-b42d-00c04fd430c8'
A, B = 'aaaaaaaa-0000-0000-0000-000000000001', 'bbbbbbbb-0000-0000-0000-000000000002'
BYU, USU = 'GEMI-NCAAM-2612100300-USU-BYU-M-BYU', 'GEMI-NCAAM-2612100300-USU-BYU-M-USU'


def snapshot(seq=10, life=3, status='OPEN', nonce=1):
    return {'ts': 1, 'nonce': nonce, 'snapshot': {M: {'eventId': 'e', 'lifecycle': {'seq': life, 'status': status},
            'book': {'seq': seq, 'orders': {A: [{'orderId': 'o1', 'price': '0.660', 'qty': 300},
                                                {'orderId': 'o2', 'price': '0.665', 'qty': 110}],
                                            B: [{'orderId': 'o3', 'price': '0.340', 'qty': 90}]}}}}}


def book_delta(seq, *deltas):
    return {'ts': 2, 'delta': {M: {'eventId': 'e', 'book': {'seq': seq, 'deltas': list(deltas)}}}}


class NovigBooksTests(unittest.TestCase):
    def test_snapshot_and_deltas_give_the_rest_shape(self):
        b = ns.Books()
        b.handle(snapshot(), 1)
        b.handle(book_delta(11, {'kind': 'add', 'orderId': 'o4', 'outcomeId': B, 'price': '0.345', 'qty': 50},
                            {'kind': 'update', 'orderId': 'o1', 'remaining': 150},
                            {'kind': 'remove', 'orderId': 'o3', 'reason': 'fill'},
                            {'kind': 'update', 'orderId': 'not-held', 'remaining': 5}), 2)
        body = b.rest_body(M)
        self.assertEqual(body['marketId'], M)
        self.assertEqual(body['orders'][A], [{'orderId': 'o2', 'price': '0.665', 'qty': 110},
                                             {'orderId': 'o1', 'price': '0.660', 'qty': 150}])
        self.assertEqual(body['orders'][B], [{'orderId': 'o4', 'price': '0.345', 'qty': 50}])

    def test_gap_and_void_drop_the_market_until_a_snapshot(self):
        b = ns.Books()
        b.handle(snapshot(), 1)
        b.handle(book_delta(12), 2)  # Skipped 11.
        self.assertIsNone(b.rest_body(M))
        self.assertEqual(b.need_snapshot, {M})
        b.handle(snapshot(seq=20, nonce=2), 3)
        self.assertIsNotNone(b.rest_body(M))
        self.assertEqual(b.need_snapshot, set())
        b.handle({'delta': {M: {'lifecycle': {'seq': 4, 'deltas': [{'kind': 'GOLIVE', 'status': 'OPEN'}]}}}}, 4)
        self.assertIsNone(b.rest_body(M))  # GOLIVE voids every resting order.
        b.handle(snapshot(status='CLOSED', nonce=3), 5)
        self.assertIsNone(b.rest_body(M))  # Not OPEN: never used.

    def test_bad_messages_resync(self):
        for bad in ([1], snapshot() | {'snapshot': {M: {'book': {'orders': {}}}}},
                    book_delta(11, {'kind': 'mystery'})):
            b = ns.Books()
            b.handle(snapshot(), 1)
            with self.subTest(bad=str(bad)[:40]), self.assertRaises(ns.Resync):
                b.handle(bad, 2)

    def test_errors_refuse_markets_and_scope_errors_reconnect(self):
        s = ns.NovigStream(('ed25519', b'x' * 32), 'kid', threading.Event())
        s.pending = {1: {M}}
        s.state.handle({'nonce': 1, 'error': {'code': 'MARKET_NOT_FOUND'}}, 1)
        s._errors()
        self.assertEqual(s.refused, {M})
        s.state.handle({'nonce': 2, 'error': {'code': 'SCOPE_INSUFFICIENT'}}, 1)
        with self.assertRaises(ns.Resync):
            s._errors()


class NovigStreamTests(unittest.TestCase):
    def test_signed_handshake_subscribes_book_and_serves_responses(self):
        key = signing.load_private_key(signing.new_ed25519()[0])
        h = ns.auth_headers(key, 'kid', clock=lambda: 1.5)
        self.assertEqual((h['Novig-Key-Id'], h['Novig-Timestamp']), ('kid', '1500'))
        stop = threading.Event()
        ws = FakeWS([snapshot()], after=stop.set)
        s = ns.NovigStream(key, 'kid', stop, connect=lambda url, headers: ws, clock=lambda: 100.0)
        s.watch([M, 'not-a-uuid'])
        s._session()
        self.assertEqual(ws.sent[0], {'nonce': 1, 'subscribe': {'markets': {M: 'book'}}})
        r = s.response(M, 100.0)
        self.assertEqual(r.json()['orders'][B][0]['price'], '0.340')
        self.assertIsNone(s.response(M, 100.0 + ns.ALIVE_SECONDS + 1))
        self.assertIn('hidden', repr(s))

    def test_dropped_market_asks_for_a_snapshot(self):
        stop = threading.Event()
        ws = FakeWS([snapshot(), book_delta(12)], after=stop.set)
        s = ns.NovigStream(('ed25519', b'x' * 32), 'kid', stop, connect=lambda u, h: ws, clock=lambda: 100.0)
        s.watch([M])
        stop_after = []
        orig = ws.recv

        def recv():
            stop_after.append(1)
            if len(stop_after) > 3:
                stop.set()
            return orig()
        ws.recv = recv
        s._session()
        self.assertEqual(ws.sent[1], {'nonce': 2, 'snapshot': {'markets': {M: 'book'}}})


class GeminiStreamTests(unittest.TestCase):
    def test_tickers_and_auth(self):
        t = gs.Tickers()
        t.handle({'u': 1, 's': BYU, 'b': '0.70', 'B': '10', 'a': '0.72', 'A': '5'}, 1)
        t.handle({'u': 2, 's': USU, 'a': '0.31', 'A': '5'}, 1)  # No bid side.
        self.assertEqual(t.quotes, {BYU: (D('0.70'), D('0.72')), USU: (None, D('0.31'))})
        t.handle({'id': '1', 'status': 200, 'result': None}, 2)
        t.handle({'e': 'depthUpdate', 's': BYU, 'b': [['0.1', '1']]}, 2)  # Not a ticker: ignored.
        self.assertEqual(t.quotes[BYU], (D('0.70'), D('0.72')))
        with self.assertRaises(gs.Resync):
            t.handle({'id': '1', 'status': 401, 'error': {'code': -1002, 'msg': 'Authentication required'}}, 3)
        h = gs.auth_headers('account-x', 'SECRET', clock=lambda: 1755000000.9)
        self.assertEqual(h['X-GEMINI-NONCE'], '1755000000')
        self.assertEqual(h['X-GEMINI-SIGNATURE'], signing.hmac_sha384_hex('SECRET', h['X-GEMINI-PAYLOAD'].encode()))

    def test_session_subscribes_book_tickers(self):
        stop = threading.Event()
        ws = FakeWS([{'id': '1', 'status': 200}, {'s': BYU, 'b': '0.70', 'a': '0.72'}], after=stop.set)
        s = gs.GeminiStream('account-x', 'S', stop, connect=lambda u, h: ws, clock=lambda: 50.0)
        s.watch([BYU, 'junk'])
        s._session()
        self.assertEqual(ws.sent[0], {'id': '1', 'method': 'SUBSCRIBE', 'params': [f'{BYU}@bookTicker']})
        self.assertEqual(s.quote(BYU, 50.0), (D('0.70'), D('0.72')))
        self.assertIsNone(s.quote(BYU, 50.0 + gs.ALIVE_SECONDS + 1))
        self.assertIsNone(s.quote(USU, 50.0))

    def test_refused_handshake_switches_between_public_and_signed(self):
        stop, seen = threading.Event(), []

        def connect(url, headers):
            seen.append(sorted(headers))
            if len(seen) >= 3:
                stop.set()
            raise ns.wsclient.WebSocketError('handshake refused: HTTP 500')
        s = gs.GeminiStream('account-x', 'S', stop, connect=connect, clock=lambda: 50.0)
        s.stop.wait = lambda t: stop.is_set()
        s.watch([BYU])
        s.run()
        self.assertEqual(seen[0], [])
        self.assertIn('X-GEMINI-SIGNATURE', seen[1])
        self.assertEqual(seen[2], [])


class FakeGemini:
    def __init__(self, quotes):
        self.quotes, self.watched = quotes, []

    def watch(self, syms):
        self.watched = list(syms)

    def quote(self, sym, now=None):
        return self.quotes.get(sym)


class GeminiLivePricesTests(unittest.TestCase):
    started = gemini.parse_time('2026-12-10T03:00:00Z') + 60

    def test_stream_prices_replace_rest_and_allow_in_play(self):
        live = {BYU: (D('0.70'), D('0.74')), USU: (D('0.25'), D('0.29'))}.get
        byu = next(g for g in gemini.games(GEMINI, live) if g['home'] == 'BYU Cougars')
        self.assertTrue(byu['live'])
        # BYU: its Yes at 0.74 or USU No at 1 - 0.25 = 0.75 -> 0.74.
        self.assertEqual(byu['asks'], {'BYU Cougars': D('0.74'), 'Utah State Aggies': D('0.29')})
        events = [odds_event('e1', 'BYU Cougars', 'Utah State Aggies', '2026-12-10T03:00:00Z', ('1.5', '2.6'))]
        self.assertEqual(gemini.attach(events, [byu], self.started), 1)
        self.assertEqual([m['key'] for m in events[0]['bookmakers'][-1]['markets']], ['h2h'])  # No REST lines in play.

    def test_one_contract_without_a_stream_price_stays_pregame_only(self):
        live = {BYU: (D('0.70'), D('0.74'))}.get
        byu = next(g for g in gemini.games(GEMINI, live) if g['home'] == 'BYU Cougars')
        self.assertFalse(byu['live'])
        events = [odds_event('e1', 'BYU Cougars', 'Utah State Aggies', '2026-12-10T03:00:00Z', ('1.5', '2.6'))]
        self.assertEqual(gemini.attach(events, [byu], self.started), 0)

    def test_tracker_watches_symbols_and_refresh_reuses_the_rest_list(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        calls = []

        def fetch(url):
            calls.append(url)
            return GEMINI
        s = OddsSettings(api_key=KEY, sports=('basketball_ncaab',), bet_venues=('kalshi', 'gemini'),
                         signal_venues=(), gemini_stream=True)
        clock = [NOW]
        t = OddsTracker(s, Limits(), Path(d.name), FakeClient([]), clock=lambda: clock[0], gemini_fetch=fetch)
        t.gemini_stream = FakeGemini({BYU: (D('0.70'), D('0.74')), USU: (D('0.25'), D('0.29'))})
        events = [odds_event('e1', 'BYU Cougars', 'Utah State Aggies', '2026-12-10T03:00:00Z', ('1.5', '2.6'))]
        t.add_gemini(events, {})
        self.assertIn(BYU, t.gemini_stream.watched)
        self.assertEqual(t.gemini_stats['live_games'], 1)
        n = len(calls)
        clock[0] = NOW + 60
        t.refresh_gemini(events, {})
        self.assertEqual(len(calls), n)  # REST game list reused within GEMINI_REST_EVERY.
        books = [b for b in events[0]['bookmakers'] if b['key'] == 'gemini']
        self.assertEqual(len(books), 1)  # Old Gemini book replaced, not doubled.
        price = {o['name']: D(o['price']) for o in books[0]['markets'][0]['outcomes']}['BYU Cougars']
        self.assertAlmostEqual(price, 1 / D('0.74'), places=6)


class SettingsTests(unittest.TestCase):
    def test_gemini_stream_needs_gemini_listed(self):
        from arbwatch.oddsapi import prophetx_settings
        with self.assertRaises(ValueError):
            prophetx_settings({'gemini_stream': True}, ('kalshi',))
        self.assertTrue(prophetx_settings({'gemini_stream': True}, ('kalshi', 'gemini'))['gemini_stream'])


if __name__ == '__main__':
    unittest.main()
