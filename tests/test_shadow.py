"""Shadow mode: recheck an arb's legs a few seconds later, read only."""
from decimal import Decimal as D
from pathlib import Path
import tempfile
import unittest

from arbwatch import arbscan, shadow
from arbwatch.arbscan import MarketGroup, Quote
from arbwatch.oddsapi import OddsSettings

NOW = 1_800_000_000.0
START = '2027-01-15T09:00:00Z'  # Well after NOW: pregame.
KEY = 'k' * 32


def make_arb(venue_a='kalshi', venue_b='novig'):
    from arbwatch.oddsapi import iso_seconds
    quotes = (Quote(venue_a, 'Home', D('2.20'), NOW), Quote(venue_b, 'Away', D('2.20'), NOW))
    g = MarketGroup('e1', 'basketball_nba', 'Away @ Home', iso_seconds(START), 'h2h', '', ('Home', 'Away'), quotes)
    return arbscan.find_arb(g, arbscan.Settings(), D('100'), NOW)


def event(home_odds, away_odds, venues=('kalshi', 'novig')):
    books = [{'key': venues[0], 'markets': [{'key': 'h2h', 'last_update': '2027-01-15T08:00:00Z',
                                             'outcomes': [{'name': 'Home', 'price': home_odds}]}]},
             {'key': venues[1], 'markets': [{'key': 'h2h', 'last_update': '2027-01-15T08:00:00Z',
                                             'outcomes': [{'name': 'Away', 'price': away_odds}]}]}]
    return {'id': 'e1', 'sport_key': 'basketball_nba', 'home_team': 'Home', 'away_team': 'Away',
            'commence_time': START, 'bookmakers': books}


class Budget:
    def __init__(self, ok=True):
        self.ok, self.spent = ok, []

    def allows(self, cost):
        return self.ok

    def spend(self, cost, quota, touch=True):
        self.spent.append((cost, touch))


class Client:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def get(self, path, params):
        self.calls.append((path, params))
        return self.replies.pop(0), {'last': 1}, NOW, NOW


class Tracker:
    def __init__(self, replies, ok=True, direct=False):
        self.settings = OddsSettings(api_key=KEY, bet_venues=('kalshi', 'novig', 'prophetx'),
                                     signal_venues=(), prophetx_direct=direct)
        self.client, self.budget = Client(replies), Budget(ok)
        self.prophetx_calls = 0

    def add_prophetx(self, events, errors):
        self.prophetx_calls += 1


class Shadow_(unittest.TestCase):
    def make(self, replies, **kw):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        clock = [NOW]
        self.path = Path(d.name) / 's.db'
        tracker = Tracker(replies, **{k: v for k, v in kw.items() if k in ('ok', 'direct')})
        s = shadow.Shadow(self.path, tracker, shadow.ShadowSettings(True, (15, 45), kw.get('cap', 60)),
                          clock=lambda: clock[0])
        self.addCleanup(s.close)
        return s, tracker, clock

    def test_rechecks_at_each_delay_and_records_survival(self):
        s, t, clock = self.make([event('2.20', '2.20'), event('1.80', '2.00')])
        s.add([make_arb()])
        self.assertEqual(s.run_due(), 0)
        clock[0] = NOW + 15
        self.assertEqual(s.run_due(), 1)
        clock[0] = NOW + 45
        self.assertEqual(s.run_due(), 1)
        out = shadow.summary(self.path)
        self.assertEqual(out['by_delay'], {'15s': [1, 1], '45s': [0, 1]})
        self.assertEqual(out['by_timing'], {'pregame': [1, 2]})
        path, params = t.client.calls[0]
        self.assertEqual(path, '/v4/sports/basketball_nba/events/e1/odds')
        self.assertEqual((params['markets'], params['bookmakers']), ('h2h', 'kalshi,novig'))
        # Credits count toward the day but never push back the next scan.
        self.assertEqual(t.budget.spent, [(1, False), (1, False)])
        self.assertIn('still an arb 1/1', shadow.describe(out))

    def test_same_arb_is_not_rescheduled_within_ten_minutes(self):
        s, _, _ = self.make([])
        s.add([make_arb()])
        s.add([make_arb()])
        self.assertEqual(len(s.pending), 2)

    def test_credit_cap_stops_calls(self):
        s, t, clock = self.make([], ok=False)
        s.add([make_arb()])
        clock[0] = NOW + 100
        s.run_due()
        self.assertEqual(t.client.calls, [])
        self.assertEqual(shadow.summary(self.path)['by_delay'], {})

    def test_prophetx_leg_uses_direct_feed_not_credits(self):
        s, t, clock = self.make([event('2.20', '2.20')], direct=True)
        s.add([make_arb('kalshi', 'prophetx')])
        clock[0] = NOW + 15
        s.run_due()
        self.assertEqual(t.client.calls[0][1]['bookmakers'], 'kalshi')
        self.assertEqual(t.prophetx_calls, 1)

    def test_gemini_arbs_are_left_out(self):
        s, _, _ = self.make([])
        s.add([make_arb('kalshi', 'gemini')])
        self.assertEqual(s.pending, [])

    def test_settings(self):
        self.assertFalse(shadow.load_settings({}).enabled)
        self.assertEqual(shadow.load_settings({'shadow': {'enabled': True, 'delays': [60, 10]}}).delays, (10, 60))
        for bad in ({'enabled': 'yes'}, {'delays': [0]}, {'delays': []}, {'surprise': 1}):
            with self.assertRaises(ValueError):
                shadow.load_settings({'shadow': bad})


if __name__ == '__main__':
    unittest.main()
