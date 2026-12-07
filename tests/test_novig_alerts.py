from copy import deepcopy
from decimal import Decimal as D
import json
from pathlib import Path
import tempfile
import unittest

from arbwatch.config import load
from arbwatch.fees import fee_ceiling
from arbwatch.live import LiveSettings
from arbwatch.marketdata import NOVIG_BASE
from arbwatch.notify import message
import test_qualification as _q

FIX = Path(__file__).parent / 'fixtures'
START_MS = 1794625200000  # The POR vs SAC fixture game.


class NovigAlertTests(unittest.TestCase):
    """Novig pairs on the reviewed POR/SAC fixture game, with fresh HTTP evidence."""
    def setUp(self):
        _q.QualificationTests.setUp(self)
        n = json.loads((FIX / 'novig.json').read_text())
        self.event = {**n['events']['items'][0], 'startsTs': START_MS}
        self.market = deepcopy(n['markets']['items'][0])
        self.market['startsTs'] = START_MS
        por, sac = self.market['outcomes']
        por['name'], sac['name'] = 'POR', 'SAC'
        self.por, self.sac = por['outcomeId'], sac['outcomeId']
        # POR YES ask 0.30 (1 - SAC bid 0.70); SAC ask 0.45 (1 - POR bid 0.55).
        self.nbook = {'marketId': self.market['marketId'], 'seq': 1, 'orders': {
            self.sac: [{'orderId': 'a', 'price': '0.70', 'qty': 10000}],
            self.por: [{'orderId': 'b', 'price': '0.55', 'qty': 10000}]}}
        self.novig_reads = 0
        self.novig_age = 0
        self.novig_fade = False
        self.novig_voids_on_recheck = None
        self.settings = LiveSettings(alert_policy='conditional', fee_profile='standard_direct',
                                     novig=True, novig_alerts=True)

    def fetch(self, url):
        if not url.startswith(NOVIG_BASE):
            return _q.QualificationTests.fetch(self, url)
        market = deepcopy(self.market)
        if url.endswith('/book'):
            self.novig_reads += 1
            book = deepcopy(self.nbook)
            if self.novig_fade and self.novig_reads > 1:
                book['orders'][self.sac][0]['price'] = '0.40'
                book['orders'][self.por][0]['price'] = '0.30'
            return self.response(url, book, self.novig_age)
        if '/catalog/markets/' in url:
            if self.novig_voids_on_recheck:
                market['voids'] = self.novig_voids_on_recheck
            return self.response(url, market)
        if '/catalog/events/' in url:
            return self.response(url, self.event)
        if '/catalog/events' in url:
            return self.response(url, {'items': [self.event]})
        return self.response(url, {'items': [market]})

    response = _q.QualificationTests.response
    tracker = _q.QualificationTests.tracker
    confirmed = _q.QualificationTests.confirmed

    def novig_candidates(self, candidates):
        return [c for c in candidates if 'novig' in (c.yes.venue, c.no.venue)]

    def test_novig_pair_confirms_and_reaches_notification(self):
        t, candidates = self.confirmed()
        game = t.report['games'][0]
        self.assertTrue(game['novig']['alert_eligible'], game['novig']['alert_blockers'])
        found = self.novig_candidates(candidates)
        self.assertTrue(found)
        c = found[0]
        self.assertEqual(self.novig_reads, 2)  # Poll, then the second check.
        payload = c.payload()
        self.assertIsNotNone(payload['rechecked_at'])
        self.assertGreater(c.profit, 0)
        body, headers = message(payload)
        self.assertIn('novig', body)
        novig_leg = 'yes' if c.yes.venue == 'novig' else 'no'
        team = c.match.long_team if novig_leg == 'yes' else c.match.short_team
        outcome = self.por if team == 'POR' else self.sac
        self.assertEqual(payload[novig_leg + '_market_url'], f'https://novig.com/events/{outcome}')
        self.assertIn(f'https://novig.com/events/{outcome}', headers['Actions'])
        self.assertEqual(headers['Title'], 'Arbwatch CONDITIONAL opportunity')

    def test_novig_fee_ceiling_is_rounded_up_at_worst_price(self):
        self.assertEqual(fee_ceiling('novig', D('0.03'), D('0.30'), 100, fills=1), D('0.63'))
        self.assertEqual(fee_ceiling('novig', D('0.03'), D('0.90'), 1, fills=1), D('0.01'))
        self.assertEqual(fee_ceiling('novig', D('0'), D('0.30'), 100, fills=5), D('0'))
        with self.assertRaises(ValueError):
            fee_ceiling('novig', D('2'), D('0.30'), 1, fills=1)
        with self.assertRaises(ValueError):
            fee_ceiling('novig', D('0.03'), D('0.30'), 1)  # Unknown fill count fails closed.

    def test_fee_ceiling_covers_separately_rounded_fills(self):
        # 100 contracts at 0.30 hit as 40 resting orders, each fee rounded up to a cent.
        per_fill = [D('0.03') * D('2.5') * D('0.30') * D('0.70')] * 40
        rounded = sum(-(-f // D('.01')) * D('.01') for f in per_fill)
        self.assertGreaterEqual(fee_ceiling('novig', D('0.03'), D('0.30'), 100, fills=40), rounded)
        from arbwatch.opportunities import fills_needed
        from arbwatch.models import Book, Level
        b = Book('novig', 'novig', 'm', 'g', 'yes', 0.0,
                 (Level(D('0.30'), 10), Level(D('0.31'), 10), Level(D('0.40'), 10)), None,
                 order_counts=(3, 4, 5))
        self.assertEqual(fills_needed(b, 10), 3)
        self.assertEqual(fills_needed(b, 11), 7)

    def test_disabled_flag_keeps_novig_watch_only(self):
        self.settings = LiveSettings(alert_policy='conditional', fee_profile='standard_direct',
                                     novig=True, novig_alerts=False)
        t, candidates = self.confirmed()
        self.assertEqual(self.novig_candidates(candidates), [])
        self.assertIn('novig_alerts_disabled', t.report['games'][0]['novig']['alert_blockers'])

    def test_main_game_blockers_also_block_novig(self):
        self.settings = LiveSettings(alert_policy='strict', fee_profile='standard_direct',
                                     novig=True, novig_alerts=True)
        t, candidates = self.confirmed()
        self.assertEqual(self.novig_candidates(candidates), [])
        self.assertIn('main_independent_fair_price_settlement',
                      t.report['games'][0]['novig']['alert_blockers'])

    def test_stale_novig_cache_blocks(self):
        self.novig_age = 30
        t, candidates = self.confirmed()
        self.assertEqual(self.novig_candidates(candidates), [])
        self.assertIn('novig_snapshot_stale', t.report['games'][0]['novig']['alert_blockers'])

    def test_unknown_void_terms_block(self):
        self.market['voids'] = 'SOMETHING_NEW'
        t, candidates = self.confirmed()
        self.assertEqual(self.novig_candidates(candidates), [])
        self.assertIn('novig_settlement_unreviewed', t.report['games'][0]['novig']['alert_blockers'])

    def test_second_check_drops_faded_price_or_changed_settlement_terms(self):
        for attr, value in (('novig_fade', True), ('novig_voids_on_recheck', 'PUSH')):
            with self.subTest(attr=attr):
                self.novig_reads = 0
                self.book_reads = {'kalshi': 0, 'polymarket_us': 0}
                setattr(self, attr, value)
                t, candidates = self.confirmed()
                self.assertTrue([p for p in t.proposals if 'novig' in (p.yes.venue, p.no.venue)])
                self.assertEqual(self.novig_candidates(candidates), [])
                setattr(self, attr, type(value)() if attr == 'novig_fade' else None)

    def test_skewed_novig_snapshot_never_clears_an_active_alert(self):
        t, candidates = self.confirmed()
        keys = {c.key for c in self.novig_candidates(candidates)}
        self.assertTrue(keys)
        real = self.fetch
        def skewed(url):
            r = real(url)
            if url.startswith(NOVIG_BASE) and url.endswith('/book'):
                from email.utils import formatdate
                r = type(r)(r.url, r.requested_at, r.received_at, r.body,
                            {**r.headers, 'date': formatdate(self.now - 4, usegmt=True)}, r.elapsed_seconds)
            return r
        t.fetch = skewed
        t.poll()
        self.assertIn('novig_snapshot_time_skew',
                      {b for c in t.report['games'][0]['novig']['comparisons'] for b in c['alert_blockers']})
        self.assertFalse(keys & t.invalidated_keys)
        section = t.report['games'][0]['novig']
        self.assertFalse(section['alert_eligible'])
        self.assertIn('novig_snapshot_time_skew', section['alert_blockers'])

    def test_delivery_test_supports_novig_and_polymarket(self):
        from unittest.mock import patch
        from arbwatch.notify import send_test
        sent = {}
        with patch('arbwatch.notify.publish', lambda url, env, body, headers, auth_mode: sent.update(body=body, headers=headers)):
            send_test('https://ntfy.sh/topic', 'X', auth_mode='anonymous', yes_venue='novig', no_venue='polymarket_us',
                      yes_url=f'https://novig.com/events/{self.por}',
                      no_url='https://polymarket.us/sports/nba/nba-por-sac-2026-11-13?marketSlug=aec-nba-por-sac-2026-11-13&outcomeId=3921427')
        self.assertIn('YES on Novig, NO on Polymarket US', sent['body'])
        self.assertEqual(sent['headers']['Click'], f'https://novig.com/events/{self.por}')
        with self.assertRaises(ValueError):
            send_test('https://ntfy.sh/topic', 'X', yes_venue='novig', no_venue='novig')

    def test_config_requires_novig_for_alerts(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'c.toml'
            p.write_text('source = "live"\npoll_seconds = 5\n[live]\nnovig_alerts = true\n')
            with self.assertRaises(ValueError):
                load(p)
            p.write_text('source = "live"\npoll_seconds = 5\n[live]\nnovig = true\nnovig_alerts = true\n')
            self.assertTrue(load(p).live.novig_alerts)


if __name__ == '__main__':
    unittest.main()
