from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal as D
import http.client
import json
from pathlib import Path
import plistlib
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

from arbwatch.config import load
from arbwatch.dashboard import Application, make_server
from arbwatch.engine import Limits, scan
from arbwatch.history import History, unpack
from arbwatch.journal import metrics, validate
from arbwatch.models import Level
from arbwatch.sources import demo
from arbwatch.store import Store
from scripts.service import mac_plist, windows_xml


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        config = self.path / 'config.toml'
        config.write_text('source="live"\npoll_seconds=5\n[notifications]\nntfy_url="https://ntfy.sh/private-topic-test"\n')
        self.cfg = load(config)
        self.app = Application(self.cfg)
        self.now = time.time()

    def entry(self, **changes):
        at = datetime.fromtimestamp(self.now - 60, timezone.utc).isoformat()
        return dict(title='Test position', notes='', kind='actual', status='closed',
                    yes_venue='kalshi', no_venue='polymarket_us', yes_quantity='10', no_quantity='10',
                    yes_price='.3', no_price='.4', fees='.2', exit_fees='.1', proceeds='10',
                    opened_at=at, closed_at=at, **changes)

    def test_manual_pnl_precision_edit_archive_and_simulation_separation(self):
        raw = self.entry()
        saved = self.app.save_journal(raw)
        self.assertEqual(D(saved['realized_pnl']), D('2.7'))
        raw['fees'] = '.4'
        self.app.save_journal(raw, saved['id'])
        self.assertEqual(self.app.overview()['journal']['realized_pnl'], '2.5')
        raw['kind'] = 'simulation'; raw['proceeds'] = '1000'
        self.app.save_journal(raw)
        self.assertEqual(self.app.overview()['journal']['realized_pnl'], '2.5')
        self.app.archive(saved['id'], True)
        self.assertIsNone(self.app.overview()['journal']['realized_pnl'])
        self.assertEqual(self.app.journal(archived=True)['items'][0]['id'], saved['id'])
        self.app.archive(saved['id'], False)
        self.assertEqual(self.app.overview()['journal']['closed_actual'], 1)
        with closing(self.app.connect()) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM journal_revisions').fetchone()[0], 3)

    def test_invalid_fills_dates_and_unknown_realized_results(self):
        base = self.entry()
        for change in ({'yes_price':'1.01'}, {'fees':'NaN'}, {'no_quantity':'-1'},
                       {'kind':'guaranteed'}, {'opened_at':'2039-01-01T00:00:00Z'},
                       {'closed_at':'2000-01-01T00:00:00Z'}, {'yes_quantity':'0','no_quantity':'0'},
                       {'status':'open','proceeds':'10'}, {'opened_at':'2026-01-01T00:00:00'}):
            with self.subTest(change=change), self.assertRaises((ValueError, ArithmeticError)):
                validate({**base, **change}, self.now)
        entry = validate({**base,'status':'open','proceeds':'0','exit_fees':'0','no_quantity':'4'}, self.now)
        self.assertIsNone(metrics(entry)['realized_pnl'])
        self.assertEqual(metrics(entry)['unmatched_quantity'], '6')

    def test_health_history_filters_and_no_secret_exposure(self):
        self.assertTrue(self.app.overview()['stale'])
        (self.cfg.data_dir/'status.json').write_text(json.dumps({'state':'ok','heartbeat_at':self.now,'source':'live'}))
        self.assertFalse(self.app.overview()['stale'])
        self.assertNotIn('private-topic', json.dumps(self.app.overview(), default=str))
        store=Store(self.app.path)
        try:
            store.record(scan(demo(self.now), Limits(), self.now), self.now, 60, D(1))
        finally:store.close()
        self.assertEqual(self.app.history({'kind':['conditional']})['total'], 0)
        self.assertEqual(self.app.history({'kind':['simulation']})['total'], 1)
        self.assertEqual(self.app.reports(7)['alerts'], [])
        self.assertIsNone(self.app.detail(999))

    def test_http_boundary_and_journal_roundtrip(self):
        server=make_server(self.cfg, 0)
        thread=threading.Thread(target=server.serve_forever, daemon=True);thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(2)))
        port=server.server_port
        def request(method, path, body=None, headers=None):
            with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=3)) as client:
                data=None if body is None else json.dumps(body)
                client.request(method,path,data,headers or {})
                response=client.getresponse();return response.status,response.getheaders(),response.read()
        code,headers,body=request('GET','/')
        self.assertEqual(code,200);self.assertIn(b'Market overview',body)
        self.assertIn('Content-Security-Policy',dict(headers))
        self.assertEqual(request('GET','/api/overview',headers={'Host':'evil.example'})[0],403)
        self.assertEqual(request('GET','/api/journal',headers={'Origin':'https://evil.example'})[0],403)
        self.assertEqual(request('GET','/api/session',headers={'Sec-Fetch-Site':'cross-site'})[0],403)
        self.assertEqual(request('GET','/../config.toml')[0],404)
        self.assertEqual(request('POST','/api/journal',self.entry(),{'Content-Type':'application/json'})[0],403)
        token=json.loads(request('GET','/api/session')[2])['csrf']
        headers={'Content-Type':'application/json','X-Arbwatch-CSRF':token,'Origin':f'http://127.0.0.1:{port}'}
        code,_,body=request('POST','/api/journal',self.entry(),headers)
        self.assertEqual(code,200);self.assertEqual(json.loads(body)['realized_pnl'],'2.7')
        self.assertEqual(len(json.loads(request('GET','/api/journal')[2])['items']),1)
        self.assertEqual(request('POST','/api/trade',{},headers)[0],404)
        code,_,body=request('GET','/api/export?days=7')
        self.assertEqual(code,200);self.assertTrue(body.startswith(b'day_utc,scans'))

    def test_dashboard_service_is_independent_from_scanner(self):
        p=plistlib.loads(mac_plist(Path('/python'),Path('/config'),component='dashboard'))
        self.assertEqual(p['Label'],'com.arbwatch.dashboard')
        self.assertIn('dashboard',p['ProgramArguments'])
        self.assertNotIn('run',p['ProgramArguments'])
        xml=windows_xml(Path('python'),Path('config'),'user',component='dashboard').decode('utf-16')
        self.assertIn('dashboard',xml)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name)/'data.db');self.addCleanup(self.store.close)
        self.history=History(self.store.db)
        self.game={'key':'game','title':'Sample game','evaluated_at':1006,'rules_fingerprint':'reviewed',
                   'alert_blockers':[], 'fee_coefficients':{'kalshi':'.07','polymarket_us':'.095'}}
        self.report={'state':'ok','matched_games':1,'markets_received':2,'eligible_games_at_evaluation':1,
                     'preliminary_opportunities':0,'confirmed_opportunities':0,'cycle_seconds':1,
                     'alert_blockers':{},'games':[self.game]}
        grid={'price_ranges':[{'start':'0','end':'1','step':'.01'}]}
        self.match=SimpleNamespace(key='game',rules_fingerprint='reviewed',kalshi=grid)
        self.tracker=SimpleNamespace(report=self.report,matches=[self.match])
        self.books=[SimpleNamespace(venue='kalshi',market_id='k',outcome='yes',levels=(Level(D('.3'),100),)),
                    SimpleNamespace(venue='polymarket_us',market_id='p',outcome='no',levels=(Level(D('.4'),100),))]
        payload={'kind':'CONDITIONAL_OPPORTUNITY','settlement_group':'game','rules_fingerprint':'reviewed',
                 'quantity':10,'rechecked_at':1000,'yes_venue':'kalshi','no_venue':'polymarket_us',
                 'yes_market':'k','no_market':'p'}
        with self.store.db:self.store.db.execute('INSERT INTO observations(created_at,payload) VALUES (?,?)',(1000,json.dumps(payload)))

    def test_followups_original_size_unknown_stale_and_late_sampling(self):
        self.history.record(self.tracker,self.books,Limits(),1006)
        self.game['evaluated_at']=1018;self.game['alert_blockers']=['polymarket_us_snapshot_stale']
        self.history.record(self.tracker,self.books,Limits(),1018)
        self.game['evaluated_at']=1080;self.game['alert_blockers']=[]
        self.history.record(self.tracker,self.books,Limits(),1080)
        rows=self.store.db.execute('SELECT target_seconds,result,payload FROM followups ORDER BY target_seconds').fetchall()
        self.assertEqual([(r[0],r[1]) for r in rows],[(5,'available'),(15,'unknown'),(30,'unknown')])
        self.assertEqual(json.loads(rows[0][2])['quantity'],10)
        self.assertEqual(json.loads(rows[0][2])['actual_delay_seconds'],6)
        self.assertIn('Sampling window missed',rows[2][2])

    def test_depth_loss_and_rule_change_are_not_survival(self):
        p=json.loads(self.store.db.execute('SELECT payload FROM observations').fetchone()[0])
        by_book={(b.venue,b.market_id,b.outcome):b for b in self.books}
        self.books[0].levels=(Level(D('.3'),1),)
        self.assertEqual(History.followup(p,self.game,{'game':self.match},by_book,Limits())[0],'faded')
        self.match.rules_fingerprint='changed'
        self.assertEqual(History.followup(p,self.game,{'game':self.match},by_book,Limits())[0],'unknown')

    def test_samples_are_throttled_and_retention_prunes_old_records(self):
        self.history.record(self.tracker,self.books,Limits(),1006)
        self.history.record(self.tracker,self.books,Limits(),1010)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM market_samples').fetchone()[0],1)
        raw=self.store.db.execute('SELECT payload FROM market_samples').fetchone()[0]
        self.assertEqual(unpack(raw)['title'],'Sample game')
        now=1006+31*86400;self.game['evaluated_at']=now
        self.history.record(self.tracker,self.books,Limits(),now)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM scan_cycles').fetchone()[0],1)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM market_samples').fetchone()[0],1)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM observations').fetchone()[0],0)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM followups').fetchone()[0],0)


class ArbBoardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        (self.path / 'config.toml').write_text(
            'source="oddsapi"\npoll_seconds=30\n[oddsapi]\napi_key="secretkey123"\n')
        self.cfg = load(self.path / 'config.toml')
        data = self.cfg.data_dir
        data.mkdir(parents=True, exist_ok=True)
        (data / 'oddsapi.json').write_text(json.dumps({'kind': 'ODDS_API_SCAN', 'state': 'ok',
            'updated_at': time.time(), 'groups': [], 'budget': {'remaining': 480, 'used': 20}}))

    def test_board_api_never_returns_key(self):
        result = Application(self.cfg).odds()
        self.assertNotIn('secretkey123', json.dumps(result))
        self.assertTrue(result['settings']['key_configured'])
        self.assertEqual(result['budget']['remaining'], 480)
        self.assertEqual(result['report']['kind'], 'ODDS_API_SCAN')

    def test_board_is_home_page_for_oddsapi(self):
        server = make_server(self.cfg, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(2)))
        def get(path):
            with closing(http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)) as c:
                c.request('GET', path); r = c.getresponse(); return r.status, r.read()
        code, body = get('/')
        self.assertEqual(code, 200); self.assertIn(b'board.js', body)
        self.assertIn(b'Market overview', get('/classic')[1])
        for asset in ('/board.js', '/board.css', '/tools.js', '/slips.js'):
            self.assertEqual(get(asset)[0], 200)
        code, body = get('/api/odds')
        self.assertEqual(code, 200); self.assertNotIn(b'secretkey123', body)
        code, body = get('/v4/sports')  # Local Odds-API-style feed.
        self.assertEqual(code, 200); self.assertIn(b'basketball_nba', body)
        self.assertEqual(get('/v4/historical/sports/basketball_nba/odds')[0], 422)

    def test_scan_now_runs_one_manual_scan(self):
        app = Application(self.cfg)
        calls = []
        class Fake:
            def __init__(self, *a):
                self.fresh, self.report = False, {}
            def poll(self, manual=False):
                calls.append(manual)
                self.fresh = True
                self.report = {'arbs_found': 1, 'markets_received': 4, 'errors': {}, 'budget': {'remaining': 470}}
        result = app.scan_now(Fake)
        self.assertEqual(calls, [True])
        self.assertEqual(result, {'ok': True, 'line_alerts_sent': 0, 'arbs_found': 1, 'paper_trades': 0, 'markets': 4, 'alerts_sent': 0, 'errors': {}, 'credits_left': 470})
        class Waiting(Fake):
            def poll(self, manual=False):
                self.report = {'waiting': 'daily_credit_cap'}
        self.assertIn('cap', app.scan_now(Waiting)['reason'])

    def test_scan_now_needs_csrf(self):
        server = make_server(self.cfg, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(2)))
        with closing(http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)) as c:
            c.request('POST', '/api/scan', '{}', {'Content-Type': 'application/json'})
            self.assertEqual(c.getresponse().status, 403)

