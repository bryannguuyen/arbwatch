"""ProphetX prices read straight from ProphetX's Trading API with your own key (read only).

The Odds API's ProphetX prices can lag. With prophetx_direct = true, each scan logs in with
your ProphetX access key + secret key (made in the app: menu > API Integration > Create
token), reads the full-game moneylines, spreads and totals for the leagues you scan, and
puts them in place of the Odds API's ProphetX prices on the matching games. No credits.

This module can only call the endpoints in ALLOWED: log in, refresh, list tournaments,
list games, read markets, read your cash balance, and set up the live price stream
(prophetx_stream.py). It has no way to place, change or cancel an order.

Fail closed: two-team games only; NBA, NHL and NCAAB only (NFL ties settle at a price
under ProphetX's Dec 2026 rule, unreviewed here); .5 spreads and totals only (whole lines
can tie); a game that doesn't match exactly one Odds API game is left out.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import gzip
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__
from .gemini import norm, parse_time, MATCH_WINDOW

PRODUCTION = 'https://cash.api.prophetx.co/partner'
SANDBOX = 'https://api.sandbox.prophetx.dev/partner'
ALLOWED = {('POST', '/auth/login'), ('POST', '/auth/refresh'), ('GET', '/mm/get_tournaments'),
           ('GET', '/mm/get_sport_events'), ('GET', '/v4/mm/get_multiple_markets'),
           ('GET', '/v4/mm/get_balance'),
           # Live price stream: where to connect, and which game channels to listen to.
           ('GET', '/websocket/connection-config'), ('POST', '/v4/mm/websocket')}
MAX_BYTES = 5_000_000
TOKEN_LIFE = 8 * 60  # Access tokens last 10 minutes; refresh a little early.
BATCH = 50  # get_multiple_markets takes up to 50 event ids.
# Self-serve keys start at 1 request/second per endpoint (HTTP 429 above that), so space
# every call a little over a second apart and wait once more on a 429.
SPACING = 1.1
RETRY_WAIT = 2.0
# Odds API sport key -> ProphetX tournament names (ids from ProphetX's docs as a fallback).
LEAGUES = {'basketball_nba': ({'nba'}, 132), 'icehockey_nhl': ({'nhl'}, 234),
           'basketball_ncaab': ({'ncaab', 'ncaa basketball', 'ncaa division i', 'ncaam',
                                 "ncaa men's basketball", 'college basketball'}, None)}


class ProphetXError(Exception):
    """Safe to print: never holds a key or token."""


_SESSIONS = {}  # (base, access_key) -> Session: one login per process, not per scan.
_LOCK = threading.Lock()


def session_for(access_key, secret_key, sandbox=False, opener=None, clock=time.time, sleep=time.sleep):
    base = SANDBOX if sandbox else PRODUCTION
    with _LOCK:
        s = _SESSIONS.get((base, access_key))
        if s is None or s.secret_key != secret_key:
            s = _SESSIONS[(base, access_key)] = Session(access_key, secret_key, base, opener, clock, sleep)
        return s


class Session:
    """Logs in once, then refreshes; ProphetX caps live sessions at 20 per key."""

    def __init__(self, access_key, secret_key, base=PRODUCTION, opener=None, clock=time.time, sleep=time.sleep):
        self.access_key, self.secret_key, self.base = access_key, secret_key, base
        self.opener = opener or urllib.request.build_opener(_NoRedirect)
        self.clock, self.sleep = clock, sleep
        self._last = None  # time.monotonic() of the last call
        self._token = self._refresh = None
        self._at = 0.0
        self._lock = threading.RLock()  # `run` and the stream thread share one session.

    def __repr__(self):
        return f'Session(base={self.base!r}, keys=<hidden>)'

    def get(self, path, params=None):
        return self._authed('GET', path, params=params)

    def post(self, path, body, headers=None):
        return self._authed('POST', path, body=body, headers=headers)

    def _authed(self, method, path, params=None, body=None, headers=None):
        with self._lock:
            return self._authed_locked(method, path, params, body, headers)

    def _authed_locked(self, method, path, params, body, headers):
        self._ensure_token()
        try:
            return self._send(method, path, params, body, self._token, headers)
        except ProphetXError as exc:
            if 'HTTP 401' not in str(exc):
                raise
            self._token = None  # Expired early: log in once more, then give up.
            self._ensure_token()
            return self._send(method, path, params, body, self._token, headers)

    def _ensure_token(self):
        now = self.clock()
        if self._token and now - self._at < TOKEN_LIFE:
            return
        data = None
        if self._refresh:
            try:
                data = self._send('POST', '/auth/refresh', body={'refresh_token': self._refresh})
            except ProphetXError:
                data = None  # Refresh token expired (3 days): log in again.
        if not data:
            data = self._send('POST', '/auth/login', body={'access_key': self.access_key,
                                                          'secret_key': self.secret_key})
            self._refresh = (data.get('data') or {}).get('refresh_token') or self._refresh
        token = (data.get('data') or {}).get('access_token')
        if not isinstance(token, str) or not token:
            raise ProphetXError('ProphetX login gave no access token')
        self._token, self._at = token, now

    def _send(self, method, path, params=None, body=None, token=None, extra=None):
        if (method, path) not in ALLOWED:
            raise ProphetXError('Only ProphetX read-only endpoints are allowed')
        try:
            return self._send_once(method, path, params, body, token, extra)
        except ProphetXError as exc:
            if 'HTTP 429' not in str(exc):
                raise
            self.sleep(RETRY_WAIT)  # Over the per-second limit: wait, try once more.
            return self._send_once(method, path, params, body, token, extra)

    def _pace(self):
        if self._last is not None:
            wait = SPACING - (time.monotonic() - self._last)
            if wait > 0:
                self.sleep(wait)
        self._last = time.monotonic()

    def _send_once(self, method, path, params, body, token, extra=None):
        self._pace()
        url = self.base + path
        if params:
            url += '?' + urllib.parse.urlencode(params)
        headers = {'Accept': 'application/json', 'Accept-Encoding': 'gzip',
                   'User-Agent': f'arbwatch/{__version__}'}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers['Content-Type'] = 'application/json'
        if token:
            headers['Authorization'] = f'Bearer {token}'
        headers.update(extra or {})
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=10) as resp:
                raw = resp.read(MAX_BYTES + 1)
                encoding = (getattr(resp, 'headers', {}) or {}).get('Content-Encoding', '')
        except urllib.error.HTTPError as exc:
            raise ProphetXError(f'ProphetX {path}: HTTP {exc.code}') from None
        except (urllib.error.URLError, OSError) as exc:
            raise ProphetXError(f'ProphetX {path}: {type(exc).__name__}') from None
        if len(raw) > MAX_BYTES:
            raise ProphetXError(f'ProphetX {path}: response too large')
        if encoding == 'gzip':
            raw = gzip.decompress(raw)
        try:
            value = json.loads(raw.decode('utf-8'), parse_float=str)
        except (UnicodeDecodeError, ValueError):
            raise ProphetXError(f'ProphetX {path}: not JSON') from None
        if not isinstance(value, dict):
            raise ProphetXError(f'ProphetX {path}: unexpected reply')
        return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # Never send a token to another host.



def decimal_odds(american):
    try:
        a = Decimal(str(american))
    except (InvalidOperation, ValueError):
        return None
    if not a.is_finite() or -100 < a < 100:
        return None
    return 1 + (a / 100 if a > 0 else Decimal(100) / -a)


def _half(value):
    try:
        v = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return v if v.is_finite() and abs(v) % 1 == Decimal('0.5') else None


def size(sel):
    """Dollars you can stake at this price. ProphetX's `value` is that number; `quantity`
    is the makers' original stake (it counts parts already filled), so it is only a
    fallback for replies without `value`. None when unknown."""
    raw = sel.get('value') if 'value' in sel else sel.get('quantity')
    try:
        out = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None
    return out if out.is_finite() else None


def best(levels):
    """Highest available price on one side: (decimal odds, selection) or None."""
    out = None
    for s in levels if isinstance(levels, list) else []:
        if not isinstance(s, dict):
            continue
        n = size(s)
        if n is None or n <= 0:
            continue  # Includes ProphetX's empty placeholder selection.
        d = decimal_odds(s.get('price'))
        if d is not None and (out is None or d > out[0]):
            out = (d, s)
    return out


def _walk(markets):
    for m in markets if isinstance(markets, list) else []:
        if isinstance(m, dict):
            yield m
            yield from _walk(m.get('market_strikes'))


def lines(markets, names) -> dict:
    """{'h2h': {team: odds}, 'spreads': {(team, point): odds}, 'totals': {('Over'|'Under', point): odds}}."""
    out = {'h2h': {}, 'spreads': {}, 'totals': {}, 'depth': {}}
    teams = {norm(n): n for n in names}
    for m in _walk(markets):
        if (m.get('status') not in (None, 'active', 'open')
                or m.get('sub_type') not in (None, 'moneyline', 'spread', 'total')):
            continue
        sides = [best(levels) for levels in m.get('selections') or []]
        if len(sides) != 2 or None in sides:
            continue
        kind = m.get('type')
        if kind == 'moneyline':
            _moneyline(out, sides, teams)
        elif kind == 'spread':
            _spread(out, sides, teams)
        elif kind == 'total':
            _total(out, sides)
    return out


def _put(out, kind, key, odds, sel=None):
    """Keep the best price per side, and the dollars you can stake there as its bet limit."""
    table = out[kind]
    if key not in table or odds > table[key]:
        table[key] = odds
        n = size(sel or {})
        out['depth'][(kind, key)] = n if n is not None and n > 0 else None


def _moneyline(out, sides, teams):
    picked = {teams.get(norm(s.get('name'))): (d, s) for d, s in sides}
    if None not in picked and len(picked) == 2:
        for team, (d, s) in picked.items():
            _put(out, 'h2h', team, d, s)


def _spread(out, sides, teams):
    rows = [(teams.get(norm(s.get('name'))), _half(s.get('strike')), d, s) for d, s in sides]
    if any(t is None or p is None for t, p, _, _ in rows) or rows[0][0] == rows[1][0] \
            or rows[0][1] != -rows[1][1]:
        return  # Not one clean +x/-x pair: don't guess the sign.
    for team, point, d, s in rows:
        _put(out, 'spreads', (team, point), d, s)


def _total(out, sides):
    rows = []
    for d, s in sides:
        word = str(s.get('name') or '').strip().lower()
        side = 'Over' if word.startswith('over') else 'Under' if word.startswith('under') else None
        rows.append((side, _half(s.get('strike')), d, s))
    if {r[0] for r in rows} != {'Over', 'Under'} or rows[0][1] is None or rows[0][1] != rows[1][1] \
            or rows[0][1] <= 0:
        return
    for side, point, d, s in rows:
        _put(out, 'totals', (side, point), d, s)


def tournament_ids(session, sport_keys) -> dict:
    """Odds API sport key -> ProphetX tournament id, by name (doc ids as a fallback)."""
    wanted = {k: LEAGUES[k] for k in sport_keys if k in LEAGUES}
    if all(fallback for _, fallback in wanted.values()):
        return {k: fallback for k, (_, fallback) in wanted.items()}  # Saves a call (1/second limit).
    found = {}
    data = session.get('/mm/get_tournaments')
    for t in (data.get('data') or {}).get('tournaments') or []:
        name = str((t or {}).get('name') or '').strip().lower()
        for key, (names, _) in wanted.items():
            if name in names and isinstance(t.get('id'), int):
                found.setdefault(key, t['id'])
    for key, (_, fallback) in wanted.items():
        if key not in found and fallback:
            found[key] = fallback
    return found


def fetch_games(session, sport_keys) -> list[dict]:
    """Two-team games with their prices: {'home', 'away', 'start', 'lines'}."""
    return build_games(fetch_raw(session, sport_keys))


def fetch_raw(session, sport_keys, clock=time.time) -> dict:
    """One REST snapshot: {'at': when it started, 'keys', 'rows': [(event, markets, sport key)]}."""
    at, rows = clock(), []
    keys = sorted({k for k in sport_keys if k})
    for key, tid in tournament_ids(session, keys).items():
        data = session.get('/mm/get_sport_events', {'tournament_id': tid})
        events = [e for e in (data.get('data') or {}).get('sport_events') or [] if _usable(e)]
        for i in range(0, len(events), BATCH):
            chunk = events[i:i + BATCH]
            ids = ','.join(str(e['event_id']) for e in chunk)
            markets = session.get('/v4/mm/get_multiple_markets', {'event_ids': ids}).get('data')
            rows.extend((e, _markets_for(markets, e['event_id']), key) for e in chunk)
    return {'at': at, 'keys': frozenset(keys), 'rows': rows}


def build_games(raw, stream=None, now=None, rest_max_age=30) -> list[dict]:
    """Games from a REST snapshot. With a live stream, pushed prices go on top; a game the
    stream can't vouch for keeps its REST prices (stamped with their real age) only while
    the snapshot is under rest_max_age seconds old, else it is left out."""
    now = time.time() if now is None else now
    games = []
    for e, markets, key in raw['rows']:
        at = raw['at']  # Prices are as old as the snapshot...
        if stream is not None:
            pushed = stream.since(e['event_id'], raw['at'], now)
            if pushed is None:
                if now - raw['at'] > rest_max_age:
                    continue
            else:
                at = now  # ...unless the stream proves they are current.
                from .prophetx_stream import overlay
                markets = overlay(markets, pushed)
                if markets is None:
                    continue
        game = _game(e, markets)
        if game:
            games.append({**game, 'sport_key': key, 'at': at})
    return games


def _usable(e):
    return (isinstance(e, dict) and isinstance(e.get('event_id'), int)
            and not e.get('live_disabled') and e.get('status') not in ('ended', 'closed', 'cancelled',
                                                                        'abandoned', 'postponed', 'suspended'))


def _markets_for(markets, event_id):
    if isinstance(markets, dict):
        return markets.get(str(event_id)) or []
    if isinstance(markets, list):  # Docs: a few replies come back flat.
        return [m for m in markets if isinstance(m, dict) and m.get('event_id') == event_id]
    return []


def _game(e, markets):
    names = {}
    for c in e.get('competitors') or []:
        if isinstance(c, dict) and c.get('side') in ('home', 'away') and c.get('name'):
            names[c['side']] = c['name']
    start = parse_time(e.get('scheduled'))
    if set(names) != {'home', 'away'} or start is None:
        return None
    found = lines(markets, list(names.values()))
    if not any(found[k] for k in ('h2h', 'spreads', 'totals')):
        return None
    return {'home': names['home'], 'away': names['away'], 'start': start, 'lines': found}


def attach(events: list, found: list, now: float) -> int:
    """Put ProphetX's own prices in place of the Odds API's on each matching game.
    Returns how many games matched."""
    def stamp_of(g):
        at = min(g.get('at', now), now)
        return datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    index = {}
    for g in found:
        index.setdefault(frozenset((norm(g['home']), norm(g['away']))), []).append(g)
    matched = 0
    for ev in events:
        try:
            start = parse_time(ev['commence_time'])
            teams = {norm(ev['home_team']): ev['home_team'], norm(ev['away_team']): ev['away_team']}
            cands = [g for g in index.get(frozenset(teams), [])
                     if start is not None and abs(g['start'] - start) <= MATCH_WINDOW]
        except (KeyError, TypeError, AttributeError):
            continue
        if len(cands) != 1:
            continue  # None, or two ProphetX games for one matchup: don't guess.
        _replace(ev, cands[0]['lines'], teams, stamp_of(cands[0]))
        matched += 1
    return matched


def missing_events(events: list, found: list) -> list:
    """Bare Odds-API-style games for ProphetX games no event covers yet (free mode:
    no Odds API scan to start from). Prices are added by attach()."""
    have = set()
    for ev in events:
        try:
            have.add((frozenset((norm(ev['home_team']), norm(ev['away_team']))), parse_time(ev['commence_time'])))
        except (KeyError, TypeError, AttributeError):
            continue
    out = []
    for g in found:
        teams = frozenset((norm(g['home']), norm(g['away'])))
        if not g.get('sport_key') or any(t == teams and s is not None and abs(s - g['start']) <= MATCH_WINDOW
                                         for t, s in have):
            continue
        start = datetime.fromtimestamp(g['start'], timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        out.append({'id': f"free:{g['sport_key']}:{norm(g['away'])}@{norm(g['home'])}:{start}",
                    'sport_key': g['sport_key'], 'commence_time': start,
                    'home_team': g['home'], 'away_team': g['away'], 'bookmakers': []})
        have.add((teams, g['start']))
    return out


def _replace(ev, found, teams, stamp):
    book = next((b for b in ev.setdefault('bookmakers', []) if b.get('key') == 'prophetx'), None)
    if book is None:
        book = {'key': 'prophetx', 'title': 'ProphetX', 'markets': []}
        ev['bookmakers'].append(book)
    old = {m.get('key'): m for m in book.get('markets') or [] if isinstance(m, dict)}
    for key in ('h2h', 'spreads', 'totals'):
        if not found[key]:
            continue
        extras = {(o.get('name'), str(o.get('point'))): o for o in (old.get(key) or {}).get('outcomes') or []}
        outcomes = []
        for name_point, odds in sorted(found[key].items(), key=str):
            name, point = (name_point, None) if key == 'h2h' else name_point
            name = teams.get(norm(name), name)
            o = {k: v for k, v in extras.get((name, str(point) if point is not None else 'None'), {}).items()
                 if k in ('link', 'sid', 'bet_limit')}
            o.update({'name': name, 'price': str(odds)})
            depth = found.get('depth', {}).get((key, name_point))
            if depth is not None:
                o['bet_limit'] = str(depth)  # ProphetX's own size beats the Odds API's.
            if point is not None:
                o['point'] = str(point)
            outcomes.append(o)
        old[key] = {'key': key, 'last_update': stamp, 'outcomes': outcomes}
    book['markets'] = list(old.values())
    book['last_update'] = stamp
