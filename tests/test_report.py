"""Results report: the paper ledger broken down by app, pair, league, market, hour."""
from decimal import Decimal as D
import unittest

from arbwatch import report

H = 3600.0
START = 1_800_000_000.0


def trade(venues, profit, cost='100', status='settled', live=True, sport='basketball_nba',
          title='Los Angeles Lakers @ Boston Celtics', market='Moneyline', at=START):
    settle = (at - 600 if live else at + 3600) + 3 * H
    return {'status': status, 'profit': profit, 'cost': cost if status in ('open', 'settled') else '0',
            'created_at': at, 'settle_at': settle, 'sport': sport, 'title': title, 'market': market,
            'legs': [{'venue': v, 'stake': '50' if status in ('open', 'settled') else '0'} for v in venues]}


class ReportTests(unittest.TestCase):
    def build(self, rows):
        return report.build(rows, settle_hours=3)

    def test_totals_and_roi(self):
        r = self.build([trade(('kalshi', 'prophetx'), '3.00'), trade(('novig', 'prophetx'), '1.00', status='open'),
                        trade(('kalshi', 'novig'), '0', status='missed')])
        t = r['totals']
        self.assertEqual((t['placed'], t['missed'], t['settled'], t['open']), (2, 1, 1, 1))
        self.assertEqual(D(t['staked']), D('200'))
        self.assertEqual(D(t['profit']), D('4.00'))
        self.assertEqual(D(t['roi']), D('0.02'))

    def test_by_app_and_pair(self):
        r = self.build([trade(('kalshi', 'prophetx'), '3.00'), trade(('prophetx', 'novig'), '1.00')])
        apps = {a['key']: a for a in r['by_app']}
        self.assertEqual(apps['prophetx']['arbs'], 2)
        self.assertEqual(D(apps['prophetx']['stake']), D('100'))
        self.assertEqual(r['by_app'][0]['key'], 'prophetx')  # Most used first.
        pairs = {p['key']: p for p in r['by_pair']}
        self.assertEqual(set(pairs), {'Kalshi + ProphetX', 'Novig + ProphetX'})
        self.assertEqual(D(pairs['Kalshi + ProphetX']['profit']), D('3.00'))

    def test_league_timing_and_hour(self):
        r = self.build([trade(('kalshi', 'prophetx'), '3.00', live=False),
                        trade(('kalshi', 'prophetx'), '2.00', sport=None, title='Vancouver Canucks @ San Jose Sharks')])
        self.assertEqual({x['key'] for x in r['by_league']}, {'NBA', 'NHL'})
        self.assertEqual({x['key']: x['arbs'] for x in r['by_timing']}, {'Pre-game': 1, 'In-play': 1})
        self.assertEqual(len(r['by_hour']), 1)

    def test_suspect_gemini_and_too_good_are_split_out(self):
        r = self.build([trade(('gemini', 'novig'), '18.00'), trade(('kalshi', 'prophetx'), '2.00')])
        self.assertEqual(r['suspect']['arbs'], 1)
        self.assertEqual(D(r['clean']['profit']), D('2.00'))

    def test_empty(self):
        r = self.build([])
        self.assertEqual(r['totals']['placed'], 0)
        self.assertIsNone(r['totals']['roi'])

    def test_text(self):
        txt = report.text(self.build([trade(('kalshi', 'prophetx'), '3.00')]))
        self.assertIn('Kalshi + ProphetX', txt)
        self.assertIn('ProphetX', txt)


if __name__ == '__main__':
    unittest.main()
