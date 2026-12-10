"""Local Odds-API-style feed: live + historical snapshots from data arbwatch already reads."""
import tempfile
import unittest
from pathlib import Path

from arbwatch import oddsfeed

T0 = 1_765_300_000.0  # 2025-12-09T17:06:40Z


def live_report(at=T0, yes='0.40', no='0.62', novig=None):
    game = {
        'key': 'nba:2025-12-09:LAL:BOS', 'title': 'Los Angeles Lakers vs Boston Celtics (2025-12-09)',
        'start_at': T0 + 7200, 'evaluated_at': at, 'match_version': 'nba_identity_v1',
        'yes_team': 'Los Angeles Lakers', 'no_team': 'Boston Celtics',
        'quotes': {
            'kalshi': {'received_at': at - 1, 'asks': {
                'yes': {'price': yes, 'quantity': 300, 'url': 'https://kalshi.com/markets/x'},
                'no': {'price': no, 'quantity': 50, 'url': 'https://kalshi.com/markets/x'}}},
            'polymarket_us': {'received_at': at - 2, 'asks': {
                'yes': {'price': '0.41', 'quantity': 10, 'url': None},
                'no': {'price': None, 'quantity': 0, 'url': None}}},
        },
    }
    if novig:
        game['novig'] = {'matched': True, 'received_at': at, 'asks': novig}
    return {'updated_at': at, 'games': [game]}


def api_event(eid='abc', home='Boston Celtics', away='Los Angeles Lakers', start=T0 + 7200, books=None):
    return {'id': eid, 'sport_key': 'basketball_nba', 'sport_title': 'NBA',
            'commence_time': oddsfeed.iso(start), 'home_team': home, 'away_team': away,
            'bookmakers': books if books is not None else [
                {'key': 'fanduel', 'title': 'FanDuel', 'last_update': oddsfeed.iso(T0 - 30), 'markets': [
                    {'key': 'h2h', 'outcomes': [{'name': away, 'price': 2.3}, {'name': home, 'price': 1.65}]},
                    {'key': 'spreads', 'outcomes': [{'name': away, 'price': 1.91, 'point': 4.5},
                                                    {'name': home, 'price': 1.91, 'point': -4.5}]}]}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def get(self, path, now, **params):
        return oddsfeed.api(self.dir, path, {k: [str(v)] for k, v in params.items()}, now)


class LiveEvents(Base):
    def test_converts_asks_to_decimal_odds_with_team_names(self):
        events = oddsfeed.live_events(live_report())
        [e] = events['basketball_nba']
        self.assertEqual(len(e['id']), 32)
        self.assertIsNone(e['home_team'])  # Direct feeds don't say who is home: never guess.
        self.assertEqual(e['teams'], ['Los Angeles Lakers', 'Boston Celtics'])
        books = {b['key']: b for b in e['bookmakers']}
        k = books['kalshi']['markets'][0]
        self.assertEqual(k['key'], 'h2h')
        self.assertEqual(k['outcomes'][0], {'name': 'Los Angeles Lakers', 'price': 2.5, 'bet_limit': 300,
                                            'link': 'https://kalshi.com/markets/x'})
        self.assertAlmostEqual(k['outcomes'][1]['price'], 1.613, places=3)
        # A side with no ask is left out, not priced at zero.
        self.assertEqual([o['name'] for o in books['polymarket_us']['markets'][0]['outcomes']],
                         ['Los Angeles Lakers'])

    def test_novig_section_is_a_bookmaker(self):
        r = live_report(novig={'yes': {'price': '0.5', 'quantity': 5, 'url': 'https://novig.com/events/1'},
                               'no': {'price': '0.52', 'quantity': 5, 'url': None}})
        [e] = oddsfeed.live_events(r)['basketball_nba']
        self.assertIn('novig', {b['key'] for b in e['bookmakers']})

    def test_bad_prices_are_skipped(self):
        r = live_report(yes='1.5', no='abc')
        [e] = oddsfeed.live_events(r)['basketball_nba']
        self.assertNotIn('kalshi', {b['key'] for b in e['bookmakers']})


class Recording(Base):
    def test_live_snapshots_are_throttled(self):
        self.assertTrue(oddsfeed.record_live(self.dir, live_report(T0), T0))
        self.assertFalse(oddsfeed.record_live(self.dir, live_report(T0 + 10), T0 + 10))
        self.assertTrue(oddsfeed.record_live(self.dir, live_report(T0 + 61), T0 + 61))

    def test_oddsapi_scan_merges_prop_calls_for_the_same_event(self):
        props = {**api_event(), 'bookmakers': [{'key': 'fanduel', 'title': 'FanDuel', 'markets': [
            {'key': 'player_points', 'outcomes': [{'name': 'Over', 'description': 'X', 'price': 1.9, 'point': 20.5}]}]}]}
        oddsfeed.record_oddsapi(self.dir, [api_event(), props], T0)
        code, body = self.get('/v4/sports/basketball_nba/odds', T0 + 5, markets='h2h,player_points')
        self.assertEqual(code, 200)
        [fd] = body[0]['bookmakers']
        self.assertEqual([m['key'] for m in fd['markets']], ['h2h', 'player_points'])

    def test_old_snapshots_are_pruned(self):
        oddsfeed.record_oddsapi(self.dir, [api_event()], T0)
        oddsfeed.record_oddsapi(self.dir, [api_event()], T0 + oddsfeed.KEEP_DAYS * 86400 + 10)
        code, body = self.get('/v4/historical/sports/basketball_nba/odds', T0 + 99 * 86400, date=oddsfeed.iso(T0 + 5))
        self.assertEqual(code, 200)
        self.assertEqual(body['data'], [])


class CurrentOdds(Base):
    def test_live_merges_into_the_odds_api_game(self):
        oddsfeed.record_oddsapi(self.dir, [api_event()], T0)
        oddsfeed.record_live(self.dir, live_report(T0 + 5), T0 + 5)
        code, body = self.get('/v4/sports/basketball_nba/odds', T0 + 6)
        self.assertEqual(code, 200)
        self.assertEqual(len(body), 1)
        e = body[0]
        self.assertEqual((e['id'], e['home_team']), ('abc', 'Boston Celtics'))
        self.assertEqual({b['key'] for b in e['bookmakers']}, {'fanduel', 'kalshi', 'polymarket_us'})
        # Default market is h2h only, like the real API.
        self.assertEqual({m['key'] for b in e['bookmakers'] for m in b['markets']}, {'h2h'})

    def test_newer_copy_of_the_same_book_wins(self):
        old = [{'key': 'kalshi', 'title': 'Kalshi', 'last_update': oddsfeed.iso(T0 - 500), 'markets': [
            {'key': 'h2h', 'outcomes': [{'name': 'Los Angeles Lakers', 'price': 9.0}]}]}]
        oddsfeed.record_oddsapi(self.dir, [api_event(books=old)], T0)
        oddsfeed.record_live(self.dir, live_report(T0 + 5), T0 + 5)
        _, body = self.get('/v4/sports/basketball_nba/odds', T0 + 6)
        [k] = [b for b in body[0]['bookmakers'] if b['key'] == 'kalshi']
        self.assertEqual(k['markets'][0]['outcomes'][0]['price'], 2.5)

    def test_stale_sources_drop_out_of_current_odds(self):
        oddsfeed.record_oddsapi(self.dir, [api_event()], T0)
        _, body = self.get('/v4/sports/basketball_nba/odds', T0 + oddsfeed.CURRENT_MAX_AGE + 1)
        self.assertEqual(body, [])

    def test_filters_and_formats(self):
        oddsfeed.record_oddsapi(self.dir, [api_event(), api_event('zzz', start=T0 + 90000)], T0)
        _, body = self.get('/v4/sports/basketball_nba/odds', T0 + 1, markets='spreads', bookmakers='fanduel',
                           oddsFormat='american', dateFormat='unix', eventIds='abc')
        self.assertEqual(len(body), 1)
        self.assertEqual(body[0]['commence_time'], int(T0 + 7200))
        outs = body[0]['bookmakers'][0]['markets'][0]['outcomes']
        self.assertEqual(outs[0], {'name': 'Los Angeles Lakers', 'price': -110, 'point': 4.5})
        _, body = self.get('/v4/sports/basketball_nba/odds', T0 + 1,
                           commenceTimeFrom=oddsfeed.iso(T0 + 80000))
        self.assertEqual([e['id'] for e in body], ['zzz'])

    def test_american_conversion(self):
        self.assertEqual(oddsfeed.american(2.5), 150)
        self.assertEqual(oddsfeed.american(1.5), -200)
        self.assertEqual(oddsfeed.american(2.0), 100)

    def test_events_endpoint_and_single_event(self):
        oddsfeed.record_oddsapi(self.dir, [api_event()], T0)
        _, body = self.get('/v4/sports/basketball_nba/events', T0 + 1)
        self.assertNotIn('bookmakers', body[0])
        code, body = self.get('/v4/sports/basketball_nba/events/abc/odds', T0 + 1, markets='spreads')
        self.assertEqual((code, body['id']), (200, 'abc'))
        code, _ = self.get('/v4/sports/basketball_nba/events/nope/odds', T0 + 1)
        self.assertEqual(code, 404)

    def test_upcoming_and_sports_list(self):
        oddsfeed.record_oddsapi(self.dir, [api_event()], T0)
        _, body = self.get('/v4/sports/upcoming/odds', T0 + 1)
        self.assertEqual(len(body), 1)
        _, sports = self.get('/v4/sports', T0 + 1)
        nba = [s for s in sports if s['key'] == 'basketball_nba'][0]
        self.assertEqual((nba['title'], nba['active']), ('NBA', True))

    def test_bad_input(self):
        self.assertEqual(self.get('/v4/sports/basketball_nba/odds', T0, oddsFormat='fractional')[0], 422)
        self.assertEqual(self.get('/v4/sports/bad sport!/odds', T0)[0], 404)
        self.assertEqual(self.get('/v4/historical/sports/basketball_nba/odds', T0)[0], 422)
        self.assertEqual(self.get('/v4/historical/sports/basketball_nba/odds', T0, date='nope')[0], 422)
        self.assertEqual(self.get('/v4/nothing', T0)[0], 404)


class Historical(Base):
    def test_closest_earlier_snapshot_with_prev_and_next(self):
        for i, yes in enumerate(('0.40', '0.45', '0.50')):
            oddsfeed.record_live(self.dir, live_report(T0 + i * 120, yes=yes), T0 + i * 120)
        code, body = self.get('/v4/historical/sports/basketball_nba/odds', T0 + 9999,
                              date=oddsfeed.iso(T0 + 150))
        self.assertEqual(code, 200)
        self.assertEqual(body['timestamp'], oddsfeed.iso(T0 + 120))
        self.assertEqual(body['previous_timestamp'], oddsfeed.iso(T0))
        self.assertEqual(body['next_timestamp'], oddsfeed.iso(T0 + 240))
        [k] = [b for b in body['data'][0]['bookmakers'] if b['key'] == 'kalshi']
        self.assertAlmostEqual(k['markets'][0]['outcomes'][0]['price'], 2.222, places=3)

    def test_date_after_last_snapshot_returns_the_last_one(self):
        oddsfeed.record_live(self.dir, live_report(), T0)
        _, body = self.get('/v4/historical/sports/basketball_nba/odds', T0 + 5, date=oddsfeed.iso(T0 + 86400))
        self.assertEqual((body['timestamp'], len(body['data'])), (oddsfeed.iso(T0), 1))

    def test_before_first_snapshot_is_empty(self):
        oddsfeed.record_live(self.dir, live_report(), T0)
        _, body = self.get('/v4/historical/sports/basketball_nba/odds', T0 + 5, date=oddsfeed.iso(T0 - 60))
        self.assertEqual((body['timestamp'], body['data']), (None, []))

    def test_historical_events(self):
        oddsfeed.record_live(self.dir, live_report(), T0)
        _, body = self.get('/v4/historical/sports/basketball_nba/events', T0 + 5, date=oddsfeed.iso(T0 + 1))
        self.assertEqual(body['data'][0]['teams'], ['Los Angeles Lakers', 'Boston Celtics'])
        self.assertNotIn('bookmakers', body['data'][0])


if __name__ == '__main__':
    unittest.main()


def board_report(scan_at=T0, age=30):
    q = lambda v, o, odds: {'venue': v, 'outcome': o, 'odds': odds, 'after_fees': odds, 'age_seconds': age,
                           'role': 'bet', 'bet_limit': None, 'url': None}
    return {'updated_at': scan_at, 'groups': [
        {'gid': 'g1', 'title': 'Los Angeles Lakers @ Boston Celtics', 'commence_at': T0 + 7200,
         'market_key': 'h2h', 'outcomes': ['Boston Celtics', 'Los Angeles Lakers'],
         'quotes': [q('kalshi', 'Los Angeles Lakers', '2.1'), q('fanduel', 'Los Angeles Lakers', '2.3')]},
        {'gid': 'g2', 'title': 'Los Angeles Lakers @ Boston Celtics', 'commence_at': T0 + 7200,
         'market_key': 'spreads', 'outcomes': ['Boston Celtics -4.5', 'Los Angeles Lakers +4.5'],
         'quotes': [q('kalshi', 'Los Angeles Lakers +4.5', '1.9')]}]}


class BoardOverlay(unittest.TestCase):
    def test_newer_direct_price_replaces_the_scan_price(self):
        r = oddsfeed.overlay_live(board_report(), live_report(T0 + 300), T0 + 310,
                                  fee_odds=lambda v, o: round(o * 0.98, 4))
        k = [q for q in r['groups'][0]['quotes'] if q['venue'] == 'kalshi']
        self.assertEqual(len(k), 2)  # Boston was not in the scan; the direct feed adds it.
        lal = [q for q in k if q['outcome'] == 'Los Angeles Lakers'][0]
        self.assertEqual((lal['odds'], lal['scan_odds'], lal['live_at']), ('2.5', '2.1', T0 + 299))
        self.assertEqual(lal['after_fees'], '2.45')
        fd = [q for q in r['groups'][0]['quotes'] if q['venue'] == 'fanduel'][0]
        self.assertNotIn('live_at', fd)
        # Spreads are untouched: the direct feed is moneyline only.
        self.assertEqual(r['groups'][1]['quotes'][0]['odds'], '1.9')
        self.assertEqual(r['live_overlay']['games'], 1)

    def test_stale_or_older_direct_prices_are_ignored(self):
        stale = oddsfeed.overlay_live(board_report(), live_report(T0 + 300), T0 + 300 + oddsfeed.LIVE_OVERLAY_MAX_AGE + 1)
        self.assertEqual(stale['groups'][0]['quotes'][0]['odds'], '2.1')
        older = oddsfeed.overlay_live(board_report(scan_at=T0 + 400, age=0), live_report(T0 + 300), T0 + 320)
        self.assertEqual(older['groups'][0]['quotes'][0]['odds'], '2.1')

    def test_different_game_time_is_not_matched(self):
        rep = board_report()
        for g in rep['groups']:
            g['commence_at'] += 86400
        r = oddsfeed.overlay_live(rep, live_report(T0 + 300), T0 + 310)
        self.assertEqual(r['groups'][0]['quotes'][0]['odds'], '2.1')


class DashboardLivePrices(Base):
    def test_board_shows_newer_direct_prices_with_fees(self):
        import json
        import time
        from arbwatch.config import load
        from arbwatch.dashboard import Application
        now = time.time()
        cfg_path = self.dir / 'config.toml'
        cfg_path.write_text('source = "all"\npoll_seconds = 5\n[oddsapi]\napi_key = "k' + 'x' * 31 + '"\n')
        cfg = load(cfg_path)
        data = cfg.data_dir
        data.mkdir(parents=True, exist_ok=True)
        rep = board_report(scan_at=now - 600)
        for g in rep['groups']:
            g['commence_at'] = now + 7200
        (data / 'oddsapi.json').write_text(json.dumps(rep))
        live = live_report(now - 5)
        live['games'][0]['start_at'] = now + 7200
        (data / 'live.json').write_text(json.dumps(live))
        out = Application(cfg).odds()['report']
        lal = [q for q in out['groups'][0]['quotes'] if q['venue'] == 'kalshi' and q['outcome'] == 'Los Angeles Lakers'][0]
        self.assertEqual((lal['odds'], lal['scan_odds']), ('2.5', '2.1'))
        self.assertLess(float(lal['after_fees']), 2.5)  # Kalshi fee applied.
