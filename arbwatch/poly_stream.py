"""Polymarket US live order books over its Markets WebSocket (read only, needs your
Polymarket US key from [keys]).

Polymarket US sends the whole top of book (`marketData`, the same shape as the REST
/book reply) every time a subscribed market changes, plus heartbeats. LiveTracker reads
from here first and falls back to REST when the stream can't prove a book is current.

Current means (fail closed otherwise):
- a full book for this market arrived on this connection, and
- something arrived on the connection within ALIVE_SECONDS (heartbeats, our pings).
  Messages come in order on one connection, so a later sign of life proves no newer
  book was missed. A reconnect or an error drops every book.
"""
import base64
from email.utils import formatdate
import json
import re
import threading
import time

from . import signing, wsclient
from .marketdata import Response

URL = 'wss://api.polymarket.us/v1/ws/markets'
PATH = '/v1/ws/markets'
PING_SECONDS = 5
ALIVE_SECONDS = 12
MAX_MARKETS = 100  # Polymarket US: at most 100 markets per subscription.
BACKOFF = (1, 2, 5, 10, 30, 60)


class Resync(Exception):
    """The local books can no longer be trusted."""


def _camel(key):
    return re.sub(r'_([a-z])', lambda m: m.group(1).upper(), key)


def book_of(msg):
    """The marketData object of a message (camelCase or snake_case), or None."""
    data = msg.get('marketData', msg.get('market_data'))
    if data is None:
        return None
    if not isinstance(data, dict):
        raise Resync('bad marketData')
    data = {_camel(k): v for k, v in data.items()}
    if not isinstance(data.get('marketSlug'), str) or not data['marketSlug']:
        raise Resync('marketData without market')
    return data


class Books:
    """Book state for one connection. Pure: feed it messages, read books out."""

    def __init__(self):
        self.books = {}  # slug -> marketData
        self.alive_at = None

    def handle(self, msg, now):
        if not isinstance(msg, dict):
            raise Resync('message is not an object')
        self.alive_at = now
        if msg.get('error'):
            raise Resync('Polymarket US stream error')
        data = book_of(msg)
        if data is not None:
            self.books[data['marketSlug']] = data


def seed(secret_key):
    raw = base64.b64decode(secret_key, validate=True)[:32]
    if len(raw) != 32:
        raise ValueError('polymarket_secret_key is too short')
    return raw


def auth_headers(key_id, key_seed, clock=time.time):
    ts = str(int(clock() * 1000))
    sig = base64.b64encode(signing.ed25519_sign(key_seed, f'{ts}GET{PATH}'.encode())).decode()
    return {'X-PM-Access-Key': key_id, 'X-PM-Timestamp': ts, 'X-PM-Signature': sig}


class PolyStream:
    """Background thread keeping Polymarket US books live for the markets LiveTracker watches."""

    def __init__(self, key_id, key_seed, stop, connect=wsclient.connect, clock=time.time, url=URL):
        self.key_id, self.seed, self.stop = key_id, key_seed, stop
        self.connect, self.clock, self.url = connect, clock, url
        self.lock = threading.Lock()
        self.state = Books()
        self.wanted, self.sent = set(), set()
        self.ws = None
        self.thread = None
        self.next_id = 1
        self.status = {'state': 'starting', 'reconnects': 0, 'error': None, 'markets': 0}

    def __repr__(self):
        return 'PolyStream(key=<hidden>)'

    def start(self):
        self.thread = threading.Thread(target=self.run, name='polymarket-stream', daemon=True)
        self.thread.start()

    def watch(self, slugs):
        with self.lock:
            self.wanted = set(list(dict.fromkeys(slugs))[:MAX_MARKETS])

    def response(self, slug, now=None):
        """A REST-shaped Response for this market's live book, or None (use REST)."""
        now = self.clock() if now is None else now
        with self.lock:
            alive = self.state.alive_at
            book = self.state.books.get(slug)
            if book is None or alive is None or not 0 <= now - alive <= ALIVE_SECONDS:
                return None
            body = json.dumps({'marketData': book})
        return Response(f'{self.url}#marketData:{slug}', alive, alive, body,
                        {'date': formatdate(alive, usegmt=True), 'age': '0'}, 0.0)

    def run(self):
        failures = 0
        while not self.stop.is_set():
            try:
                self._session()
                failures = 0
            except (wsclient.WebSocketError, Resync, OSError, ValueError, TypeError) as exc:
                failures += 1
                self._drop(str(exc) if isinstance(exc, (Resync, wsclient.WebSocketError)) else type(exc).__name__)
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

    def _subscribe(self, ws, slugs):
        ws.send_text(json.dumps({'subscribe': {
            'requestId': f'arbwatch-{self.next_id}', 'subscriptionType': 'SUBSCRIPTION_TYPE_MARKET_DATA',
            'marketSlugs': slugs}}))
        self.next_id += 1
        with self.lock:
            self.sent |= set(slugs)

    def _session(self):
        with self.lock:
            wanted = set(self.wanted)
        if not wanted:
            self.stop.wait(2)
            return
        self.ws = ws = self.connect(self.url, auth_headers(self.key_id, self.seed, self.clock))
        ws.settimeout(PING_SECONDS)
        with self.lock:
            self.state.alive_at = self.clock()  # Connected; no book counts until one arrives.
        self._subscribe(ws, sorted(wanted))
        with self.lock:
            self.status.update(state='live', error=None)
        last_ping = time.monotonic()
        while not self.stop.is_set():
            with self.lock:
                new = sorted(self.wanted - self.sent)
            if new:
                self._subscribe(ws, new)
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
