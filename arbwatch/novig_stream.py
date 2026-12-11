"""Novig live order books over its websocket (read only).

Needs the read-only `trading::read` key that `python -m arbwatch keys --novig-stream-key`
makes (data/keys/novig-stream.pem + .json). That key can't place orders, and this module
only ever sends `subscribe` and `snapshot`.

We subscribe each watched market on the `book` channel. Novig sends a snapshot of every
resting order, then deltas (add / update / remove), numbered per market with `seq`.
LiveTracker reads a book from here in the same shape as the REST /book reply and falls
back to REST when the stream can't prove the book is current.

Current means (fail closed otherwise):
- a snapshot for this market arrived on this connection and every delta since then
  arrived in order (a skipped `seq` drops the market until a fresh snapshot),
- the market's lifecycle status is OPEN, and
- something arrived on the connection within ALIVE_SECONDS (our pings, Novig's data).
GOLIVE, CLOSE and GRADE void every resting order with no `remove`, so they also drop the
market until a fresh snapshot. A reconnect or an error drops every book.
"""
from email.utils import formatdate
import json
import re
import threading
import time

from . import wsclient
from .accounts import novig_headers
from .marketdata import Response

URL = 'wss://api.novig.com/v3/ws'
PATH = '/v3/ws'
PING_SECONDS = 5
ALIVE_SECONDS = 12
MAX_MARKETS = 25  # A book subscribe costs 32 + 16 per market; the base stream throttle holds 512.
VOIDS = {'GOLIVE', 'CLOSE', 'GRADE'}  # Void every resting order without a remove.
BACKOFF = (1, 2, 5, 10, 30, 60)
UUID = re.compile(r'^[0-9a-fA-F-]{36}$')


class Resync(Exception):
    """The local books can no longer be trusted."""


def _seq(body):
    seq = body.get('seq') if isinstance(body, dict) else None
    if type(seq) is not int or seq < 0:
        raise Resync('missing seq')
    return seq


class Books:
    """Book state for one connection. Pure: feed it messages, read books out."""

    def __init__(self):
        self.markets = {}  # market id -> {'book': seq, 'life': seq, 'status', 'orders': {orderId: [outcome, price, qty]}}
        self.alive_at = None
        self.need_snapshot = set()  # Dropped markets to ask a fresh snapshot for.
        self.errors = []

    def handle(self, msg, now):
        if not isinstance(msg, dict):
            raise Resync('message is not an object')
        self.alive_at = now
        if msg.get('error') is not None:
            self.errors.append((msg.get('nonce'), msg.get('error')))
            return
        gone = (msg.get('unsubscribed') or {}).get('markets') or {}
        for market_id in gone:
            self.markets.pop(market_id, None)
        for market_id, body in (msg.get('snapshot') or {}).items():
            self._snapshot(market_id, body)
        for market_id, body in (msg.get('delta') or {}).items():
            self._delta(market_id, body)

    def _snapshot(self, market_id, body):
        book, life = (body or {}).get('book'), (body or {}).get('lifecycle')
        if not isinstance(book, dict) or not isinstance(book.get('orders'), dict) or not isinstance(life, dict):
            raise Resync('snapshot without book')
        orders = {}
        for outcome, rows in book['orders'].items():
            for row in rows if isinstance(rows, list) else ():
                _check(row)
                orders[row['orderId']] = [outcome, row['price'], row['qty']]
        self.markets[market_id] = {'book': _seq(book), 'life': _seq(life),
                                   'status': life.get('status'), 'orders': orders}
        self.need_snapshot.discard(market_id)

    def _delta(self, market_id, body):
        m = self.markets.get(market_id)
        if m is None or not isinstance(body, dict):
            return  # Not ours, or waiting for a fresh snapshot.
        life, book = body.get('lifecycle'), body.get('book')
        if life is not None:
            if _seq(life) != m['life'] + 1:
                return self._drop(market_id)
            m['life'] = life['seq']
            for d in life.get('deltas') or []:
                if not isinstance(d, dict):
                    raise Resync('bad lifecycle delta')
                m['status'] = d.get('status', m['status'])
                if d.get('kind') in VOIDS:
                    return self._drop(market_id)  # Orders voided: start again from a snapshot.
        if book is not None:
            if _seq(book) != m['book'] + 1:
                return self._drop(market_id)
            m['book'] = book['seq']
            for d in book.get('deltas') or []:
                _apply(m['orders'], d)

    def _drop(self, market_id):
        self.markets.pop(market_id, None)
        self.need_snapshot.add(market_id)

    def rest_body(self, market_id):
        """The REST /book shape: {'marketId', 'orders': {outcomeId: [orders, best first]}}, or None."""
        m = self.markets.get(market_id)
        if m is None or m['status'] != 'OPEN':
            return None
        by_outcome = {}
        for order_id, (outcome, price, qty) in m['orders'].items():
            by_outcome.setdefault(outcome, []).append({'orderId': order_id, 'price': price, 'qty': qty})
        for rows in by_outcome.values():
            rows.sort(key=lambda r: -float(r['price']))
        return {'marketId': market_id, 'orders': by_outcome}


def _check(row):
    if (not isinstance(row, dict) or not isinstance(row.get('orderId'), str)
            or not isinstance(row.get('price'), str) or type(row.get('qty')) is not int or row['qty'] <= 0):
        raise Resync('malformed resting order')


def _apply(orders, d):
    if not isinstance(d, dict):
        raise Resync('bad book delta')
    kind = d.get('kind')
    if kind == 'add':
        _check(d)
        if not isinstance(d.get('outcomeId'), str):
            raise Resync('add without outcome')
        orders[d['orderId']] = [d['outcomeId'], d['price'], d['qty']]
    elif kind == 'update':
        left = d.get('remaining')
        if type(left) is not int or left < 0:
            raise Resync('bad update')
        if d.get('orderId') in orders:  # Orders past the snapshot depth aren't held: ignore them.
            if left == 0:
                del orders[d['orderId']]
            else:
                orders[d['orderId']][2] = left
    elif kind == 'remove':
        orders.pop(d.get('orderId'), None)
    else:
        raise Resync(f'unknown book delta {kind!r}')


def auth_headers(key, key_id, clock=time.time):
    return novig_headers(key, key_id, 'GET', PATH, b'', str(int(clock() * 1000)))


class NovigStream:
    """Background thread keeping Novig books live for the markets LiveTracker watches."""

    def __init__(self, key, key_id, stop, connect=wsclient.connect, clock=time.time, url=URL):
        self.key, self.key_id, self.stop = key, key_id, stop
        self.connect, self.clock, self.url = connect, clock, url
        self.lock = threading.Lock()
        self.state = Books()
        self.wanted, self.sent, self.refused = set(), set(), set()
        self.pending = {}  # nonce -> market ids it asked for
        self.nonce = 0
        self.ws = None
        self.thread = None
        self.status = {'state': 'starting', 'reconnects': 0, 'error': None, 'markets': 0}

    def __repr__(self):
        return 'NovigStream(key=<hidden>)'

    def start(self):
        self.thread = threading.Thread(target=self.run, name='novig-stream', daemon=True)
        self.thread.start()

    def watch(self, market_ids):
        ids = [m for m in dict.fromkeys(market_ids) if isinstance(m, str) and UUID.match(m)]
        with self.lock:
            self.wanted = set(ids[:MAX_MARKETS])

    def response(self, market_id, now=None):
        """A REST-shaped Response for this market's live book, or None (use REST)."""
        now = self.clock() if now is None else now
        with self.lock:
            alive = self.state.alive_at
            body = self.state.rest_body(market_id)
            if body is None or alive is None or not 0 <= now - alive <= ALIVE_SECONDS:
                return None
            text = json.dumps(body)
        return Response(f'{self.url}#book:{market_id}', alive, alive, text,
                        {'date': formatdate(alive, usegmt=True), 'age': '0'}, 0.0)

    def run(self):
        failures = 0
        while not self.stop.is_set():
            try:
                self._session()
                failures = 0
            except (wsclient.WebSocketError, Resync, OSError, ValueError, TypeError, AttributeError) as exc:
                failures += 1
                self._drop(str(exc) if isinstance(exc, (Resync, wsclient.WebSocketError)) else type(exc).__name__)
            self.stop.wait(BACKOFF[min(failures, len(BACKOFF) - 1)] if failures else 1)

    def _drop(self, error):
        with self.lock:
            self.state = Books()
            self.sent, self.pending, self.nonce = set(), {}, 0
            self.status.update(state='reconnecting', error=error, markets=0)
            self.status['reconnects'] += 1
        if self.ws is not None:
            self.ws.close()
            self.ws = None

    def _send(self, ws, verb, ids):
        self.nonce += 1
        ws.send_text(json.dumps({'nonce': self.nonce, verb: {'markets': {m: 'book' for m in ids}}}))
        self.pending[self.nonce] = set(ids)

    def _errors(self):
        """Novig refused a request: don't ask for those markets again on this run."""
        for nonce, error in self.state.errors:
            self.refused |= self.pending.pop(nonce, set())
            code = error.get('code') if isinstance(error, dict) else error
            self.status['error'] = str(code)[:80]
            if str(code) in ('SCOPE_INSUFFICIENT', 'UNAUTHORIZED') or str(code).startswith('GEOLOCATION'):
                raise Resync(f'Novig refused the stream: {code}')
        self.state.errors = []

    def _session(self):
        with self.lock:
            wanted = self.wanted - self.refused
        if not wanted:
            self.stop.wait(2)
            return
        self.ws = ws = self.connect(self.url, auth_headers(self.key, self.key_id, self.clock))
        ws.settimeout(PING_SECONDS)
        with self.lock:
            self.state.alive_at = self.clock()  # Connected; no book counts until its snapshot arrives.
            self.status.update(state='live', error=None)
        last_ping = time.monotonic()
        while not self.stop.is_set():
            with self.lock:
                new = sorted(self.wanted - self.sent - self.refused)
                again = sorted(self.state.need_snapshot & self.wanted)
                self.state.need_snapshot -= set(again)
                self.sent |= set(new)
            if new:
                self._send(ws, 'subscribe', new)
            if again:
                self._send(ws, 'snapshot', again)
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
                    self._errors()
                self.status['markets'] = len(self.state.markets)
        ws.close()
