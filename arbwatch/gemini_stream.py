"""Gemini prediction-market prices over its websocket (read only).

Book tickers are public data, so we connect without a key first. If Gemini refuses that
handshake we try again signed with the account-scoped key (starts `account-`, made with
"Uses a time based nonce"; Auditor role is enough), and keep switching on each refusal.
We only subscribe to
`{instrumentSymbol}@bookTicker`, Gemini's best bid / best ask for one contract, and
never send an order method.

The REST events list gives every game and its two contracts; this stream keeps their
best prices current, which is what lets Gemini join in-play arbs (REST prices lag live
games, so without the stream Gemini stays pregame only).

Current means (fail closed otherwise):
- a book ticker for this contract arrived on this connection, and
- something arrived on the connection within ALIVE_SECONDS (our pings, Gemini's data).
  Messages come in order on one connection, so a later sign of life proves no newer
  ticker was missed. A reconnect or an error drops every price.
"""
import base64
from decimal import Decimal, InvalidOperation
import json
import threading
import time

from . import signing, wsclient

URL = 'wss://ws.gemini.com'
PING_SECONDS = 5
ALIVE_SECONDS = 12
MAX_SYMBOLS = 200
BATCH = 50  # Streams per SUBSCRIBE message.
BACKOFF = (1, 2, 5, 10, 30, 60)


class Resync(Exception):
    """The local prices can no longer be trusted."""


def _price(value):
    """A real resting price strictly between 0 and 1, else None (empty side)."""
    try:
        p = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return p if p.is_finite() and 0 < p < 1 else None


class Tickers:
    """Ticker state for one connection. Pure: feed it messages, read prices out."""

    def __init__(self):
        self.quotes = {}  # symbol -> (best bid, best ask); None for an empty side
        self.alive_at = None
        self.errors = []

    def handle(self, msg, now):
        if not isinstance(msg, dict):
            raise Resync('message is not an object')
        self.alive_at = now
        if msg.get('error') is not None or (isinstance(msg.get('status'), int) and msg['status'] >= 400):
            err = msg.get('error') if isinstance(msg.get('error'), dict) else {}
            if msg.get('status') == 401 or err.get('code') == -1002:
                raise Resync('Gemini refused the key (needs an account- key with a time based nonce)')
            self.errors.append(str(err.get('msg') or msg.get('status'))[:80])
            return
        sym = msg.get('s')
        if isinstance(sym, str) and 'e' not in msg and ('b' in msg or 'a' in msg):
            self.quotes[sym] = (_price(msg.get('b')), _price(msg.get('a')))


def auth_headers(api_key, api_secret, clock=time.time):
    nonce = str(int(clock()))  # Time-based nonce keys take Unix seconds.
    payload = base64.b64encode(nonce.encode()).decode()
    return {'X-GEMINI-APIKEY': api_key, 'X-GEMINI-NONCE': nonce, 'X-GEMINI-PAYLOAD': payload,
            'X-GEMINI-SIGNATURE': signing.hmac_sha384_hex(api_secret, payload.encode())}


class GeminiStream:
    """Background thread keeping Gemini best prices live for the contracts we watch."""

    def __init__(self, api_key, api_secret, stop, connect=wsclient.connect, clock=time.time, url=URL):
        self.api_key, self.api_secret, self.stop = api_key, api_secret, stop
        self.connect, self.clock, self.url = connect, clock, url
        self.lock = threading.Lock()
        self.state = Tickers()
        self.wanted, self.sent = set(), set()
        self.next_id = 1
        self.ws = None
        self.thread = None
        self.signed = False  # Public first; a refused handshake flips this.
        self.status = {'state': 'starting', 'reconnects': 0, 'error': None, 'markets': 0, 'auth': 'public'}

    def __repr__(self):
        return 'GeminiStream(key=<hidden>)'

    def start(self):
        self.thread = threading.Thread(target=self.run, name='gemini-stream', daemon=True)
        self.thread.start()

    def watch(self, symbols):
        syms = [s for s in dict.fromkeys(symbols) if isinstance(s, str) and s.startswith('GEMI-')]
        with self.lock:
            self.wanted = set(syms[:MAX_SYMBOLS])

    def live(self, now=None):
        now = self.clock() if now is None else now
        with self.lock:
            alive = self.state.alive_at
        return alive is not None and 0 <= now - alive <= ALIVE_SECONDS and self.status['state'] == 'live'

    def quote(self, symbol, now=None):
        """(best bid, best ask) for this contract if provably current, else None."""
        now = self.clock() if now is None else now
        with self.lock:
            alive = self.state.alive_at
            q = self.state.quotes.get(symbol)
        if q is None or alive is None or not 0 <= now - alive <= ALIVE_SECONDS:
            return None
        return q

    def run(self):
        failures = 0
        while not self.stop.is_set():
            try:
                self._session()
                failures = 0
            except (wsclient.WebSocketError, Resync, OSError, ValueError, TypeError) as exc:
                failures += 1
                if 'handshake refused' in str(exc) or 'refused the key' in str(exc):
                    self.signed = not self.signed and bool(self.api_key)
                self._drop(str(exc) if isinstance(exc, (Resync, wsclient.WebSocketError)) else type(exc).__name__)
            # At least a second apart: each connection needs a larger nonce than the last.
            self.stop.wait(BACKOFF[min(failures, len(BACKOFF) - 1)] if failures else 1.1)

    def _drop(self, error):
        with self.lock:
            self.state = Tickers()
            self.sent = set()
            self.status.update(state='reconnecting', error=error, markets=0)
            self.status['reconnects'] += 1
        if self.ws is not None:
            self.ws.close()
            self.ws = None

    def _subscribe(self, ws, symbols):
        for i in range(0, len(symbols), BATCH):
            chunk = symbols[i:i + BATCH]
            ws.send_text(json.dumps({'id': str(self.next_id), 'method': 'SUBSCRIBE',
                                     'params': [f'{s}@bookTicker' for s in chunk]}))
            self.next_id += 1
        with self.lock:
            self.sent |= set(symbols)

    def _session(self):
        with self.lock:
            wanted = set(self.wanted)
        if not wanted:
            self.stop.wait(2)
            return
        headers = auth_headers(self.api_key, self.api_secret, self.clock) if self.signed else {}
        self.status['auth'] = 'signed' if self.signed else 'public'
        self.ws = ws = self.connect(self.url, headers)
        ws.settimeout(PING_SECONDS)
        with self.lock:
            self.state.alive_at = self.clock()  # Connected; no price counts until its ticker arrives.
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
                    if self.state.errors:
                        self.status['error'] = self.state.errors[-1]
                        self.state.errors = []
                self.status['markets'] = len(self.state.quotes)
        ws.close()
