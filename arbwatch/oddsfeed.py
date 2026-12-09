"""A local, Odds-API-shaped odds feed with history (GET /v4/... on the dashboard).

Built only from data arbwatch already reads, so it costs no credits:
- the direct public feeds (Kalshi, Polymarket US, Novig) on every `run` poll,
  saved at most once a minute;
- your own Odds API scans (Scan now or auto scan), saved as they arrive.

Same paths, parameters and JSON shape as The Odds API v4 for the parts it can
cover. Differences, on purpose:
- Bookmakers are only what you already scan. Nothing is scraped from sportsbooks.
- Direct-feed games don't say which team is home, so `home_team`/`away_team` are
  null and `teams` lists both, unless an Odds API game for the same matchup
  supplies them.
- Exchange prices are the best ask turned into decimal odds (1 / price), before
  fees. `bet_limit` is the contracts at that ask.
- History starts the day you start recording and is kept KEEP_DAYS days.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
import sqlite3
import zlib

DB_NAME = 'oddsfeed.db'
LIVE_EVERY = 60          # seconds between saved direct-feed snapshots
KEEP_DAYS = 30
CURRENT_MAX_AGE = 600    # a source older than this drops out of "current" odds
HISTORY_MAX_AGE = 3600   # ...and out of a historical snapshot
MATCH_WINDOW = 3 * 3600  # same matchup if start times are this close
SPORTS = {
    'nba': ('basketball_nba', 'Basketball', 'NBA', 'US Basketball'),
    'nhl': ('icehockey_nhl', 'Ice Hockey', 'NHL', 'US Ice Hockey'),
    'nfl': ('americanfootball_nfl', 'American Football', 'NFL', 'US Football'),
}
BY_KEY = {v[0]: v for v in SPORTS.values()}
BOOK_TITLES = {'kalshi': 'Kalshi', 'polymarket_us': 'Polymarket US', 'novig': 'Novig'}
SPORT_RE = re.compile(r'^[a-z0-9_]{2,60}$')
SCHEMA = '''CREATE TABLE IF NOT EXISTS snapshots (
 id INTEGER PRIMARY KEY, at REAL NOT NULL, source TEXT NOT NULL, sport TEXT NOT NULL, payload BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS snapshots_sport_at ON snapshots(sport, at);
CREATE INDEX IF NOT EXISTS snapshots_at ON snapshots(at);'''


class BadRequest(ValueError):
    pass


def iso(t) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def parse_iso(value) -> float:
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except ValueError:
        raise BadRequest('Dates must be ISO 8601, like 2026-12-10T00:00:00Z') from None


def american(decimal_odds) -> int:
    d = Decimal(str(decimal_odds))
    return int(round((d - 1) * 100)) if d >= 2 else int(round(-100 / (d - 1)))


# ---------- sources ----------

def ask_odds(price):
    try:
        p = Decimal(str(price))
    except (InvalidOperation, TypeError):
        return None
    if not p.is_finite() or not 0 < p < 1:
        return None
    return float(round(1 / p, 3))


def live_book(key, asks, at, teams):
    outcomes = []
    for side, team in zip(('yes', 'no'), teams):
        a = (asks or {}).get(side) or {}
        price = ask_odds(a.get('price'))
        if price is None:
            continue
        o = {'name': team, 'price': price, 'bet_limit': a.get('quantity', 0)}
        if a.get('url'):
            o['link'] = a['url']
        outcomes.append(o)
    if not outcomes:
        return None
    return {'key': key, 'title': BOOK_TITLES[key], 'last_update': iso(at),
            'markets': [{'key': 'h2h', 'last_update': iso(at), 'outcomes': outcomes}]}


def live_events(report) -> dict:
    """Direct-feed games from data/live.json -> {sport_key: [v4 events]}."""
    out = {}
    for g in report.get('games') or []:
        league = str(g.get('match_version', 'nba_identity_v1')).split('_', 1)[0]
        if league not in SPORTS or not g.get('yes_team') or not g.get('no_team'):
            continue
        sport, _, title, _ = SPORTS[league]
        teams = [g['yes_team'], g['no_team']]
        at = g.get('evaluated_at') or report.get('updated_at')
        books = [live_book(v, q.get('asks'), q.get('received_at') or at, teams)
                 for v, q in (g.get('quotes') or {}).items() if v in BOOK_TITLES]
        nv = g.get('novig') or {}
        if nv.get('asks'):
            books.append(live_book('novig', nv['asks'], nv.get('received_at') or at, teams))
        out.setdefault(sport, []).append({
            'id': hashlib.md5(g['key'].encode()).hexdigest(), 'sport_key': sport, 'sport_title': title,
            'commence_time': iso(g['start_at']), 'home_team': None, 'away_team': None, 'teams': teams,
            'bookmakers': [b for b in books if b]})
    return out


def oddsapi_events(events) -> dict:
    """Raw Odds API events (game lines + per-event prop calls) -> {sport_key: [events]}."""
    merged = {}
    for e in events:
        if not isinstance(e, dict) or not e.get('id') or not e.get('sport_key'):
            continue
        cur = merged.setdefault(e['id'], {**e, 'bookmakers': []})
        books = {b['key']: b for b in cur['bookmakers']}
        for b in e.get('bookmakers') or []:
            if b.get('key') in books:
                books[b['key']]['markets'] = books[b['key']]['markets'] + list(b.get('markets') or [])
            else:
                books[b.get('key')] = {**b, 'markets': list(b.get('markets') or [])}
        cur['bookmakers'] = list(books.values())
    out = {}
    for e in merged.values():
        out.setdefault(e['sport_key'], []).append(e)
    return out


# ---------- storage ----------

def connect(data_dir):
    data_dir.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(data_dir / DB_NAME, timeout=5)
    db.executescript(SCHEMA)
    return db


def save(data_dir, source, by_sport, now, every=0) -> bool:
    db = connect(data_dir)
    try:
        with db:
            last = db.execute('SELECT MAX(at) FROM snapshots WHERE source=?', (source,)).fetchone()[0]
            if every and last is not None and 0 <= now - last < every:
                return False
            db.executemany('INSERT INTO snapshots(at,source,sport,payload) VALUES (?,?,?,?)',
                           [(now, source, sport, zlib.compress(json.dumps(evs).encode()))
                            for sport, evs in by_sport.items()])
            if not by_sport:  # Remember the attempt so throttling still works.
                db.execute('INSERT INTO snapshots(at,source,sport,payload) VALUES (?,?,?,?)',
                           (now, source, '', zlib.compress(b'[]')))
            db.execute('DELETE FROM snapshots WHERE at<?', (now - KEEP_DAYS * 86400,))
        return True
    finally:
        db.close()


def record_live(data_dir, report, now) -> bool:
    return save(data_dir, 'live', live_events(report), now, LIVE_EVERY)


def record_oddsapi(data_dir, events, now) -> bool:
    return save(data_dir, 'oddsapi', oddsapi_events(events), now)


def snapshot_view(data_dir, sport, at, max_age):
    """Merged events as of `at`: each source's newest snapshot no older than max_age."""
    db = connect(data_dir)
    try:
        sports = [sport] if sport != 'upcoming' else [
            r[0] for r in db.execute("SELECT DISTINCT sport FROM snapshots WHERE sport!=''")]
        parts, stamp = [], None
        for sp in sports:
            for source in ('oddsapi', 'live'):
                row = db.execute('SELECT at,payload FROM snapshots WHERE sport=? AND source=? AND at<=? AND at>=? '
                                 'ORDER BY at DESC LIMIT 1', (sp, source, at, at - max_age)).fetchone()
                if row:
                    parts.append(json.loads(zlib.decompress(row[1])))
                    stamp = max(stamp or row[0], row[0])
        return stamp, merge(parts)
    finally:
        db.close()


def neighbours(data_dir, sport, stamp, inclusive=False):
    db = connect(data_dir)
    try:
        where, args = ("sport!=''", ()) if sport == 'upcoming' else ('sport=?', (sport,))
        op = '<=' if inclusive else '<'
        prev = db.execute(f'SELECT MAX(at) FROM snapshots WHERE {where} AND at{op}?', (*args, stamp)).fetchone()[0]
        nxt = db.execute(f'SELECT MIN(at) FROM snapshots WHERE {where} AND at>?', (*args, stamp)).fetchone()[0]
        return prev, nxt
    finally:
        db.close()


def same_game(a, b):
    teams = {a.get('home_team'), a.get('away_team')} - {None}
    other = set(b.get('teams') or ())
    return (a['sport_key'] == b['sport_key'] and len(teams) == 2 and teams == other
            and abs(parse_iso(a['commence_time']) - parse_iso(b['commence_time'])) <= MATCH_WINDOW)


def merge(parts):
    """Odds API games first; direct-feed games join a matching one. Newest copy of a book wins."""
    games = []
    for part in parts:
        for e in part:
            target = next((g for g in games if g['id'] == e['id'] or same_game(g, e) or same_game(e, g)), None)
            if target is None:
                games.append({**e, 'bookmakers': list(e.get('bookmakers') or [])})
                continue
            books = {b['key']: b for b in target['bookmakers']}
            for b in e.get('bookmakers') or []:
                old = books.get(b['key'])
                if old is None or (b.get('last_update') or '') > (old.get('last_update') or ''):
                    books[b['key']] = b
            target['bookmakers'] = list(books.values())
            if target.get('home_team') is None and e.get('home_team'):
                target.update(home_team=e['home_team'], away_team=e['away_team'], id=e['id'])
    games.sort(key=lambda g: (g['commence_time'], g['id']))
    return games


# ---------- the API ----------

def arg(params, name, default=None):
    v = params.get(name)
    return v[0] if v else default


def shape(events, params, with_books=True):
    markets = set((arg(params, 'markets') or 'h2h').split(','))
    books = set(arg(params, 'bookmakers', '').split(',')) - {''}
    ids = set(arg(params, 'eventIds', '').split(',')) - {''}
    fmt, datefmt = arg(params, 'oddsFormat', 'decimal'), arg(params, 'dateFormat', 'iso')
    if fmt not in ('decimal', 'american') or datefmt not in ('iso', 'unix'):
        raise BadRequest('oddsFormat must be decimal or american; dateFormat iso or unix')
    lo = parse_iso(arg(params, 'commenceTimeFrom')) if arg(params, 'commenceTimeFrom') else None
    hi = parse_iso(arg(params, 'commenceTimeTo')) if arg(params, 'commenceTimeTo') else None

    def when(s):
        return int(parse_iso(s)) if datefmt == 'unix' else s

    out = []
    for e in events:
        start = parse_iso(e['commence_time'])
        if (ids and e['id'] not in ids) or (lo and start < lo) or (hi and start > hi):
            continue
        ev = {k: v for k, v in e.items() if k != 'bookmakers'}
        ev['commence_time'] = when(e['commence_time'])
        if with_books:
            ev['bookmakers'] = []
            for b in e.get('bookmakers') or []:
                if books and b['key'] not in books:
                    continue
                ms = [{**m, 'outcomes': [{**o, 'price': american(o['price']) if fmt == 'american' else o['price']}
                                         for o in m.get('outcomes') or []],
                       **({'last_update': when(m['last_update'])} if m.get('last_update') else {})}
                      for m in b.get('markets') or [] if m.get('key') in markets]
                if ms:
                    ev['bookmakers'].append({**b, 'markets': ms,
                                             **({'last_update': when(b['last_update'])} if b.get('last_update') else {})})
        out.append(ev)
    return out


def sports_list(data_dir, now):
    db = connect(data_dir)
    try:
        seen = {r[0] for r in db.execute("SELECT DISTINCT sport FROM snapshots WHERE sport!=''")}
    finally:
        db.close()
    rows = []
    for key in sorted(seen | set(BY_KEY)):
        _, group, title, desc = BY_KEY.get(key, (key, '', key, ''))
        active = bool(snapshot_view(data_dir, key, now, CURRENT_MAX_AGE)[1])
        rows.append({'key': key, 'group': group, 'title': title, 'description': desc,
                     'active': active, 'has_outrights': False})
    return rows


def api(data_dir, path, params, now):
    """Route one GET /v4/... request. Returns (status code, JSON body)."""
    try:
        parts = path.strip('/').split('/')
        if parts == ['v4', 'sports']:
            return 200, sports_list(data_dir, now)
        historical = parts[1:2] == ['historical']
        if historical:
            parts = parts[:1] + parts[2:]
        if len(parts) < 4 or parts[:2] != ['v4', 'sports']:
            return 404, {'message': 'Unknown endpoint'}
        sport = parts[2]
        if not SPORT_RE.match(sport):
            return 404, {'message': 'Unknown sport'}
        at, max_age = now, CURRENT_MAX_AGE
        if historical:
            if not arg(params, 'date'):
                raise BadRequest('Missing date')
            at, max_age = parse_iso(arg(params, 'date')), HISTORY_MAX_AGE
            # Like the real API: the closest snapshot at or before `date`, however old.
            at = neighbours(data_dir, sport, at, inclusive=True)[0] or at
        stamp, events = snapshot_view(data_dir, sport, at, max_age)
        if parts[3:] == ['odds']:
            body = shape(events, params)
        elif parts[3:] == ['events']:
            body = shape(events, params, with_books=False)
        elif len(parts) == 6 and parts[3] == 'events' and parts[5] == 'odds':
            body = shape([e for e in events if e['id'] == parts[4]], params)
            if not body:
                return 404, {'message': 'Event not found'}
            body = body[0]
        else:
            return 404, {'message': 'Unknown endpoint'}
        if not historical:
            return 200, body
        prev, nxt = neighbours(data_dir, sport, stamp) if stamp else (None, None)
        return 200, {'timestamp': iso(stamp) if stamp else None,
                     'previous_timestamp': iso(prev) if prev else None,
                     'next_timestamp': iso(nxt) if nxt else None, 'data': body}
    except BadRequest as exc:
        return 422, {'message': str(exc)}


# ---------- board overlay: fresher direct-feed prices between Odds API scans ----------

LIVE_OVERLAY_MAX_AGE = 120  # the direct feed must have polled this recently


def overlay_live(report, live_report, now, fee_odds=None):
    """Swap in Kalshi/Polymarket US/Novig moneyline prices from the direct feed when
    they are newer than the last Odds API scan. Display only: arbs, +EV and alerts
    still come from the scan (alerts on direct-feed prices come from `run`)."""
    updated = live_report.get('updated_at')
    if not updated or not 0 <= now - updated <= LIVE_OVERLAY_MAX_AGE or not report.get('groups'):
        return report
    live = [e for evs in live_events(live_report).values() for e in evs]
    scan_at, games = report.get('updated_at') or now, set()
    for row in report['groups']:
        if row.get('market_key') != 'h2h':
            continue
        teams = set(row.get('outcomes') or ())
        event = next((e for e in live if set(e['teams']) == teams and row.get('commence_at')
                      and abs(parse_iso(e['commence_time']) - row['commence_at']) <= MATCH_WINDOW), None)
        if event is None:
            continue
        quotes = row.setdefault('quotes', [])
        for book in event['bookmakers']:
            at = parse_iso(book['last_update'])
            for o in book['markets'][0]['outcomes']:
                q = next((x for x in quotes if x['venue'] == book['key'] and x['outcome'] == o['name']), None)
                if q is not None and at <= scan_at - (q.get('age_seconds') or 0):
                    continue  # The scan's price is as new or newer.
                if q is None:
                    q = {'venue': book['key'], 'outcome': o['name'], 'role': 'bet', 'bet_limit': None,
                         'url': o.get('link'), 'scan_odds': None}
                    quotes.append(q)
                else:
                    q['scan_odds'] = q.get('odds')
                q.update(odds=str(o['price']), live_at=at, age_seconds=round(scan_at - at, 1),
                         after_fees=str(fee_odds(book['key'], o['price'])) if fee_odds else None)
                games.add(row.get('gid'))
    report['live_overlay'] = {'games': len(games), 'direct_feed_at': updated}
    return report
