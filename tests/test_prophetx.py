"""ProphetX's own prices, read with the user's ProphetX key, replace the Odds API's."""
from decimal import Decimal
import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
from urllib.parse import urlsplit, parse_qs

from arbwatch import prophetx
from arbwatch.engine import Limits
from arbwatch.oddsapi import OddsSettings, OddsTracker, load_settings

from test_oddsapi import KEY, NOW, FakeClient

ACCESS, SECRET = 'px-access-123', 'px-secret-456'
START = '2026-12-11T03:00:00Z'
SLEEPS = []
NOSLEEP = SLEEPS.append


def sel(name, price, qty=100, strike=None):
    return {'name': name, 'price': price, 'quantity': qty, 'strike': strike, 'strike_id': f'{name}{strike}'}


MARKETS = [
    {'type': 'moneyline', 'sub_type': 'moneyline', 'status': 'active',
     'selections': [[sel('Los Angeles Lakers', -150), sel('Los Angeles Lakers', -160)], [sel('Utah Jazz', 130)]]},
    {'type': 'spread', 'sub_type': 'spread', 'status': 'active',
     'selections': [[sel('Los Angeles Lakers', -110, strike=-6.5)], [sel('Utah Jazz', -105, strike=6.5)]],
     'market_strikes': [
         {'type': 'spread', 'sub_type': 'spread', 'selections': [
             [sel('Los Angeles Lakers', 120, strike=-8)], [sel('Utah Jazz', -140, strike=8)]]}]},
    {'type': 'total', 'sub_type': 'total', 'status': 'active',
     'selections': [[sel('Over 222.5', -108, strike=222.5)], [sel('Under 222.5', -112, strike=222.5)]]},
    {'type': 'total', 'sub_type': 'first_half_total', 'status': 'active',
     'selections': [[sel('Over', 100, strike=110.5)], [sel('Under', -120, strike=110.5)]]},
]
EVENTS = {'sport_events': [{'event_id': 7, 'tournament_id': 132, 'name': 'Utah Jazz at Los Angeles Lakers',
                            'scheduled': START, 'status': 'scheduled', 'live_disabled': False,
                            'competitors': [{'id': 1, 'name': 'Los Angeles Lakers', 'side': 'home'},
                                            {'id': 2, 'name': 'Utah Jazz', 'side': 'away'}]}]}


class FakeResp(io.BytesIO):
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    """Plays ProphetX: login, refresh, tournaments, games, markets."""

    def __init__(self, fail_401_once=False, fail_429_once=False):
        self.calls, self.fail_401_once, self.tokens = [], fail_401_once, 0
        self.fail_429_once = fail_429_once

    def open(self, req, timeout=None):
        parts = urlsplit(req.full_url)
        path = parts.path.split('/partner', 1)[1]
        body = json.loads(req.data) if req.data else None
        self.calls.append((req.get_method(), path, parse_qs(parts.query), body, req.headers.get('Authorization')))
        if path in ('/auth/login', '/auth/refresh'):
            self.tokens += 1
            data = {'access_token': f'tok{self.tokens}'}
            if path == '/auth/login':
                data['refresh_token'] = 'refresh1'
            return FakeResp(json.dumps({'data': data}).encode())
        if self.fail_429_once:
            self.fail_429_once = False
            raise urllib.error.HTTPError(req.full_url, 429, 'slow down', {}, None)
        if self.fail_401_once:
            self.fail_401_once = False
            raise urllib.error.HTTPError(req.full_url, 401, 'no', {}, None)
        if path == '/mm/get_tournaments':
            data = {'tournaments': [{'id': 132, 'name': 'NBA'}, {'id': 31, 'name': 'NFL'}]}
        elif path == '/mm/get_sport_events':
            data = EVENTS
        else:
            data = {'7': MARKETS}
        return FakeResp(json.dumps({'data': data}).encode())


def odds_event(prices=('1.80', '2.10')):
    return {'id': 'e1', 'sport_key': 'basketball_nba', 'commence_time': START,
            'home_team': 'Los Angeles Lakers', 'away_team': 'Utah Jazz', 'bookmakers': [
                {'key': 'kalshi', 'last_update': '2026-12-10T18:00:00Z', 'markets': [{'key': 'h2h', 'outcomes': [
                    {'name': 'Los Angeles Lakers', 'price': prices[0]}, {'name': 'Utah Jazz', 'price': prices[1]}]}]},
                {'key': 'prophetx', 'last_update': '2026-12-10T17:00:00Z', 'markets': [{'key': 'h2h', 'outcomes': [
                    {'name': 'Los Angeles Lakers', 'price': '1.50', 'link': 'https://www.prophetx.co/x'},
                    {'name': 'Utah Jazz', 'price': '2.40'}]}]}]}


class Parse(unittest.TestCase):
    def test_moneyline_spread_total_best_price(self):
        got = prophetx.lines(MARKETS, ['Los Angeles Lakers', 'Utah Jazz'])
        # -150 beats -160 on the Lakers side: 1 + 100/150.
        self.assertAlmostEqual(got['h2h']['Los Angeles Lakers'], 1 + Decimal(100) / 150, places=9)
        self.assertEqual(got['h2h']['Utah Jazz'], Decimal('2.3'))
        self.assertIn(('Los Angeles Lakers', Decimal('-6.5')), got['spreads'])
        self.assertIn(('Utah Jazz', Decimal('6.5')), got['spreads'])
        self.assertEqual(got['totals'][('Over', Decimal('222.5'))], 1 + Decimal(100) / 108)

    def test_depth_at_the_best_price_becomes_the_bet_limit(self):
        mk = [{'type': 'moneyline', 'selections': [[sel('Los Angeles Lakers', -150, qty=40),
                                                    sel('Los Angeles Lakers', -160, qty=900)],
                                                   [sel('Utah Jazz', 130, qty='12.5')]]}]
        got = prophetx.lines(mk, ['Los Angeles Lakers', 'Utah Jazz'])
        self.assertEqual(got['depth'][('h2h', 'Los Angeles Lakers')], Decimal('40'))  # The -150 level only.
        self.assertEqual(got['depth'][('h2h', 'Utah Jazz')], Decimal('12.5'))

    def test_whole_lines_halves_and_empty_sides_are_skipped(self):
        got = prophetx.lines(MARKETS, ['Los Angeles Lakers', 'Utah Jazz'])
        self.assertNotIn(('Los Angeles Lakers', Decimal('-8')), got['spreads'])  # Can tie.
        self.assertNotIn(('Over', Decimal('110.5')), got['totals'])  # First half, not the game.
        empty = [{'type': 'moneyline', 'selections': [[sel('Los Angeles Lakers', -150, qty=0)],
                                                      [sel('Utah Jazz', 130)]]}]
        self.assertEqual(prophetx.lines(empty, ['Los Angeles Lakers', 'Utah Jazz'])['h2h'], {})

    def test_spread_signs_must_pair(self):
        bad = [{'type': 'spread', 'selections': [[sel('Los Angeles Lakers', -110, strike=6.5)],
                                                 [sel('Utah Jazz', -110, strike=6.5)]]}]
        self.assertEqual(prophetx.lines(bad, ['Los Angeles Lakers', 'Utah Jazz'])['spreads'], {})


class Sessions(unittest.TestCase):
    def test_logs_in_once_then_refreshes_and_retries_a_401(self):
        clock = [NOW]
        opener = FakeOpener()
        s = prophetx.Session(ACCESS, SECRET, opener=opener, clock=lambda: clock[0], sleep=NOSLEEP)
        s.get('/mm/get_tournaments')
        s.get('/mm/get_tournaments')
        self.assertEqual([c[1] for c in opener.calls].count('/auth/login'), 1)
        self.assertEqual(opener.calls[1][4], 'Bearer tok1')
        self.assertEqual(opener.calls[0][3], {'access_key': ACCESS, 'secret_key': SECRET})
        clock[0] += prophetx.TOKEN_LIFE + 1
        s.get('/mm/get_tournaments')
        self.assertEqual(opener.calls[-2][1:4:2], ('/auth/refresh', {'refresh_token': 'refresh1'}))
        opener.fail_401_once = True
        s.get('/mm/get_tournaments')
        self.assertEqual(opener.calls[-1][4], 'Bearer tok3')  # Refreshed again, no new login.
        self.assertEqual([c[1] for c in opener.calls].count('/auth/login'), 1)

    def test_waits_and_retries_once_on_429(self):
        opener = FakeOpener(fail_429_once=True)
        s = prophetx.Session(ACCESS, SECRET, opener=opener, clock=lambda: NOW, sleep=NOSLEEP)
        del SLEEPS[:]
        s.get('/mm/get_sport_events', {'tournament_id': 132})
        self.assertIn(prophetx.RETRY_WAIT, SLEEPS)
        self.assertEqual([c[1] for c in opener.calls].count('/mm/get_sport_events'), 2)
        # Calls are spaced to stay under 1 request/second.
        self.assertTrue(all(0 < w <= prophetx.SPACING for w in SLEEPS if w != prophetx.RETRY_WAIT))

    def test_known_leagues_skip_the_tournament_call(self):
        opener = FakeOpener()
        s = prophetx.Session(ACCESS, SECRET, opener=opener, clock=lambda: NOW, sleep=NOSLEEP)
        self.assertEqual(prophetx.tournament_ids(s, ['basketball_nba', 'icehockey_nhl']),
                         {'basketball_nba': 132, 'icehockey_nhl': 234})
        self.assertEqual(opener.calls, [])

    def test_order_endpoints_cannot_be_called(self):
        s = prophetx.Session(ACCESS, SECRET, opener=FakeOpener(), clock=lambda: NOW, sleep=NOSLEEP)
        for path in ('/v4/mm/submit_order', '/v4/mm/cancel_all_orders', '/v4/mm/cancel_order'):
            with self.assertRaises(prophetx.ProphetXError):
                s.get(path)
        self.assertNotIn(SECRET, repr(s))

    def test_errors_never_show_keys(self):
        class Down:
            def open(self, req, timeout=None):
                raise urllib.error.HTTPError(req.full_url, 403, 'no', {}, None)
        s = prophetx.Session(ACCESS, SECRET, opener=Down(), clock=lambda: NOW, sleep=NOSLEEP)
        with self.assertRaises(prophetx.ProphetXError) as ctx:
            s.get('/mm/get_tournaments')
        self.assertNotIn(ACCESS, str(ctx.exception))
        self.assertNotIn(SECRET, str(ctx.exception))


class Attach(unittest.TestCase):
    def test_replaces_odds_api_prices_and_keeps_the_link(self):
        s = prophetx.Session(ACCESS, SECRET, opener=FakeOpener(), clock=lambda: NOW, sleep=NOSLEEP)
        games = prophetx.fetch_games(s, ['basketball_nba', 'americanfootball_nfl'])
        self.assertEqual(len(games), 1)
        events = [odds_event()]
        self.assertEqual(prophetx.attach(events, games, NOW), 1)
        book = next(b for b in events[0]['bookmakers'] if b['key'] == 'prophetx')
        h2h = next(m for m in book['markets'] if m['key'] == 'h2h')
        lakers = next(o for o in h2h['outcomes'] if o['name'] == 'Los Angeles Lakers')
        self.assertNotEqual(lakers['price'], '1.50')
        self.assertEqual(lakers['link'], 'https://www.prophetx.co/x')
        self.assertEqual({m['key'] for m in book['markets']}, {'h2h', 'spreads', 'totals'})
        self.assertEqual(lakers['bet_limit'], '100')  # ProphetX's own depth, not the Odds API's.

    def test_nfl_is_not_read(self):
        opener = FakeOpener()
        s = prophetx.Session(ACCESS, SECRET, opener=opener, clock=lambda: NOW, sleep=NOSLEEP)
        self.assertEqual(prophetx.fetch_games(s, ['americanfootball_nfl']), [])
        self.assertEqual([c for c in opener.calls if c[1] == '/mm/get_sport_events'], [])


class Tracking(unittest.TestCase):
    def test_scan_uses_prophetx_prices_and_reports(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        events = [odds_event()]
        s = OddsSettings(api_key=KEY, sports=('basketball_nba',), bet_venues=('kalshi', 'prophetx'),
                         signal_venues=(), max_quote_age_seconds=600, include_live=True, prophetx_direct=True)
        client = FakeClient(events)
        client.games = {'basketball_nba': events}
        session = prophetx.Session(ACCESS, SECRET, opener=FakeOpener(), clock=lambda: NOW, sleep=NOSLEEP)
        t = OddsTracker(s, Limits(min_profit=Decimal('0.01')), Path(d.name), client, clock=lambda: NOW,
                        prophetx_session=session)
        t.poll(manual=True)
        self.assertEqual(t.report['prophetx_direct'], {'games_found': 1, 'games_matched': 1})

    def test_settings_need_keys_and_prophetx(self):
        base = {'api_key': KEY, 'prophetx_direct': True}
        with self.assertRaises(ValueError):
            load_settings(base, required=True)
        with self.assertRaises(ValueError):
            load_settings({**base, 'bet_venues': ['kalshi'], 'prophetx_access_key': ACCESS,
                           'prophetx_secret_key': SECRET}, required=True)
        s = load_settings({**base, 'prophetx_access_key': ACCESS, 'prophetx_secret_key': SECRET}, required=True)
        self.assertTrue(s.prophetx_direct)
        self.assertNotIn(SECRET, repr(s))
        self.assertFalse(load_settings({'api_key': KEY}, required=True).prophetx_direct)


if __name__ == '__main__':
    unittest.main()
