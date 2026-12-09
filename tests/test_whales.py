"""Whale watch: big Kalshi sports trades from the public tape."""
from decimal import Decimal as D
import json
import unittest

from arbwatch import whales
from arbwatch.marketdata import BASES, Response


def trade(ticker, count, yes, side='yes', at='2026-12-08T20:00:00Z'):
    return {'trade_id': 'x', 'ticker': ticker, 'count_fp': count, 'yes_price_dollars': yes,
            'no_price_dollars': str(1 - D(yes)), 'taker_outcome_side': side, 'created_time': at}


class Fetch:
    def __init__(self, trades):
        self.trades, self.calls = trades, []

    def __call__(self, url):
        self.calls.append(url)
        if '/markets/trades' in url:
            body = {'trades': self.trades, 'cursor': ''}
        else:
            body = {'market': {'title': 'Spurs at Grizzlies', 'yes_sub_title': 'Spurs'}}
        return Response(url, 0, 0, json.dumps(body))


class Whales(unittest.TestCase):
    def setUp(self):
        whales._CACHE.update(at=0.0, key=None, value=None)
        whales.TITLES.clear()

    def test_filters_sports_and_size(self):
        f = Fetch([trade('KXNBAGAME-26DEC09SASMEM-SAS', '5000.00', '0.40'),
                   trade('KXNBAGAME-26DEC09SASMEM-SAS', '100.00', '0.40'),
                   trade('KXNBAGAME-26DEC09SASMEM-MEM', '3000.00', '0.40', side='no',
                         at='2026-12-08T20:05:00Z'),
                   trade('KXFEDRATE-26DEC', '90000.00', '0.50'),
                   {'ticker': 'bad ticker!', 'count_fp': '1'}])
        r = whales.whales(D('1000'), fetch=f, clock=lambda: 1.0)
        self.assertTrue(f.calls[0].startswith(BASES['kalshi'] + '/markets/trades?limit=1000'))
        self.assertEqual([w['dollars'] for w in r['whales']], ['1800.00', '2000.00'])  # newest first
        self.assertEqual(r['whales'][0]['side'], 'no')
        self.assertEqual(r['whales'][1]['title'], 'Spurs at Grizzlies · Spurs')
        self.assertEqual(r['sports_trades'], 3)
        self.assertEqual(r['markets'][0]['yes'], '2000.00')

    def test_cached_for_30_seconds(self):
        f = Fetch([trade('KXNBAGAME-A', '5000', '0.5')])
        whales.whales(D('1000'), fetch=f, clock=lambda: 100.0)
        n = len(f.calls)
        whales.whales(D('1000'), fetch=f, clock=lambda: 120.0)
        self.assertEqual(len(f.calls), n)
        whales.whales(D('1000'), fetch=f, clock=lambda: 140.0)
        self.assertGreater(len(f.calls), n)

    def test_rejects_bad_trades(self):
        for t in (trade('KXNBA-A', '0', '0.5'), trade('KXNBA-A', '5', '1.00'), {**trade('KXNBA-A', '5', '0.5'), 'taker_outcome_side': 'maybe'}):
            self.assertIsNone(whales.parse_trade(t))


if __name__ == '__main__':
    unittest.main()
