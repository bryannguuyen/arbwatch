"""NHL on the free direct feed: matching, rules review, links, fees, Novig names."""
import json
from pathlib import Path
import tempfile
import threading
import unittest

from arbwatch import novig
from arbwatch.discovery import match_nba
from arbwatch.fees import kalshi_coefficient
from arbwatch.leagues import NBA, NHL, by_series
from arbwatch.links import nba_market_url
from arbwatch.live import LiveSettings, LiveTracker
from arbwatch.marketdata import Response
from arbwatch.engine import Limits
from arbwatch.rules import review

F = json.loads((Path(__file__).parent / 'fixtures' / 'nhl_live.json').read_text())
NOW = 1796860800.0 - 6 * 3600  # Dec 9 2026, hours before DET @ NJ


class NHLTests(unittest.TestCase):
    def poly(self):
        return F['polymarket_event']['markets']

    def test_matches_kalshi_and_polymarket(self):
        matches, stats = match_nba(F['kalshi'], self.poly(), NOW, 48, 20, NHL)
        self.assertEqual(len(matches), 1, stats)
        m = matches[0]
        self.assertEqual((m.key, m.league), ('nhl:2026-12-09:DET:NJ', 'nhl'))
        self.assertEqual(match_nba(F['kalshi'], self.poly(), NOW, 48, 20, NBA)[0], [])

    def test_reviewed_rules_pass_conditional_and_strict_still_blocks(self):
        m = match_nba(F['kalshi'], self.poly(), NOW, 48, 20, NHL)[0][0]
        self.assertEqual(review(m, 'conditional'), [])
        self.assertEqual(review(m, 'strict'), ['independent_fair_price_settlement'])
        changed = m.__class__(**{**m.__dict__, 'kalshi': {**m.kalshi, 'rules_secondary': m.kalshi['rules_secondary'] + ' Extra.'}})
        self.assertEqual(review(changed, 'conditional'), ['rules_changed_or_unreviewed'])

    def test_links_and_fee_series(self):
        k = F['kalshi'][0]
        self.assertTrue(nba_market_url('kalshi', k, 'yes').startswith('https://kalshi.com/markets/kxnhlgame/x/kxnhlgame-26dec09detnj?'))
        self.assertIn('polymarket.us/sports/nhl/nhl-det-nj-2026-12-09?', nba_market_url('polymarket_us', self.poly()[0], 'yes'))
        self.assertEqual(by_series(k['event_ticker']), NHL)
        self.assertEqual(str(kalshi_coefficient(F['series'], [], k['event_ticker'], NOW)), '0.07')
        with self.assertRaises(ValueError):  # NBA series never prices an NHL event
            kalshi_coefficient({**F['series'], 'ticker': 'KXNBAGAME'}, [], k['event_ticker'], NOW)

    def test_novig_names_map_to_kalshi_codes(self):
        self.assertEqual(NHL.novig_code('NJD'), 'NJ')
        self.assertEqual(NHL.novig_code('DET'), 'DET')
        self.assertIsNone(NHL.novig_code('XYZ'))
        start = int(NOW * 1000) + 6 * 3600 * 1000
        event = {'eventId': 'e1', 'league': 'NHL', 'status': 'OPEN_PREGAME', 'startsTs': start}
        market = {'marketId': '01a25832-7988-7d43-8def-d3dbdcccd65f', 'eventId': 'e1', 'marketType': 'MONEY',
                  'status': 'OPEN', 'strike': '0', 'startsTs': start,
                  'outcomes': [{'name': 'DET', 'outcomeId': '01a25832-7988-7d43-8def-d3eece6059fc', 'status': 'TBD'},
                               {'name': 'NJD', 'outcomeId': '01a25832-7988-7d43-8def-d3fa0f0a2668', 'status': 'TBD'}]}
        index, _ = novig.index_nba([market], [event], NHL)
        m = match_nba(F['kalshi'], self.poly(), NOW, 48, 20, NHL)[0][0]
        self.assertIsNotNone(novig.find(index, m))
        self.assertEqual(novig.index_nba([market], [event], NBA)[0], {})

    def test_tracker_discovers_both_leagues(self):
        def fetch(url):
            if '/events/fee_changes' in url:
                data = {'event_fee_changes': [], 'cursor': ''}
            elif '/series/' in url:
                data = {'series': F['series']}
            elif 'KXNHLGAME' in url:
                data = {'markets': F['kalshi'], 'cursor': ''}
            elif '/markets?' in url:
                data = {'markets': [], 'cursor': ''}
            elif '/leagues/nhl/' in url:
                data = {'events': [F['polymarket_event']]}
            else:
                data = {'events': []}
            return Response(url, NOW, NOW, json.dumps(data))
        with tempfile.TemporaryDirectory() as d:
            t = LiveTracker(LiveSettings(), Limits(), Path(d), threading.Event(), fetch, lambda: NOW)
            t.discover()
            self.assertEqual([m.key for m in t.matches], ['nhl:2026-12-09:DET:NJ'])
            self.assertEqual(t.catalog_status['leagues'], {'nba': 0, 'nhl': 1, 'nfl': 0})
            self.assertEqual(t.series_for(t.matches[0])['ticker'], 'KXNHLGAME')


class NBARulesDec2026(unittest.TestCase):
    def test_current_nba_rules_text_is_reviewed(self):
        f = F['nba_dec']
        m = match_nba(f['kalshi'], f['polymarket'], f['start'] - 6 * 3600, 48, 20)[0][0]
        self.assertEqual(review(m, 'conditional'), [])


class NFLTests(unittest.TestCase):
    def setUp(self):
        from arbwatch.leagues import NFL
        self.NFL, self.f = NFL, F['nfl']
        self.m = match_nba(self.f['kalshi'], self.f['polymarket'], self.f['start'] - 6 * 3600, 48, 20, NFL)[0][0]

    def test_matches_and_tie_rules_reviewed(self):
        self.assertEqual(self.m.key, self.f['key'])
        self.assertEqual(review(self.m, 'conditional'), [])
        self.assertIn('$0.50', self.m.kalshi['rules_secondary'])
        self.assertIn('$0.50', self.m.polymarket['description'])

    def test_novig_names_and_tie_blocker(self):
        self.assertEqual(self.NFL.novig_code('JAX'), 'JAC')
        self.assertEqual(self.NFL.novig_code('WSH'), 'WAS')
        self.assertIn('novig_tie_rule_unverified', self.NFL.novig_blockers)

    def test_links(self):
        self.assertIn('kalshi.com/markets/kxnflgame/x/', nba_market_url('kalshi', self.f['kalshi'][0], 'yes'))
        self.assertIn('polymarket.us/sports/nfl/', nba_market_url('polymarket_us', self.f['polymarket'][0], 'no'))
