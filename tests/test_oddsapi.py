"""Odds API adapter and N-venue engine, with mock data only (no network)."""
from decimal import Decimal
import gzip
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.error

from arbwatch import arbscan
from arbwatch.config import load
from arbwatch.engine import Limits
from arbwatch.notify import message
from arbwatch.oddsapi import (Budget, Client, OddsApiError, OddsSettings, OddsTracker,
                              groups, iso_seconds, load_settings, safe_link)

FIXTURE = Path(__file__).parent / 'fixtures' / 'oddsapi_odds.json'
QUOTED_AT = iso_seconds('2026-12-09T18:00:00Z')
NOW = QUOTED_AT + 10
KEY = 'abc123def456abc123def456abc12345'


def events():
    return json.loads(FIXTURE.read_text(), parse_float=str, parse_int=str)


def find(found, event_id, market):
    return next(g for g in found if g.event_id == event_id and g.market == market)


class FakeResponse:
    def __init__(self, body, headers):
        self.body, self.headers = body, headers

    def read(self, n):
        return self.body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeClient:
    def __init__(self, data, remaining=480):
        self.data, self.calls, self.remaining = data, [], remaining

    def get(self, path, params):
        self.calls.append((path, params))
        if path.endswith('/events'):
            games = getattr(self, 'games', {}).get(path.split('/')[3], [])
            return games, {'remaining': self.remaining, 'last': 0}, NOW, NOW
        self.remaining -= 1
        return self.data, {'remaining': self.remaining, 'used': 500 - self.remaining, 'last': 1}, NOW, NOW


class Groups(unittest.TestCase):
    def setUp(self):
        self.found, self.skipped = groups(events(), OddsSettings(markets=('h2h', 'spreads', 'totals'), signal_venues=('fanduel', 'draftkings')))

    def test_ignores_books_not_requested(self):
        venues = {q.venue for g in self.found for q in g.quotes}
        self.assertNotIn('betmgm', venues)

    def test_spreads_group_by_home_line(self):
        g = find(self.found, 'nba1', 'spreads')
        self.assertEqual(g.line, '-4.5')
        self.assertEqual(set(g.outcomes), {'Los Angeles Lakers +4.5', 'Boston Celtics -4.5'})

    def test_totals_and_links(self):
        g = find(self.found, 'nhl1', 'totals')
        self.assertEqual(set(g.outcomes), {'Over 6.5', 'Under 6.5'})
        h2h = find(self.found, 'nba1', 'h2h')
        urls = {(q.venue, q.outcome): q.url for q in h2h.quotes}
        self.assertEqual(urls[('kalshi', 'Los Angeles Lakers')], 'https://kalshi.com/markets/kxnbagame/lal-bos')
        # A link to another website is dropped, never sent in an alert.
        self.assertIsNone(urls[('novig', 'Boston Celtics')])

    def test_safe_link(self):
        self.assertEqual(safe_link('prophetx', 'https://app.prophetx.co/x'), 'https://app.prophetx.co/x')
        for bad in ('http://kalshi.com/x', 'https://kalshi.com.evil.io/x', 'https://u:p@kalshi.com/x',
                    'https://kalshi.com:8443/x', 'https://kalshi.com/a b', None, 5):
            self.assertIsNone(safe_link('kalshi', bad))


class Engine(unittest.TestCase):
    def setUp(self):
        self.found, _ = groups(events(), OddsSettings(markets=('h2h', 'spreads', 'totals')))
        self.settings = arbscan.Settings()

    def test_two_venue_moneyline_arb_with_fees_and_bet_limit(self):
        arb = arbscan.find_arb(find(self.found, 'nba1', 'h2h'), self.settings, Decimal('100'), NOW)
        self.assertIsNotNone(arb)
        legs = {leg.quote.outcome: leg for leg in arb.legs}
        self.assertEqual(legs['Los Angeles Lakers'].quote.venue, 'kalshi')
        self.assertEqual(legs['Boston Celtics'].quote.venue, 'novig')
        # Novig's $30 bet limit caps the Celtics leg and scales the whole arb.
        self.assertLessEqual(legs['Boston Celtics'].stake, Decimal('30'))
        self.assertLess(arb.cost, Decimal('60'))
        self.assertGreater(arb.profit, 0)
        self.assertLess(arb.implied_total, 1)
        # Every outcome pays at least the total staked.
        for leg in arb.legs:
            self.assertGreaterEqual(leg.payout, arb.cost)

    def test_fees_can_remove_an_arb(self):
        g = find(self.found, 'nba1', 'h2h')
        heavy = dict(arbscan.DEFAULT_FEES)
        heavy['kalshi'] = arbscan.FeeModel('binary', Decimal('0.30'), Decimal('0.30'))
        self.assertIsNone(arbscan.find_arb(g, arbscan.Settings(fees=heavy), Decimal('100'), NOW))

    def test_signal_books_are_never_legs(self):
        # FanDuel + DraftKings alone show an "arb" here; they cannot be bet in CA.
        g = find(self.found, 'nfl1', 'h2h')
        self.assertIsNone(arbscan.find_arb(g, self.settings, Decimal('100'), NOW))
        fair = arbscan.fair_probabilities(g, ('fanduel', 'draftkings'), NOW, 60)
        self.assertAlmostEqual(float(sum(fair.values())), 1.0, places=6)

    def test_soccer_moneyline_needs_draw(self):
        g = find(self.found, 'epl1', 'h2h')
        self.assertIn('three_way_draw_missing', arbscan.blockers(g, self.settings, NOW))
        self.assertIsNone(arbscan.find_arb(g, self.settings, Decimal('100'), NOW))

    def test_three_way_arb(self):
        q = lambda venue, outcome, odds: arbscan.Quote(venue, outcome, Decimal(odds), NOW)
        g = arbscan.MarketGroup('e', 'soccer_epl', 'A v B', NOW + 3600, 'h2h', '',
                                ('A', 'B', 'Draw'),
                                (q('kalshi', 'A', '3.2'), q('novig', 'B', '3.4'),
                                 q('prophetx', 'Draw', '3.6'), q('kalshi', 'Draw', '3.0')))
        arb = arbscan.find_arb(g, self.settings, Decimal('100'), NOW)
        self.assertEqual(len(arb.legs), 3)
        # Stakes are floored to cents, so legs never add up past the budget.
        self.assertLessEqual(arb.cost, Decimal('100'))
        self.assertTrue(all(l.stake == l.stake.quantize(Decimal('0.01')) for l in arb.legs))
        self.assertEqual({l.quote.venue for l in arb.legs}, {'kalshi', 'novig', 'prophetx'})
        self.assertGreater(arb.profit, 0)

    def test_stale_quotes_never_count(self):
        g = find(self.found, 'nhl1', 'totals')
        self.assertIsNone(arbscan.find_arb(g, self.settings, Decimal('100'), NOW))
        relaxed = arbscan.Settings(max_quote_age_seconds=3600)
        self.assertIsNotNone(arbscan.find_arb(g, relaxed, Decimal('100'), NOW))

    def test_single_venue_is_not_an_arb(self):
        q = lambda outcome, odds: arbscan.Quote('kalshi', outcome, Decimal(odds), NOW)
        g = arbscan.MarketGroup('e', 'basketball_nba', 't', NOW + 3600, 'h2h', '', ('A', 'B'),
                                (q('A', '3'), q('B', '3')))
        self.assertIsNone(arbscan.find_arb(g, self.settings, Decimal('100'), NOW))

    def test_whole_number_lines_never_arb(self):
        q = lambda venue, outcome, odds: arbscan.Quote(venue, outcome, Decimal(odds), NOW)
        for market, line, outcomes in (('totals', '6', ('Over 6', 'Under 6')),
                                       ('spreads', '-3', ('A +3', 'B -3'))):
            g = arbscan.MarketGroup('e', 'icehockey_nhl', 't', NOW + 3600, market, line, outcomes,
                                    (q('kalshi', outcomes[0], '2.4'), q('prophetx', outcomes[1], '2.4')))
            with self.subTest(market=market):
                self.assertIn('integer_line_push_risk', arbscan.blockers(g, self.settings, NOW))
                self.assertIsNone(arbscan.find_arb(g, self.settings, Decimal('100'), NOW))
        half = arbscan.MarketGroup('e', 'icehockey_nhl', 't', NOW + 3600, 'totals', '6.5',
                                   ('Over 6.5', 'Under 6.5'),
                                   (q('kalshi', 'Over 6.5', '2.4'), q('prophetx', 'Under 6.5', '2.4')))
        self.assertIsNotNone(arbscan.find_arb(half, self.settings, Decimal('100'), NOW))

    def test_in_play_blocked_by_default(self):
        g = find(self.found, 'nba1', 'h2h')
        later = g.commence_at + 60
        self.assertIn('in_play', arbscan.blockers(g, self.settings, later))

    def test_prophetx_fee_on_winnings(self):
        fee = arbscan.DEFAULT_FEES['prophetx']
        self.assertEqual(fee.effective_odds(Decimal('3'), False), Decimal('2.96'))


class Settings(unittest.TestCase):
    def test_defaults_cost_one_credit(self):
        s = load_settings({'api_key': KEY}, required=True)
        self.assertEqual(s.cost_per_cycle, 3)
        self.assertEqual(load_settings({'api_key': KEY, 'sports': ['upcoming']}, required=True).cost_per_cycle, 1)
        # Game lines: exchanges + sharp comparison books (pick'em apps have no game lines).
        self.assertEqual(s.line_bookmakers, ('kalshi', 'polymarket_us', 'novig', 'prophetx', 'fanduel', 'draftkings',
                                             'pinnacle', 'betonlineag'))
        # Props: exchanges + pick'em apps + as many comparison books as fit in 10 (sharpest first).
        self.assertEqual(s.prop_bookmakers, ('kalshi', 'polymarket_us', 'novig', 'prophetx',
                                             'prizepicks', 'underdog', 'pick6', 'parlayplay', 'fanduel', 'draftkings'))
        self.assertEqual(s.book_groups, 1)
        # With no pick'em apps every comparison book fits in prop calls too.
        lean = load_settings({'api_key': KEY, 'dfs_venues': []}, required=True)
        self.assertEqual(len(lean.prop_bookmakers), 8)
        # Past 10 line books, game-line calls cost double.
        big = load_settings({'api_key': KEY, 'signal_venues': ['a%d' % i for i in range(1, 8)]}, required=True)
        self.assertEqual(big.cost_per_sport, 2)
        self.assertEqual(s.book_groups, 1)

    def test_key_hidden_from_repr(self):
        s = load_settings({'api_key': KEY}, required=True)
        self.assertNotIn(KEY, repr(s))
        self.assertNotIn(KEY, repr(Client(KEY)))

    def test_key_from_environment(self):
        with mock.patch.dict(os.environ, {'ARBWATCH_ODDS_API_KEY': KEY}):
            self.assertEqual(load_settings({}, required=True).api_key, KEY)

    def test_rejections(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                load_settings({}, required=True)
        bad = [
            {'bet_venues': ['fanduel']},  # Not legal to bet in California.
            {'bet_venues': ['kalshi'], 'signal_venues': ['kalshi']},
            {'markets': ['player_points']},
            {'signal_venues': ['a%d' % i for i in range(1, 18)]}, {'dfs_venues': ['betr']},
            {'sports': ['upcoming'] * 2},
            {'max_credits_per_day': 1, 'markets': ['h2h', 'totals']},
            {'fees': {'betmgm': '0.1'}},
            {'alerts': 'yes'},
            {'api_key': 'has space'},
            {'surprise': 1},
        ]
        for raw in bad:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                load_settings({'api_key': KEY, **raw}, required=True)

    def test_config_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.toml'
            path.write_text(f'source = "oddsapi"\npoll_seconds = 5\n[oddsapi]\napi_key = "{KEY}"\n'
                            'sports = ["upcoming"]\nmarkets = ["h2h", "totals"]\n[oddsapi.fees]\nnovig = "0.05"\n')
            with mock.patch.dict(os.environ, {}, clear=True):
                cfg = load(path)
            self.assertEqual(cfg.source, 'oddsapi')
            self.assertEqual(cfg.oddsapi.cost_per_cycle, 2)
            self.assertEqual(cfg.oddsapi.fees['novig'].live, Decimal('0.05'))
            self.assertNotIn(KEY, repr(cfg))


class HttpClient(unittest.TestCase):
    def test_key_in_header_not_url_and_gzip(self):
        seen = {}

        def opener(request, timeout):
            seen['url'], seen['headers'] = request.full_url, dict(request.header_items())
            body = gzip.compress(json.dumps([{'key': 'basketball_nba'}]).encode())
            return FakeResponse(body, {'Content-Encoding': 'gzip', 'x-requests-remaining': '499',
                                       'x-requests-used': '1', 'x-requests-last': '0'})

        data, quota, _, _ = Client(KEY, opener).get('/v4/sports/', {})
        self.assertNotIn(KEY, seen['url'])
        self.assertEqual(seen['headers']['X-api-key'], KEY)
        self.assertEqual(data, [{'key': 'basketball_nba'}])
        self.assertEqual(quota, {'remaining': 499, 'used': 1, 'last': 0})

    def test_malformed_reply_is_an_api_error_and_charged(self):
        for body, headers in ((b'{not json', {}), (b'not gzip', {'Content-Encoding': 'gzip'})):
            opener = lambda request, timeout, b=body, h=headers: FakeResponse(b, h)
            with self.subTest(body=body), self.assertRaises(OddsApiError):
                Client(KEY, opener).get('/v4/sports/x/odds/', {})
        with tempfile.TemporaryDirectory() as d:
            calls = []
            client = Client(KEY, lambda request, timeout: calls.append(1) or FakeResponse(b'{oops', {}))
            t = OddsTracker(OddsSettings(api_key=KEY, sports=('upcoming',)), Limits(), Path(d), client,
                            clock=lambda: NOW)
            t.poll()
            t.poll()
            self.assertEqual(len(calls), 1)  # Spaced, not retried on the next poll.
            self.assertEqual(t.budget.state['credits_today'], 1)

    def test_errors_never_include_key(self):
        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 401, 'no', {}, io.BytesIO(b''))

        with self.assertRaises(OddsApiError) as caught:
            Client(KEY, opener).get('/v4/sports/', {})
        self.assertIn('401', str(caught.exception))
        self.assertNotIn(KEY, str(caught.exception))


class Tracking(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.data = Path(self.dir.name)
        self.now = [NOW]

    def tearDown(self):
        self.dir.cleanup()

    def tracker(self, client, **overrides):
        overrides.setdefault('sports', ('upcoming',))
        settings = OddsSettings(api_key=KEY, **overrides)
        limits = Limits(min_profit=Decimal('0.50'), min_roi=Decimal('0.01'))
        return OddsTracker(settings, limits, self.data, client, clock=lambda: self.now[0])

    def test_scan_reports_but_does_not_alert_by_default(self):
        client = FakeClient(events())
        t = self.tracker(client)
        self.assertEqual(t.poll(), [])
        report = json.loads((self.data / 'oddsapi.json').read_text())
        self.assertEqual(report['arbs_found'], 1)
        self.assertIn('oddsapi_alerts_disabled', report['alert_blockers'])
        self.assertEqual(report['groups'][0]['title'], 'Los Angeles Lakers @ Boston Celtics')
        _, params = client.calls[0]
        self.assertEqual(params['bookmakers'], 'kalshi,polymarket_us,novig,prophetx,fanduel,draftkings,'
                                               'pinnacle,betonlineag')
        self.assertNotIn(KEY, (self.data / 'oddsapi.json').read_text())
        # Every quote is saved for the dashboard's odds-by-venue table; only bet venues keep links.
        top = report['groups'][0]
        self.assertEqual(set(top['outcomes']), set(top['best']))
        roles = {q['venue']: q['role'] for q in top['quotes']}
        self.assertEqual(roles.get('kalshi'), 'bet')
        self.assertTrue(all(q['url'] is None for q in top['quotes'] if q['role'] == 'signal'))

    def test_alerts_when_enabled_and_message(self):
        arbs = self.tracker(FakeClient(events()), alerts=True).poll()
        self.assertEqual(len(arbs), 1)
        body, headers = message(arbs[0].payload())
        self.assertIn('Kalshi', body)
        self.assertIn('Novig', body)
        self.assertIn('No orders placed', body)
        actions = json.loads(headers['Actions'])
        # Only the Kalshi link survived; the off-site Novig link was dropped.
        self.assertEqual([a['url'] for a in actions], ['https://kalshi.com/markets/kxnbagame/lal-bos'])

    def test_budget_spacing_survives_restart(self):
        client = FakeClient(events())
        self.tracker(client).poll()
        self.now[0] += 60
        restarted = self.tracker(client)
        self.assertEqual(restarted.poll(), [])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(restarted.report['waiting'], 'waiting_between_calls')
        # The earlier scan stays readable through `markets` after a restart.
        self.assertEqual(json.loads((self.data / 'oddsapi.json').read_text())['kind'], 'ODDS_API_SCAN')
        self.now[0] += 270 * 60
        restarted.poll()
        self.assertEqual(len(client.calls), 2)

    def test_manual_scan_skips_spacing_but_not_cap(self):
        client = FakeClient(events())
        t = self.tracker(client, max_credits_per_day=2)
        t.poll()
        self.now[0] += 30
        t.poll(manual=True)
        self.assertEqual(t.report['waiting'], 'scanned_under_a_minute_ago')
        self.now[0] += 60
        t.poll(manual=True)
        self.assertTrue(t.fresh)
        self.assertEqual(len(client.calls), 2)
        self.now[0] += 120
        # A second tracker (the dashboard) sees spending saved by the first.
        other = self.tracker(client, max_credits_per_day=2)
        other.poll(manual=True)
        self.assertFalse(other.fresh)
        self.assertEqual(other.report['waiting'], 'daily_credit_cap')
        self.assertEqual(len(client.calls), 2)

    def test_failed_manual_scan_keeps_last_board(self):
        self.tracker(FakeClient(events())).poll()
        class Down:
            def get(self, *a):
                raise OddsApiError('Odds API unreachable (URLError)')
        self.now[0] += 120
        t = self.tracker(Down())
        t.poll(manual=True)
        self.assertFalse(t.fresh)
        self.assertIn('unreachable', t.report['waiting'])
        self.assertEqual(json.loads((self.data / 'oddsapi.json').read_text())['arbs_found'], 1)

    def test_daily_cap_and_reserve(self):
        client = FakeClient(events())
        t = self.tracker(client, min_minutes_between_calls=1, max_credits_per_day=2)
        for _ in range(4):
            t.poll()
            self.now[0] += 120
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(t.report['waiting'], 'daily_credit_cap')
        low = FakeClient(events(), remaining=21)
        t2 = OddsTracker(OddsSettings(api_key=KEY, sports=('upcoming',), min_minutes_between_calls=1), Limits(),
                         self.data / 'b', low, clock=lambda: self.now[0])
        t2.poll()
        self.now[0] += 120
        t2.poll()
        self.assertEqual(len(low.calls), 1)
        self.assertEqual(t2.report['waiting'], 'credit_reserve')

    def test_api_error_is_reported_and_spaced(self):
        class Failing:
            calls = 0

            def get(self, path, params):
                Failing.calls += 1
                raise OddsApiError('Odds API HTTP 401: the key was rejected (check oddsapi.api_key)')

        t = self.tracker(Failing())
        self.assertEqual(t.poll(), [])
        self.assertEqual(t.report['state'], 'degraded')
        self.assertIn('401', t.report['errors']['upcoming'])
        t.poll()
        self.assertEqual(Failing.calls, 1)  # No instant retry that could burn credits.
        # A failed paid call still counts toward the daily cap, in case it was billed.
        self.assertEqual(t.budget.state['credits_today'], 1)

    def test_free_events_check_skips_sports_without_games(self):
        client = FakeClient(events())
        client.games = {'basketball_nba': [{'commence_time': '2026-12-10T00:30:00Z'}],
                        'icehockey_nhl': [{'commence_time': '2026-12-09T17:00:00Z'}]}  # Started.
        t = self.tracker(client, sports=('basketball_nba', 'icehockey_nhl', 'soccer_epl'))
        t.poll()
        paid = [path for path, _ in client.calls if path.endswith('/odds/')]
        self.assertEqual(paid, ['/v4/sports/basketball_nba/odds/'])
        self.assertEqual(t.budget.state['credits_today'], 1)
        self.assertEqual(t.report['sports_without_games'], ['icehockey_nhl', 'soccer_epl'])

    def test_budget_resets_daily(self):
        b = Budget(self.data / 'x.json', OddsSettings(min_minutes_between_calls=1, max_credits_per_day=1),
                   clock=lambda: self.now[0])
        b.spend(1, {'last': 1})
        self.now[0] += 120
        self.assertEqual(b.wait_reason(1), 'daily_credit_cap')
        self.now[0] += 86400
        self.assertIsNone(b.wait_reason(1))


if __name__ == '__main__':
    unittest.main()


class Cli(unittest.TestCase):
    def test_run_once_check_and_markets(self):
        from contextlib import redirect_stdout
        from arbwatch.cli import main
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.toml'
            path.write_text(f'source = "oddsapi"\nrole = "primary"\npoll_seconds = 5\n'
                            f'[oddsapi]\napi_key = "{KEY}"\nsports = ["upcoming"]\nmax_quote_age_seconds = 600\n')
            fake = FakeClient(events())
            out = io.StringIO()
            with mock.patch.dict(os.environ, {}, clear=True), \
                    mock.patch('arbwatch.oddsapi.Client', return_value=fake), \
                    mock.patch('arbwatch.oddsapi.time.time', return_value=NOW), redirect_stdout(out):
                self.assertEqual(main(['check', '--config', str(path)]), 0)
                self.assertEqual(main(['run', '--once', '--config', str(path)]), 0)
            text = out.getvalue()
            self.assertIn('Odds API key set', text)
            self.assertIn('"arbs_found": 1', text)
            self.assertNotIn(KEY, text)
            for name in ('status.json', 'oddsapi.json', 'oddsapi-budget.json', 'arbwatch.log'):
                self.assertNotIn(KEY, (Path(d) / 'data' / name).read_text())
