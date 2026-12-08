"""Closing-line value on logged bets, and cash rebalancing across apps."""
from contextlib import closing
from decimal import Decimal as D
from pathlib import Path
import sqlite3
import tempfile
import unittest

from arbwatch import bets
from arbwatch.paper import Paper, PaperSettings
from test_paper import NOW, arb


def bet(**kw):
    return {'event': 'B @ A', 'pick': 'A', 'venue': 'kalshi', 'kind': 'ev', 'status': 'open',
            'odds': '2.10', 'stake': '50', 'placed_at': '2026-12-08T20:00:00Z', **kw}


class Rebalance(unittest.TestCase):
    def test_moves_even_out_cash(self):
        moves = bets.rebalance({'kalshi': D('1752.84'), 'polymarket_us': D('759.23'),
                                'novig': D('479.14'), 'prophetx': D('1194.63')})
        cash = {'kalshi': D('1752.84'), 'polymarket_us': D('759.23'), 'novig': D('479.14'), 'prophetx': D('1194.63')}
        for m in moves:
            cash[m['from']] -= D(m['amount'])
            cash[m['to']] += D(m['amount'])
        self.assertLess(max(cash.values()) - min(cash.values()), 50)

    def test_nothing_to_move_when_even(self):
        self.assertEqual(bets.rebalance({'kalshi': D('1000'), 'novig': D('1010')}), [])

    def test_paper_auto_rebalances_weekly(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        clock = [NOW]
        b = Paper(Path(d.name) / 'p.db', PaperSettings(miss_rate=D(0)), clock=lambda: clock[0])
        self.addCleanup(b.close)
        b.record([arb('g1')])
        clock[0] = NOW + 8 * 86400
        b.record([arb('g2')])
        self.assertTrue(b.transfers())
        s = b.summary()
        self.assertEqual(D(s['bankroll']), D('4000') + D(s['realized_profit']))


class ClosingLine(unittest.TestCase):
    def test_validate_keeps_link_and_close_fields(self):
        v = bets.validate_bet(bet(market_ref='e1|Moneyline', outcome='A', commence_at=NOW, close_odds='2.0'))
        self.assertEqual((v['market_ref'], v['outcome'], v['close_odds']), ('e1|Moneyline', 'A', '2.0'))
        self.assertEqual(bets.clv(v), D('0.05'))

    def test_track_closing_uses_fair_price_until_start(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = Path(d.name) / 'a.db'
        with closing(sqlite3.connect(path)) as db:
            led = bets.Ledger(db)
            led.save_bet(bet(market_ref='e1|Moneyline', outcome='A', commence_at=NOW + 600))
            led.save_bet(bet(pick='other'))  # not linked: untouched
        group = {'event_id': 'e1', 'market': 'Moneyline', 'commence_at': NOW + 600,
                 'fair_probability': {'A': '0.5', 'B': '0.5'}, 'quotes': [{'outcome': 'A', 'odds': '2.2'}]}
        self.assertEqual(bets.track_closing(path, [group], now=NOW), 1)
        group['fair_probability']['A'] = '0.4'
        self.assertEqual(bets.track_closing(path, [group], now=NOW + 700), 0)  # game started: close is fixed
        with closing(sqlite3.connect(path)) as db:
            listed = bets.Ledger(db).list()
        linked = [b for b in listed['bets'] if b['payload'].get('market_ref')][0]
        self.assertEqual(linked['clv'], '0.0500')
        self.assertEqual(listed['summary']['clv'], {'bets': 1, 'average': '0.0500', 'beat_close': 1, 'expected_profit': '2.50', 'actual_profit': '0.00'})

    def test_falls_back_to_best_price_without_fair(self):
        price, src = bets.closing_price({'quotes': [{'outcome': 'A', 'odds': '1.9'}, {'outcome': 'A', 'odds': '2.05'}]}, 'A')
        self.assertEqual((price, src), (D('2.05'), 'best'))


class Digest(unittest.TestCase):
    def test_once_a_day_after_the_hour(self):
        from datetime import datetime
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        base = datetime(2026, 12, 8, 10, 0).timestamp()  # local 10am
        b = Paper(Path(d.name) / 'p.db', PaperSettings(miss_rate=D(0), daily_summary_hour=22), clock=lambda: base)
        self.addCleanup(b.close)
        self.assertIsNone(b.daily_digest(base))
        late = datetime(2026, 12, 8, 22, 30).timestamp()
        text = b.daily_digest(late)
        self.assertIn('Bankroll $4,000.00', text)
        self.assertIsNone(b.daily_digest(late + 60))
        off = Paper(Path(d.name) / 'q.db', PaperSettings(daily_summary_hour=-1), clock=lambda: late)
        self.addCleanup(off.close)
        self.assertIsNone(off.daily_digest(late))
