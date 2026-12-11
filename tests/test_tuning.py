"""Self-tuning the pilot from shadow-mode rechecks."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from arbwatch import pilot, tuning

PRIORS = pilot.priors()


def shadow_db(path, rows):
    db = sqlite3.connect(path)
    db.execute('''CREATE TABLE shadow_checks (
        arb_key TEXT, found_at REAL, checked_at REAL, delay INTEGER, game TEXT, market TEXT,
        line TEXT, venues TEXT, live INTEGER, roi_found TEXT, roi_now TEXT, still_arb INTEGER,
        legs_found TEXT, legs_now TEXT, credits INTEGER, error TEXT)''')
    for delay, live, still, found, now, err in rows:
        db.execute('INSERT INTO shadow_checks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   ('k', 0, 0, delay, 'g', 'h2h', '', 'a+b', live, '0.02', None, still,
                    json.dumps(found), json.dumps(now), 1, err))
    db.commit()
    db.close()


class TuningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.db = self.dir / 'shadow.db'

    def test_measure_uses_shortest_delay_only(self):
        rows = [(15, 0, 1, ['2.10', '2.00'], ['2.10', '1.98'], None),  # 2nd leg 1% worse: not there
                (15, 0, 0, ['2.10', '2.00'], ['2.10', None], None),
                (45, 0, 0, ['2.10', '2.00'], [None, None], None),  # ignored (longer delay)
                (15, 0, 1, ['2.10', '2.00'], ['2.10', '2.00'], 'boom')]  # ignored (error)
        shadow_db(self.db, rows)
        m = tuning.measure(tuning._rows(self.db))['pregame']
        self.assertEqual((m['n'], m['delay']), (2, 15))
        self.assertAlmostEqual(m['leg_fill'], 2 / 4)
        self.assertAlmostEqual(m['slippage'], 0.01 / 3, places=6)
        self.assertAlmostEqual(m['miss_rate'], 0.5)
        self.assertNotIn('live', tuning.measure(tuning._rows(self.db)))

    def test_small_sample_changes_nothing(self):
        shadow_db(self.db, [(15, 1, 0, ['2.1', '2.0'], [None, None], None)] * (tuning.MIN_SAMPLES - 1))
        out = tuning.tune(self.db, PRIORS, 1000)
        self.assertEqual(out['rates']['live']['leg_fill'], PRIORS['live']['leg_fill'])

    def test_blend_moves_halfway_at_prior_weight_and_clamps(self):
        n = tuning.PRIOR_WEIGHT
        self.assertAlmostEqual(tuning.blend(0.8, 0.6, n, 'leg_fill'), 0.7)
        self.assertEqual(tuning.blend(0.8, 0.0, 10_000, 'leg_fill'), tuning.LIMITS['leg_fill'][0])
        self.assertEqual(tuning.blend(0.01, 0.5, 10_000, 'slippage'), tuning.LIMITS['slippage'][1])

    def test_big_sample_is_used_by_the_pilot(self):
        rows = [(15, 0, 1, ['2.1', '2.0'], ['2.1', '2.0'], None)] * 60 + \
               [(15, 0, 0, ['2.1', '2.0'], ['2.1', None], None)] * 60
        shadow_db(self.db, rows)
        out = tuning.tune(self.db, PRIORS, 1000)
        tuning.save(self.dir / 'tuning.json', out)
        data = tuning.load(self.dir / 'tuning.json', now=1000)
        rates = pilot.tuned_rates(data)
        self.assertLess(rates[False][0], PRIORS['pregame']['leg_fill'])  # 75% measured < 87% guess
        self.assertGreater(rates[False][0], 0.75)
        self.assertEqual(rates[True][0], pilot.LEG_FILL[True])  # No live data: unchanged.
        self.assertIn('pregame: 120 rechecks', tuning.describe(PRIORS, out))

    def test_load_fails_closed(self):
        path = self.dir / 'tuning.json'
        self.assertIsNone(tuning.load(path))
        path.write_text('{"version": 1, "updated_at": 0, "rates": {"pregame": {"leg_fill": 5}}}')
        self.assertIsNone(tuning.load(path))
        path.write_text('{"version": 1, "updated_at": 0, "rates": {"pregame": {"leg_fill": 0.8}}}')
        self.assertIsNotNone(tuning.load(path, now=100))
        self.assertIsNone(tuning.load(path, now=30 * 86400))  # Too old.

    def test_no_shadow_db_keeps_estimates(self):
        out = tuning.tune(self.dir / 'missing.db', PRIORS, 1000)
        self.assertEqual(out['rates']['pregame']['leg_fill'], PRIORS['pregame']['leg_fill'])

    def test_simulated_uses_rates(self):
        sim = pilot.Simulated(lambda: 0.5, {False: (0.4, pilot.Decimal('0')), True: (0.9, pilot.Decimal('0'))})
        leg = {'stake': pilot.Decimal('10'), 'odds': pilot.Decimal('2')}
        self.assertFalse(sim.buy(leg, False)['ok'])
        self.assertTrue(sim.buy(leg, True)['ok'])
        self.assertEqual(sim.buy(leg, True)['payout'], pilot.Decimal('20.00'))


if __name__ == '__main__':
    unittest.main()
