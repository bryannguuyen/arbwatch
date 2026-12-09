"""+EV finder: exchange prices that beat the no-vig FanDuel/DraftKings fair price."""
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
from arbwatch.store import Store

from test_oddsapi import KEY, NOW, FakeClient

START = NOW + 3600


def group(kalshi_over='2.20', fd=('1.91', '1.91'), dk=('1.91', '1.91'), age=0):
    o, u = 'Tatum Over 27.5', 'Tatum Under 27.5'
    quotes = [Quote('kalshi', o, D(kalshi_over), NOW - age, None, 'https://kalshi.com/markets/x'),
              Quote('kalshi', u, D('1.70'), NOW)]
    if fd:
        quotes += [Quote('fanduel', o, D(fd[0]), NOW), Quote('fanduel', u, D(fd[1]), NOW)]
    if dk:
        quotes += [Quote('draftkings', o, D(dk[0]), NOW), Quote('draftkings', u, D(dk[1]), NOW)]
    return MarketGroup('nba1', 'basketball_nba', 'LAL @ BOS', START, 'player_points', 'Tatum 27.5',
                       (o, u), tuple(quotes))


def ev_for(g, min_ev=D('0.02'), cost=D('100'), settings=None):
    s = settings or arbscan.Settings()
    fair = arbscan.fair_probabilities(g, ('fanduel', 'draftkings'), NOW, 60)
    books = arbscan.signal_books(g, ('fanduel', 'draftkings'), NOW, 60)
    return arbscan.find_ev(g, s, fair, books, cost, NOW, min_ev)


class Finder(unittest.TestCase):
    def test_flags_price_above_fair_after_fees(self):
        bets = ev_for(group())
        self.assertEqual(len(bets), 1)
        b = bets[0]
        self.assertEqual((b.quote.venue, b.quote.outcome), ('kalshi', 'Tatum Over 27.5'))
        self.assertEqual(b.fair_probability, D('0.5'))
        self.assertEqual(b.books, 2)
        # Kalshi's fee is taken out: +EV is smaller than the raw 2.20 vs 2.00 gap.
        self.assertLess(b.ev, D('0.10'))
        self.assertGreater(b.ev, D('0.05'))
        self.assertTrue(b.key.startswith('odds:ev:'))

    def test_threshold_and_fees_can_remove_it(self):
        self.assertEqual(ev_for(group(), min_ev=D('0.10')), [])
        self.assertEqual(ev_for(group(kalshi_over='2.04')), [])

    def test_needs_fresh_reference_price(self):
        self.assertEqual(ev_for(group(fd=None, dk=None)), [])
        self.assertEqual(ev_for(group(age=600)), [])  # Stale exchange price.

    def test_signal_books_are_never_bets(self):
        bets = ev_for(group(fd=('1.91', '1.91'), dk=('3.0', '1.5')))
        self.assertTrue(all(b.quote.venue not in ('fanduel', 'draftkings') for b in bets))

    def test_stake_capped_by_limit(self):
        s = arbscan.Settings(max_stake={'kalshi': D('25')})
        self.assertEqual(ev_for(group(), settings=s)[0].stake, D('25.00'))

    def test_alert_says_not_an_arb(self):
        body, headers = message(ev_for(group())[0].payload())
        self.assertIn('+EV', body)
        self.assertIn('NOT an arb', body)
        self.assertIn('Kalshi', body)
        self.assertEqual(json.loads(headers['Actions'])[0]['url'], 'https://kalshi.com/markets/x')

    def test_settings(self):
        s = load_settings({'api_key': KEY, 'ev_min': '0.03', 'ev_min_books': 2, 'ev_alerts': True},
                          required=True)
        self.assertEqual((s.ev_min, s.ev_min_books, s.ev_alerts), (D('0.03'), 2, True))
        for bad in ({'ev_min': '0'}, {'ev_min': 0.02}, {'ev_min_books': 0}, {'ev_alerts': 'yes'}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                load_settings({'api_key': KEY, **bad}, required=True)


def event():
    t = '2026-12-09T18:00:00Z'
    m = lambda over, under: [{'key': 'totals', 'last_update': t, 'outcomes': [
        {'name': 'Over', 'price': over, 'point': '220.5'}, {'name': 'Under', 'price': under, 'point': '220.5'}]}]
    return [{'id': 'nba9', 'sport_key': 'basketball_nba', 'commence_time': '2026-12-10T00:30:00Z',
             'home_team': 'Boston Celtics', 'away_team': 'Los Angeles Lakers', 'bookmakers': [
                 {'key': 'kalshi', 'last_update': t, 'markets': m('2.20', '1.70')},
                 {'key': 'fanduel', 'last_update': t, 'markets': m('1.91', '1.91')},
                 {'key': 'draftkings', 'last_update': t, 'markets': m('1.91', '1.91')}]}]


class Tracking(unittest.TestCase):
    def scan(self, **kw):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        settings = OddsSettings(api_key=KEY, sports=('upcoming',), markets=('totals',),
                                max_quote_age_seconds=600, **kw)
        t = OddsTracker(settings, Limits(), Path(d.name), FakeClient(event()), clock=lambda: NOW)
        return t, t.poll(manual=True), Path(d.name)

    def test_board_shows_ev_but_no_alert_by_default(self):
        t, alerts, _ = self.scan(alerts=True)
        self.assertEqual(alerts, [])
        self.assertEqual(t.report['ev_found'], 1)
        self.assertEqual(t.report['groups'][0]['ev'][0]['venue'], 'kalshi')

    def test_ev_alerts_need_both_switches(self):
        self.assertEqual(self.scan(ev_alerts=True)[1], [])
        t, alerts, d = self.scan(alerts=True, ev_alerts=True)
        self.assertEqual([a.payload()['kind'] for a in alerts], ['ODDS_EV'])
        store = Store(d / 'db.sqlite')
        self.assertEqual(len(store.record(alerts, NOW, 60, D('1'), deactivate_missing=False)), 1)
        self.assertEqual(store.record(alerts, NOW + 120, 60, D('1'), deactivate_missing=False), [])
        store.close()

    def test_min_books(self):
        self.assertEqual(self.scan(ev_min_books=3)[0].report['ev_found'], 0)


if __name__ == '__main__':
    unittest.main()
