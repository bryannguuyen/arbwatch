"""Kalshi live order books over Kalshi's WebSocket (read only, needs your Kalshi key).

The REST feed asks Kalshi for each book every few seconds. This keeps a live copy of the
books instead: Kalshi sends a full snapshot per market, then every change as it happens.
LiveTracker reads from here first and falls back to REST whenever the stream is not
provably current.

When a book counts as current (fail closed otherwise):
- Its snapshot arrived on this connection and every later message on the subscription
  arrived in order (no `seq` gap). A gap, an error, or a reconnect drops every book.
- Something came back on the connection within ALIVE_SECONDS. We ping every
  PING_SECONDS; TCP delivers in order, so a pong proves every earlier change arrived.
  The book's time is that last sign of life, never the time it was read.
"""
from decimal import Decimal, InvalidOperation
from email.utils import formatdate
import base64
import json
import threading
import time

from . import signing, wsclient
from .marketdata import Response

URL = 'wss://external-api-ws.kalshi.com/trade-api/ws/v2'
PATH = '/trade-api/ws/v2'
PING_SECONDS = 5
ALIVE_SECONDS = 12
MAX_TICKERS = 200
BACKOFF = (1, 2, 5, 10, 30, 60)


class Resync(Exception):
    """The local books can no longer be trusted (gap, error, bad message)."""


def _num(value):
    try:
        out = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise Resync('bad number') from None
    if not out.is_finite():
        raise Resync('bad number')
    return out


class Books:
    """Book state for one connection. Pure: feed it messages, read books out."""

    def __init__(self):
        self.books = {}  # ticker -> {'yes': {price: qty}, 'no': {price: qty}, 'at': float}
        self.seq = {}  # sid -> last seq
        self.sid = None  # From Kalshi's `subscribed` reply.
        self.alive_at = None

    def handle(self, msg, now):
        if not isinstance(msg, dict):
            raise Resync('message is not an object')
        self.alive_at = now
        kind = msg.get('type')
        if kind == 'error':
            raise Resync('Kalshi stream error ' + str((msg.get('msg') or {}).get('code')))
        if kind == 'subscribed' and type((msg.get('msg') or {}).get('sid')) is int:
            self.sid = msg['msg']['sid']
        if kind not in ('orderbook_snapshot', 'orderbook_delta'):
            return  # subscribed / ok / unsubscribed carry no book data.
        sid, seq, body = msg.get('sid'), msg.get('seq'), msg.get('msg')
        if type(sid) is not int or type(seq) is not int or not isinstance(body, dict):
            raise Resync('message without sid/seq')
        last = self.seq.get(sid)
        if last is not None and seq != last + 1:
            raise Resync('sequence gap')
        self.seq[sid] = seq
        ticker = body.get('market_ticker')
        if not isinstance(ticker, str) or not ticker:
            raise Resync('message without market')
        if kind == 'orderbook_snapshot':
            self.books[ticker] = {side: self._levels(body.get(side + '_dollars_fp', []))
                                  for side in ('yes', 'no')}
            return
        book = self.books.get(ticker)
        if book is None:
            raise Resync('delta before snapshot')
        side = body.get('side')
        if side not in ('yes', 'no'):
            raise Resync('bad side')
        price, delta = _num(body.get('price_dollars')), _num(body.get('delta_fp'))
        qty = book[side].get(price, Decimal(0)) + delta
        if qty < 0:
            raise Resync('negative size')
        if qty == 0:
            book[side].pop(price, None)
        else:
            book[side][price] = qty

    @staticmethod
    def _levels(rows):
        if not isinstance(rows, list):
            raise Resync('bad snapshot')
        out = {}
        for row in rows:
            if not isinstance(row, list) or len(row) != 2:
                raise Resync('bad snapshot level')
            price, qty = _num(row[0]), _num(row[1])
            if price in out:
                raise Resync('duplicate level')
            if qty > 0:
                out[price] = qty
        return out

    def rest_body(self, ticker):
        """The book in the shape of Kalshi's REST /orderbook reply (bids on each side)."""
        book = self.books[ticker]
        return {'orderbook_fp': {
            side + '_dollars': [[f'{p:.4f}', f'{q:.2f}'] for p, q in sorted(book[side].items())]
            for side in ('yes', 'no')}}


def auth_headers(key_id, key, clock=time.time):
    ts = str(int(clock() * 1000))
    sig = base64.b64encode(signing.sign(key, f'{ts}GET{PATH}'.encode())).decode()
    return {'KALSHI-ACCESS-KEY': key_id, 'KALSHI-ACCESS-SIGNATURE': sig, 'KALSHI-ACCESS-TIMESTAMP': ts}


class KalshiStream:
    """Background thread keeping Kalshi books live for the tickers LiveTracker watches."""

    def __init__(self, key_id, key, stop, connect=wsclient.connect, clock=time.time, url=URL):
        self.key_id, self.key, self.stop = key_id, key, stop
        self.connect, self.clock, self.url = connect, clock, url
        self.lock = threading.Lock()
        self.state = Books()
        self.wanted, self.sent = set(), set()
        self.ws = None
        self.thread = None
        self.status = {'state': 'starting', 'reconnects': 0, 'error': None, 'markets': 0}

    def __repr__(self):
        return 'KalshiStream(key=<hidden>)'

    def start(self):
        self.thread = threading.Thread(target=self.run, name='kalshi-stream', daemon=True)
        self.thread.start()

    def watch(self, tickers):
        with self.lock:
            self.wanted = set(list(dict.fromkeys(tickers))[:MAX_TICKERS])

    def response(self, ticker, now=None):
        """A REST-shaped Response for this ticker's live book, or None (use REST)."""
        now = self.clock() if now is None else now
        with self.lock:
            alive = self.state.alive_at
            if (ticker not in self.state.books or alive is None
                    or not 0 <= now - alive <= ALIVE_SECONDS):
                return None
            body = json.dumps(self.state.rest_body(ticker))
        return Response(f'{self.url}#orderbook_delta:{ticker}', alive, alive, body,
                        {'date': formatdate(alive, usegmt=True), 'age': '0'}, 0.0)

    def run(self):
        failures = 0
        while not self.stop.is_set():
            try:
                self._session()
                failures = 0
            except (wsclient.WebSocketError, Resync, OSError, ValueError, TypeError) as exc:
                failures += 1
                self._drop(type(exc).__name__ if not isinstance(exc, (Resync, wsclient.WebSocketError))
                           else str(exc))
            self.stop.wait(BACKOFF[min(failures, len(BACKOFF) - 1)] if failures else 1)

    def _drop(self, error):
        with self.lock:
            self.state = Books()
            self.sent = set()
            self.status.update(state='reconnecting', error=error, markets=0)
            self.status['reconnects'] += 1
        if self.ws is not None:
            self.ws.close()
            self.ws = None

    def _session(self):
        with self.lock:
            wanted = set(self.wanted)
        if not wanted:
            self.stop.wait(2)
            return
        self.ws = ws = self.connect(self.url, auth_headers(self.key_id, self.key, self.clock))
        ws.settimeout(PING_SECONDS)
        with self.lock:
            self.state.alive_at = self.clock()  # Connected; no book counts until one arrives.
        self._subscribe(ws, sorted(wanted), first=True)
        with self.lock:
            self.status.update(state='live', error=None)
        next_id, last_ping = 2, time.monotonic()
        while not self.stop.is_set():
            with self.lock:
                new = sorted(self.wanted - self.sent)
            if new:
                self._add(ws, new, next_id)
                next_id += 1
            if time.monotonic() - last_ping >= PING_SECONDS:
                ws.ping()
                last_ping = time.monotonic()
            try:
                kind, text = ws.recv()
            except TimeoutError:
                with self.lock:
                    alive = self.state.alive_at
                if alive is None or self.clock() - alive > ALIVE_SECONDS:
                    raise Resync('stream went quiet')
                continue
            now = self.clock()
            with self.lock:
                if kind == 'pong':
                    self.state.alive_at = now
                else:
                    self.state.handle(json.loads(text, parse_float=str), now)
                self.status['markets'] = len(self.state.books)
        ws.close()

    def _subscribe(self, ws, tickers, first):
        ws.send_text(json.dumps({'id': 1, 'cmd': 'subscribe', 'params': {
            'channels': ['orderbook_delta'], 'market_tickers': tickers}}))
        with self.lock:
            self.sent = set(tickers)

    def _add(self, ws, tickers, cmd_id):
        sid = self.state.sid
        if sid is None:
            return  # No subscription id yet: add on the next loop.
        ws.send_text(json.dumps({'id': cmd_id, 'cmd': 'update_subscription', 'params': {
            'sids': [sid], 'market_tickers': tickers, 'action': 'add_markets'}}))
        with self.lock:
            self.sent |= set(tickers)
