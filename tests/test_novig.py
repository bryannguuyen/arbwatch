from copy import deepcopy
from dataclasses import replace
from decimal import Decimal as D
import json
from pathlib import Path
import tempfile
import threading
import unittest

from arbwatch import novig
from arbwatch.config import load
from arbwatch.discovery import match_nba
from arbwatch.engine import Limits, scan
from arbwatch.live import LiveSettings, LiveTracker, PublicClient
from arbwatch.marketdata import BASES, NOVIG_BASE, Response, get_public

FIX = Path(__file__).parent / 'fixtures'


class NovigAdapterTests(unittest.TestCase):
    def setUp(self):
        self.f = json.loads((FIX / 'novig.json').read_text())
        self.market = self.f['markets']['items'][0]
        self.event = self.f['events']['items'][0]

    def game(self):
        index, stats = novig.index_nba(self.f['markets']['items'], self.f['events']['items'])
        self.assertEqual(stats['novig_rejected'], 0)
        return index[('2026-12-07', ('BKN', 'CHI'))]

    def test_identity_uses_team_codes_eastern_date_and_start(self):
        dates, teams, by_team, start = novig.nba_identity(self.market, self.event)
        self.assertIn('2026-12-07', dates)
        self.assertEqual(teams, ('BKN', 'CHI'))
        self.assertEqual(set(by_team), {'BKN', 'CHI'})
        self.assertEqual(start, 1796691900)

    def test_rejects_non_moneyline_live_graded_or_unknown_teams(self):
        cases = [('marketType', 'SPREAD'), ('status', 'CLOSED'), ('strike', '-3.5'),
                 ('startsTs', 1796691900001)]
        for field, value in cases:
            m = deepcopy(self.market); m[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                novig.nba_identity(m, self.event)
        e = deepcopy(self.event); e['status'] = 'OPEN_INGAME'
        with self.assertRaises(ValueError):
            novig.nba_identity(self.market, e)
        for change in ({'name': 'XYZ'}, {'status': 'WIN'}, {'name': 'BKN'}):
            m = deepcopy(self.market); m['outcomes'][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                novig.nba_identity(m, self.event)

    def test_futures_and_unmatched_events_are_rejected_not_indexed(self):
        index, stats = novig.index_nba(self.f['markets']['items'] + [{'eventId': 'x'}],
                                       self.f['events']['items'])
        self.assertEqual(stats['novig_rejected'], 1)
        self.assertEqual(len({id(v) for v in index.values()}), 1)

    def test_asks_are_complement_of_other_side_bids_in_dollar_contracts(self):
        yes, no = novig.normalize(self.game(), self.f['book'], 'CHI', 'BKN', 1.0)
        # Buy CHI = cross BKN bids. 0.43 bids (18460+200 cents) -> 0.57 ask, 186 $1 contracts.
        self.assertEqual((yes.outcome, yes.levels[0].price, yes.levels[0].quantity), ('yes', D('0.57'), 186))
        self.assertEqual([str(l.price) for l in yes.levels], ['0.57', '0.575', '0.58'])
        # Buy BKN = cross CHI bids. 0.565 -> 0.435; 0.56 has 415 cents -> 4 contracts.
        self.assertEqual(no.levels[0].price, D('0.435'))
        self.assertEqual(no.levels[0].quantity, (93489 + 15600) // 100)
        self.assertEqual(no.levels[1].quantity, 4)
        for b in (yes, no):
            self.assertFalse(b.rules_verified or b.healthy)
            self.assertIsNone(b.fee_per_contract)
            self.assertEqual(b.venue, 'novig')

    def test_links_open_the_order_slip_for_each_team(self):
        yes, no = novig.normalize(self.game(), self.f['book'], 'CHI', 'BKN', 1.0)
        chi, bkn = (o['outcomeId'] for o in self.market['outcomes'])
        self.assertEqual(yes.market_url, f'https://novig.com/events/{chi}')
        self.assertEqual(no.market_url, f'https://novig.com/events/{bkn}')
        from arbwatch.links import market_url, novig_outcome_url
        self.assertIsNone(novig_outcome_url('../evil'))
        with self.assertRaises(ValueError):
            market_url('novig', 'https://evil.example/events/' + chi)

    def test_swapped_sides_follow_matched_long_team(self):
        yes, _ = novig.normalize(self.game(), self.f['book'], 'BKN', 'CHI', 1.0)
        self.assertEqual(yes.levels[0].price, D('0.435'))

    def test_dust_below_one_dollar_contract_is_dropped(self):
        book = deepcopy(self.f['book'])
        chi = self.market['outcomes'][0]['outcomeId']
        book['orders'][chi] = [{'orderId': 'a', 'price': '0.50', 'qty': 99}]
        _, no = novig.normalize(self.game(), book, 'CHI', 'BKN', 1.0)
        self.assertEqual(no.levels, ())

    def test_malformed_books_fail_closed(self):
        chi = self.market['outcomes'][0]['outcomeId']
        bad = []
        b = deepcopy(self.f['book']); b['marketId'] = 'other'; bad.append(b)
        b = deepcopy(self.f['book']); b['orders']['unknown-outcome'] = []; bad.append(b)
        for row in ({'orderId': 'a', 'price': '1.2', 'qty': 100}, {'orderId': 'a', 'price': '0.5', 'qty': 1.5},
                    {'orderId': 'a', 'price': '0.5', 'qty': 0}, {'orderId': 'a', 'price': 0.5, 'qty': 100},
                    {'price': '0.5', 'qty': 100}, {'orderId': 'a', 'price': '0.5005', 'qty': 100}):
            b = deepcopy(self.f['book']); b['orders'][chi] = [row]; bad.append(b)
        for b in bad:
            with self.subTest(book=b['orders'].get(chi, b['marketId'])), self.assertRaises(ValueError):
                novig.normalize(self.game(), b, 'CHI', 'BKN', 1.0)
        with self.assertRaises(ValueError):
            novig.normalize(self.game(), self.f['book'], 'CHI', 'NYK', 1.0)

    def test_novig_books_never_reach_scanner_even_if_prices_cross(self):
        yes, no = novig.normalize(self.game(), self.f['book'], 'CHI', 'BKN', 1.0)
        forced = [replace(b, healthy=True, fee_per_contract=D(0)) for b in (yes, no)]
        self.assertEqual(scan(forced, Limits(min_profit=D(0), min_roi=D(0)), 1.0), [])

    def test_fee_formula_and_null_pregame(self):
        self.assertEqual(novig.coefficient(self.market), D('0.03'))
        m = deepcopy(self.market); m['fee']['preGame'] = None
        self.assertEqual(novig.coefficient(m), D(0))
        m = deepcopy(self.market); del m['fee']
        with self.assertRaises(ValueError):
            novig.coefficient(m)
        yes, _ = novig.normalize(self.game(), self.f['book'], 'CHI', 'BKN', 1.0)
        fees = novig.estimated_fees(yes, D('0.03'), 2)
        self.assertEqual(fees[1], D('0.03') * D('0.57') * D('0.43'))

    def test_in_play_allows_in_game_markets_and_live_fee(self):
        e = deepcopy(self.event); e['status'] = 'OPEN_INGAME'
        self.assertEqual(novig.nba_identity(self.market, e, in_play=True)[1], ('BKN', 'CHI'))
        m = deepcopy(self.market); m['fee'] = {'preGame': {'coefficient': '0.03'}, 'live': {'coefficient': '0.06'}}
        self.assertEqual(novig.coefficient(m, live=True), D('0.06'))
        self.assertEqual(novig.coefficient(m), D('0.03'))
        del m['fee']['live']
        with self.assertRaises(ValueError):
            novig.coefficient(m, live=True)  # Unknown live fee fails closed.

    def test_catalog_pagination_is_bounded_and_rejects_repeats(self):
        pages = iter([{'items': [{}], 'next': 'a'}, {'items': [{}]}])
        seen = []
        fetch = lambda url: (seen.append(url), Response(url, 0, 0, json.dumps(next(pages))))[1]
        self.assertEqual(len(novig.catalog(fetch, '/catalog/markets')), 2)
        self.assertIn('after=a', seen[1])
        self.assertIn('marketType=MONEY', seen[0])
        loop = lambda url: Response(url, 0, 0, json.dumps({'items': [], 'next': 'same'}))
        with self.assertRaises(ValueError):
            novig.catalog(loop, '/catalog/events')

    def test_only_public_novig_routes_are_allowed(self):
        for url in ('https://api.novig.com/v3/orders', 'https://api.novig.com/v3/catalog/markets',
                    'https://api.novig.com/v3/public@evil.example/x'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                get_public(url)
        self.assertNotIn('novig', BASES)

    def test_config_flag_defaults_off_and_must_be_boolean(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'c.toml'
            p.write_text('source = "live"\npoll_seconds = 5\n')
            self.assertFalse(load(p).live.novig)
            p.write_text('source = "live"\npoll_seconds = 5\n[live]\nnovig = true\n')
            self.assertTrue(load(p).live.novig)
            p.write_text('source = "live"\npoll_seconds = 5\n[live]\nnovig = "yes"\n')
            with self.assertRaises(ValueError):
                load(p)

    def test_public_client_rate_limits_novig_separately(self):
        client = PublicClient(threading.Event())
        self.assertIn('novig', client.locks)


class NovigLiveTests(unittest.TestCase):
    """Novig attached to the existing Kalshi/Polymarket fixture game (POR vs SAC)."""
    def setUp(self):
        self.f = json.loads((FIX / 'nba_live.json').read_text())
        n = json.loads((FIX / 'novig.json').read_text())
        self.now = self.f['captured_at']
        start_ms = 1794625200000
        event = {**n['events']['items'][0], 'startsTs': start_ms}
        market = deepcopy(n['markets']['items'][0])
        market['startsTs'] = start_ms
        market['outcomes'][0]['name'], market['outcomes'][1]['name'] = 'POR', 'SAC'
        self.novig = {'events': {'items': [event]}, 'markets': {'items': [market]}, 'book': n['book']}
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fail_novig = False
        self.calls = []

    def response(self, url, data):
        return Response(url, self.now, self.now, json.dumps(data))

    def fetch(self, url):
        self.calls.append(url)
        if url.startswith(NOVIG_BASE):
            if self.fail_novig:
                raise OSError('Simulated Novig outage')
            if '/book' in url:
                return self.response(url, self.novig['book'])
            return self.response(url, self.novig['events' if '/events' in url else 'markets'])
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
        return Response(**{**self.f['responses'][venue], 'url': url})

    def run_poll(self, enabled):
        t = LiveTracker(LiveSettings(novig=enabled), Limits(), Path(self.temp.name),
                        threading.Event(), self.fetch, lambda: self.now)
        books = t.poll()
        return t, books

    def test_disabled_by_default_makes_no_novig_requests(self):
        t, _ = self.run_poll(False)
        self.assertFalse(any(u.startswith(NOVIG_BASE) for u in self.calls))
        self.assertNotIn('novig', t.report['games'][0])

    def test_enabled_adds_watch_only_section_without_changing_alerts(self):
        base, base_books = self.run_poll(False)
        self.calls.clear()
        t, books = self.run_poll(True)
        game = t.report['games'][0]
        watch = game['novig']
        self.assertTrue(watch['matched'])
        self.assertFalse(watch['alert_eligible'])
        self.assertIn('novig_alerts_disabled', watch['alert_blockers'])
        self.assertEqual(watch['voids'], 'FMV')
        self.assertEqual(watch['asks']['yes']['price'], '0.57')
        venues = {(c['yes_venue'], c['no_venue']) for c in watch['comparisons']}
        self.assertTrue(venues <= {('novig', 'kalshi'), ('kalshi', 'novig'),
                                   ('novig', 'polymarket_us'), ('polymarket_us', 'novig')})
        self.assertTrue(venues)
        self.assertTrue(all(not c['alert_eligible'] for c in watch['comparisons']))
        # Alert pipeline output is unchanged by Novig.
        self.assertEqual(game['alert_blockers'], base.report['games'][0]['alert_blockers'])
        self.assertEqual(t.proposals, base.proposals)
        self.assertEqual(len(books), len(base_books))
        self.assertTrue(all(b.venue != 'novig' for b in books))
        self.assertTrue(t.report['novig_watch'])

    def test_novig_outage_never_degrades_main_tracker(self):
        base, _ = self.run_poll(False)
        self.fail_novig = True
        t, _ = self.run_poll(True)
        self.assertEqual(t.report['state'], base.report['state'])
        self.assertIn('novig_discovery_error', t.report['catalog'])
        self.assertFalse(t.report['games'][0]['novig']['matched'])
        self.assertTrue(t.report['games'][0]['quotes'])


if __name__ == '__main__':
    unittest.main()
