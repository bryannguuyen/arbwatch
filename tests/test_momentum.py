"""Momentum alerts and the sharp-reference (+EV) option."""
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
O, U = 'Over 220.5', 'Under 220.5'


def grp(kalshi=('2.00', '1.80'), novig=None, fd=('1.91', '1.91')):
    quotes = [Quote('kalshi', O, D(kalshi[0]), NOW, None, 'https://kalshi.com/markets/x'),
              Quote('kalshi', U, D(kalshi[1]), NOW),
              Quote('fanduel', O, D(fd[0]), NOW), Quote('fanduel', U, D(fd[1]), NOW)]
    if novig:
        quotes += [Quote('novig', O, D(novig[0]), NOW), Quote('novig', U, D(novig[1]), NOW)]
    return MarketGroup('nba9', 'basketball_nba', 'LAL @ BOS', START, 'totals', '220.5', (O, U), tuple(quotes))


def moms(g, before, prev_odds, min_move=D('0.03')):
    fair = arbscan.fair_probabilities(g, ('fanduel',), NOW, 60)
    return arbscan.find_momentum(g, arbscan.Settings(), fair, before, prev_odds, NOW - 300,
                                 D('100'), NOW, min_move, D('0.001'))


class Finder(unittest.TestCase):
    moved = ('1.70', '2.15')  # FanDuel now ~55.8% on the Over (was 50%).

    def test_stale_price_after_sharp_move(self):
        found = moms(grp(fd=self.moved), {O: D('0.5'), U: D('0.5')}, {('kalshi', O): D('2.00')})
        self.assertEqual(len(found), 1)
        m = found[0]
        self.assertEqual((m.quote.venue, m.quote.outcome), ('kalshi', O))
        self.assertGreater(m.move, D('0.05'))
        self.assertGreater(m.ev, 0)
        self.assertTrue(m.key.startswith('odds:mom:'))
        body, headers = message(m.payload())
        self.assertIn('still shows 2.000', body)
        self.assertIn('NOT an arb', body)
        self.assertEqual(json.loads(headers['Actions'])[0]['url'], 'https://kalshi.com/markets/x')

    def test_venue_already_moved_or_small_move(self):
        self.assertEqual(moms(grp(fd=self.moved), {O: D('0.5'), U: D('0.5')}, {('kalshi', O): D('2.10')}), [])
        self.assertEqual(moms(grp(fd=self.moved), {O: D('0.5'), U: D('0.5')}, {}), [])
        self.assertEqual(moms(grp(), {O: D('0.49'), U: D('0.51')}, {('kalshi', O): D('2.00')}), [])
        self.assertEqual(moms(grp(fd=self.moved), {O: D('0.5'), U: D('0.5')}, {('kalshi', O): D('2.00')},
                              min_move=D('0.10')), [])

    def test_stale_price_must_still_be_plus_ev(self):
        # Sharp moved but the stale price is still worse than the new fair price.
        self.assertEqual(moms(grp(kalshi=('1.60', '2.30'), fd=self.moved), {O: D('0.5'), U: D('0.5')},
                              {('kalshi', O): D('1.60')}), [])


class SharpReference(unittest.TestCase):
    def test_settings(self):
        s = load_settings({'api_key': KEY, 'ev_reference': ['novig', 'fanduel'], 'momentum_min': '0.04',
                           'momentum_alerts': True, 'momentum_window_minutes': 45}, required=True)
        self.assertEqual(s.reference, ('novig', 'fanduel'))
        self.assertEqual((s.momentum_min, s.momentum_alerts, s.momentum_window_minutes),
                         (D('0.04'), True, 45.0))
        self.assertEqual(load_settings({'api_key': KEY}, required=True).reference,
                         ('fanduel', 'draftkings', 'pinnacle', 'betonlineag'))
        for bad in ({'ev_reference': ['bovada']}, {'momentum_min': '0'}, {'momentum_alerts': 1},
                    {'momentum_window_minutes': 0}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                load_settings({'api_key': KEY, **bad}, required=True)

    def test_reference_venue_is_never_bet_against_itself(self):
        g = grp(kalshi=('2.20', '1.70'), novig=('2.02', '2.02'))
        fair = arbscan.fair_probabilities(g, ('novig',), NOW, 60)
        found = arbscan.find_ev(g, arbscan.Settings(), fair, 1, D('100'), NOW, D('0.02'), reference=('novig',))
        self.assertEqual({b.quote.venue for b in found}, {'kalshi'})
        self.assertEqual(found[0].payload()['reference'], ['novig'])


def event(fd, kalshi=('2.00', '1.80'), novig=None):
    t = '2026-12-09T18:00:00Z'
    m = lambda over, under: [{'key': 'totals', 'last_update': t, 'outcomes': [
        {'name': 'Over', 'price': over, 'point': '220.5'}, {'name': 'Under', 'price': under, 'point': '220.5'}]}]
    books = [{'key': 'kalshi', 'last_update': t, 'markets': m(*kalshi)},
             {'key': 'fanduel', 'last_update': t, 'markets': m(*fd)}]
    if novig:
        books.append({'key': 'novig', 'last_update': t, 'markets': m(*novig)})
    return [{'id': 'nba9', 'sport_key': 'basketball_nba', 'commence_time': '2026-12-10T00:30:00Z',
             'home_team': 'Boston Celtics', 'away_team': 'Los Angeles Lakers', 'bookmakers': books}]


class Tracking(unittest.TestCase):
    def tracker(self, **kw):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.now = NOW
        settings = OddsSettings(api_key=KEY, sports=('upcoming',), markets=('totals',),
                                signal_venues=('fanduel',), max_quote_age_seconds=900, **kw)
        self.client = FakeClient(event(('1.91', '1.91')))
        return OddsTracker(settings, Limits(), Path(d.name), self.client, clock=lambda: self.now)

    def test_second_scan_finds_momentum(self):
        t = self.tracker(alerts=True, momentum_alerts=True)
        self.assertEqual(t.poll(manual=True), [])
        self.assertEqual(t.report['momentum_found'], 0)
        self.client.data = event(('1.70', '2.15'))
        self.now = NOW + 300
        alerts = t.poll(manual=True)
        self.assertEqual(t.report['momentum_found'], 1)
        self.assertEqual(t.report['groups'][0]['momentum'][0]['venue'], 'kalshi')
        self.assertIn('ODDS_MOMENTUM', [a.payload()['kind'] for a in alerts])

    def test_no_alert_without_switch_and_old_scans_ignored(self):
        t = self.tracker(alerts=True, momentum_window_minutes=3)
        t.poll(manual=True)
        self.client.data = event(('1.70', '2.15'))
        self.now = NOW + 120
        self.assertEqual(t.poll(manual=True), [])
        self.assertEqual(t.report['momentum_found'], 1)  # Shown on the board only.
        self.now = NOW + 600  # More than 3 minutes after the last scan.
        t.poll(manual=True)
        self.assertEqual(t.report['momentum_found'], 0)

    def test_novig_as_sharp_reference(self):
        t = self.tracker(ev_reference=('novig', 'fanduel'), bet_venues=('kalshi', 'novig'))
        self.client.data = event(('1.91', '1.91'), kalshi=('2.20', '1.70'), novig=('2.02', '2.02'))
        t.poll(manual=True)
        ev = t.report['groups'][0]['ev']
        self.assertEqual([e['venue'] for e in ev], ['kalshi'])
        # Kalshi is priced against Novig + FanDuel; Novig only against FanDuel (not itself).
        self.assertEqual(ev[0]['reference'], ['novig', 'fanduel'])


if __name__ == '__main__':
    unittest.main()
