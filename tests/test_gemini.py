"""Gemini Predictions game winners as a free extra bet venue on Odds API scans."""
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

from arbwatch import gemini
from arbwatch.engine import Limits
from arbwatch.oddsapi import OddsSettings, OddsTracker, load_settings

from test_oddsapi import KEY, NOW, FakeClient

FIXTURE = json.loads((Path(__file__).parent / 'fixtures' / 'gemini_events.json').read_text())
T = '2026-12-09T18:00:00Z'


def odds_event(eid, home, away, start, prices):
    return {'id': eid, 'sport_key': 'basketball_ncaab', 'commence_time': start, 'home_team': home, 'away_team': away,
            'bookmakers': [{'key': 'kalshi', 'last_update': T, 'markets': [{'key': 'h2h', 'last_update': T, 'outcomes': [
                {'name': home, 'price': prices[0]}, {'name': away, 'price': prices[1]}]}]}]}


class Parse(unittest.TestCase):
    def test_game_winners_become_best_asks(self):
        games = gemini.games(FIXTURE)
        self.assertEqual(len(games), 2)
        byu = next(g for g in games if g['home'] == 'BYU Cougars')
        self.assertEqual(byu['away'], 'Utah State Aggies')
        # Backing BYU: buy BYU Yes at 0.62 or Utah State No at 0.62, whichever is cheaper.
        self.assertEqual(byu['asks'], {'BYU Cougars': Decimal('0.62'), 'Utah State Aggies': Decimal('0.41')})
        self.assertEqual(byu['start'], gemini.parse_time('2026-12-10T03:00:00.000Z'))

    def test_cheaper_side_wins(self):
        data = json.loads(json.dumps(FIXTURE))
        utah = next(e for e in data['data'] if e['title'].startswith('Utah'))
        utah['contracts'][1]['prices']['bestBid'] = '0.42'  # Utah State No at 1 - 0.42 = backing BYU.
        byu = next(g for g in gemini.games(data) if g['home'] == 'BYU Cougars')
        self.assertEqual(byu['asks']['BYU Cougars'], Decimal('0.58'))

    def test_empty_book_last_trade_is_not_an_ask(self):
        # Late in live games Gemini's prices.buy falls back to the last trade when no order rests.
        data = json.loads(json.dumps(FIXTURE))
        utah = next(e for e in data['data'] if e['title'].startswith('Utah'))
        for c in utah['contracts']:
            c['prices'] = {'buy': {'yes': '0.67', 'no': '0.33'}, 'sell': {'yes': '0.67', 'no': '0.33'},
                           'lastTradePrice': '0.67'}
        self.assertFalse([g for g in gemini.games(data) if g['home'] == 'BYU Cougars'])
        self.assertEqual(gemini.book_asks({'prices': {'bestAsk': '0.02', 'buy': {'no': '0.89'}}}),
                         (Decimal('0.02'), None))

    def test_bad_or_closed_rows_are_skipped(self):
        data = json.loads(json.dumps(FIXTURE))
        data['data'][0]['contracts'][0]['marketState'] = 'closed'
        data['data'][1]['sportsMarket']['sport'] = 'american_football'  # Tie rules unreviewed.
        self.assertEqual(gemini.games(data), [])
        data = json.loads(json.dumps(FIXTURE))
        data['data'][1]['contracts'].append(dict(data['data'][1]['contracts'][0], sportsSide='draw'))
        self.assertEqual([g['home'] for g in gemini.games(data)], ['Maryland Terrapins'])  # Three-way: out.


class Lines(unittest.TestCase):
    def test_spreads_and_totals_from_the_nested_markets(self):
        byu = next(g for g in gemini.games(FIXTURE) if g['home'] == 'BYU Cougars')
        spreads, totals = byu['lines']['spreads'], byu['lines']['totals']
        # "BYU wins by more than 3.5": Yes = BYU -3.5, No = Utah State +3.5.
        self.assertEqual(spreads[('BYU Cougars', Decimal('-3.5'))], Decimal('0.49'))
        self.assertEqual(spreads[('Utah State Aggies', Decimal('3.5'))], Decimal('0.53'))
        # "More than 164.5 points": Yes = Over, No = Under.
        self.assertEqual(totals[('Over', Decimal('164.5'))], Decimal('0.62'))
        self.assertEqual(totals[('Under', Decimal('164.5'))], Decimal('0.41'))

    def test_whole_number_lines_are_skipped(self):
        # "More than 164 points" loses on exactly 164; a sportsbook total of 164 pushes.
        data = json.loads(json.dumps(FIXTURE))
        utah = next(e for e in data['data'] if e['title'].startswith('Utah'))
        total = next(n for n in utah['events'] if n['sportsMarket']['type'] == 'total')
        for c in total['contracts']:
            c['strike']['value'] = '164'
        byu = next(g for g in gemini.games(data) if g['home'] == 'BYU Cougars')
        self.assertEqual(byu['lines']['totals'], {})

    def test_only_the_lines_the_books_post_are_added(self):
        ev = odds_event('e1', 'BYU Cougars', 'Utah State Aggies', '2026-12-10T03:00:00Z', ('2.0', '2.0'))
        ev['bookmakers'][0]['markets'] += [
            {'key': 'spreads', 'last_update': T, 'outcomes': [
                {'name': 'BYU Cougars', 'price': '1.9', 'point': '-3.5'},
                {'name': 'Utah State Aggies', 'price': '1.9', 'point': '3.5'}]},
            {'key': 'totals', 'last_update': T, 'outcomes': [
                {'name': 'Over', 'price': '1.9', 'point': '164.5'}, {'name': 'Under', 'price': '1.9', 'point': '164.5'}]}]
        gemini.attach([ev], gemini.games(FIXTURE), NOW)
        book = {m['key']: m for m in ev['bookmakers'][-1]['markets']}
        self.assertEqual(sorted(book), ['h2h', 'spreads', 'totals'])
        sp = {(o['name'], o['point']): Decimal(o['price']) for o in book['spreads']['outcomes']}
        self.assertEqual(set(sp), {('BYU Cougars', '-3.5'), ('Utah State Aggies', '3.5')})
        self.assertAlmostEqual(sp[('BYU Cougars', '-3.5')], 1 / Decimal('0.49'), places=6)
        tot = {(o['name'], o['point']) for o in book['totals']['outcomes']}
        self.assertEqual(tot, {('Over', '164.5'), ('Under', '164.5')})


class Attach(unittest.TestCase):
    def test_adds_a_gemini_book_to_the_matching_game(self):
        events = [odds_event('e1', 'BYU Cougars', 'Utah State Aggies', '2026-12-10T03:00:00Z', ('1.5', '2.6')),
                  odds_event('e2', 'Duke Blue Devils', 'UNC Tar Heels', '2026-12-10T03:00:00Z', ('1.5', '2.6'))]
        n = gemini.attach(events, gemini.games(FIXTURE), NOW)
        self.assertEqual(n, 1)
        book = events[0]['bookmakers'][-1]
        self.assertEqual(book['key'], 'gemini')
        prices = {o['name']: Decimal(o['price']) for o in book['markets'][0]['outcomes']}
        self.assertAlmostEqual(prices['BYU Cougars'], 1 / Decimal('0.62'), places=6)
        self.assertEqual(len(events[1]['bookmakers']), 1)

    def test_in_play_games_are_left_out(self):
        events = [odds_event('e1', 'BYU Cougars', 'Utah State Aggies', '2026-12-10T03:00:00Z', ('1.5', '2.6'))]
        started = gemini.parse_time('2026-12-10T03:00:00Z') + 60
        self.assertEqual(gemini.attach(events, gemini.games(FIXTURE), started), 0)

    def test_start_time_must_be_close(self):
        events = [odds_event('e1', 'BYU Cougars', 'Utah State Aggies', '2026-12-11T03:00:00Z', ('1.5', '2.6'))]
        self.assertEqual(gemini.attach(events, gemini.games(FIXTURE), NOW), 0)


class Tracking(unittest.TestCase):
    def scan(self, bet, fetch):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        events = [odds_event('e1', 'BYU Cougars', 'Utah State Aggies', '2026-12-10T03:00:00Z', ('2.00', '2.00'))]
        s = OddsSettings(api_key=KEY, sports=('basketball_ncaab',), bet_venues=bet, signal_venues=(),
                         max_quote_age_seconds=600, include_live=True, alerts=True)
        client = FakeClient(events)
        client.games = {'basketball_ncaab': events}
        t = OddsTracker(s, Limits(min_profit=Decimal('0.01')), Path(d.name), client, clock=lambda: NOW, gemini_fetch=fetch)
        return t, client, t.poll(manual=True)

    def test_gemini_never_goes_to_the_odds_api_and_costs_no_credits(self):
        s = load_settings({'api_key': KEY, 'bet_venues': ['kalshi', 'gemini']}, required=True)
        self.assertEqual(s.line_bookmakers[:1], ('kalshi',))
        self.assertNotIn('gemini', s.line_bookmakers + s.prop_bookmakers)
        self.assertEqual(s.cost_per_sport, load_settings({'api_key': KEY, 'bet_venues': ['kalshi']}, required=True).cost_per_sport)

    def test_arb_with_gemini_is_found_but_never_alerts(self):
        calls = []
        t, client, alerts = self.scan(('kalshi', 'gemini'), lambda url: calls.append(url) or FIXTURE)
        self.assertTrue(calls and calls[0].startswith(gemini.BASE))
        self.assertNotIn('gemini', client.calls[-1][1]['bookmakers'])
        # Kalshi BYU 2.00 + Gemini Utah State at 0.41 (both after fees) = an arb.
        self.assertTrue(t.paper_candidates)
        self.assertEqual(alerts, [])
        row = next(r for r in t.report['groups'] if r['market_key'] == 'h2h')
        self.assertIn('gemini_rules_unreviewed', row['blockers'])
        self.assertEqual(t.report['gemini']['games_matched'], 1)

    def test_gemini_does_not_hide_an_alertable_arb_without_it(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        ev = odds_event('e1', 'BYU Cougars', 'Utah State Aggies', '2026-12-10T03:00:00Z', ('2.00', '1.50'))
        ev['bookmakers'].append({'key': 'novig', 'last_update': T, 'markets': [{'key': 'h2h', 'last_update': T,
                                 'outcomes': [{'name': 'BYU Cougars', 'price': '1.60'},
                                              {'name': 'Utah State Aggies', 'price': '2.20'}]}]})
        s = OddsSettings(api_key=KEY, sports=('basketball_ncaab',), bet_venues=('kalshi', 'novig', 'gemini'),
                         signal_venues=(), max_quote_age_seconds=600, include_live=True, alerts=True)
        client = FakeClient([ev])
        client.games = {'basketball_ncaab': [ev]}
        t = OddsTracker(s, Limits(min_profit=Decimal('0.01')), Path(d.name), client, clock=lambda: NOW,
                        gemini_fetch=lambda url: FIXTURE)
        alerts = t.poll(manual=True)
        # Best arb uses Gemini (blocked); Kalshi BYU + Novig Utah State is still a real arb.
        self.assertEqual(len(alerts), 1)
        self.assertEqual({leg.quote.venue for leg in alerts[0].legs}, {'kalshi', 'novig'})

    def test_off_unless_listed_and_errors_are_reported(self):
        calls = []
        self.scan(('kalshi',), lambda url: calls.append(url) or FIXTURE)
        self.assertEqual(calls, [])

        def broken(url):
            raise OSError('down')
        t, _, _ = self.scan(('kalshi', 'gemini'), broken)
        self.assertEqual(t.report['errors'].get('gemini'), 'OSError')


if __name__ == '__main__':
    unittest.main()


NBA_TERMS = gemini.REVIEWED_TERMS['NBA']


def nba_event(url=NBA_TERMS, text=None):
    """A Gemini NBA game winner shaped like the live API (Dec 11, 2026)."""
    def contract(side, team, other):
        words = text or (f'If {team} wins the Pro Basketball game between {team} and {other} originally '
                         'scheduled for December 11, 2026 at 8:00 PM ET, this market will resolve to Yes.')
        return {'sportsSide': side, 'label': team, 'status': 'active', 'marketState': 'open',
                'prices': {'bestAsk': '0.55', 'bestBid': '0.40'}, 'termsAndConditionsUrl': url,
                'description': {'nodeType': 'document', 'content': [{'nodeType': 'text', 'value': words}]}}
    return {'data': [{'ticker': 'NBA-2612120100-SAS-BOS-M', 'status': 'active', 'startTime': '2026-12-10T03:00:00Z',
                      'sportsMarket': {'sport': 'basketball', 'type': 'moneyline'},
                      'participants': [{'side': 'home', 'name': 'Boston Celtics', 'abbreviation': 'BOS'},
                                       {'side': 'away', 'name': 'San Antonio Spurs', 'abbreviation': 'SAS'}],
                      'contracts': [contract('home', 'Boston', 'San Antonio'),
                                    contract('away', 'San Antonio', 'Boston')]}]}


class ReviewedRules(unittest.TestCase):
    def test_nba_win_lose_terms_are_reviewed(self):
        self.assertTrue(gemini.games(nba_event())[0]['reviewed'])

    def test_new_terms_file_or_wording_fails_closed(self):
        self.assertFalse(gemini.games(nba_event(url=NBA_TERMS.replace('925a', '0000')))[0]['reviewed'])
        self.assertFalse(gemini.games(nba_event(text='Resolves Yes if Boston leads at halftime.'))[0]['reviewed'])

    def test_college_games_stay_unreviewed(self):
        self.assertFalse(any(g['reviewed'] for g in gemini.games(FIXTURE)))

    def test_attach_marks_only_reviewed_games(self):
        ev = odds_event('e9', 'Boston Celtics', 'San Antonio Spurs', '2026-12-10T03:00:00Z', ('1.9', '1.9'))
        ev['sport_key'] = 'basketball_nba'
        gemini.attach([ev], gemini.games(nba_event()), NOW)
        self.assertTrue(ev.get(gemini.REVIEWED_FLAG))
        byu = odds_event('e1', 'BYU Cougars', 'Utah State Aggies', '2026-12-10T03:00:00Z', ('1.5', '2.6'))
        gemini.attach([byu], gemini.games(FIXTURE), NOW)
        self.assertFalse(byu.get(gemini.REVIEWED_FLAG))


class ReviewedAlerts(unittest.TestCase):
    def tracker(self, events):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        s = OddsSettings(api_key=KEY, sports=('basketball_nba',), bet_venues=('kalshi', 'gemini'), signal_venues=(),
                         max_quote_age_seconds=600, include_live=True, alerts=True)
        client = FakeClient(events)
        client.games = {'basketball_nba': events}
        return OddsTracker(s, Limits(min_profit=Decimal('0.01')), Path(d.name), client, clock=lambda: NOW,
                           gemini_fetch=lambda url: nba_event())

    def test_reviewed_pregame_moneyline_arb_alerts(self):
        # Kalshi Boston 1.60 / Spurs 2.60 vs Gemini Spurs No... Gemini backs each team at 0.55 (1.818).
        ev = odds_event('e9', 'Boston Celtics', 'San Antonio Spurs', '2026-12-10T03:00:00Z', ('1.40', '2.60'))
        ev['sport_key'] = 'basketball_nba'
        t = self.tracker([ev])
        alerts = t.poll(manual=True)
        legs = [{leg.quote.venue for leg in a.legs} for a in alerts if hasattr(a, 'legs')]
        self.assertIn({'kalshi', 'gemini'}, legs)
        row = next(r for r in t.report['groups'] if r['market_key'] == 'h2h')
        self.assertNotIn('gemini_rules_unreviewed', row['blockers'])

    def test_spreads_with_gemini_stay_blocked(self):
        from arbwatch import arbscan
        g = arbscan.MarketGroup('e9', 'basketball_nba', 't', NOW + 3600, 'spreads', '-3.5', ('A', 'B'), ())
        self.assertFalse(gemini.alertable(g, {'e9'}, NOW))
        h2h = arbscan.MarketGroup('e9', 'basketball_nba', 't', NOW + 3600, 'h2h', '', ('A', 'B'), ())
        self.assertTrue(gemini.alertable(h2h, {'e9'}, NOW))
        self.assertFalse(gemini.alertable(h2h, {'e9'}, NOW + 3600))  # Started.
        self.assertFalse(gemini.alertable(h2h, set(), NOW))
