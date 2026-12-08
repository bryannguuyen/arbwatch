"""Middles: Over at a lower line + Under at a higher line (or spread sides)."""
from decimal import Decimal as D
import json
from pathlib import Path
import tempfile
import unittest

from arbwatch import arbscan
from arbwatch.arbscan import MarketGroup, Quote
from arbwatch.engine import Limits
from arbwatch.notify import message
from arbwatch.oddsapi import OddsSettings, OddsTracker, load_settings

from test_oddsapi import KEY, NOW, FakeClient

START = NOW + 3600


def ou(line, over, under, market='totals', who='', venues=('kalshi', 'novig')):
    pre = who + ' ' if who else ''
    o, u = f'{pre}Over {line}', f'{pre}Under {line}'
    quotes = (Quote(venues[0], o, D(over), NOW, None, 'https://kalshi.com/m'),
              Quote(venues[1], u, D(under), NOW, None, 'https://novig.com/events/1'))
    return MarketGroup('nba9', 'basketball_nba', 'LAL @ BOS', START, market,
                       (who + ' ' if who else '') + line, (o, u), quotes)


def spread(home_line, home_odds, away_odds):
    h = D(home_line)
    home, away = f'BOS {h:+}', f'LAL {-h:+}'
    quotes = (Quote('kalshi', home, D(home_odds), NOW), Quote('novig', away, D(away_odds), NOW))
    return MarketGroup('nba9', 'basketball_nba', 'LAL @ BOS', START, 'spreads', str(h), (home, away), quotes)


def find(groups, **kw):
    return arbscan.find_middles(groups, arbscan.Settings(), D('100'), NOW, **kw)


class Finder(unittest.TestCase):
    def test_total_middle(self):
        found = find([ou('220.5', '2.10', '1.60'), ou('223.5', '1.60', '2.10')])
        self.assertEqual(len(found), 1)
        m = found[0]
        self.assertEqual((m.low_line, m.high_line, m.gap), (D('220.5'), D('223.5'), D('3.0')))
        self.assertIn('Over 220.5', m.low.quote.outcome)
        self.assertIn('Under 223.5', m.high.quote.outcome)
        self.assertGreater(m.hit, 50)
        self.assertTrue(m.key.startswith('odds:mid:'))
        body, headers = message(m.payload())
        self.assertIn('Both win if the result between 220.5 and 223.5', body)
        self.assertEqual(len(json.loads(headers['Actions'])), 2)

    def test_no_middle_when_lines_wrong_way_or_too_costly(self):
        self.assertEqual(find([ou('223.5', '1.60', '2.10'), ou('220.5', '1.60', '1.60')]), [])
        self.assertEqual(find([ou('220.5', '1.80', '1.60'), ou('223.5', '1.60', '1.80')], max_loss=D('0.01')), [])

    def test_props_pair_only_same_player(self):
        a = ou('24.5', '2.10', '1.60', 'player_points', 'Jayson Tatum')
        b = ou('26.5', '1.60', '2.10', 'player_points_alternate', 'Jayson Tatum')
        c = ou('26.5', '1.60', '2.10', 'player_points', 'Jaylen Brown')
        found = find([a, b, c])
        self.assertEqual(len(found), 1)
        self.assertIn('Tatum', found[0].high.quote.outcome)

    def test_spread_middle(self):
        # BOS -3.5 and LAL +5.5: both win if BOS wins by 4 or 5.
        found = find([spread('-3.5', '2.05', '1.70'), spread('-5.5', '1.70', '2.05')])
        self.assertEqual(len(found), 1)
        m = found[0]
        self.assertEqual((m.low_line, m.high_line), (D('3.5'), D('5.5')))
        self.assertTrue(m.low.quote.outcome.startswith('BOS'))
        self.assertTrue(m.high.quote.outcome.startswith('LAL'))
        self.assertIn('BOS margin', m.window())

    def test_settings(self):
        s = load_settings({'api_key': KEY, 'middle_max_loss': '0.03', 'middle_alerts': True}, required=True)
        self.assertEqual((s.middle_max_loss, s.middle_alerts), (D('0.03'), True))
        for bad in ({'middle_max_loss': '0.5'}, {'middle_alerts': 'yes'}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                load_settings({'api_key': KEY, **bad}, required=True)


class Tracking(unittest.TestCase):
    def test_report_and_alert_switch(self):
        t0 = '2026-12-09T18:00:00Z'
        m = lambda pt, o, u: {'key': 'totals', 'last_update': t0, 'outcomes': [
            {'name': 'Over', 'price': o, 'point': pt}, {'name': 'Under', 'price': u, 'point': pt}]}
        ev = [{'id': 'nba9', 'sport_key': 'basketball_nba', 'commence_time': '2026-12-10T00:30:00Z',
               'home_team': 'Boston Celtics', 'away_team': 'Los Angeles Lakers', 'bookmakers': [
                   {'key': 'kalshi', 'last_update': t0, 'markets': [m('220.5', '2.10', '1.60')]},
                   {'key': 'novig', 'last_update': t0, 'markets': [m('223.5', '1.60', '2.10')]}]}]
        for alerts, want in ((False, []), (True, ['ODDS_MIDDLE'])):
            with tempfile.TemporaryDirectory() as d:
                s = OddsSettings(api_key=KEY, sports=('upcoming',), markets=('totals',),
                                 max_quote_age_seconds=600, alerts=True, middle_alerts=alerts)
                t = OddsTracker(s, Limits(), Path(d), FakeClient(ev), clock=lambda: NOW)
                got = t.poll(manual=True)
                self.assertEqual(len(t.report['middles']), 1)
                self.assertEqual([a.payload()['kind'] for a in got if a.payload()['kind'] == 'ODDS_MIDDLE'], want)


if __name__ == '__main__':
    unittest.main()
