"""Bet log and bankroll ledger."""
from decimal import Decimal as D
import sqlite3
import unittest

from arbwatch.bets import Ledger, profit, summary, validate_bet, validate_transaction

NOW = 1_800_000_000
WHEN = '2026-12-08T20:00:00+00:00'


def bet(**kw):
    raw = {'event': 'LAL @ BOS', 'market': 'moneyline', 'pick': 'Lakers', 'venue': 'kalshi', 'kind': 'arb',
           'status': 'open', 'odds': '2.10', 'stake': '50.00', 'fee': '0.50', 'placed_at': WHEN}
    raw.update(kw)
    return validate_bet(raw, NOW)


class Validation(unittest.TestCase):
    def test_profit_by_status(self):
        self.assertIsNone(profit(bet()))
        self.assertEqual(profit(bet(status='won')), D('54.50'))   # 105 back - 50 - 0.50
        self.assertEqual(profit(bet(status='lost')), D('-50.50'))
        self.assertEqual(profit(bet(status='void')), D('-0.50'))
        self.assertEqual(profit(bet(status='cashed_out', cashout='60.00')), D('9.50'))

    def test_rejections(self):
        for bad in ({'odds': '0.9'}, {'stake': '0'}, {'stake': '1.234'}, {'venue': 'fanduel'},
                    {'status': 'pending'}, {'event': ''}, {'placed_at': '2099-01-01T00:00:00+00:00'},
                    {'cashout': '5'}, {'odds': 1.9}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bet(**bad)
        for bad in ({'kind': 'deposit', 'amount': '-5'}, {'kind': 'gift', 'amount': '5'},
                    {'kind': 'deposit', 'amount': '0'}, {'venue': 'draftkings', 'kind': 'deposit', 'amount': '5'}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_transaction({'venue': 'kalshi', 'at': WHEN, **bad}, NOW)


class Summary(unittest.TestCase):
    def test_balances_and_results(self):
        txs = [validate_transaction({'venue': 'kalshi', 'kind': 'deposit', 'amount': '500', 'at': WHEN}, NOW),
               validate_transaction({'venue': 'novig', 'kind': 'deposit', 'amount': '300', 'at': WHEN}, NOW),
               validate_transaction({'venue': 'novig', 'kind': 'withdrawal', 'amount': '50', 'at': WHEN}, NOW)]
        bets = [bet(status='won'), bet(venue='novig', pick='Celtics', odds='2.00', fee='0', status='lost'),
                bet(kind='ev', stake='20.00', fee='0')]
        s = summary(bets, txs)
        self.assertEqual(s['venues']['kalshi']['balance'], '534.50')  # 500 - 50.50 - 20 + 105
        self.assertEqual(s['venues']['novig']['balance'], '200.00')
        self.assertEqual(s['open_stake'], '20.00')
        self.assertEqual(s['bankroll'], '754.50')
        self.assertEqual(s['realized_profit'], '4.50')  # The arb: +54.50 - 50 (Novig leg, no fee)
        self.assertEqual(s['by_kind']['arb']['settled'], 2)
        self.assertEqual(s['by_kind']['ev']['bets'], 1)


class LedgerDb(unittest.TestCase):
    def test_save_settle_archive(self):
        db = sqlite3.connect(':memory:')
        led = Ledger(db)
        raw = {'event': 'A @ B', 'pick': 'A', 'venue': 'prophetx', 'kind': 'ev', 'status': 'open',
               'odds': '2.5', 'stake': '10', 'placed_at': WHEN}
        oid = led.save_bet(raw)['id']
        led.save_bet({**raw, 'status': 'won'}, oid)
        led.add_transaction({'venue': 'prophetx', 'kind': 'deposit', 'amount': '100', 'at': WHEN})
        out = led.list()
        self.assertEqual(out['bets'][0]['profit'], '15.00')
        self.assertEqual(out['summary']['venues']['prophetx']['balance'], '115.00')
        led.archive_bet(oid, True)
        self.assertEqual(led.list()['bets'], [])
        with self.assertRaises(ValueError):
            led.save_bet(raw, 999)
        tx = led.list()['transactions'][0]['id']
        led.remove_transaction(tx)
        self.assertEqual(led.list()['transactions'], [])


if __name__ == '__main__':
    unittest.main()
