"""WebSocket client and the Kalshi live order book stream (no network)."""
import base64
from decimal import Decimal as D
import hashlib
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest

from arbwatch import kalshi_stream as ks
from arbwatch import wsclient
from arbwatch.engine import Limits
from arbwatch.freshness import assess
from arbwatch.live import LiveSettings, LiveTracker
from arbwatch.marketdata import BASES, Response, normalize

FIXTURE = Path(__file__).parent / 'fixtures/nba_live.json'


def server_frame(opcode, payload):
    return wsclient.frame(opcode, payload, mask=False)


class FakeServer:
    """The other end of a socketpair: answers the handshake, then sends scripted frames."""

    def __init__(self, after_handshake=b'', accept=None):
        self.client_sock, self.sock = socket.socketpair()
        self.sock.settimeout(5)
        self.after, self.accept = after_handshake, accept
        self.request = b''
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while b'\r\n\r\n' not in self.request:
            self.request += self.sock.recv(1024)
        key = [l.split(': ')[1] for l in self.request.decode().split('\r\n')
               if l.lower().startswith('sec-websocket-key')][0]
        accept = self.accept or base64.b64encode(
            hashlib.sha1((key + wsclient.GUID).encode()).digest()).decode()
        self.sock.sendall(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n'
                           f'Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n').encode()
                          + self.after)

    def close(self):
        self.client_sock.close()
        self.sock.close()

    def opener(self, host, port, timeout):
        return self.client_sock

    def read_frame(self):
        ws = wsclient.WebSocket(self.sock)
        return ws._frame()


class WebSocketClientTests(unittest.TestCase):
    def server(self, *args, **kw):
        srv = FakeServer(*args, **kw)
        self.addCleanup(srv.close)
        return srv

    def test_handshake_then_first_frame_in_same_packet(self):
        srv = self.server(server_frame(wsclient.TEXT, b'{"hi":1}'))
        ws = wsclient.connect('wss://example.test/path?q=1', {'X-Test': 'yes'}, opener=srv.opener)
        self.assertEqual(ws.recv(), ('text', '{"hi":1}'))
        self.assertIn(b'GET /path?q=1 HTTP/1.1', srv.request)
        self.assertIn(b'X-Test: yes', srv.request)

    def test_bad_accept_key_is_refused(self):
        srv = self.server(accept='wrong')
        with self.assertRaises(wsclient.WebSocketError):
            wsclient.connect('wss://example.test/', opener=srv.opener)

    def test_ping_is_answered_and_fragments_join(self):
        frames = (server_frame(wsclient.PING, b'x')
                  + bytes([0x01, 3]) + b'abc' + bytes([0x80, 3]) + b'def')  # TEXT no-FIN, then CONT FIN
        srv = self.server(frames)
        ws = wsclient.connect('wss://example.test/', opener=srv.opener)
        self.assertEqual(ws.recv(), ('text', 'abcdef'))
        fin, opcode, data = srv.read_frame()
        self.assertEqual((opcode, data), (wsclient.PONG, b'x'))

    def test_client_frames_are_masked_and_large_lengths_work(self):
        payload = b'y' * 70000
        raw = wsclient.frame(wsclient.TEXT, payload)
        self.assertTrue(raw[1] & 0x80)
        ws = wsclient.WebSocket(None, raw)
        self.assertEqual(ws._parse(), (True, wsclient.TEXT, payload))

    def test_half_a_frame_waits_without_losing_bytes(self):
        raw = server_frame(wsclient.TEXT, b'hello')
        ws = wsclient.WebSocket(None, raw[:3])
        self.assertIsNone(ws._parse())
        ws.buf += raw[3:]
        self.assertEqual(ws._parse(), (True, wsclient.TEXT, b'hello'))

    def test_server_close_raises(self):
        srv = self.server(server_frame(wsclient.CLOSE, b'\x03\xe8'))
        ws = wsclient.connect('wss://example.test/', opener=srv.opener)
        with self.assertRaises(wsclient.WebSocketError):
            ws.recv()

    def test_proxy_settings(self):
        env = {'HTTPS_PROXY': 'http://u:p@proxy.test:8080', 'NO_PROXY': 'localhost,.internal'}
        self.assertEqual(wsclient._proxy_for('api.kalshi.com', env), ('proxy.test', 8080, 'u', 'p'))
        self.assertIsNone(wsclient._proxy_for('x.internal', env))
        self.assertIsNone(wsclient._proxy_for('api.kalshi.com', {}))


def snap(seq, ticker='T', yes=(('0.4000', '10.00'),), no=(('0.5500', '7.00'),), sid=1):
    return {'type': 'orderbook_snapshot', 'sid': sid, 'seq': seq,
            'msg': {'market_ticker': ticker, 'market_id': '', 'clock': 1,
                    'yes_dollars_fp': [list(r) for r in yes], 'no_dollars_fp': [list(r) for r in no]}}


def delta(seq, price, amount, side='yes', ticker='T', sid=1):
    return {'type': 'orderbook_delta', 'sid': sid, 'seq': seq,
            'msg': {'market_ticker': ticker, 'market_id': '', 'clock': 2,
                    'price_dollars': price, 'delta_fp': amount, 'side': side, 'ts_ms': 1}}


class BooksTests(unittest.TestCase):
    def test_snapshot_then_deltas(self):
        b = ks.Books()
        b.handle({'type': 'subscribed', 'msg': {'channel': 'orderbook_delta', 'sid': 1}}, 1)
        b.handle(snap(1), 1)
        b.handle(delta(2, '0.4000', '-4.00'), 2)
        b.handle(delta(3, '0.4200', '5.00'), 2)
        b.handle(delta(4, '0.5500', '-7.00', side='no'), 3)
        body = b.rest_body('T')['orderbook_fp']
        self.assertEqual(body['yes_dollars'], [['0.4000', '6.00'], ['0.4200', '5.00']])
        self.assertEqual(body['no_dollars'], [])
        self.assertEqual(b.alive_at, 3)

    def test_missing_side_is_an_empty_side(self):
        b = ks.Books()
        msg = snap(1)
        del msg['msg']['no_dollars_fp']
        b.handle(msg, 1)
        self.assertEqual(b.rest_body('T')['orderbook_fp']['no_dollars'], [])

    def test_fail_closed_cases(self):
        cases = [
            [snap(1), delta(3, '0.4000', '1.00')],  # seq gap
            [delta(1, '0.4000', '1.00')],  # delta before snapshot
            [snap(1), delta(2, '0.4000', '-11.00')],  # size below zero
            [snap(1), delta(2, '0.4000', 'NaN')],
            [snap(1), delta(2, '0.4000', '1.00', side='maybe')],
            [{'type': 'error', 'msg': {'code': 9, 'msg': 'auth'}}],
            [{'type': 'orderbook_delta', 'msg': {}}],
            [snap(1, yes=(('0.4', '1'), ('0.4', '2')))],
        ]
        for msgs in cases:
            with self.subTest(msgs=msgs[-1]):
                b = ks.Books()
                with self.assertRaises(ks.Resync):
                    for m in msgs:
                        b.handle(m, 1)


class FakeWS:
    def __init__(self, script, after=None):
        self.script, self.sent, self.closed, self.pings = list(script), [], False, 0
        self.after = after

    def settimeout(self, s):
        pass

    def send_text(self, text):
        self.sent.append(json.loads(text))

    def ping(self):
        self.pings += 1

    def recv(self):
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            return ('pong', '') if item == 'pong' else ('text', json.dumps(item))
        if self.after:
            self.after()
        raise TimeoutError()

    def close(self):
        self.closed = True


class KalshiStreamTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.stop = threading.Event()

    def stream(self, connect):
        s = ks.KalshiStream('key-id', None, self.stop, connect=connect, clock=lambda: self.now)
        return s

    def test_response_is_fresh_while_alive_and_none_after(self):
        s = self.stream(None)
        s.state.handle(snap(1, ticker='KX-A'), self.now)
        r = s.response('KX-A', self.now + 3)
        self.assertEqual((r.requested_at, r.received_at, r.elapsed_seconds), (self.now, self.now, 0.0))
        self.assertTrue(assess(r, self.now + 3, 5).usable)
        self.assertIsNone(s.response('KX-A', self.now + ks.ALIVE_SECONDS + 1))
        self.assertIsNone(s.response('OTHER', self.now))

    def test_stream_book_normalizes_like_rest(self):
        f = json.loads(FIXTURE.read_text())
        ticker = f['kalshi']['ticker']
        rest = Response(**f['responses']['kalshi'])
        depth = rest.json()['orderbook_fp']
        s = self.stream(None)
        s.state.handle(snap(1, ticker=ticker, yes=depth['yes_dollars'], no=depth['no_dollars']), self.now)
        meta = Response('catalog', self.now, self.now, json.dumps({'market': f['kalshi']}))
        a = normalize('kalshi', ticker, meta, rest)
        b = normalize('kalshi', ticker, meta, s.response(ticker, self.now))
        self.assertEqual([x.levels for x in a], [x.levels for x in b])

    def test_session_subscribes_adds_and_resyncs_on_gap(self):
        conns = []

        def connect(url, headers):
            self.assertEqual(set(headers), {'KALSHI-ACCESS-KEY', 'KALSHI-ACCESS-SIGNATURE',
                                            'KALSHI-ACCESS-TIMESTAMP'})
            ws = FakeWS([{'type': 'subscribed', 'msg': {'sid': 1}}, snap(1, 'A'), 'pong',
                         snap(2, 'B'), delta(4, '0.4000', '1.00', ticker='A')])
            conns.append(ws)
            return ws

        s = self.stream(connect)
        s.watch(['A', 'B'])
        with unittest.mock.patch.object(ks, 'auth_headers', lambda *a: {
                'KALSHI-ACCESS-KEY': 'k', 'KALSHI-ACCESS-SIGNATURE': 's', 'KALSHI-ACCESS-TIMESTAMP': '1'}):
            with self.assertRaises(ks.Resync):
                s._session()
        self.assertEqual(conns[0].sent[0]['params'], {'channels': ['orderbook_delta'],
                                                      'market_tickers': ['A', 'B']})
        s._drop('sequence gap')
        self.assertIsNone(s.response('A', self.now))
        self.assertEqual(s.status['state'], 'reconnecting')
        self.assertTrue(conns[0].closed)

    def test_new_tickers_are_added_to_the_live_subscription(self):
        def connect(url, headers):
            def later():
                s.watch(['A', 'C'])
                self.stop.set()
            return FakeWS([snap(1, 'A')], after=later)

        s = self.stream(connect)
        s.watch(['A'])
        with unittest.mock.patch.object(ks, 'auth_headers', lambda *a: {}):
            s._session()
        self.assertEqual(s.sent, {'A'})  # Stopped before the next loop.
        self.stop.clear()
        ws = FakeWS([])
        s.state.sid = 7
        s._add(ws, ['C'], 5)
        self.assertEqual(ws.sent[0], {'id': 5, 'cmd': 'update_subscription', 'params': {
            'sids': [7], 'market_tickers': ['C'], 'action': 'add_markets'}})

    def test_quiet_stream_raises(self):
        def connect(url, headers):
            return FakeWS([snap(1, 'A')])
        s = self.stream(connect)
        s.watch(['A'])
        clock = iter([self.now, self.now + ks.ALIVE_SECONDS + 5, self.now + 99])
        s.clock = lambda: next(clock, self.now + 99)
        with unittest.mock.patch.object(ks, 'auth_headers', lambda *a: {}):
            with self.assertRaises(ks.Resync):
                s._session()


class LiveTrackerStreamTests(unittest.TestCase):
    def setUp(self):
        self.f = json.loads(FIXTURE.read_text())
        self.now = self.f['captured_at']
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.urls = []

    def fetch(self, url):
        self.urls.append(url)
        venue = 'kalshi' if url.startswith(BASES['kalshi']) else 'polymarket_us'
        return Response(**{**self.f['responses'][venue], 'url': url})

    def test_read_market_prefers_live_stream_and_falls_back_to_rest(self):
        t = LiveTracker(LiveSettings(), Limits(), Path(self.temp.name), threading.Event(),
                        self.fetch, lambda: self.now)
        t.discovery_at = self.now
        ticker = self.f['kalshi']['ticker']
        s = ks.KalshiStream('id', None, threading.Event(), clock=lambda: self.now)
        depth = Response(**self.f['responses']['kalshi']).json()['orderbook_fp']
        s.state.handle(snap(1, ticker=ticker, yes=depth['yes_dollars'], no=depth['no_dollars']), self.now)
        t.streams = {'kalshi': s}
        books, response = t.read_market('kalshi', self.f['kalshi'])
        self.assertEqual(self.urls, [])
        self.assertTrue(response.url.startswith('wss://'))
        s.state.alive_at = self.now - 60
        t.read_market('kalshi', self.f['kalshi'])
        self.assertEqual(len(self.urls), 1)
        self.assertEqual(t.stream_reads, {'kalshi_stream': 1, 'kalshi_rest': 1})


import unittest.mock  # noqa: E402

if __name__ == '__main__':
    unittest.main()


# ---------------- ProphetX ----------------
from arbwatch import prophetx, prophetx_stream as pxs, freerefresh  # noqa: E402


def px_push(channel, market_id, selections, op='u', event_id=7):
    body = {'sport_event_id': event_id, 'market_id': market_id,
            'info': {'id': market_id, 'name': 'Moneyline', 'type': 'moneyline', 'selections': selections}}
    payload = base64.b64encode(json.dumps(body).encode()).decode()
    return {'event': 'v2.market_selections', 'channel': channel,
            'data': json.dumps({'timestamp': 1, 'change_type': 'market_selections', 'op': op,
                                'payload': payload})}


def px_sel(name, price, value=50):
    return {'name': name, 'price': price, 'value': value, 'quantity': value * 3}


CH = 'private-broadcast-service=6-device_type=5-event=7'
ML = {'id': 501, 'type': 'moneyline', 'sub_type': 'moneyline', 'status': 'active',
      'selections': [[px_sel('Los Angeles Lakers', -150)], [px_sel('Utah Jazz', 130)]]}
SPREAD = {'id': 502, 'type': 'spread', 'sub_type': 'spread', 'status': 'active',
          'selections': [[px_sel('Los Angeles Lakers', -110) | {'strike': -6.5}],
                         [px_sel('Utah Jazz', -105) | {'strike': 6.5}]]}
EVENT = {'event_id': 7, 'scheduled': '2026-12-11T03:00:00Z', 'status': 'scheduled',
         'competitors': [{'name': 'Los Angeles Lakers', 'side': 'home'}, {'name': 'Utah Jazz', 'side': 'away'}]}


class ProphetXChannelTests(unittest.TestCase):
    def live_channels(self, subscribed_at=10):
        c = pxs.Channels()
        c.handle({'event': 'pusher:connection_established', 'data': json.dumps({'socket_id': '1.2'})}, 1)
        c.scope[CH] = 7
        c.handle({'event': 'pusher_internal:subscription_succeeded', 'channel': CH, 'data': '{}'}, subscribed_at)
        return c

    def test_handshake_ping_and_push(self):
        c = self.live_channels()
        self.assertEqual(c.socket_id, '1.2')
        self.assertEqual(c.handle({'event': 'pusher:ping', 'data': {}}, 11), {'event': 'pusher:pong', 'data': {}})
        c.handle(px_push(CH, 501, [[px_sel('Los Angeles Lakers', -140)], [px_sel('Utah Jazz', 120)]]), 30)
        pushed = c.since(7, 20, 31)
        self.assertEqual(pushed[501]['selections'][0][0]['price'], -140)
        self.assertEqual(c.since(7, 40, 41), {})  # Pushes before the snapshot are inside it.

    def test_since_fails_closed(self):
        c = self.live_channels(subscribed_at=50)
        self.assertIsNone(c.since(7, 20, 51))  # Subscribed after the snapshot: gap possible.
        self.assertIsNone(c.since(8, 60, 61))  # Never subscribed.
        self.assertIsNone(c.since(7, 60, 50 + pxs.ALIVE_SECONDS + 1))  # Quiet stream.

    def test_bad_messages_resync(self):
        c = self.live_channels()
        for msg in ({'event': 'pusher:error', 'data': {}},
                    {'event': 'v2.market_selections', 'channel': CH, 'data': '{"payload": "!!"}'},
                    px_push(CH, 501, [], event_id=99)):
            with self.subTest(msg=msg['event']), self.assertRaises(pxs.Resync):
                c.handle(msg, 20)

    def test_delete_and_unknown_channel(self):
        c = self.live_channels()
        c.handle(px_push(CH, 501, [], op='d'), 30)
        c.handle(px_push('other', 999, []), 30)  # Not ours: ignored.
        self.assertEqual(c.since(7, 20, 31), {501: None})

    def test_overlay_rules(self):
        new = {'id': 501, 'selections': [[px_sel('Los Angeles Lakers', -140)], [px_sel('Utah Jazz', 125)]]}
        out = pxs.overlay([ML, SPREAD], {501: new})
        self.assertEqual(out[0]['selections'], new['selections'])
        self.assertIs(out[1], SPREAD)
        self.assertEqual(pxs.overlay([ML, SPREAD], {502: new}), [ML])  # Changed spread: dropped.
        self.assertEqual(pxs.overlay([ML], {777: new}), [ML])  # A market we don't read.
        self.assertEqual(pxs.overlay([ML], {501: None})[0]['status'], 'deleted')
        self.assertEqual(pxs.overlay([ML], {}), [ML])
        no_id = {k: v for k, v in ML.items() if k != 'id'}
        self.assertIsNone(pxs.overlay([no_id], {}))  # Can't match pushes: not vouched.


class FakeStream:
    def __init__(self, pushed):
        self.pushed = pushed

    def since(self, event_id, rest_at, now):
        return self.pushed


class ProphetXBuildTests(unittest.TestCase):
    raw = {'at': 100.0, 'keys': frozenset({'basketball_nba'}), 'rows': [(EVENT, [ML, SPREAD], 'basketball_nba')]}

    def test_rest_only(self):
        g = prophetx.build_games(self.raw, None, 105)[0]
        self.assertEqual(g['at'], 100.0)
        self.assertEqual(g['lines']['depth'][('h2h', 'Utah Jazz')], D('50'))  # value, not quantity

    def test_stream_vouched_prices_are_current(self):
        new = {'id': 501, 'selections': [[px_sel('Los Angeles Lakers', -140)], [px_sel('Utah Jazz', 125, 80)]]}
        g = prophetx.build_games(self.raw, FakeStream({501: new}), 125)[0]
        self.assertEqual(g['at'], 125)
        self.assertEqual(g['lines']['h2h']['Utah Jazz'], D('2.25'))
        self.assertEqual(g['lines']['depth'][('h2h', 'Utah Jazz')], D('80'))

    def test_unvouched_game_keeps_rest_only_while_young(self):
        self.assertEqual(len(prophetx.build_games(self.raw, FakeStream(None), 125)), 1)
        self.assertEqual(prophetx.build_games(self.raw, FakeStream(None), 135), [])
        g = prophetx.build_games(self.raw, FakeStream({502: {}}), 105)[0]
        self.assertEqual(g['lines']['spreads'], {})  # The changed spread is gone, moneyline stays.
        self.assertTrue(g['lines']['h2h'])

    def test_placeholder_selection_is_skipped(self):
        empty = {**ML, 'selections': [[{'name': 'Los Angeles Lakers', 'price': 0, 'value': 0}],
                                      [px_sel('Utah Jazz', 130)]]}
        raw = {**self.raw, 'rows': [(EVENT, [empty], 'basketball_nba')]}
        self.assertEqual(prophetx.build_games(raw, None, 101), [])


class FakeSession:
    def __init__(self, host='ws.prophetx.co'):
        self.host, self.posts = host, []

    def get(self, path, params=None):
        return {'data': {'ws_host': self.host, 'key': 'abc123', 'app_id': '1'}}

    def post(self, path, body, headers=None):
        self.posts.append((path, body, headers))
        return {'data': {'success': True, 'authenticated': {'auth': 'k:sig', 'user_data': '{"id":"u"}'},
                         'authorized_channel': [
                             {'channel_name': 'private-broadcast-service=6-device_type=5', 'auth': 'a0'},
                             {'channel_name': 'private-service=6-device_type=5-user=u', 'auth': 'a1'},
                             {'channel_name': CH, 'auth': 'a2', 'scope': {'event_id': 7}}]}}


class ProphetXStreamTests(unittest.TestCase):
    def test_url_only_for_documented_hosts(self):
        s = pxs.ProphetXStream(FakeSession(), threading.Event())
        self.assertEqual(s._url(), 'wss://ws.prophetx.co/app/abc123?protocol=7&client=arbwatch&version=1.0&flash=false')
        with self.assertRaises(pxs.Resync):
            pxs.ProphetXStream(FakeSession('evil.example'), threading.Event())._url()

    def test_session_registers_signs_in_and_subscribes(self):
        stop = threading.Event()
        now = [100.0]
        ws = FakeWS([{'event': 'pusher:connection_established', 'data': json.dumps({'socket_id': '9.9'})},
                     {'event': 'pusher_internal:subscription_succeeded', 'channel': CH, 'data': '{}'},
                     {'event': 'pusher:ping', 'data': {}}], after=stop.set)
        session = FakeSession()
        s = pxs.ProphetXStream(session, stop, connect=lambda url, h: ws, clock=lambda: now[0])
        s.watch([7])
        s._session()
        path, body, headers = session.posts[0]
        self.assertEqual((path, headers), ('/v4/mm/websocket', {'X-CFTC-Terminology': 'true'}))
        self.assertEqual(body['socket_id'], '9.9')
        self.assertEqual(body['subscriptions'], [{'type': 'event', 'ids': ['7']}])
        events = [(m['event'], (m.get('data') or {}).get('channel')) for m in ws.sent]
        self.assertEqual(events, [('pusher:signin', None),
                                  ('pusher:subscribe', 'private-service=6-device_type=5-user=u'),
                                  ('pusher:subscribe', CH), ('pusher:pong', None)])
        self.assertTrue(s.live(101))
        self.assertEqual(s.since(7, 100, 101), {})
        self.assertIsNone(s.since(7, 99, 101))  # Snapshot older than the subscription.

    def test_refresh_runs_every_5_s_while_stream_is_live(self):
        class T:
            prophetx_stream = None
        r = freerefresh.FreeRefresh(T())
        self.assertEqual(r.interval(0), freerefresh.REFRESH_SECONDS)
        T.prophetx_stream = type('S', (), {'live': lambda self, now: True})()
        self.assertEqual(r.interval(0), freerefresh.FAST_SECONDS)


# ---------------- Polymarket US ----------------
from arbwatch import poly_stream as ps  # noqa: E402


class PolyStreamTests(unittest.TestCase):
    def setUp(self):
        self.f = json.loads(FIXTURE.read_text())
        self.now = self.f['captured_at']
        self.rest = Response(**self.f['responses']['polymarket_us'])
        self.slug = self.f['polymarket_us']['slug']

    def msg(self, snake=False):
        data = self.rest.json()['marketData']
        if snake:
            data = {('market_slug' if k == 'marketSlug' else 'transact_time' if k == 'transactTime' else k): v
                    for k, v in data.items()}
            return {'request_id': 'x', 'market_data': data}
        return {'requestId': 'x', 'subscriptionType': 'SUBSCRIPTION_TYPE_MARKET_DATA', 'marketData': data}

    def test_stream_book_normalizes_like_rest(self):
        meta = Response('catalog', self.now, self.now, json.dumps({'market': self.f['polymarket_us']}))
        for snake in (False, True):
            s = ps.PolyStream('id', b'x' * 32, threading.Event(), clock=lambda: self.now)
            s.state.handle(self.msg(snake), self.now)
            a = normalize('polymarket_us', self.slug, meta, self.rest)
            b = normalize('polymarket_us', self.slug, meta, s.response(self.slug, self.now))
            self.assertEqual([x.levels for x in a], [x.levels for x in b])

    def test_freshness_and_errors(self):
        s = ps.PolyStream('id', b'x' * 32, threading.Event(), clock=lambda: self.now)
        s.state.handle(self.msg(), self.now)
        s.state.handle({'heartbeat': {}}, self.now + 10)
        self.assertIsNotNone(s.response(self.slug, self.now + 20))  # heartbeat at +10 vouches
        self.assertIsNone(s.response(self.slug, self.now + 10 + ps.ALIVE_SECONDS + 1))
        for bad in ({'requestId': 'x', 'error': 'nope'}, {'marketData': {'bids': []}}, [1]):
            with self.subTest(bad=bad), self.assertRaises(ps.Resync):
                ps.Books().handle(bad, 1)

    def test_signed_handshake_and_subscribe(self):
        seed = bytes(range(32))
        h = ps.auth_headers('kid', seed, clock=lambda: 1.5)
        self.assertEqual((h['X-PM-Access-Key'], h['X-PM-Timestamp']), ('kid', '1500'))
        from arbwatch import signing
        self.assertEqual(base64.b64decode(h['X-PM-Signature']), signing.ed25519_sign(seed, b'1500GET/v1/ws/markets'))
        stop = threading.Event()
        ws = FakeWS([self.msg()], after=stop.set)
        s = ps.PolyStream('kid', seed, stop, connect=lambda url, headers: ws, clock=lambda: self.now)
        s.watch([self.slug])
        s._session()
        self.assertEqual(ws.sent[0]['subscribe']['marketSlugs'], [self.slug])
        self.assertEqual(ws.sent[0]['subscribe']['subscriptionType'], 'SUBSCRIPTION_TYPE_MARKET_DATA')
        self.assertIsNotNone(s.response(self.slug, self.now))

    def test_live_tracker_uses_it(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        urls = []

        def fetch(url):
            urls.append(url)
            return Response(**{**self.f['responses']['polymarket_us'], 'url': url})
        t = LiveTracker(LiveSettings(), Limits(), Path(temp.name), threading.Event(), fetch, lambda: self.now)
        s = ps.PolyStream('id', b'x' * 32, threading.Event(), clock=lambda: self.now)
        s.state.handle(self.msg(), self.now)
        t.streams = {'polymarket_us': s}
        t.read_market('polymarket_us', self.f['polymarket_us'])
        self.assertEqual(urls, [])
        self.assertEqual(t.stream_reads, {'polymarket_us_stream': 1})
