"""Real cash per app from `keys`: saved without keys, used for tips and paper start."""
from decimal import Decimal as D
from pathlib import Path
import json
import tempfile
import unittest

from arbwatch import balances, bets
from arbwatch.paper import Paper, PaperSettings

NOW = 1_800_000_000.0
ROWS = [{'venue': 'kalshi', 'state': 'ok', 'cash': D('300')}, {'venue': 'novig', 'state': 'ok', 'cash': D('20')},
        {'venue': 'gemini', 'state': 'failed', 'error': 'x'}, {'venue': 'prophetx', 'state': 'ok', 'cash': None}]


class BalanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_saved_file_has_only_cash(self):
        balances.save(self.dir, ROWS, NOW)
        raw = json.loads((self.dir / 'balances.json').read_text())
        self.assertEqual(raw, {'checked_at': NOW, 'cash': {'kalshi': '300', 'novig': '20'}})
        self.assertEqual(balances.load(self.dir, NOW + 60)['cash']['kalshi'], D('300'))
        self.assertIsNone(balances.load(self.dir, NOW + balances.MAX_AGE + 1))

    def test_move_money_tips_use_real_cash(self):
        real = {'checked_at': NOW, 'cash': {'kalshi': D('300'), 'novig': D('20')}}
        s = bets.summary([], [], real)
        self.assertEqual(s['rebalance'][0]['from'], 'kalshi')
        self.assertEqual(s['real_cash']['cash']['novig'], '20')
        self.assertEqual(bets.summary([], [])['real_cash'], None)

    def test_paper_starts_from_real_cash(self):
        balances.save(self.dir, ROWS, None)
        p = Paper(self.dir / 'paper.db', PaperSettings())
        self.addCleanup(p.close)
        p.reset_from_real(self.dir)
        cash, _ = p.balances()
        self.assertEqual((cash['kalshi'], cash['novig'], cash['prophetx']), (D('300'), D('20'), D('0')))

    def test_paper_refuses_too_little_real_cash(self):
        balances.save(self.dir, [{'venue': 'kalshi', 'state': 'ok', 'cash': D('0.21')}], None)
        p = Paper(self.dir / 'paper.db', PaperSettings())
        self.addCleanup(p.close)
        with self.assertRaises(ValueError):
            p.reset_from_real(self.dir)


if __name__ == '__main__':
    unittest.main()
