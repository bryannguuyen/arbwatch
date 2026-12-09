"""Upside/OddsJam/PickTheOdds gap features: fair-odds book weights, line history,
line-watch alerts and quiet hours."""
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path
import tempfile
import unittest

from arbwatch import arbscan, linewatch
from arbwatch.arbscan import MarketGroup, Quote
from arbwatch.oddsapi import load_settings

from test_oddsapi import KEY, NOW

START = NOW + 3600


def group(quotes):
    return MarketGroup('e1', 'basketball_nba', 'A @ B', START, 'h2h', '', ('A', 'B'),
                       tuple(Quote(v, o, D(x), NOW) for v, o, x in quotes))


TWO_BOOKS = group([('fanduel', 'A', '1.50'), ('fanduel', 'B', '2.50'),     # fair A 0.625
                   ('pinnacle', 'A', '1.80'), ('pinnacle', 'B', '2.00')])  # fair A ~0.5263


class FairWeights(unittest.TestCase):
    def fair(self, weights):
        return arbscan.fair_probabilities(TWO_BOOKS, ('fanduel', 'pinnacle'), NOW, 60, weights=weights)

    def test_no_weights_is_plain_average(self):
        self.assertEqual(self.fair(None), arbscan.fair_probabilities(TWO_BOOKS, ('fanduel', 'pinnacle'), NOW, 60))
        self.assertAlmostEqual(float(self.fair(None)['A']), (0.625 + 0.526316) / 2, places=4)

    def test_weights_tilt_the_average(self):
        p = self.fair({'pinnacle': 3})  # fanduel keeps weight 1
        self.assertAlmostEqual(float(p['A']), (0.625 + 3 * 0.526316) / 4, places=4)
        self.assertAlmostEqual(float(p['A'] + p['B']), 1.0, places=6)

    def test_zero_weight_drops_a_book(self):
        p = self.fair({'fanduel': 0})
        self.assertAlmostEqual(float(p['A']), 0.526316, places=4)

    def test_all_zero_fails_closed(self):
        self.assertIsNone(self.fair({'fanduel': 0, 'pinnacle': 0}))

    def test_config_validates_weights(self):
        s = load_settings({'api_key': KEY, 'fair_weights': {'fanduel': 2, 'draftkings': 0.5}}, required=True)
        self.assertEqual(s.fair_weights, {'fanduel': D('2'), 'draftkings': D('0.5')})
        for bad in ({'fanduel': -1}, {'fanduel': 'x'}, {'nope': 1}, {'fanduel': 11}, ['fanduel']):
            with self.assertRaises(ValueError):
                load_settings({'api_key': KEY, 'fair_weights': bad}, required=True)


class QuietHours(unittest.TestCase):
    def at(self, h, m=0):
        return datetime(2026, 12, 9, h, m)

    def test_overnight_window(self):
        self.assertTrue(linewatch.is_quiet('23:00-08:00', self.at(23, 30)))
        self.assertTrue(linewatch.is_quiet('23:00-08:00', self.at(3)))
        self.assertFalse(linewatch.is_quiet('23:00-08:00', self.at(8)))
        self.assertFalse(linewatch.is_quiet('23:00-08:00', self.at(15)))

    def test_same_day_window_and_off(self):
        self.assertTrue(linewatch.is_quiet('14:00-18:00', self.at(14)))
        self.assertFalse(linewatch.is_quiet('14:00-18:00', self.at(18)))
        self.assertFalse(linewatch.is_quiet('', self.at(3)))

    def test_parse_rejects_junk(self):
        for bad in ('23-8', '25:00-01:00', '10:00-10:00', 'x', 5):
            with self.assertRaises(ValueError):
                linewatch.parse_quiet(bad)


class LineHistory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'lines.db'

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self, a_odds, at):
        return [{'gid': 'g1', 'quotes': [{'venue': 'kalshi', 'outcome': 'A', 'odds': a_odds},
                                         {'venue': 'kalshi', 'outcome': 'B', 'odds': '1.9'}],
                 'fair_probability': {'A': '0.5', 'B': '0.5'}}]

    def test_records_and_reads_points_in_order(self):
        linewatch.record_lines(self.db, self.rows('2.10', NOW), NOW)
        linewatch.record_lines(self.db, self.rows('2.20', NOW + 60), NOW + 60)
        h = linewatch.line_history(self.db, 'g1')
        self.assertEqual([p['odds'] for p in h['kalshi|A']], ['2.10', '2.20'])
        self.assertEqual(float(h['fair|A'][0]['odds']), 2.0)  # fair shown as decimal odds

    def test_unchanged_price_is_not_duplicated(self):
        linewatch.record_lines(self.db, self.rows('2.10', NOW), NOW)
        linewatch.record_lines(self.db, self.rows('2.10', NOW + 60), NOW + 60)
        self.assertEqual(len(linewatch.line_history(self.db, 'g1')['kalshi|A']), 1)

    def test_old_points_are_pruned(self):
        linewatch.record_lines(self.db, self.rows('2.10', NOW), NOW)
        linewatch.record_lines(self.db, self.rows('2.30', NOW + 8 * 86400), NOW + 8 * 86400)
        self.assertEqual([p['odds'] for p in linewatch.line_history(self.db, 'g1')['kalshi|A']], ['2.30'])


class LineWatch(unittest.TestCase):
    ROW = {'gid': 'g1', 'title': 'A @ B', 'market': 'Moneyline', 'commence_at': START,
           'quotes': [{'venue': 'kalshi', 'outcome': 'A', 'odds': '2.10', 'role': 'bet', 'url': None},
                      {'venue': 'novig', 'outcome': 'A', 'odds': '2.30', 'role': 'bet', 'url': None},
                      {'venue': 'fanduel', 'outcome': 'A', 'odds': '2.50', 'role': 'signal', 'url': None}]}

    def watch(self, **kw):
        return {'id': 'w1', 'gid': 'g1', 'outcome': 'A', 'target': '2.20', 'venue': None, **kw}

    def test_hit_uses_best_bet_venue_only(self):
        hits = linewatch.check_watches([self.watch()], [self.ROW])
        self.assertEqual(len(hits), 1)
        self.assertEqual((hits[0]['venue'], hits[0]['odds']), ('novig', '2.30'))  # never the signal book

    def test_venue_filter_and_miss(self):
        self.assertEqual(linewatch.check_watches([self.watch(venue='kalshi')], [self.ROW]), [])
        self.assertEqual(linewatch.check_watches([self.watch(target='2.40')], [self.ROW]), [])
        self.assertEqual(linewatch.check_watches([self.watch(gid='zzz')], [self.ROW]), [])

    def test_store_add_remove_and_fire_once(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'watches.json'
            w = linewatch.add_watch(path, {'gid': 'g1', 'outcome': 'A', 'target': '+120', 'title': 'A @ B',
                                           'market': 'Moneyline'})
            self.assertEqual(w['target'], '2.2')
            self.assertEqual(len(linewatch.load_watches(path)), 1)
            hits = linewatch.fire(path, [self.ROW])
            self.assertEqual(len(hits), 1)
            self.assertEqual(linewatch.fire(path, [self.ROW]), [])  # one ping per watch
            linewatch.remove_watch(path, w['id'])
            self.assertEqual(linewatch.load_watches(path), [])

    def test_bad_watch_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'watches.json'
            for bad in ({'gid': 'g1', 'outcome': 'A', 'target': 'abc'},
                        {'gid': '', 'outcome': 'A', 'target': '2'},
                        {'gid': 'g1', 'outcome': 'A', 'target': '1.0'}):
                with self.assertRaises(ValueError):
                    linewatch.add_watch(path, bad)

    def test_alert_message_is_plain(self):
        from arbwatch.notify import message
        body, headers = message(linewatch.payload({**self.watch(), 'title': 'A @ B', 'market': 'Moneyline'},
                                                  'novig', '2.30', None))
        self.assertIn('Novig', body)
        self.assertIn('+130', body)
        self.assertIn('line alert', headers['Title'].lower())


if __name__ == '__main__':
    unittest.main()
