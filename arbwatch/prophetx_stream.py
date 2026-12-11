"""ProphetX live prices over ProphetX's WebSocket ("Talaria", Pusher wire protocol). Read only.

Without this, `run` re-reads ProphetX's REST markets every 20 seconds. With [oddsapi]
prophetx_stream = true it subscribes to each game's channel and ProphetX pushes every
price change (`v2.market_selections`) the moment it happens. The game list and a full
market snapshot still come from REST every REST_EVERY seconds; between those, pushed
changes are laid over that snapshot.

When the pushed prices count as current (fail closed otherwise):
- The game's channel was confirmed subscribed BEFORE the REST snapshot was taken, on the
  same connection, and the connection has stayed alive since (a reconnect starts over).
- Something arrived within ALIVE_SECONDS (ProphetX health checks come every 5 s, and we
  ping too).
- Every pushed change after the snapshot is for a market we can place exactly: a
  full-game moneyline by its market id. A change to anything else (a spread or total
  strike) drops that game until the next REST snapshot.

Setup needs only the ProphetX keys already in [oddsapi]; nothing here can place an order.
"""
import base64
import json
import threading
import time

from . import wsclient

HOSTS = {'ws.prophetx.co', 'ws.sandbox.prophetx.dev'}  # From ProphetX's docs; nothing else.
PING_SECONDS = 5
ALIVE_SECONDS = 15
REST_EVERY = 30
MAX_EVENTS = 60
BACKOFF = (2, 5, 10, 30, 60)


class Resync(Exception):
    """The stream can't be trusted any more; drop everything and reconnect."""


def decode(data):
    """A market_selections push: Pusher double-encodes `data`; its payload is base64 JSON."""
    outer = json.loads(data) if isinstance(data, str) else data
    if not isinstance(outer, dict) or not isinstance(outer.get('payload'), str):
        raise Resync('bad market_selections message')
    try:
        body = json.loads(base64.b64decode(outer['payload'], validate=True).decode('utf-8'),
                          parse_float=str)
    except (ValueError, UnicodeDecodeError):
        raise Resync('bad market_selections payload') from None
    if not isinstance(body, dict) or not isinstance(body.get('market_id'), int):
        raise Resync('market_selections without market id')
    return outer.get('op'), body


class Channels:
    """Stream state for one connection. Pure: feed it messages, read prices out."""

    def __init__(self):
        self.socket_id = None
        self.scope = {}  # channel name -> event id
        self.subscribed_at = {}  # event id -> when ProphetX confirmed its channel
        self.updates = {}  # event id -> {market id: (info or None if deleted, received at)}
        self.alive_at = None

    def handle(self, msg, now):
        """Returns a message to send back (a pong), or None."""
        if not isinstance(msg, dict):
            raise Resync('message is not an object')
        self.alive_at = now
        event, channel = msg.get('event'), msg.get('channel')
        if event == 'pusher:connection_established':
            data = json.loads(msg.get('data') or '{}')
            if not isinstance(data, dict) or not isinstance(data.get('socket_id'), str):
                raise Resync('no socket id')
            self.socket_id = data['socket_id']
        elif event == 'pusher:ping':
            return {'event': 'pusher:pong', 'data': {}}
        elif event == 'pusher:error':
            raise Resync('ProphetX stream error')
        elif event == 'pusher_internal:subscription_succeeded' and channel in self.scope:
            self.subscribed_at[self.scope[channel]] = now
        elif event == 'v2.market_selections' and channel in self.scope:
            event_id = self.scope[channel]
            op, body = decode(msg.get('data'))
            if body.get('sport_event_id') not in (None, event_id):
                raise Resync('push for another game')
            info = body.get('info') if op != 'd' else None
            if info is not None and not isinstance(info, dict):
                raise Resync('bad market info')
            self.updates.setdefault(event_id, {})[body['market_id']] = (info, now)
        return None

    def since(self, event_id, rest_at, now):
        """{market id: info or None} pushed after a REST snapshot taken at rest_at, or None
        when this game's stream can't prove the snapshot plus pushes is current."""
        at = self.subscribed_at.get(event_id)
        if at is None or at > rest_at or self.alive_at is None or not 0 <= now - self.alive_at <= ALIVE_SECONDS:
            return None
        return {m: info for m, (info, t) in self.updates.get(event_id, {}).items() if t >= rest_at}


def overlay(markets, pushed):
    """REST markets with pushed moneyline prices laid over them, or None to drop the game.
    Only a full-game moneyline matched by its market id is replaced; any other pushed
    change means the snapshot is out of date in a way we can't fix, so the game is left out."""
    if not pushed:
        return markets
    out, used = [], set()
    for m in markets:
        mid = m.get('id') if isinstance(m, dict) else None
        if mid in pushed:
            if m.get('type') != 'moneyline' or m.get('sub_type') != 'moneyline' or m.get('market_strikes'):
                return None
            info = pushed[mid]
            m = {**m, 'selections': (info or {}).get('selections') or []}
            if info is None:
                m['status'] = 'deleted'
            used.add(mid)
        out.append(m)
    return out if used == set(pushed) else None


class ProphetXStream:
    """Background thread: one Talaria connection carrying a channel per watched game."""

    def __init__(self, session, stop, connect=wsclient.connect, clock=time.time):
        self.session, self.stop, self.connect, self.clock = session, stop, connect, clock
        self.lock = threading.Lock()
        self.state = Channels()
        self.wanted, self.registered = set(), set()
        self.health_channel = None  # Our private channel: ProphetX health checks every 5 s.
        self.ws = None
        self.thread = None
        self.status = {'state': 'starting', 'reconnects': 0, 'error': None, 'games': 0}

    def __repr__(self):
        return 'ProphetXStream(keys=<hidden>)'

    def start(self):
        self.thread = threading.Thread(target=self.run, name='prophetx-stream', daemon=True)
        self.thread.start()

    def watch(self, event_ids):
        with self.lock:
            self.wanted = {int(e) for e in list(dict.fromkeys(event_ids))[:MAX_EVENTS]}

    def since(self, event_id, rest_at, now=None):
        with self.lock:
            return self.state.since(event_id, rest_at, self.clock() if now is None else now)

    def live(self, now=None):
        now = self.clock() if now is None else now
        with self.lock:
            a = self.state.alive_at
            return bool(self.state.subscribed_at) and a is not None and 0 <= now - a <= ALIVE_SECONDS

    def run(self):
        from .prophetx import ProphetXError
        failures = 0
        while not self.stop.is_set():
            try:
                self._session()
                failures = 0
            except (wsclient.WebSocketError, Resync, ProphetXError, OSError, ValueError, TypeError,
                    KeyError) as exc:
                failures += 1
                self._drop(str(exc) if isinstance(exc, (Resync, wsclient.WebSocketError, ProphetXError))
                           else type(exc).__name__)
            self.stop.wait(BACKOFF[min(failures, len(BACKOFF) - 1)] if failures else 1)

    def _drop(self, error):
        with self.lock:
            self.state = Channels()
            self.registered, self.health_channel = set(), None
            self.status.update(state='reconnecting', error=error, games=0)
            self.status['reconnects'] += 1
        if self.ws is not None:
            self.ws.close()
            self.ws = None

    def _url(self):
        cfg = self.session.get('/websocket/connection-config')
        cfg = cfg.get('data', cfg) if isinstance(cfg, dict) else {}
        host, key = cfg.get('ws_host'), cfg.get('key')
        if host not in HOSTS or not isinstance(key, str) or not key.replace('-', '').isalnum():
            raise Resync('unexpected ProphetX stream host')
        return f'wss://{host}/app/{key}?protocol=7&client=arbwatch&version=1.0&flash=false'

    def _session(self):
        with self.lock:
            wanted = set(self.wanted)
        if not wanted:
            self.stop.wait(2)
            return
        self.ws = ws = self.connect(self._url(), {})
        ws.settimeout(PING_SECONDS)
        while self.state.socket_id is None:
            self._read(ws)
        self._register(ws, wanted, signin=True)
        last_ping = time.monotonic()
        while not self.stop.is_set():
            with self.lock:
                wanted = set(self.wanted)
            if wanted - self.registered:
                self._register(ws, wanted | self.registered, signin=False)
            if time.monotonic() - last_ping >= PING_SECONDS:
                ws.ping()
                last_ping = time.monotonic()
            self._read(ws)
        ws.close()

    def _read(self, ws):
        try:
            kind, text = ws.recv()
        except TimeoutError:
            with self.lock:
                alive = self.state.alive_at
            if alive is not None and self.clock() - alive > ALIVE_SECONDS:
                raise Resync('stream went quiet') from None
            return
        now = self.clock()
        with self.lock:
            if kind == 'pong':
                self.state.alive_at = now
                return
            msg = json.loads(text)
            reply = self.state.handle(msg, now)
            self.status['games'] = len(self.state.subscribed_at)
            if isinstance(msg, dict) and msg.get('event') == 'v2.market_selections':
                self.status['pushes'] = self.status.get('pushes', 0) + 1
        if reply:
            ws.send_text(json.dumps(reply))

    def _register(self, ws, event_ids, signin):
        """Ask ProphetX for the game channels (the full set every time, per its docs), then
        subscribe to each new one with its own auth."""
        body = {'socket_id': self.state.socket_id, 'service': 'pusher',
                'subscriptions': [{'type': 'event', 'ids': [str(e) for e in sorted(event_ids)]}]}
        reply = self.session.post('/v4/mm/websocket', body, {'X-CFTC-Terminology': 'true'})
        data = reply.get('data') if isinstance(reply, dict) else None
        if not isinstance(data, dict) or data.get('success') is False:
            raise Resync('ProphetX refused the stream subscription')
        if signin:
            auth = data.get('authenticated') or {}
            ws.send_text(json.dumps({'event': 'pusher:signin', 'data': {
                'auth': auth.get('auth'), 'user_data': auth.get('user_data')}}))
        for ch in data.get('authorized_channel') or []:
            name, scope = ch.get('channel_name'), ch.get('scope') or {}
            event_id = scope.get('event_id')
            health = isinstance(name, str) and name.startswith('private-service=')  # health_check
            if not isinstance(name, str) or (event_id is None and not health):
                continue
            with self.lock:
                if name in self.state.scope or name == self.health_channel:
                    continue  # Already subscribed on this connection.
                if health:
                    self.health_channel = name
                else:
                    self.state.scope[name] = int(event_id)
            ws.send_text(json.dumps({'event': 'pusher:subscribe',
                                     'data': {'auth': ch.get('auth'), 'channel': name}}))
        with self.lock:
            self.registered = set(event_ids)
            self.status['state'] = 'live'
