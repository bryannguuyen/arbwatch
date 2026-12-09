"""Line history, line-watch alerts and quiet hours.

- Line history: every scan's prices per market, kept 7 days in data/lines.db, so the
  board can draw a price chart (OddsJam's "line movement history", Upside's steam chart).
  Costs no Odds API credits: it only saves what a scan already fetched.
- Line watches: "ping me when this side reaches +120 on one of my apps" (PickTheOdds).
  Saved in data/watches.json; each watch pings once, then is marked done.
- Quiet hours: "23:00-08:00" holds phone alerts overnight (skipped; the board still shows them).
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import secrets
import sqlite3
import time

from .runtime import write_status

KEEP_SECONDS = 7 * 86400
MAX_WATCHES = 100
_HHMM = re.compile(r'^([01]\d|2[0-3]):([0-5]\d)$')


# ---------- quiet hours ----------
def parse_quiet(spec) -> tuple[int, int] | None:
    """'23:00-08:00' -> (start, end) in minutes after midnight; '' -> None (off)."""
    if spec in ('', None):
        return None
    if not isinstance(spec, str) or spec.count('-') != 1:
        raise ValueError('notifications.quiet_hours must look like "23:00-08:00" (or "" for off)')
    parts = []
    for part in spec.split('-'):
        m = _HHMM.match(part.strip())
        if not m:
            raise ValueError('notifications.quiet_hours must look like "23:00-08:00" (or "" for off)')
        parts.append(int(m[1]) * 60 + int(m[2]))
    if parts[0] == parts[1]:
        raise ValueError('notifications.quiet_hours start and end must differ')
    return parts[0], parts[1]


def is_quiet(spec, now: datetime | None = None) -> bool:
    window = parse_quiet(spec)
    if window is None:
        return False
    now = now or datetime.now()
    m = now.hour * 60 + now.minute
    start, end = window
    return start <= m < end if start < end else m >= start or m < end


# ---------- line history ----------
SCHEMA = '''CREATE TABLE IF NOT EXISTS lines (
 gid TEXT NOT NULL, side TEXT NOT NULL, at REAL NOT NULL, odds TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS lines_gid ON lines(gid, side, at);
CREATE INDEX IF NOT EXISTS lines_at ON lines(at);'''


def _connect(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=5)
    db.executescript(SCHEMA)
    return db


def _sides(row: dict):
    """(side, decimal odds text) for each venue quote plus the fair price."""
    for q in row.get('quotes') or []:
        yield f"{q['venue']}|{q['outcome']}", str(q['odds'])
    for outcome, p in (row.get('fair_probability') or {}).items():
        try:
            prob = Decimal(p)
        except (InvalidOperation, TypeError):
            continue
        if 0 < prob < 1:
            yield f'fair|{outcome}', str(round(1 / prob, 3).normalize())


def record_lines(path: Path, rows: list, now: float):
    """Save one point per side whose price changed since its last point."""
    db = _connect(path)
    try:
        with db:
            last = {}
            gids = {r['gid'] for r in rows if r.get('gid')}
            for gid in gids:
                for side, odds in db.execute(
                        'SELECT side, odds FROM lines WHERE gid=? AND at=(SELECT MAX(at) FROM lines l2 '
                        'WHERE l2.gid=lines.gid AND l2.side=lines.side)', (gid,)):
                    last[(gid, side)] = odds
            new = [(r['gid'], side, now, odds) for r in rows if r.get('gid')
                   for side, odds in _sides(r) if last.get((r['gid'], side)) != odds]
            db.executemany('INSERT INTO lines VALUES (?,?,?,?)', new)
            db.execute('DELETE FROM lines WHERE at < ?', (now - KEEP_SECONDS,))
    finally:
        db.close()


def line_history(path: Path, gid: str) -> dict:
    """{'venue|outcome': [{'at', 'odds'}...]} oldest first, for one market."""
    if not Path(path).exists():
        return {}
    db = _connect(path)
    try:
        out = {}
        for side, at, odds in db.execute('SELECT side, at, odds FROM lines WHERE gid=? ORDER BY at', (gid,)):
            out.setdefault(side, []).append({'at': at, 'odds': odds})
        return out
    finally:
        db.close()


# ---------- line watches ----------
def parse_target(text) -> Decimal:
    """'+120', '-110' or '2.20' -> decimal odds above 1."""
    s = str(text or '').strip().replace('−', '-')
    try:
        x = Decimal(s.lstrip('+'))
    except InvalidOperation:
        raise ValueError('Target must be odds like +120, -110 or 2.20') from None
    if s[:1] in '+-' or abs(x) >= 100:
        if x >= 100:
            x = 1 + x / 100
        elif x <= -100:
            x = 1 + 100 / -x
        else:
            raise ValueError('American odds must be +100 or more, or -100 or less')
    if not x.is_finite() or x <= 1 or x > 1000:
        raise ValueError('Target odds must be above 1.0 (even money is 2.0 / +100)')
    return round(x, 4).normalize()


def load_watches(path: Path) -> list:
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        return [w for w in data if isinstance(w, dict)] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(path: Path, watches: list):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    write_status(Path(path), watches)


def _text(value, limit=200):
    return str(value or '')[:limit]


def add_watch(path: Path, data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError('Expected a JSON object')
    gid, outcome = _text(data.get('gid'), 64), _text(data.get('outcome'))
    if not re.fullmatch(r'[0-9a-f]{6,64}|[A-Za-z0-9_-]{1,64}', gid) or not outcome:
        raise ValueError('Pick a market and a side to watch')
    venue = data.get('venue') or None
    if venue is not None and not re.fullmatch(r'[a-z0-9_]{2,32}', str(venue)):
        raise ValueError('Unknown venue')
    watches = load_watches(path)
    if len([w for w in watches if not w.get('done')]) >= MAX_WATCHES:
        raise ValueError(f'You already have {MAX_WATCHES} active watches; remove some first')
    watch = {'id': secrets.token_hex(6), 'gid': gid, 'outcome': outcome, 'venue': venue,
             'target': str(parse_target(data.get('target'))), 'title': _text(data.get('title')),
             'market': _text(data.get('market')), 'created_at': time.time(), 'done': False}
    _save(path, watches + [watch])
    return watch


def remove_watch(path: Path, watch_id: str) -> bool:
    watches = load_watches(path)
    kept = [w for w in watches if w.get('id') != watch_id]
    _save(path, kept)
    return len(kept) != len(watches)


def check_watches(watches: list, rows: list) -> list:
    """Watches whose side now pays at least the target at a bet venue (never a signal book)."""
    by_gid = {r.get('gid'): r for r in rows}
    hits = []
    for w in watches:
        row = by_gid.get(w.get('gid'))
        if row is None or w.get('done'):
            continue
        best = None
        for q in row.get('quotes') or []:
            if q.get('role') != 'bet' or q.get('outcome') != w.get('outcome'):
                continue
            if w.get('venue') and q.get('venue') != w['venue']:
                continue
            odds = Decimal(str(q['odds']))
            if odds >= Decimal(w['target']) and (best is None or odds > Decimal(best['odds'])):
                best = q
        if best is not None:
            hits.append({**w, 'venue': best['venue'], 'odds': str(best['odds']), 'url': best.get('url'),
                         'title': w.get('title') or row.get('title'), 'market': w.get('market') or row.get('market')})
    return hits


def fire(path: Path, rows: list) -> list:
    """Check watches against a scan; mark hits done so each pings once."""
    watches = load_watches(path)
    hits = check_watches(watches, rows)
    if hits:
        done = {h['id'] for h in hits}
        _save(path, [{**w, 'done': True, 'hit_at': time.time()} if w.get('id') in done else w
                     for w in watches])
    return hits


def payload(watch: dict, venue: str, odds: str, url) -> dict:
    return {'kind': 'LINE_WATCH', 'title': watch.get('title') or '', 'market': watch.get('market') or '',
            'outcome': watch['outcome'], 'venue': venue, 'odds': str(odds), 'target': watch['target'],
            'url': url}


def american(decimal_odds) -> str:
    d = Decimal(str(decimal_odds))
    return f'+{round((d - 1) * 100):.0f}' if d >= 2 else f'-{round(100 / (d - 1)):.0f}'


def notify_hits(cfg, rows: list, sender=None) -> int:
    """After a fresh scan: ping each line watch that hit (once). During quiet hours the
    watches stay armed and ping on the first scan after quiet hours end."""
    if not rows or getattr(cfg, 'role', 'primary') != 'primary' or not cfg.ntfy_url:
        return 0
    if is_quiet(getattr(cfg, 'quiet_hours', '')):
        return 0
    from .notify import send
    sender = sender or send
    sent = 0
    for hit in fire(Path(cfg.data_dir) / 'watches.json', rows):
        try:
            sender(cfg.ntfy_url, cfg.ntfy_token_env, payload(hit, hit['venue'], hit['odds'], hit.get('url')),
                   auth_mode=cfg.ntfy_auth_mode)
            sent += 1
        except Exception:  # A failed ping never breaks a scan.
            pass
    return sent
