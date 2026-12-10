"""Player props, game props and other per-game markets from The Odds API."""
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from arbwatch import arbscan
from arbwatch.engine import Limits
from arbwatch.oddsapi import OddsSettings, OddsTracker, groups, load_settings

from test_oddsapi import KEY, NOW, FakeClient, events

T = '2026-12-09T18:00:00Z'


def market(key, outcomes):
    return {'key': key, 'last_update': T, 'outcomes': outcomes}


def event_odds():
    # Numbers as strings, the way the client parses JSON (parse_float=str).
    return {'id': 'nba1', 'sport_key': 'basketball_nba', 'commence_time': '2026-12-10T00:30:00Z',
            'home_team': 'Boston Celtics', 'away_team': 'Los Angeles Lakers', 'bookmakers': [
        {'key': 'kalshi', 'last_update': T, 'markets': [
            market('player_points', [
                {'name': 'Over', 'description': 'Jayson Tatum', 'point': '27.5', 'price': '2.25',
                 'link': 'https://kalshi.com/markets/kxnbapts/tatum'},
                {'name': 'Under', 'description': 'Jayson Tatum', 'point': '27.5', 'price': '1.6'}]),
            market('player_first_basket', [
                {'name': 'Jayson Tatum', 'price': '5.0'}, {'name': 'LeBron James', 'price': '6.0'}]),
        ]},
        {'key': 'prophetx', 'last_update': T, 'markets': [
            market('player_points', [
                {'name': 'Over', 'description': 'Jayson Tatum', 'point': '27.5', 'price': '1.7'},
                {'name': 'Under', 'description': 'Jayson Tatum', 'point': '27.5', 'price': '2.2',
                 'bet_limit': '40'}]),
            market('player_first_basket', [{'name': 'Anthony Davis', 'price': '7.0'}]),
        ]},
    ]}


class PropsClient(FakeClient):
    def get(self, path, params):
        self.calls.append((path, params))
        if path.endswith('/markets'):
            return {'bookmakers': [
                {'key': 'kalshi', 'markets': [{'key': 'player_points'}, {'key': 'player_first_basket'},
                                              {'key': 'player_assists'}]},
                {'key': 'prophetx', 'markets': [{'key': 'player_points'}, {'key': 'player_first_basket'}]},
                {'key': 'fanduel', 'markets': [{'key': 'player_assists'}]},
                {'key': 'prizepicks', 'markets': [{'key': 'player_fantasy_points'}, {'key': 'player_blocks'}]},
            ]}, {'remaining': 470, 'last': 1}, NOW, NOW
        if '/events/' in path:
            return event_odds(), {'remaining': 468, 'last': len(params['markets'].split(','))}, NOW, NOW
        return super().get(path, params)


class Grouping(unittest.TestCase):
    def test_player_prop_groups_by_player_and_line(self):
        found, _ = groups([event_odds()], OddsSettings(extra_markets=('all',)))
        g = next(x for x in found if x.market == 'player_points')
        self.assertEqual(g.line, 'Jayson Tatum 27.5')
        self.assertEqual(set(g.outcomes), {'Jayson Tatum Over 27.5', 'Jayson Tatum Under 27.5'})
        self.assertTrue(g.shape_ok)
        self.assertEqual(g.label, 'player points Jayson Tatum 27.5')

    def test_prop_arb_capped_by_prophetx_limit(self):
        found, _ = groups([event_odds()], OddsSettings(extra_markets=('all',)))
        g = next(x for x in found if x.market == 'player_points')
        arb = arbscan.find_arb(g, arbscan.Settings(), Decimal('100'), NOW)
        self.assertIsNotNone(arb)
        self.assertEqual({leg.quote.venue for leg in arb.legs}, {'kalshi', 'prophetx'})
        self.assertEqual(arb.capped_by, 'prophetx')

    def test_scorer_lists_never_arb(self):
        # First-basket odds list a few players, not every result: never an arb.
        found, _ = groups([event_odds()], OddsSettings(extra_markets=('all',)))
        g = next(x for x in found if x.market == 'player_first_basket')
        self.assertFalse(g.shape_ok)
        self.assertIn('unsupported_market_shape', arbscan.blockers(g, arbscan.Settings(), NOW))
        self.assertIsNone(arbscan.find_arb(g, arbscan.Settings(), Decimal('100'), NOW))

    def test_period_three_way_needs_draw(self):
        g = arbscan.MarketGroup('e', 'basketball_nba', 'A @ B', NOW + 3600, 'h2h_3_way_q1', '',
                                ('A', 'B'), (), True)
        self.assertIn('three_way_draw_missing', arbscan.blockers(g, arbscan.Settings(), NOW))

    def test_whole_number_prop_lines_never_arb(self):
        g = arbscan.MarketGroup('e', 'basketball_nba', 'A @ B', NOW + 3600, 'player_points', 'Jayson Tatum 25',
                                ('Jayson Tatum Over 25', 'Jayson Tatum Under 25'), (), True)
        self.assertIn('integer_line_push_risk', arbscan.blockers(g, arbscan.Settings(), NOW))
        self.assertFalse(arbscan.whole_number_line('Jayson Tatum 24.5'))
        self.assertTrue(arbscan.whole_number_line('-3'))

    def test_extra_markets_ignored_unless_asked(self):
        found, _ = groups([event_odds()], OddsSettings())
        self.assertEqual(found, [])

    def test_settings(self):
        self.assertEqual(load_settings({'api_key': KEY, 'extra_markets': 'all'}, required=True).extra_markets,
                         ('all',))
        s = load_settings({'api_key': KEY, 'extra_markets': ['player_points']}, required=True)
        self.assertEqual(s.extra_markets, ('player_points',))
        for bad in ({'extra_markets': ['all', 'player_points']}, {'extra_markets': 'some'},
                    {'max_events_per_scan': 0}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                load_settings({'api_key': KEY, **bad}, required=True)


class Tracking(unittest.TestCase):
    def run_scan(self, **overrides):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        settings = OddsSettings(api_key=KEY, sports=('upcoming',), alerts=True, extra_markets=('all',),
                                max_quote_age_seconds=600, max_credits_per_day=100, **overrides)
        client = PropsClient(events())
        t = OddsTracker(settings, Limits(min_profit=Decimal('0.5')), Path(d.name), client, clock=lambda: NOW)
        return t, client, t.poll(manual=True)

    def test_fetches_only_markets_two_bet_venues_offer(self):
        t, client, arbs = self.run_scan()
        paths = [p for p, _ in client.calls]
        self.assertIn('/v4/sports/basketball_nba/events/nba1/markets', paths)
        odds_call = next(params for p, params in client.calls if p.endswith('/events/nba1/odds'))
        # player_assists: Kalshi + FanDuel (reference) is enough for +EV, so it is fetched too.
        # player_fantasy_points is pick'em only, but the Fantasy scores tool compares against it.
        # player_blocks on PrizePicks alone has nothing to compare with, so it stays out.
        self.assertEqual(odds_call['markets'], 'player_assists,player_fantasy_points,player_first_basket,player_points')
        self.assertIn('player_points', {a.group.market for a in arbs})
        stats = t.report['extra_markets']
        self.assertEqual(stats['markets_fetched'], 4 * stats['games_checked'])

    def test_credit_cap_stops_prop_calls(self):
        t, client, _ = self.run_scan()
        t2, client2, _ = Tracking.run_scan(self, max_events_per_scan=1)
        self.assertLessEqual(sum(p.endswith('/markets') for p, _ in client2.calls), 1)
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        settings = OddsSettings(api_key=KEY, sports=('upcoming',), extra_markets=('all',),
                                max_credits_per_day=2)
        client3 = PropsClient(events())
        t3 = OddsTracker(settings, Limits(), Path(d.name), client3, clock=lambda: NOW)
        t3.poll(manual=True)
        self.assertFalse(any(p.endswith('/odds') and '/events/' in p for p, _ in client3.calls))
        self.assertEqual(t3.report['extra_markets']['stopped'], 'credit_cap')


if __name__ == '__main__':
    unittest.main()


class PickEm(unittest.TestCase):
    def test_dfs_quotes_are_reference_rows_only(self):
        t0 = '2026-12-09T18:00:00Z'
        mk = lambda o, u: [{'key': 'player_points', 'last_update': t0, 'outcomes': [
            {'name': 'Over', 'description': 'Ja Morant', 'price': o, 'point': '24.5'},
            {'name': 'Under', 'description': 'Ja Morant', 'price': u, 'point': '24.5'}]}]
        ev = [{'id': 'nba9', 'sport_key': 'basketball_nba', 'commence_time': '2026-12-10T00:30:00Z',
               'home_team': 'Memphis Grizzlies', 'away_team': 'San Antonio Spurs', 'bookmakers': [
                   {'key': 'prizepicks', 'last_update': t0, 'markets': mk('9.0', '9.0')},
                   {'key': 'fanduel', 'last_update': t0, 'markets': mk('1.70', '2.20')}]}]
        with tempfile.TemporaryDirectory() as d:
            s = OddsSettings(api_key=KEY, sports=('upcoming',), extra_markets=('all',), max_quote_age_seconds=600,
                             alerts=True, ev_alerts=True, dfs_venues=('prizepicks',))
            t = OddsTracker(s, Limits(), Path(d), PropsClient(events()), clock=lambda: NOW)
            alerts = t.evaluate(ev, {}, NOW)
        row = t.report['groups'][0]
        self.assertEqual({q['venue']: q['role'] for q in row['quotes']}, {'prizepicks': 'dfs', 'fanduel': 'signal'})
        self.assertEqual(row['ev'], [])  # 9.0 on PrizePicks is never a bet or an alert.
        self.assertEqual(alerts, [])
        self.assertIsNotNone(row['fair_probability'])

    def test_a_fifth_pickem_app_squeezes_out_a_comparison_book_not_credits(self):
        s = load_settings({'api_key': KEY, 'dfs_venues': ['prizepicks', 'underdog', 'pick6', 'parlayplay', 'dabble_us_dfs']},
                          required=True)
        self.assertEqual(s.book_groups, 1)
        self.assertEqual(s.prop_bookmakers[-1], 'fanduel')  # Only the sharpest comparison book still fits.
