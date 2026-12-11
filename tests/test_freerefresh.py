"""Free refresh between Odds API scans: fresh ProphetX + direct-feed prices only."""
from datetime import datetime, timezone
from decimal import Decimal as D
import unittest

from arbwatch import arbscan, freerefresh
from arbwatch.engine import Limits
from arbwatch.oddsapi import OddsSettings

NOW = 1_800_000_000.0
KEY = 'k' * 32


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def h2h(key, home, away, at):
    return {'key': key, 'title': key, 'last_update': iso(at),
            'markets': [{'key': 'h2h', 'last_update': iso(at),
                         'outcomes': [{'name': 'Boston Celtics', 'price': home},
                                      {'name': 'Los Angeles Lakers', 'price': away}]}]}


def event(books):
    return {'id': 'e1', 'sport_key': 'basketball_nba', 'home_team': 'Boston Celtics',
            'away_team': 'Los Angeles Lakers', 'commence_time': iso(NOW + 3600), 'bookmakers': books}


class Tracker:
    def __init__(self, events, prophetx=None, alerts=True):
        self.settings = OddsSettings(api_key=KEY, bet_venues=('kalshi', 'prophetx', 'novig', 'gemini'),
                                     signal_venues=(), prophetx_direct=True, alerts=alerts)
        self.limits = Limits(max_cost=D('100'), min_profit=D('0.5'), min_roi=D('0.005'))
        self.last_events, self.last_scan_at = events, NOW - 600
        self.prophetx, self.prophetx_stats, self.calls = prophetx, None, 0

    def add_prophetx(self, events, errors, sport_keys=(), add_missing=False):
        self.calls += 1
        if add_missing and not events and self.prophetx:
            events.append(event([]))
        if self.prophetx:
            for ev in events:
                ev['bookmakers'] = [b for b in ev['bookmakers'] if b['key'] != 'prophetx'] + [self.prophetx]

    def _arb_without_gemini(self, group, scan, now):
        return []


def live_report(yes='0.45', no='0.60'):
    return {'games': [{'key': 'nba:x', 'match_version': 'nba_identity_v1', 'yes_team': 'LAL',
                       'no_team': 'BOS', 'start_at': NOW + 3600, 'evaluated_at': NOW,
                       'quotes': {'kalshi': {'received_at': NOW, 'asks': {
                           'yes': {'price': yes, 'quantity': 500}, 'no': {'price': no, 'quantity': 500}}}}}]}


class FreeRefreshTests(unittest.TestCase):
    def test_old_scan_prices_never_make_an_arb(self):
        stale = event([h2h('kalshi', '2.30', '1.80', NOW - 600), h2h('prophetx', '1.80', '2.30', NOW - 600)])
        t = Tracker([stale])
        alerts, found = freerefresh.FreeRefresh(t, lambda: NOW).run()
        self.assertEqual(found, [])

    def test_fresh_prophetx_plus_direct_kalshi_finds_the_arb(self):
        t = Tracker([event([h2h('kalshi', '1.90', '1.90', NOW - 600)])],
                    prophetx=h2h('prophetx', '2.25', '1.70', NOW))
        alerts, found = freerefresh.FreeRefresh(t, lambda: NOW).run(live_report(yes='0.45'))
        self.assertEqual(len(found), 1)
        venues = {l.quote.venue: l.quote.outcome for l in found[0].legs}
        self.assertEqual(venues, {'prophetx': 'Boston Celtics', 'kalshi': 'Los Angeles Lakers'})
        self.assertEqual(len(alerts), 1)
        self.assertEqual(t.last_events[0]['bookmakers'][0]['markets'][0]['outcomes'][0]['price'], '1.90')

    def test_bet_limit_is_dollars_not_contracts(self):
        events = [event([])]
        freerefresh.overlay_direct(events, live_report(), ('kalshi',))
        o = events[0]['bookmakers'][0]['markets'][0]['outcomes']
        by_name = {x['name']: x['bet_limit'] for x in o}
        self.assertEqual(by_name['Los Angeles Lakers'], '225.00')  # 500 contracts x $0.45

    def test_waits_between_refreshes_and_after_old_scans(self):
        t = Tracker([event([])])
        clock = [NOW]
        r = freerefresh.FreeRefresh(t, lambda: clock[0])
        r.run()
        r.run()
        self.assertEqual(t.calls, 1)
        clock[0] += freerefresh.REFRESH_SECONDS
        r.run()
        self.assertEqual(t.calls, 2)
        t.last_scan_at = clock[0] - freerefresh.MAX_SCAN_AGE - 1
        t.settings = OddsSettings(api_key=KEY, bet_venues=('kalshi',), signal_venues=(), prophetx_direct=False)
        clock[0] += freerefresh.REFRESH_SECONDS
        r.run()
        self.assertEqual(t.calls, 2)  # Old scan and no ProphetX direct: nothing to refresh.

    def test_free_mode_needs_no_scan(self):
        t = Tracker([], prophetx=h2h('prophetx', '2.25', '1.70', NOW))
        t.last_scan_at = 0
        r = freerefresh.FreeRefresh(t, lambda: NOW)
        alerts, found = r.run(live_report(yes='0.45'))
        self.assertEqual(r.stats['mode'], 'free')
        self.assertEqual({l.quote.venue for l in found[0].legs}, {'prophetx', 'kalshi'})

    def test_missing_events_adds_only_new_prophetx_games(self):
        from arbwatch import prophetx
        g = {'home': 'Boston Celtics', 'away': 'Los Angeles Lakers', 'start': NOW + 3600,
             'sport_key': 'basketball_nba', 'lines': {}}
        other = {**g, 'home': 'Miami Heat', 'away': 'Orlando Magic'}
        new = prophetx.missing_events([event([])], [g, other])
        self.assertEqual([(e['home_team'], e['sport_key']) for e in new], [('Miami Heat', 'basketball_nba')])
        self.assertEqual(new[0]['commence_time'], iso(NOW + 3600))

    def test_unknown_team_or_two_matches_are_skipped(self):
        events = [{**event([]), 'home_team': 'Springfield Atoms'}]
        self.assertEqual(freerefresh.overlay_direct(events, live_report(), ('kalshi',)), 0)
        rep = live_report()
        rep['games'].append(dict(rep['games'][0]))
        self.assertEqual(freerefresh.overlay_direct([event([])], rep, ('kalshi',)), 0)



class ScanDepthTests(unittest.TestCase):
    def test_scan_uses_direct_prices_and_depth(self):
        from arbwatch.oddsapi import OddsTracker
        import tempfile
        from pathlib import Path
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        s = OddsSettings(api_key=KEY, bet_venues=('kalshi', 'prophetx'), signal_venues=())
        t = OddsTracker(s, Limits(), Path(d.name), client=object(), clock=lambda: NOW)
        events = [event([h2h('kalshi', '1.90', '1.90', NOW - 30)])]
        t.add_direct(events, {})
        self.assertEqual(events, [event([h2h('kalshi', '1.90', '1.90', NOW - 30)])])  # No report: untouched.
        t.live_report = live_report(yes='0.45')
        t.add_direct(events, {})
        o = {x['name']: x for x in events[0]['bookmakers'][0]['markets'][0]['outcomes']}
        self.assertEqual(o['Los Angeles Lakers']['bet_limit'], '225.00')


if __name__ == '__main__':
    unittest.main()
