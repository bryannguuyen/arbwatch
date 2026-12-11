"""Local-only dashboard. No exchange writes or scanner control endpoints."""
from collections import Counter
from contextlib import closing
from dataclasses import asdict
from decimal import Decimal
import csv
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from io import StringIO
import json
from pathlib import Path
import secrets
import signal
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .history import initialize, unpack
from .journal import metrics, validate
from .models import money
from .store import Store


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


class Application:
    def __init__(self, config):
        self.cfg = config
        self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        store = Store(self.cfg.data_dir / 'arbwatch.db')
        try:
            initialize(store.db)
        finally:
            store.close()
        self.started_at = time.time()
        self.csrf = secrets.token_urlsafe(32)
        self.path = self.cfg.data_dir / 'arbwatch.db'
        self.scan_lock = threading.Lock()

    def connect(self):
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        return db

    def overview(self):
        now = time.time()
        status = read_json(self.cfg.data_dir / 'status.json')
        report = read_json(self.cfg.data_dir / 'live.json') if self.cfg.source in ('live', 'all') else {}
        age = now - status.get('heartbeat_at', 0)
        stale = (status.get('state') not in ('ok', 'idle', 'degraded')
                 or not 0 <= age <= max(30, self.cfg.poll_seconds * 4 + (status.get('cycle_seconds') or 0)))
        with closing(self.connect()) as db:
            started = db.execute('SELECT MIN(at) FROM scan_cycles').fetchone()[0]
            counts = db.execute("SELECT COUNT(*),SUM(delivery='sent') FROM observations WHERE json_extract(payload,'$.kind')='CONDITIONAL_OPPORTUNITY'").fetchone()
            recent = [dict(id=r['id'], at=r['created_at'], delivery=r['delivery'], payload=json.loads(r['payload']))
                      for r in db.execute("SELECT * FROM observations WHERE json_extract(payload,'$.kind')='CONDITIONAL_OPPORTUNITY' ORDER BY created_at DESC LIMIT 6")]
            entries = [json.loads(r[0]) for r in db.execute('SELECT payload FROM journal WHERE archived=0')]
        closed = [e for e in entries if e['kind'] == 'actual' and e['status'] == 'closed']
        pnl = sum((money(metrics(e)['realized_pnl']) for e in closed), Decimal(0))
        return {'now': now, 'version': __version__, 'status': status, 'stale': stale,
                'heartbeat_age_seconds': age if status else None, 'report': report,
                'history_started_at': started, 'recorded_opportunities': counts[0],
                'delivered_alerts': counts[1] or 0, 'journal': {'closed_actual': len(closed),
                'open_actual': sum(e['kind'] == 'actual' and e['status'] == 'open' for e in entries),
                'realized_pnl': str(pnl) if closed else None}, 'recent_opportunities': recent,
                'settings': {'source': self.cfg.source, 'role': self.cfg.role,
                'poll_seconds': self.cfg.poll_seconds, 'limits': asdict(self.cfg.limits),
                'live': asdict(self.cfg.live), 'notifications_configured': bool(self.cfg.ntfy_url),
                'history_retention_days': 30, 'sample_retention_days': 7, 'sample_max_rows': 50000}}

    def odds(self):
        """The latest Odds API scan for the arb board. Never includes the API key."""
        now = time.time()
        status = read_json(self.cfg.data_dir / 'status.json')
        report = read_json(self.cfg.data_dir / 'oddsapi.json')
        budget = read_json(self.cfg.data_dir / 'oddsapi-budget.json')
        o = getattr(self.cfg, 'oddsapi', None)
        settings = {'source': self.cfg.source, 'max_cost': str(self.cfg.limits.max_cost),
                    'min_profit': str(self.cfg.limits.min_profit), 'min_roi': str(self.cfg.limits.min_roi)}
        if o is not None:
            settings.update({'sports': list(o.sports), 'markets': list(o.markets),
                             'bet_venues': list(o.bet_venues), 'signal_venues': list(o.signal_venues),
                             'include_live': o.include_live, 'alerts': o.alerts, 'auto_scan': o.auto_scan,
                             'credits_per_scan': o.cost_per_cycle, 'devig': o.devig,
                             'props_on': bool(o.extra_markets), 'props_games': o.max_events_per_scan,
                             'minutes_between_scans': o.min_minutes_between_calls,
                             'max_credits_per_day': o.max_credits_per_day,
                             'min_credits_left': o.min_credits_left,
                             'key_configured': bool(o.api_key)})
        report.pop('api_key', None)
        if self.cfg.source == 'all':
            report = self.live_prices(report, o, now)
        return {'now': now, 'version': __version__, 'report': report,
                'budget': report.get('budget') or {k: budget.get(k) for k in
                          ('day', 'credits_today', 'last_call_at', 'remaining', 'used')},
                'tracker': {'state': status.get('state'),
                            'heartbeat_age_seconds': now - status['heartbeat_at'] if status.get('heartbeat_at') else None},
                'settings': settings}

    def live_prices(self, report, o, now):
        """Newer Kalshi/Polymarket US/Novig moneylines from the direct feed (display only)."""
        from decimal import Decimal
        from .oddsfeed import overlay_live
        fees = o.scan_settings().fees if o is not None else {}

        def fee_odds(venue, price):
            fee = fees.get(venue)
            return None if fee is None else round(fee.effective_odds(Decimal(str(price)), False), 4)
        try:
            return overlay_live(report, read_json(self.cfg.data_dir / 'live.json'), now, fee_odds)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            return report

    def paper(self, action, *args):
        """Paper trading ledger (fake money). action: summary, csv, record, reset."""
        from .paper import Paper, PaperSettings
        self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        book = Paper(self.cfg.data_dir / 'paper.db', getattr(self.cfg, 'paper', None) or PaperSettings())
        try:
            if action == 'reset':
                raw = args[0] if args else {}
                if raw.get('use_real') is True:
                    return book.reset_from_real(self.cfg.data_dir)
                return book.reset(money(str(raw.get('bankroll', book.settings.bankroll))))
            return getattr(book, action)(*args)
        except (ValueError, ArithmeticError) as exc:
            return {'ok': False, 'reason': str(exc) or type(exc).__name__}
        finally:
            book.close()

    def whales(self, raw, fetch=None):
        """Big recent Kalshi sports trades (public tape). Read only."""
        from . import whales
        try:
            amount = money(str(raw.get('min_dollars', '1000')))
            if not amount.is_finite() or not 50 <= amount <= 1_000_000:
                raise ValueError
        except (ValueError, ArithmeticError, AttributeError):
            return {'ok': False, 'reason': 'min_dollars must be from 50 to 1,000,000'}
        try:
            return whales.whales(amount, **({'fetch': fetch} if fetch else {}))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            return {'ok': False, 'reason': f'Kalshi trades unavailable ({type(exc).__name__})'}

    def scan_now(self, tracker_factory=None):
        """One Odds API scan on request. Spends credits and sends phone alerts for
        arbs (when [oddsapi] alerts = true); never bets."""
        o = getattr(self.cfg, 'oddsapi', None)
        if self.cfg.source not in ('oddsapi', 'all') or o is None or not o.api_key:
            return {'ok': False, 'reason': 'Scan now needs source = "oddsapi" or "all" and an API key in config.toml'}
        if not self.scan_lock.acquire(blocking=False):
            return {'ok': False, 'reason': 'A scan is already running'}
        try:
            from .oddsapi import OddsApiError, OddsTracker
            tracker = (tracker_factory or OddsTracker)(o, self.cfg.limits, self.cfg.data_dir)
            try:
                arbs = tracker.poll(manual=True) or []
            except OddsApiError as exc:
                return {'ok': False, 'reason': str(exc)}
            reasons = {'scanned_under_a_minute_ago': 'You scanned less than a minute ago',
                       'daily_credit_cap': 'Today\'s credit cap is used up (max_credits_per_day)',
                       'credit_reserve': 'Credits are down to your reserve (min_credits_left)'}
            if not tracker.fresh:
                why = tracker.report.get('waiting')
                return {'ok': False, 'reason': reasons.get(why, why or 'Scan skipped')}
            r = tracker.report
            paper_new = self.paper('record', getattr(tracker, 'paper_candidates', []))
            self.track_closing(r.get('groups'))
            try:
                from .linewatch import notify_hits
                watch_sent = notify_hits(self.cfg, r.get('groups') or [])
            except (OSError, ValueError, ArithmeticError, TypeError, KeyError):
                watch_sent = 0
            return {'ok': True, 'line_alerts_sent': watch_sent, 'arbs_found': r.get('arbs_found', 0),
                    'paper_trades': len(paper_new) if isinstance(paper_new, list) else 0, 'markets': r.get('markets_received', 0),
                    'alerts_sent': self.alert(arbs),
                    'errors': r.get('errors', {}), 'credits_left': (r.get('budget') or {}).get('remaining')}
        finally:
            self.scan_lock.release()

    def alert(self, arbs, sender=None):
        """Send Scan now arbs to ntfy, with the tracker's dedup and freshness checks."""
        if not arbs or self.cfg.role != 'primary' or not self.cfg.ntfy_url:
            return 0
        from .notify import send
        from .store import Store
        sender = sender or send
        store, sent = Store(self.path), 0
        try:
            for row_id, payload in store.record(arbs, time.time(), self.cfg.cooldown_seconds,
                                                self.cfg.improvement, deactivate_missing=False):
                now = time.time()
                from .linewatch import is_quiet
                if is_quiet(getattr(self.cfg, 'quiet_hours', '')):
                    store.delivery(row_id, 'quiet_hours')
                    continue
                if not all(-5 <= now - at <= payload['max_age_seconds'] for at in payload['leg_observed_at']):
                    store.delivery(row_id, 'expired')
                    continue
                try:
                    sender(self.cfg.ntfy_url, self.cfg.ntfy_token_env, payload, auth_mode=self.cfg.ntfy_auth_mode)
                    store.delivery(row_id, 'sent')
                    sent += 1
                except Exception:
                    store.delivery(row_id, 'failed_or_unknown')
        finally:
            store.close()
        return sent

    def history(self, params, samples=False):
        page = integer(params, 'page', 0, 0, 100000)
        query = params.get('q', [''])[0][:120]
        kind = params.get('kind', ['all'])[0]
        with closing(self.connect()) as db:
            if samples:
                where, args = 'title LIKE ?', ['%' + query + '%']
                count = db.execute('SELECT COUNT(*) FROM market_samples WHERE ' + where, args).fetchone()[0]
                rows = db.execute('SELECT * FROM market_samples WHERE ' + where + ' ORDER BY at DESC,id DESC LIMIT 25 OFFSET ?', [*args, page * 25]).fetchall()
                items = [dict(id=r['id'], at=r['at'], payload=unpack(r['payload'])) for r in rows]
            else:
                where = "(COALESCE(json_extract(payload,'$.title'),json_extract(payload,'$.settlement_group')) LIKE ?)"
                args = ['%' + query + '%']
                if kind in ('conditional', 'simulation'):
                    where += " AND json_extract(payload,'$.kind') " + ("=" if kind == 'conditional' else "!=") + " 'CONDITIONAL_OPPORTUNITY'"
                count = db.execute('SELECT COUNT(*) FROM observations WHERE ' + where, args).fetchone()[0]
                rows = db.execute('SELECT * FROM observations WHERE ' + where + ' ORDER BY created_at DESC,id DESC LIMIT 25 OFFSET ?', [*args, page * 25]).fetchall()
                items = [dict(id=r['id'], at=r['created_at'], delivery=r['delivery'], payload=json.loads(r['payload'])) for r in rows]
        return {'items': items, 'page': page, 'pages': max(1, (count + 24) // 25), 'total': count}

    def detail(self, oid, sample=False):
        with closing(self.connect()) as db:
            if sample:
                row = db.execute('SELECT * FROM market_samples WHERE id=?', (oid,)).fetchone()
                return {'id': oid, 'at': row['at'], 'payload': unpack(row['payload'])} if row else None
            row = db.execute('SELECT * FROM observations WHERE id=?', (oid,)).fetchone()
            if not row:
                return None
            checks = db.execute('SELECT * FROM followups WHERE observation_id=? ORDER BY target_seconds', (oid,)).fetchall()
            return {'id': oid, 'at': row['created_at'], 'delivery': row['delivery'],
                    'payload': json.loads(row['payload']), 'followups': [dict(target_seconds=r['target_seconds'],
                    checked_at=r['checked_at'], result=r['result'], **json.loads(r['payload'])) for r in checks]}

    def reports(self, days):
        since = time.time() - days * 86400
        with closing(self.connect()) as db:
            daily = [dict(r) for r in db.execute('''SELECT strftime('%Y-%m-%d',at,'unixepoch') day,
                COUNT(*) scans,SUM(games) evaluations,SUM(eligible) eligible,SUM(preliminary) preliminary,
                SUM(confirmed) confirmed,AVG(duration) duration,SUM(state='degraded') degraded
                FROM scan_cycles WHERE at>=? GROUP BY day ORDER BY day''', (since,))]
            blockers = Counter()
            for r in db.execute('SELECT blockers FROM scan_cycles WHERE at>=?', (since,)):
                blockers.update(json.loads(r[0]))
            alerts = [dict(r) for r in db.execute("""SELECT strftime('%Y-%m-%d',created_at,'unixepoch') day,
                COUNT(*) recorded,SUM(delivery='sent') delivered FROM observations
                WHERE created_at>=? AND json_extract(payload,'$.kind')='CONDITIONAL_OPPORTUNITY'
                GROUP BY day ORDER BY day""", (since,))]
            checks = [dict(r) for r in db.execute('''SELECT target_seconds,result,COUNT(*) count,
                AVG(checked_at-o.created_at) delay FROM followups f JOIN observations o ON o.id=f.observation_id
                WHERE o.created_at>=? GROUP BY target_seconds,result''', (since,))]
            trend = [dict(r) for r in db.execute('''SELECT CAST(at/3600 AS INTEGER)*3600 at,AVG(games) games,
                AVG(eligible) eligible,COUNT(*) scans FROM scan_cycles WHERE at>=? GROUP BY CAST(at/3600 AS INTEGER) ORDER BY at''', (since,))]
        return {'days': days, 'daily': daily, 'alerts': alerts, 'blockers': dict(blockers.most_common()),
                'followups': checks, 'trend': trend, 'timezone': 'UTC',
                'sampling_note': 'Follow-ups use the next scan after 5/15/30 seconds; actual delays vary. Quotes do not prove fills.'}

    def track_closing(self, groups):
        """Update closing-line prices on logged bets after a scan. Never fails the scan."""
        from .bets import track_closing
        try:
            return track_closing(self.path, groups)
        except (OSError, sqlite3.Error, ValueError, ArithmeticError, TypeError, KeyError):
            return 0

    def ledger(self, fn, *args):
        from .bets import Ledger
        with closing(sqlite3.connect(self.path, timeout=3)) as db:
            return getattr(Ledger(db), fn)(*args)

    def journal(self, archived=False):
        with closing(self.connect()) as db:
            rows = db.execute('SELECT * FROM journal WHERE archived=? ORDER BY id DESC', (int(archived),)).fetchall()
        return {'items': [dict(id=r['id'], updated_at=r['updated_at'], payload=json.loads(r['payload']),
                              **metrics(json.loads(r['payload']))) for r in rows]}

    def save_journal(self, raw, oid=None):
        entry = validate(raw)
        now = time.time()
        with closing(self.connect()) as db, db:
            if oid is None:
                oid = db.execute('INSERT INTO journal(created_at,updated_at,payload) VALUES (?,?,?)',
                                 (now, now, json.dumps(entry))).lastrowid
            else:
                row = db.execute('SELECT payload FROM journal WHERE id=? AND archived=0', (oid,)).fetchone()
                if row is None:
                    raise ValueError('Journal entry not found')
                db.execute('INSERT INTO journal_revisions(entry_id,at,payload) VALUES (?,?,?)', (oid, now, row['payload']))
                db.execute('UPDATE journal SET updated_at=?,payload=? WHERE id=?', (now, json.dumps(entry), oid))
        return {'id': oid, 'payload': entry, **metrics(entry)}

    def archive(self, oid, archived):
        if type(archived) is not bool:
            raise ValueError('Invalid archive value')
        with closing(self.connect()) as db, db:
            row = db.execute('SELECT payload FROM journal WHERE id=?', (oid,)).fetchone()
            if not row:
                raise ValueError('Journal entry not found')
            db.execute('INSERT INTO journal_revisions(entry_id,at,payload) VALUES (?,?,?)', (oid, time.time(), json.dumps({'archived': archived, 'entry': json.loads(row['payload'])})))
            db.execute('UPDATE journal SET archived=?,updated_at=? WHERE id=?', (int(archived), time.time(), oid))
        return {'ok': True}


def integer(params, key, default, low, high):
    try:
        value = int(params.get(key, [default])[0])
        if not low <= value <= high:
            raise ValueError()
        return value
    except (ValueError, TypeError):
        raise ValueError('Invalid ' + key) from None


def make_server(cfg, port=8765, tracker_factory=None):
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError('Invalid dashboard port')
    app = Application(cfg)
    app.tracker_factory = tracker_factory  # Practice mode: Scan now uses the fake feed.

    class Handler(BaseHTTPRequestHandler):
        server_version = 'Arbwatch'
        def log_message(self, *_):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def send_data(self, data, code=200, content_type='application/json; charset=utf-8', download=None):
            if not isinstance(data, bytes):
                data = json.dumps(data, default=str, allow_nan=False).encode()
            self.send_response(code)
            for key, value in {'Content-Type': content_type, 'Content-Length': str(len(data)),
                               'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                               'Referrer-Policy': 'no-referrer', 'X-Frame-Options': 'DENY',
                               'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"}.items():
                self.send_header(key, value)
            if download:
                self.send_header('Content-Disposition', 'attachment; filename="' + download + '"')
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)

        def permitted(self):
            host = self.headers.get('Host', '')
            allowed = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
            origin = self.headers.get('Origin')
            foreign = origin is not None and origin != 'http://' + host
            cross_api = self.path.startswith('/api/') and self.headers.get('Sec-Fetch-Site') == 'cross-site'
            if host not in allowed or foreign or cross_api:
                self.send_data({'error': 'Local same-origin access required'}, 403)
                return False
            return True

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self.permitted():
                return
            path = urlsplit(self.path)
            params = parse_qs(path.query)
            try:
                pages = {'/': 'board.html' if app.cfg.source in ('oddsapi', 'all') else 'index.html',
                         '/board': 'board.html', '/classic': 'index.html'}
                if path.path in pages or path.path in ('/app.js', '/style.css', '/icon.svg', '/board.js', '/board.css', '/tools.js', '/replica.js', '/slips.js'):
                    name = pages.get(path.path) or path.path[1:]
                    mime = {'html': 'text/html; charset=utf-8', 'js': 'text/javascript; charset=utf-8',
                            'css': 'text/css; charset=utf-8', 'svg': 'image/svg+xml'}[name.rsplit('.', 1)[1]]
                    return self.send_data(files('arbwatch').joinpath('web', name).read_bytes(), content_type=mime)
                if path.path.startswith('/v4/'):
                    from .oddsfeed import api as feed_api
                    code, body = feed_api(app.cfg.data_dir, path.path, params, time.time())
                    return self.send_data(body, code)
                if path.path == '/api/health':
                    result = {'component': 'dashboard', 'started_at': app.started_at, 'version': __version__}
                elif path.path == '/api/session':
                    result = {'csrf': app.csrf}
                elif path.path == '/api/odds':
                    result = app.odds()
                elif path.path == '/api/lines':
                    from .linewatch import line_history
                    gid = params.get('gid', [''])[0][:64]
                    result = {'gid': gid, 'sides': line_history(app.cfg.data_dir / 'lines.db', gid) if gid.isalnum() else {}}
                elif path.path == '/api/watches':
                    from .linewatch import load_watches
                    result = {'watches': load_watches(app.cfg.data_dir / 'watches.json'),
                              'quiet_hours': getattr(app.cfg, 'quiet_hours', '')}
                elif path.path == '/api/paper':
                    result = app.paper('summary')
                elif path.path == '/api/report':
                    result = app.paper('report')
                elif path.path == '/api/paper.csv':
                    return self.send_data(app.paper('csv').encode(), content_type='text/csv; charset=utf-8',
                                          download='arbwatch-paper-trades.csv')
                elif path.path == '/api/overview':
                    result = app.overview()
                elif path.path in ('/api/history', '/api/samples'):
                    result = app.history(params, path.path.endswith('samples'))
                elif path.path == '/api/reports':
                    result = app.reports(integer(params, 'days', 7, 1, 30))
                elif path.path == '/api/bets':
                    from .balances import load as real_cash
                    result = app.ledger('list', bool(integer(params, 'archived', 0, 0, 1)),
                                        real_cash(app.cfg.data_dir))
                elif path.path == '/api/journal':
                    result = app.journal(bool(integer(params, 'archived', 0, 0, 1)))
                elif path.path.startswith(('/api/opportunities/', '/api/samples/')):
                    result = app.detail(int(path.path.rsplit('/', 1)[1]), path.path.startswith('/api/samples/'))
                    if result is None:
                        return self.send_data({'error': 'Record not found'}, 404)
                elif path.path == '/api/export':
                    data = app.reports(integer(params, 'days', 7, 1, 30))
                    buffer = StringIO(newline=''); writer = csv.writer(buffer)
                    writer.writerow(['day_utc','scans','game_evaluations','eligible_evaluations','preliminary_evaluations','confirmed_evaluations','recorded_opportunities','delivered_alerts','degraded_scans'])
                    alerts = {r['day']: r for r in data['alerts']}
                    for row in data['daily']:
                        a = alerts.get(row['day'], {})
                        writer.writerow([row['day'], row['scans'], row['evaluations'], row['eligible'], row['preliminary'], row['confirmed'], a.get('recorded', 0), a.get('delivered', 0), row['degraded']])
                    return self.send_data(buffer.getvalue().encode(), content_type='text/csv; charset=utf-8', download='arbwatch-daily-report.csv')
                else:
                    return self.send_data({'error': 'Not found'}, 404)
                self.send_data(result)
            except (ValueError, TypeError):
                self.send_data({'error': 'Invalid request'}, 400)
            except (OSError, sqlite3.Error):
                self.send_data({'error': 'Local data temporarily unavailable'}, 503)

        def do_POST(self):
            if not self.permitted():
                return
            if not secrets.compare_digest(self.headers.get('X-Arbwatch-CSRF', ''), app.csrf):
                return self.send_data({'error': 'Refresh the dashboard before saving'}, 403)
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if self.headers.get('Content-Type') != 'application/json' or not 0 < length <= 12000:
                    return self.send_data({'error': 'Expected bounded JSON request'}, 400)
                raw = json.loads(self.rfile.read(length))
                path = urlsplit(self.path).path
                if path == '/api/scan':
                    result = app.scan_now(getattr(app, 'tracker_factory', None))
                elif path == '/api/whales':
                    result = app.whales(raw)
                elif path == '/api/watches':
                    from .linewatch import add_watch
                    try:
                        result = {'ok': True, 'watch': add_watch(app.cfg.data_dir / 'watches.json', raw)}
                    except ValueError as exc:
                        return self.send_data({'error': str(exc)}, 400)
                elif path.startswith('/api/watches/') and path.endswith('/remove'):
                    from .linewatch import remove_watch
                    result = {'ok': remove_watch(app.cfg.data_dir / 'watches.json', path.split('/')[3][:32])}
                elif path == '/api/paper/reset':
                    result = app.paper('reset', raw)
                elif path == '/api/paper/rebalance':
                    moved = app.paper('rebalance')
                    result = app.paper('summary') if isinstance(moved, list) else moved
                elif path == '/api/bets':
                    result = app.ledger('save_bet', raw)
                elif path.startswith('/api/bets/'):
                    parts = path.split('/')
                    oid = int(parts[3])
                    if len(parts) == 5 and parts[4] == 'archive':
                        result = app.ledger('archive_bet', oid, raw.get('archived'))
                    elif len(parts) == 4:
                        result = app.ledger('save_bet', raw, oid)
                    else:
                        return self.send_data({'error': 'Not found'}, 404)
                elif path == '/api/bankroll':
                    result = app.ledger('add_transaction', raw)
                elif path.startswith('/api/bankroll/') and path.endswith('/remove'):
                    result = app.ledger('remove_transaction', int(path.split('/')[3]))
                elif path == '/api/journal':
                    result = app.save_journal(raw)
                elif path.startswith('/api/journal/'):
                    parts = path.split('/')
                    oid = int(parts[3])
                    if len(parts) == 5 and parts[4] == 'archive':
                        result = app.archive(oid, raw.get('archived'))
                    elif len(parts) == 4:
                        result = app.save_journal(raw, oid)
                    else:
                        return self.send_data({'error': 'Not found'}, 404)
                else:
                    return self.send_data({'error': 'Not found'}, 404)
                self.send_data(result)
            except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
                self.send_data({'error': 'Invalid entry. Check dates, quantities, prices and closing proceeds.'}, 400)
            except sqlite3.Error:
                self.send_data({'error': 'Journal busy; please try again'}, 503)

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    return server


def serve(cfg, port=8765):
    server = make_server(cfg, port)
    previous = {}
    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, stop)
        print(f'Arbwatch dashboard: http://127.0.0.1:{server.server_port}', flush=True)
        server.serve_forever(poll_interval=.25)
    finally:
        server.server_close()
        for sig, original in previous.items():
            signal.signal(sig, original)
    return 0
