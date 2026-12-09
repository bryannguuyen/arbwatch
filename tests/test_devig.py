"""Devig methods for the fair price (multiplicative, additive, power, worst case)."""
from decimal import Decimal as D
import unittest

from arbwatch import arbscan
from arbwatch.arbscan import MarketGroup, Quote
from arbwatch.oddsapi import load_settings

from test_oddsapi import KEY, NOW

START = NOW + 3600


def group(fd=('1.50', '2.50')):
    names = ('Fav', 'Dog', 'Draw')[:len(fd)]
    quotes = tuple(Quote('fanduel', n, D(o), NOW) for n, o in zip(names, fd))
    return MarketGroup('e1', 'basketball_nba', 'A @ B', START, 'h2h', '', names, quotes)


def fair(g, method):
    return arbscan.fair_probabilities(g, ('fanduel',), NOW, 60, method)


class Methods(unittest.TestCase):
    # 1.50 / 2.50 -> implied 0.6667 + 0.40 = 1.0667 (6.67% hold).
    def test_multiplicative_is_default_and_unchanged(self):
        g = group()
        self.assertEqual(arbscan.fair_probabilities(g, ('fanduel',), NOW, 60), fair(g, 'multiplicative'))
        p = fair(g, 'multiplicative')
        self.assertAlmostEqual(float(p['Fav']), 0.625, places=4)
        self.assertAlmostEqual(float(p['Dog']), 0.375, places=4)

    def test_additive_takes_equal_share_of_hold(self):
        p = fair(group(), 'additive')
        self.assertAlmostEqual(float(p['Fav']), 0.63333, places=4)
        self.assertAlmostEqual(float(p['Dog']), 0.36667, places=4)

    def test_power_sums_to_one_and_shades_longshot_more(self):
        p = fair(group(), 'power')
        self.assertAlmostEqual(float(sum(p.values())), 1.0, places=6)
        mult = fair(group(), 'multiplicative')
        self.assertLess(p['Dog'], mult['Dog'])
        self.assertGreater(p['Fav'], mult['Fav'])

    def test_worst_case_uses_lowest_fair_chance_per_side(self):
        g = group()
        p = fair(g, 'worst')
        for o in ('Fav', 'Dog'):
            self.assertEqual(p[o], min(fair(g, m)[o] for m in ('multiplicative', 'additive', 'power')))

    def test_additive_fails_closed_when_a_side_goes_negative(self):
        # 3-way with a 14% hold: additive would push the 30.0 long shot below zero.
        g = group(('1.10', '5.0', '30'))
        self.assertIsNone(fair(g, 'additive'))
        self.assertIsNone(fair(g, 'worst'))
        self.assertIsNotNone(fair(g, 'power'))

    def test_unknown_method_is_rejected(self):
        with self.assertRaises(ValueError):
            fair(group(), 'magic')

    def test_ev_lower_under_worst_case(self):
        g = group()
        self.assertLessEqual(fair(g, 'worst')['Dog'], fair(g, 'multiplicative')['Dog'])


class Config(unittest.TestCase):
    def test_default_is_multiplicative(self):
        self.assertEqual(load_settings({'api_key': KEY}, required=True).devig, 'multiplicative')

    def test_accepts_known_methods(self):
        for m in ('multiplicative', 'additive', 'power', 'worst'):
            self.assertEqual(load_settings({'api_key': KEY, 'devig': m}, required=True).devig, m)

    def test_rejects_unknown_method(self):
        with self.assertRaises(ValueError):
            load_settings({'api_key': KEY, 'devig': 'magic'}, required=True)


if __name__ == '__main__':
    unittest.main()
