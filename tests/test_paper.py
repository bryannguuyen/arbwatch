"""Paper trading with a fake $4,000 bankroll."""
from decimal import Decimal as D
from pathlib import Path
import tempfile
import unittest

from arbwatch import arbscan, paper
from arbwatch.arbscan import MarketGroup, Quote
from arbwatch.paper import Paper, PaperSettings, load_settings

NOW = 1_800_000_000.0


def arb(event='g1', kalshi='2.20', novig='2.20', limit=None):
    quotes = (Quote('kalshi', 'A', D(kalshi), NOW, limit), Quote('novig', 'B', D(novig), NOW))
    g = MarketGroup(event, 'basketball_nba', 'B @ A', NOW + 3600, 'h2h', '', ('A', 'B'), quotes)
    a = arbscan.find_arb(g, arbscan.Settings(), D('100'), NOW)
    assert a is not None
    return a


class Paper_(unittest.TestCase):
    def book(self, **kw):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        b = Paper(Path(d.name) / 'p.db', PaperSettings(miss_rate=D(0), **kw), clock=lambda: NOW)
        self.addCleanup(b.close)
        return b

    def test_sizes_to_five_percent_and_locks_cash(self):
        b = self.book()
        r = b.record([arb()], NOW)
        self.assertEqual(r[0]['status'], 'open')
        s = b.summary(NOW)
        self.assertEqual(s['bankroll'], '4000.00')
        t = s['trades'][0]
        self.assertLessEqual(D(t['cost']), D('200'))  # 5% of $4,000
        self.assertGreater(D(t['cost']), D('190'))
        self.assertEqual(D(s['venues']['kalshi']['locked']) + D(s['venues']['kalshi']['cash']), D('1000'))
        self.assertEqual(s['counts']['open'], 1)

    def test_one_position_per_market_and_settles_with_profit(self):
        b = self.book()
        b.record([arb()], NOW)
        self.assertEqual(b.record([arb()], NOW + 60), [])
        s = b.summary(NOW + 3600 + 3 * 3600 + 1)
        self.assertEqual(s['counts']['settled'], 1)
        self.assertGreater(D(s['realized_profit']), 0)
        self.assertEqual(D(s['bankroll']), D('4000') + D(s['realized_profit']))
        self.assertIn('Running profit', b.csv(NOW + 99999))

    def test_cash_and_bet_limits(self):
        b = self.book()
        self.assertLess(D(b.record([arb(limit=D('30'))], NOW)[0]['cost']), D('60'))
        b2 = self.book(venues=('kalshi', 'polymarket_us'))  # No Novig account.
        self.assertEqual(b2.record([arb()], NOW)[0]['status'], 'skipped')

    def test_runs_out_of_cash(self):
        b = self.book(bankroll=D('400'), max_stake_pct=D('1'), min_stake=D('20'))
        statuses = [b.record([arb(event=f'g{i}')], NOW)[0]['status'] for i in range(4)]
        self.assertEqual(statuses[0], 'open')
        self.assertIn('skipped', statuses)

    def test_misses_are_recorded_not_paid(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        b = Paper(Path(d.name) / 'p.db', PaperSettings(miss_rate=D('0.9')), clock=lambda: NOW)
        self.addCleanup(b.close)
        statuses = [b.record([arb(event=f'g{i}')], NOW)[0]['status'] for i in range(10)]
        self.assertIn('missed', statuses)
        self.assertEqual(b.summary(NOW)['counts']['missed'], statuses.count('missed'))

    def test_direct_feed_payload(self):
        b = self.book()
        p = {'kind': 'CONDITIONAL_OPPORTUNITY', 'settlement_group': 'nba-x', 'title': 'X at Y',
             'yes_team': 'X', 'no_team': 'Y', 'yes_venue': 'kalshi', 'no_venue': 'polymarket_us',
             'quantity': 100, 'yes_limit_price': '0.45', 'no_limit_price': '0.50',
             'yes_fee_ceiling': '1.00', 'no_fee_ceiling': '1.00', 'expires_at': NOW + 600}
        r = b.record([p], NOW)
        self.assertEqual(r[0]['status'], 'open')
        self.assertEqual(D(r[0]['cost']), D('97.00'))  # Never sized above the book depth.

    def test_settings_and_reset(self):
        s = load_settings({'bankroll': '4000', 'max_stake_pct': '0.03', 'venues': ['kalshi', 'novig']})
        self.assertEqual((s.bankroll, s.max_stake_pct, s.venues), (D('4000'), D('0.03'), ('kalshi', 'novig')))
        for bad in ({'bankroll': '5'}, {'venues': ['fanduel']}, {'miss_rate': '1'}, {'surprise': 1}, {'enabled': 'yes'}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                load_settings(bad)
        b = self.book()
        b.record([arb()], NOW)
        self.assertEqual(b.reset(D('5000'))['bankroll'], '5000.00')
        self.assertEqual(b.summary(NOW)['counts']['open'], 0)


if __name__ == '__main__':
    unittest.main()
