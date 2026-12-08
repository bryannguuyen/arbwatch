"""source = "all": the direct feed and the Odds API feed alert side by side."""
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from arbwatch import arbscan
from arbwatch.config import load
from arbwatch.notify import message
from arbwatch.oddsapi import OddsSettings, groups, load_settings
from arbwatch.store import Store

from test_oddsapi import KEY, NOW, FakeClient, events, find


class FakeLive:
    """Stands in for the direct Kalshi/Polymarket/Novig tracker: no games right now."""

    def __init__(self, *args, **kwargs):
        self.proposals, self.matches, self.invalidated_keys = [], [], set()
        self.report = {'state': 'idle', 'scope': 'nba', 'matched_games': 0, 'markets_received': 0,
                       'discovery_at': None, 'alert_blockers': {}, 'conditional_alerts_enabled': True,
                       'eligible_games_at_evaluation': 0, 'preliminary_opportunities': 0}

    def poll(self):
        return []

    def confirmed_candidates(self):
        return []


class Config(unittest.TestCase):
    def write(self, d, text):
        path = Path(d) / 'config.toml'
        path.write_text(text)
        return path

    def test_all_needs_key_and_loads(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                load(self.write(d, 'source = "all"\npoll_seconds = 5\n'))
            cfg = load(self.write(d, f'source = "all"\npoll_seconds = 5\n[oddsapi]\napi_key = "{KEY}"\n'
                                     '[oddsapi.max_stake]\nprophetx = "250"\n'))
            self.assertEqual(cfg.source, 'all')
            self.assertEqual(cfg.oddsapi.max_stake, {'prophetx': Decimal('250')})
            with self.assertRaises(ValueError):
                load(self.write(d, 'source = "all"\npoll_seconds = 2\n'
                                   f'[oddsapi]\napi_key = "{KEY}"\n'))

    def test_max_stake_rejections(self):
        for caps in ({'fanduel': '50'}, {'novig': '0'}, {'novig': 1.5}, 'x'):
            with self.subTest(caps=caps), self.assertRaises(ValueError):
                load_settings({'api_key': KEY, 'max_stake': caps}, required=True)


class StakeCaps(unittest.TestCase):
    def setUp(self):
        found, _ = groups(events(), OddsSettings())
        self.group = find(found, 'nba1', 'h2h')

    def test_feed_limit_is_reported_in_alert(self):
        arb = arbscan.find_arb(self.group, arbscan.Settings(), Decimal('100'), NOW)
        self.assertEqual(arb.capped_by, 'novig')
        self.assertEqual(arb.cap_limit, Decimal('30'))
        body, _ = message(arb.payload())
        self.assertIn("Stake capped by Novig's $30.00 limit", body)

    def test_own_cap_is_tighter_than_feed_limit(self):
        settings = arbscan.Settings(max_stake={'kalshi': Decimal('10')})
        arb = arbscan.find_arb(self.group, settings, Decimal('100'), NOW)
        legs = {leg.quote.venue: leg for leg in arb.legs}
        self.assertEqual(arb.capped_by, 'kalshi')
        self.assertLessEqual(legs['kalshi'].stake, Decimal('10'))
        for leg in arb.legs:  # Still an equal-payout split.
            self.assertGreaterEqual(leg.payout, arb.cost)

    def test_no_cap_line_when_budget_binds(self):
        arb = arbscan.find_arb(self.group, arbscan.Settings(), Decimal('5'), NOW)
        self.assertIsNone(arb.capped_by)
        self.assertNotIn('capped', message(arb.payload())[0])


class StoreScopes(unittest.TestCase):
    def test_feeds_never_retire_each_others_alerts(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'db.sqlite')
            with store.db:
                store.db.execute("INSERT INTO signals VALUES ('direct1',1,0,'1')")
                store.db.execute("INSERT INTO signals VALUES ('odds:abc',1,0,'1')")
            store.deactivate_missing(set(), scope='odds')
            active = dict(store.db.execute('SELECT key, active FROM signals'))
            self.assertEqual(active, {'direct1': 1, 'odds:abc': 0})
            with store.db:
                store.db.execute("UPDATE signals SET active=1")
            store.deactivate_missing(set(), scope='direct')
            active = dict(store.db.execute('SELECT key, active FROM signals'))
            self.assertEqual(active, {'direct1': 0, 'odds:abc': 1})
            store.close()


class ConcurrentScans(unittest.TestCase):
    def test_second_process_waits_while_a_scan_is_running(self):
        from arbwatch.engine import Limits
        from arbwatch.oddsapi import OddsTracker
        with tempfile.TemporaryDirectory() as d:
            settings = OddsSettings(api_key=KEY, sports=('upcoming',))
            other = OddsTracker(settings, Limits(), Path(d), FakeClient(events()), clock=lambda: NOW)
            seen = []

            class Racing(FakeClient):
                def get(self, path, params):
                    # The dashboard's Scan now lands while the tracker's call is in flight.
                    seen.append(other.poll(manual=True) or other.report.get('waiting'))
                    return super().get(path, params)

            OddsTracker(settings, Limits(), Path(d), Racing(events()), clock=lambda: NOW).poll()
            self.assertEqual(seen, ['scanned_under_a_minute_ago'])
            self.assertEqual(other.client.calls, [])


class ScanNowOnly(unittest.TestCase):
    def test_tracker_never_scans_on_its_own(self):
        from arbwatch.engine import Limits
        from arbwatch.oddsapi import OddsTracker
        with tempfile.TemporaryDirectory() as d:
            settings = OddsSettings(api_key=KEY, sports=('upcoming',), auto_scan=False, alerts=True)
            client = FakeClient(events())
            t = OddsTracker(settings, Limits(min_profit=Decimal('0.5')), Path(d), client, clock=lambda: NOW)
            self.assertEqual(t.poll(), [])
            self.assertEqual(client.calls, [])
            self.assertEqual(t.report['waiting'], 'scan_now_only')
            self.assertEqual(len(t.poll(manual=True)), 1)
            self.assertIsNone(t.report['next_call_at'])
        self.assertFalse(load_settings({'api_key': KEY, 'auto_scan': False}, required=True).auto_scan)
        with self.assertRaises(ValueError):
            load_settings({'api_key': KEY, 'auto_scan': 'no'}, required=True)

    def test_scan_now_alerts_phone_once(self):
        from arbwatch.dashboard import Application
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {}, clear=True):
            path = Path(d) / 'config.toml'
            path.write_text('source = "all"\nrole = "primary"\npoll_seconds = 5\n'
                            '[notifications]\nntfy_url = "https://ntfy.sh/test-topic"\nauth_mode = "anonymous"\n'
                            f'[oddsapi]\napi_key = "{KEY}"\nsports = ["upcoming"]\nalerts = true\n'
                            'auto_scan = false\nmax_quote_age_seconds = 600\n')
            cfg = load(path)
            cfg.data_dir.mkdir(parents=True, exist_ok=True)
            Store(cfg.data_dir / 'arbwatch.db').close()
            app = Application(cfg)
            sent = []
            with mock.patch('arbwatch.oddsapi.Client', return_value=FakeClient(events())), \
                    mock.patch('arbwatch.notify.send', lambda url, env, payload, auth_mode: sent.append(payload)), \
                    mock.patch('arbwatch.oddsapi.time.time', return_value=NOW):
                first = app.scan_now()
                self.assertEqual(first['alerts_sent'], 1)
                self.assertEqual(sent[0]['kind'], 'ODDS_ARB')
            with mock.patch('arbwatch.oddsapi.Client', return_value=FakeClient(events())), \
                    mock.patch('arbwatch.notify.send', lambda url, env, payload, auth_mode: sent.append(payload)), \
                    mock.patch('arbwatch.oddsapi.time.time', return_value=NOW + 120):
                # Same arb a couple of minutes later: no repeat ping.
                self.assertEqual(app.scan_now()['alerts_sent'], 0)
            self.assertEqual(len(sent), 1)


class RunAll(unittest.TestCase):
    def test_run_once_alerts_odds_arb_alongside_direct_feed(self):
        from contextlib import redirect_stdout
        from arbwatch.cli import main
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.toml'
            path.write_text('source = "all"\nrole = "primary"\npoll_seconds = 5\n'
                            '[live]\nalert_policy = "conditional"\nfee_profile = "standard_direct"\n'
                            'novig = true\nnovig_alerts = true\n'
                            '[notifications]\nntfy_url = "https://ntfy.sh/test-topic"\nauth_mode = "anonymous"\n'
                            f'[oddsapi]\napi_key = "{KEY}"\nsports = ["upcoming"]\n'
                            'max_quote_age_seconds = 600\nalerts = true\n')
            out, sent = io.StringIO(), []
            with mock.patch.dict(os.environ, {}, clear=True), \
                    mock.patch('arbwatch.oddsapi.Client', return_value=FakeClient(events())), \
                    mock.patch('arbwatch.live.LiveTracker', FakeLive), \
                    mock.patch('arbwatch.cli.send', lambda url, env, payload, auth_mode: sent.append(payload)), \
                    mock.patch('arbwatch.oddsapi.time.time', return_value=NOW), redirect_stdout(out):
                self.assertEqual(main(['check', '--config', str(path)]), 0)
                self.assertEqual(main(['run', '--once', '--config', str(path)]), 0)
            text = out.getvalue()
            self.assertIn('direct Kalshi/Polymarket alerts ON', text)
            self.assertIn('Novig alerts ON', text)
            self.assertEqual([p['kind'] for p in sent], ['ODDS_ARB'])
            self.assertEqual(sent[0]['capped_by'], 'novig')
            status = json.loads((Path(d) / 'data' / 'status.json').read_text())
            self.assertEqual(status['source'], 'all')
            self.assertEqual(status['oddsapi']['arbs_found'], 1)
            self.assertNotIn(KEY, text)


if __name__ == '__main__':
    unittest.main()
