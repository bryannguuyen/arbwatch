import json
import os
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

from arbwatch import cli
from arbwatch.config import load
from arbwatch.oddsapi import Client, credit_cost, parse_odds
from arbwatch.screen import (Screener, ScreenSettings, american, effective_decimal,
                             evaluate, load_settings, message)

NOW = 1_800_000_000.0


def iso(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def event(books, sport='basketball_nba', start=NOW + 7200, eid='e1'):
    return {'id': eid, 'sport_key': sport, 'sport_title': 'NBA', 'commence_time': iso(start),
            'home_team': 'Boston Celtics', 'away_team': 'Los Angeles Lakers',
            'bookmakers': books}


def book(key, markets, updated=NOW - 10):
    return {'key': key, 'title': key, 'markets': [
        {'key': m, 'last_update': iso(updated), 'outcomes': outs} for m, outs in markets]}


def h2h(lakers, celtics):
    return ('h2h', [{'name': 'Los Angeles Lakers', 'price': lakers},
                    {'name': 'Boston Celtics', 'price': celtics}])


SETTINGS = ScreenSettings(fees={'kalshi': Decimal('0'), 'novig': Decimal('0'),
                                'polymarket_us': Decimal('0')})


class ParseTests(unittest.TestCase):
    def test_parses_and_skips_bad_entries(self):
        data = [event([book('kalshi', [h2h(2.1, 1.9),
                                       ('spreads', [{'name': 'Boston Celtics', 'price': 1.9, 'point': -3.5},
                                                    {'name': 'Los Angeles Lakers', 'price': 'x', 'point': 3.5}])])]),
                {'id': 'broken'}]
        quotes = parse_odds(data)
        self.assertEqual(len(quotes), 3)
        self.assertEqual(quotes[0].decimal, Decimal('2.1'))
        self.assertEqual(quotes[2].point, Decimal('-3.5'))

    def test_link_only_kept_for_official_host(self):
        good = book('kalshi', [('h2h', [{'name': 'Boston Celtics', 'price': 1.9,
                                          'link': 'https://kalshi.com/markets/x'},
                                         {'name': 'Los Angeles Lakers', 'price': 2.1,
                                          'link': 'https://evil.example/kalshi'}])])
        quotes = parse_odds([event([good])])
        self.assertEqual(quotes[0].link, 'https://kalshi.com/markets/x')
        self.assertIsNone(quotes[1].link)

    def test_credit_cost(self):
        self.assertEqual(credit_cost(('h2h', 'spreads', 'totals'), ['kalshi'] * 4), 3)
        self.assertEqual(credit_cost(('h2h',), ['x'] * 11), 2)


class EvaluateTests(unittest.TestCase):
    def quotes(self, *books, **kw):
        return parse_odds([event(list(books), **kw)])

    def test_finds_two_venue_moneyline_arb(self):
        quotes = self.quotes(book('kalshi', [h2h(2.2, 1.7)]), book('novig', [h2h(1.8, 2.05)]))
        arbs, _ = evaluate(quotes, SETTINGS, NOW)
        self.assertEqual(len(arbs), 1)
        arb = arbs[0]
        self.assertEqual({l.quote.venue for l in arb.legs}, {'kalshi', 'novig'})
        self.assertLess(arb.implied_sum, 1)
        self.assertGreater(arb.profit, 0)
        self.assertLessEqual(sum(l.stake for l in arb.legs), Decimal('100'))

    def test_no_arb_when_prices_overlap(self):
        quotes = self.quotes(book('kalshi', [h2h(1.95, 1.95)]), book('novig', [h2h(1.9, 1.98)]))
        arbs, near = evaluate(quotes, SETTINGS, NOW)
        self.assertEqual(arbs, [])
        self.assertEqual(len(near), 1)

    def test_fees_can_remove_an_arb(self):
        quotes = self.quotes(book('kalshi', [h2h(2.04, 1.9)]), book('novig', [h2h(1.9, 2.04)]))
        self.assertEqual(len(evaluate(quotes, SETTINGS, NOW)[0]), 1)
        costly = ScreenSettings(fees={'kalshi': Decimal('0.07'), 'novig': Decimal('0.07')})
        self.assertEqual(evaluate(quotes, costly, NOW)[0], [])

    def test_unknown_fee_venue_is_never_a_leg(self):
        quotes = self.quotes(book('kalshi', [h2h(2.2, 1.7)]), book('prophetx', [h2h(1.8, 2.05)]))
        self.assertEqual(evaluate(quotes, SETTINGS, NOW)[0], [])

    def test_stale_skewed_and_started_games_are_ignored(self):
        stale = self.quotes(book('kalshi', [h2h(2.2, 1.7)], updated=NOW - 500),
                            book('novig', [h2h(1.8, 2.05)]))
        self.assertEqual(evaluate(stale, SETTINGS, NOW)[0], [])
        skew = self.quotes(book('kalshi', [h2h(2.2, 1.7)], updated=NOW - 100),
                           book('novig', [h2h(1.8, 2.05)], updated=NOW - 1))
        self.assertEqual(evaluate(skew, SETTINGS, NOW)[0], [])
        started = self.quotes(book('kalshi', [h2h(2.2, 1.7)]), book('novig', [h2h(1.8, 2.05)]),
                              start=NOW - 60)
        self.assertEqual(evaluate(started, SETTINGS, NOW)[0], [])

    def test_spreads_match_opposite_lines_only(self):
        def spread(lakers_pt, lakers, celtics):
            return ('spreads', [{'name': 'Los Angeles Lakers', 'price': lakers, 'point': lakers_pt},
                                {'name': 'Boston Celtics', 'price': celtics, 'point': -lakers_pt}])
        same = self.quotes(book('kalshi', [spread(3.5, 2.1, 1.75)]),
                           book('novig', [spread(3.5, 1.8, 2.1)]))
        arbs = evaluate(same, SETTINGS, NOW)[0]
        self.assertEqual(len(arbs), 1)
        self.assertIn('Spread', arbs[0].market_label)
        different = self.quotes(book('kalshi', [spread(3.5, 2.1, 1.75)]),
                                book('novig', [spread(4.5, 1.8, 2.1)]))
        self.assertEqual(evaluate(different, SETTINGS, NOW)[0], [])

    def test_totals(self):
        def total(pt, over, under):
            return ('totals', [{'name': 'Over', 'price': over, 'point': pt},
                               {'name': 'Under', 'price': under, 'point': pt}])
        quotes = self.quotes(book('kalshi', [total(220.5, 2.1, 1.75)]),
                             book('polymarket_us', [total(220.5, 1.8, 2.1)]))
        arbs = evaluate(quotes, SETTINGS, NOW)[0]
        self.assertEqual(len(arbs), 1)
        self.assertEqual(arbs[0].market_label, 'Total 220.5')

    def test_soccer_moneyline_needs_draw(self):
        two_way = self.quotes(book('kalshi', [h2h(2.2, 1.7)]), book('novig', [h2h(1.8, 2.05)]),
                              sport='soccer_epl')
        self.assertEqual(evaluate(two_way, SETTINGS, NOW)[0], [])
        def three(l, c, d):
            return ('h2h', [{'name': 'Los Angeles Lakers', 'price': l},
                            {'name': 'Boston Celtics', 'price': c}, {'name': 'Draw', 'price': d}])
        quotes = self.quotes(book('kalshi', [three(3.4, 2.5, 4.0)]),
                             book('novig', [three(3.0, 2.9, 3.6)]), sport='soccer_epl')
        arbs = evaluate(quotes, SETTINGS, NOW)[0]
        self.assertEqual(len(arbs), 1)
        self.assertEqual(len(arbs[0].legs), 3)

    def test_message_and_payload(self):
        quotes = self.quotes(book('kalshi', [h2h(2.2, 1.7)]), book('novig', [h2h(1.8, 2.05)]))
        payload = evaluate(quotes, SETTINGS, NOW)[0][0].payload()
        self.assertFalse(payload['live_execution'])
        body, headers = message(payload, 'America/Los_Angeles')
        self.assertIn('ARB', body)
        self.assertIn('No bets were placed', body)
        self.assertIn('Kalshi', body)
        json.dumps(payload)

    def test_american_and_effective_odds(self):
        self.assertEqual(american(Decimal('2.5')), '+150')
        self.assertEqual(american(Decimal('1.5')), '-200')
        q = parse_odds([event([book('kalshi', [h2h(2, 2)])])])[0]
        self.assertEqual(effective_decimal(q, Decimal(0)), Decimal(2))
        self.assertLess(effective_decimal(q, Decimal('0.07')), Decimal(2))


class SplitTests(unittest.TestCase):
    def test_rounded_stakes_never_exceed_total(self):
        from arbwatch.screen import split
        for effs in ([Decimal('2.98')] * 3, [Decimal('1.99'), Decimal('2.01')],
                     [Decimal('3.1'), Decimal('2.9'), Decimal('3.0')]):
            for unit in (Decimal('1'), Decimal('5')):
                self.assertLessEqual(sum(split(Decimal('100'), effs, unit)), Decimal('100'))


class SettingsTests(unittest.TestCase):
    def test_defaults_fail_closed_for_unknown_fees(self):
        s = load_settings(None)
        self.assertEqual(s.bettable, ('kalshi', 'polymarket_us'))
        self.assertFalse(s.alerts)

    def test_blank_fee_means_watch_only(self):
        s = load_settings({'fees': {'kalshi': '0.07', 'novig': ''}})
        self.assertEqual(s.bettable, ('kalshi',))

    def test_rejects_bad_values(self):
        for bad in ({'fees': {'kalshi': 0.07}}, {'markets': ['props']}, {'sports': ['all', 'x']},
                    {'poll_seconds': 5}, {'fees': {'fanduel': '0.1'}}, {'alerts': 'yes'}):
            with self.assertRaises(ValueError):
                load_settings(bad)


class FakeClient:
    def __init__(self, data):
        self.data, self.remaining, self.last_cost, self.calls = data, 100, None, []

    def sports(self):
        return [{'key': 'basketball_nba', 'title': 'NBA', 'active': True},
                {'key': 'icehockey_nhl', 'title': 'NHL', 'active': True}]

    def events(self, sport, start, end):
        return [{'id': 'e1'}] if sport == 'basketball_nba' else []

    def odds(self, sport, venues, markets, start, end):
        self.calls.append(sport)
        self.last_cost = 3
        self.remaining -= 3
        return self.data


class ScreenerTests(unittest.TestCase):
    def test_only_pays_for_sports_with_games(self):
        client = FakeClient([event([book('kalshi', [h2h(2.2, 1.7)])])])
        quotes, report = Screener(ScreenSettings(), client).sweep(NOW)
        self.assertEqual(client.calls, ['basketball_nba'])
        self.assertEqual(report['credits_spent'], 3)
        self.assertEqual(len(quotes), 2)

    def test_stops_at_reserve(self):
        client = FakeClient([])
        client.remaining = 10
        _, report = Screener(ScreenSettings(reserve_credits=25), client).sweep(NOW)
        self.assertTrue(report['budget_stopped'])
        self.assertEqual(client.calls, [])


class ClientTests(unittest.TestCase):
    def test_key_goes_in_header_not_url(self):
        seen = {}

        class Response:
            headers = {'x-requests-remaining': '497', 'x-requests-last': '0'}
            def read(self, n): return b'[]'
            def __enter__(self): return self
            def __exit__(self, *a): return False

        class Opener:
            def open(self, request, timeout):
                seen['url'], seen['key'] = request.full_url, request.get_header('X-api-key')
                return Response()

        client = Client('secret123', opener=Opener())
        client.sports()
        self.assertNotIn('secret123', seen['url'])
        self.assertEqual(seen['key'], 'secret123')
        self.assertEqual(client.remaining, 497)


class CliTests(unittest.TestCase):
    def test_screen_once_end_to_end(self):
        data = [event([book('kalshi', [h2h(2.2, 1.7)]), book('novig', [h2h(1.8, 2.05)])],
                      start=9_999_999_999)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.toml'
            path.write_text('mode = "paper"\nrole = "primary"\n[screen]\n'
                            '[screen.fees]\nkalshi = "0"\nnovig = "0"\n', encoding='utf-8')
            cfg = load(path)
            fake = FakeClient(data)
            # Quotes must look fresh relative to the real clock for this run.
            import time
            for bm in data[0]['bookmakers']:
                for m in bm['markets']:
                    m['last_update'] = iso(time.time())
            with mock.patch.dict(os.environ, {'ARBWATCH_ODDS_API_KEY': 'k'}), \
                    mock.patch('arbwatch.oddsapi.Client', return_value=fake), \
                    mock.patch('builtins.print'):
                code = cli.run_screen(cfg, once=True)
            self.assertEqual(code, 0)
            status = json.loads((Path(tmp) / 'data' / 'screen.json').read_text())
            self.assertEqual(status['arbs'], 1)
            self.assertFalse(status['alerts_enabled'])

    def test_screen_requires_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.toml'
            path.write_text('mode = "paper"\n', encoding='utf-8')
            with mock.patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(ValueError):
                    cli.run_screen(load(path), once=True)


if __name__ == '__main__':
    unittest.main()
