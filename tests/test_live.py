from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal as D
from io import StringIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error

from arbwatch.config import load
from arbwatch.discovery import match_nba, polymarket_identity, rule_blockers, rule_fingerprint
from arbwatch.engine import Limits, scan
from arbwatch.fees import estimated_fees, kalshi_coefficient, polymarket_coefficient
from arbwatch.live import LiveSettings, LiveTracker, PublicClient, pages
from arbwatch.marketdata import BASES, Response, normalize
from arbwatch.models import Level

FIXTURE = Path(__file__).parent / 'fixtures/nba_live.json'


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.f = json.loads(FIXTURE.read_text())
        self.now = self.f['captured_at']
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.failed = set()
        self.calls = []

    def response(self, url, data):
        return Response(url, self.now, self.now, json.dumps(data))

    def fetch(self, url):
        self.calls.append(url)
        if any(fragment in url for fragment in self.failed):
            raise OSError('Simulated network outage')
        if '/events/fee_changes' in url:
            return self.response(url, {'event_fee_changes': self.f['fee_changes'], 'cursor': ''})
        if '/series/' in url:
            return self.response(url, {'series': self.f['series']})
        if '/markets?' in url:
            return self.response(url, {'markets': [self.f['kalshi']], 'cursor': ''})
        if '/leagues/' in url:
            return self.response(url, {'events': [{'active': True, 'closed': False,
                'archived': False, 'markets': [self.f['polymarket_us']]}]})
        venue = 'kalshi' if url.startswith(BASES['kalshi']) else 'polymarket_us'
        raw = self.f['responses'][venue]
        return Response(**{**raw, 'url': url})

    def tracker(self, settings=None):
        return LiveTracker(settings or LiveSettings(), Limits(), self.path,
                           threading.Event(), self.fetch, lambda: self.now)

    def matched(self, k=None, p=None):
        return match_nba([k or self.f['kalshi']], [p or self.f['polymarket_us']], self.now, 48, 20)[0]

    def test_real_fixture_match_preserves_side_identity_and_rules_gate(self):
        m = self.matched()[0]
        self.assertTrue(m.kalshi['ticker'].endswith('-' + m.long_team))
        self.assertNotEqual(m.long_team, m.short_team)
        self.assertEqual(rule_blockers(m.kalshi, m.polymarket), ['independent_fair_price_settlement'])
        original = m.rules_fingerprint
        p = deepcopy(m.polymarket)
        p['description'] += ' New clarification.'
        self.assertNotEqual(original, rule_fingerprint(m.kalshi, p))

    def test_wrong_team_date_label_and_market_type_never_match(self):
        for field, value in [('yes_sub_title', 'Wrong team'), ('market_type', 'scalar'),
                              ('status', 'closed'), ('notional_value_dollars', '100'),
                              ('ticker', self.f['kalshi']['ticker'].replace('26NOV13', '26NOV12'))]:
            k = deepcopy(self.f['kalshi']); k[field] = value
            with self.subTest(field=field):
                self.assertEqual(self.matched(k=k), [])
        for field, value in [('marketType', 'spread'), ('sportsMarketType', 'basketball_first_half_winner'),
                              ('gameStartTime', '2026-12-01T00:00:00Z'), ('active', 'true')]:
            p = deepcopy(self.f['polymarket_us']); p[field] = value
            self.assertEqual(self.matched(p=p), [])

    def test_duplicate_identities_and_sides_are_rejected(self):
        k, p = self.f['kalshi'], self.f['polymarket_us']
        for ks, ps in (([k, k], [p]), ([k], [p, p])):
            matches, stats = match_nba(ks, ps, self.now, 48, 20)
            self.assertEqual(matches, [])
            self.assertEqual(stats['ambiguous_games'], 1)
        p = deepcopy(p); p['marketSides'][0]['long'] = p['marketSides'][1]['long']
        with self.assertRaises(ValueError):
            polymarket_identity(p)

    def test_tipoff_and_horizon_are_enforced(self):
        m = self.matched()[0]
        self.assertEqual(match_nba([m.kalshi], [m.polymarket], m.start_at, 48, 20)[0], [])
        self.assertEqual(match_nba([m.kalshi], [m.polymarket], m.start_at - 49 * 3600, 48, 20)[0], [])

    def test_in_play_keeps_started_games_for_a_few_hours(self):
        m = self.matched()[0]
        args = ([m.kalshi], [m.polymarket], m.start_at + 3600, 48, 20)
        self.assertEqual(match_nba(*args)[0], [])
        self.assertEqual(len(match_nba(*args, since_seconds=4 * 3600)[0]), 1)
        self.assertEqual(match_nba([m.kalshi], [m.polymarket], m.start_at + 5 * 3600, 48, 20,
                                   since_seconds=4 * 3600)[0], [])

    def test_start_blockers_pregame_vs_in_play(self):
        m = self.matched()[0]
        off = self.tracker()
        on = self.tracker(LiveSettings(in_play=True))
        for t, delta, blocked in ((off, -3600, False), (off, -30, True), (off, 3600, True),
                                  (on, -3600, False), (on, -30, True), (on, 60, True), (on, 3600, False)):
            with self.subTest(in_play=t.settings.in_play, delta=delta):
                self.assertEqual(bool(t.start_blockers(m, m.start_at + delta)), blocked)

    def test_poll_fetches_real_books_without_creating_eligible_candidates(self):
        t = self.tracker()
        books = t.poll()
        self.assertEqual(t.report['matched_games'], 1)
        self.assertEqual(t.report['markets_received'], 2)
        self.assertEqual(len(books), 4)
        self.assertEqual(scan(books, Limits(), self.now), [])
        self.assertTrue(all(not b.rules_verified and b.fee_per_contract is None for b in books))
        self.assertEqual(t.report['games'][0]['fee_coefficients'], {'kalshi': '0.07', 'polymarket_us': '0.095'})
        self.assertFalse(t.report['games'][0]['alert_eligible'])
        self.assertEqual(json.loads((self.path / 'live.json').read_text())['kind'], 'LIVE_REST_RESEARCH')

    def test_old_exchange_timestamp_is_never_refreshed(self):
        t = self.tracker()
        original = json.loads(self.f['responses']['polymarket_us']['body'])['marketData']['transactTime']
        books = t.poll()
        observed = next(b.observed_at for b in books if b.venue == 'polymarket_us')
        self.now += 10
        books2 = t.poll()
        self.assertEqual(next(b.observed_at for b in books2 if b.venue == 'polymarket_us'), observed)
        self.assertIn('polymarket_us_http_freshness_unknown', t.report['games'][0]['alert_blockers'])
        self.assertIn(original, (self.path / 'live-raw.json').read_text())

    def test_outage_clears_failed_books_and_recovers_without_old_merge(self):
        t = self.tracker(); t.poll()
        self.failed.add('/book')
        books = t.poll()
        self.assertEqual(t.report['state'], 'degraded')
        self.assertTrue(all(b.venue == 'kalshi' for b in books))
        self.assertEqual(t.report['games'][0]['comparisons'], [])
        raw = json.loads((self.path / 'live-raw.json').read_text())
        self.assertFalse(any(k.endswith('polymarket_us') for k in raw['responses']))
        self.failed.clear()
        self.assertEqual(len(t.poll()), 4)
        self.assertEqual(t.report['state'], 'ok')

    def test_suspension_and_empty_book_block_comparisons(self):
        d = json.loads(self.f['responses']['polymarket_us']['body'])
        d['marketData']['state'] = 'MARKET_STATE_SUSPENDED'
        d['marketData']['offers'] = []
        self.f['responses']['polymarket_us']['body'] = json.dumps(d)
        t = self.tracker(); books = t.poll()
        blockers = t.report['games'][0]['alert_blockers']
        self.assertIn('polymarket_us_not_tradable', blockers)
        self.assertEqual(t.report['games'][0]['quotes']['polymarket_us']['asks']['yes']['quantity'], 0)
        self.assertEqual(scan(books, Limits(), self.now), [])

    def test_discovery_failure_invalidates_previous_matches(self):
        t = self.tracker(); t.poll()
        self.now += 61
        self.failed.add('/leagues/')
        self.assertEqual(t.poll(), [])
        self.assertEqual(t.report['matched_games'], 0)
        self.assertEqual(t.report['alert_blockers'], {'discovery_unavailable': 1})
        self.assertEqual(t.report['games'], [])
        self.failed.clear(); self.now += 61
        self.assertEqual(len(t.poll()), 4)

    def test_game_leaves_watchlist_at_tipoff_without_discovery(self):
        t = self.tracker(); t.poll()
        self.now = t.matches[0].start_at
        t.next_discovery = self.now + 60
        self.calls.clear()
        self.assertEqual(t.poll(), [])
        self.assertEqual(self.calls, [])
        self.assertEqual(t.report['state'], 'idle')

    def test_unknown_fees_do_not_become_zero_or_a_net_profit(self):
        del self.f['polymarket_us']['feeCoefficient']
        t = self.tracker(); t.poll()
        game = t.report['games'][0]
        self.assertIn('fee_schedule_unknown', game['alert_blockers'])
        self.assertTrue(all(c['estimated_net_if_normal_settlement'] is None for c in game['comparisons']))

    def test_pagination_and_repeated_cursor_fail_closed(self):
        def fetch(url):
            data = {'markets': [{'page': 2}], 'cursor': ''} if 'cursor=next' in url else {
                'markets': [{'page': 1}], 'cursor': 'next'}
            return self.response(url, data)
        self.assertEqual(len(pages(fetch, 'https://example.test/list', 'markets', cursor=True, size=1)), 2)
        with self.assertRaises(ValueError):
            pages(lambda url: self.response(url, {'markets': [], 'cursor': 'same'}),
                  'https://example.test/list', 'markets', cursor=True, size=1)
        with self.assertRaises(ValueError):
            pages(lambda url: self.response(url, {'markets': [{'id': 1}]}),
                  'https://example.test/list', 'markets', cursor=False, size=1)

    def test_429_backoff_prevents_immediate_retry(self):
        client = PublicClient(threading.Event())
        err = urllib.error.HTTPError(BASES['kalshi'], 429, 'limited', {'Retry-After': '60'}, None)
        with patch('arbwatch.live.get_public', side_effect=err) as fetch:
            for _ in range(2):
                with self.assertRaises(OSError):
                    client(BASES['kalshi'] + '/markets')
            self.assertEqual(fetch.call_count, 1)

    def test_fee_curve_depth_and_rounding(self):
        raw = self.f['responses']['kalshi']
        m = self.response('metadata', {'market': self.f['kalshi']})
        b = normalize('kalshi', self.f['kalshi']['ticker'], m, Response(**raw))[0]
        b = replace(b, levels=(Level(D('0.10'), 50), Level(D('0.50'), 50)))
        self.assertEqual(estimated_fees(b, D('0.07'), 100)[100], D('1.19'))
        b = replace(b, levels=(Level(D('0.5'), 100),))
        self.assertEqual(estimated_fees(b, D('0.07'), 100)[100], D('1.75'))
        self.assertEqual(estimated_fees(replace(b, venue='polymarket_us', market_url=None), D('0.095'), 100)[100], D('2.38'))
        self.assertEqual(estimated_fees(replace(b, venue='polymarket_us', market_url=None), D('0.10'), 1)[1], D('0.02'))

    def test_fee_overrides_effective_time_clear_and_unknown(self):
        series = self.f['series']; event = self.f['kalshi']['event_ticker']
        override = {'event_ticker': event, 'scheduled_ts': '2026-01-01T00:00:00Z',
                    'fee_type_override': 'quadratic', 'fee_multiplier_override': 2}
        self.assertEqual(kalshi_coefficient(series, [override], event, self.now), D('.14'))
        override['scheduled_ts'] = '2099-01-01T00:00:00Z'
        self.assertEqual(kalshi_coefficient(series, [override], event, self.now), D('.07'))
        override['scheduled_ts'] = '2026-01-01T00:00:00Z'
        override.update(fee_type_override=None, fee_multiplier_override=None)
        self.assertEqual(kalshi_coefficient(series, [override], event, self.now), D('.07'))
        with self.assertRaises(ValueError):
            kalshi_coefficient({**series, 'fee_type': 'new_model'}, [], event, self.now)
        with self.assertRaises(ValueError):
            polymarket_coefficient({})

    def test_live_config_rejects_unbounded_settings(self):
        p = self.path / 'config.toml'
        for options in ['poll_seconds=1', 'poll_seconds=5\n[live]\nmax_games=true',
                        'poll_seconds=5\n[live]\nmax_games=100', 'poll_seconds=5\n[live]\ndiscovery_seconds=1']:
            p.write_text('source="live"\n' + options)
            with self.assertRaises(ValueError):
                load(p)

    def test_live_daemon_cannot_send_a_blocked_price_comparison(self):
        from arbwatch.cli import run
        # A deliberately attractive spread must STILL not bypass research gates.
        k = json.loads(self.f['responses']['kalshi']['body'])
        k['orderbook_fp'] = {'yes_dollars': [['0.20', '100']], 'no_dollars': [['0.70', '100']]}
        pm = json.loads(self.f['responses']['polymarket_us']['body'])
        pm['marketData']['bids'] = [{'px': {'value': '0.60', 'currency': 'USD'}, 'qty': '100'}]
        pm['marketData']['offers'] = [{'px': {'value': '0.61', 'currency': 'USD'}, 'qty': '100'}]
        self.f['responses']['kalshi']['body'] = json.dumps(k)
        self.f['responses']['polymarket_us']['body'] = json.dumps(pm)
        p = self.path / 'config.toml'
        p.write_text('source="live"\nrole="primary"\npoll_seconds=5\n[notifications]\nntfy_url="https://ntfy.sh/test"')
        t = self.tracker()
        with patch('arbwatch.live.LiveTracker', return_value=t), patch('arbwatch.cli.send') as sender:
            with redirect_stdout(StringIO()):
                self.assertEqual(run(load(p), once=True), 0)
            sender.assert_not_called()
        self.assertTrue(any(c['meets_price_thresholds'] for c in t.report['games'][0]['comparisons']))

    def test_live_delivery_test_does_not_claim_demo(self):
        from arbwatch.notify import send_test
        with patch('arbwatch.notify.publish') as publisher:
            send_test('https://ntfy.sh/test', 'TOKEN', source='live')
        body = publisher.call_args.args[2]
        self.assertIn('Live public prices', body)
        self.assertNotIn('fictional', body)
