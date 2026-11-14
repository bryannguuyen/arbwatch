from contextlib import redirect_stdout, closing
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal as D
from email.utils import formatdate
from io import StringIO
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from arbwatch.cli import run
from arbwatch.config import load
from arbwatch.discovery import match_nba
from arbwatch.engine import Limits
from arbwatch.fees import fee_ceiling, kalshi_fill_fee, price_grid
from arbwatch.freshness import assess
from arbwatch.live import LiveSettings, LiveTracker
from arbwatch.marketdata import BASES, Response
from arbwatch.notify import message
from arbwatch.rules import REVIEWED, review, template_hashes
from arbwatch.store import Store


class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.f = json.loads((Path(__file__).parent / 'fixtures/nba_live.json').read_text())
        self.now = self.f['captured_at']
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.settings = LiveSettings(alert_policy='conditional', fee_profile='standard_direct')
        self.book_reads = {'kalshi': 0, 'polymarket_us': 0}
        self.cache_age = 0
        self.fade = False
        self.change_rules = False
        self.fail_recheck = False
        self.kbook = json.loads(self.f['responses']['kalshi']['body'])
        self.pbook = json.loads(self.f['responses']['polymarket_us']['body'])
        self.kbook['orderbook_fp'] = {'yes_dollars': [['0.20', '100']], 'no_dollars': [['0.70', '100']]}
        self.pbook['marketData']['bids'] = [{'px': {'value': '0.60', 'currency': 'USD'}, 'qty': '100'}]
        self.pbook['marketData']['offers'] = [{'px': {'value': '0.61', 'currency': 'USD'}, 'qty': '100'}]

    def response(self, url='https://example.test', data=None, age=0):
        return Response(url, self.now - .05, self.now, json.dumps(data or {}),
                        {'date': formatdate(self.now, usegmt=True), 'age': str(age),
                         'cf-cache-status': 'HIT' if age else 'MISS'}, .05)

    def fetch(self, url):
        if '/events/fee_changes' in url:
            data = {'event_fee_changes': [], 'cursor': ''}
        elif '/series/' in url:
            data = {'series': self.f['series']}
        elif '/leagues/' in url:
            data = {'events': [{'active': True, 'closed': False, 'archived': False,
                               'markets': [self.f['polymarket_us']]}]}
        elif '/markets?' in url:
            data = {'markets': [self.f['kalshi']], 'cursor': ''}
        elif url.endswith('/orderbook') or url.endswith('/book'):
            venue = 'kalshi' if url.startswith(BASES['kalshi']) else 'polymarket_us'
            self.book_reads[venue] += 1
            if self.fail_recheck and self.book_reads[venue] > 1:
                raise OSError('recheck unavailable')
            data = deepcopy(self.kbook if venue == 'kalshi' else self.pbook)
            if self.fade and venue == 'kalshi' and self.book_reads[venue] > 1:
                data['orderbook_fp']['no_dollars'] = [['0.30', '100']]
            return self.response(url, data, self.cache_age)
        else:
            data = {'market': deepcopy(self.f['polymarket_us'] if '/market/slug/' in url else self.f['kalshi'])}
            if self.change_rules and '/market/slug/' in url:
                data['market']['description'] += ' Additional exception.'
        return self.response(url, data)

    def tracker(self, settings=None):
        return LiveTracker(settings or self.settings, Limits(), self.path / 'data',
                           threading.Event(), self.fetch, lambda: self.now)

    def confirmed(self, tracker=None):
        t = tracker or self.tracker(); t.poll()
        return t, list(t.confirmed_candidates())

    def test_old_change_timestamp_is_separate_from_new_uncached_snapshot(self):
        proof = assess(self.response(), self.now, 5, source_at=self.now - 86400)
        self.assertTrue(proof.usable)
        self.assertLessEqual(proof.snapshot_at, self.now - 1)
        t, candidates = self.confirmed()
        self.assertEqual(len(candidates), 1)
        self.assertLess(candidates[0].no.observed_at, candidates[0].no_snapshot_at)

    def test_cdn_age_is_not_hidden_by_new_request_or_date(self):
        self.cache_age = 30
        t, candidates = self.confirmed()
        self.assertEqual(candidates, [])
        self.assertIn('polymarket_us_snapshot_stale', t.report['games'][0]['alert_blockers'])
        self.assertEqual(self.book_reads, {'kalshi': 1, 'polymarket_us': 1})

    def test_missing_or_invalid_http_freshness_fails_closed(self):
        base = self.response()
        for headers in ({}, {'date': 'bad'}, {**base.headers, 'age': '-1'},
                        {'date': base.headers['date'], 'cf-cache-status': 'HIT'},
                        {**base.headers, 'cf-cache-status': 'STALE'}):
            with self.subTest(headers=headers):
                self.assertFalse(assess(replace(base, headers=headers), self.now, 5).usable)
        self.assertFalse(assess(replace(base, elapsed_seconds=None), self.now, 5).usable)

    def test_cache_without_age_needs_independent_recent_producer_evidence(self):
        response = replace(self.response(), headers={
            'date': formatdate(self.now, usegmt=True), 'cf-cache-status': 'HIT'})
        recent = assess(response, self.now, 5, source_at=self.now - 3)
        self.assertTrue(recent.usable)
        self.assertEqual(recent.snapshot_at, self.now - 3)
        for source in (None, self.now - 30, self.now + 10):
            self.assertFalse(assess(response, self.now, 5, source_at=source).usable)

    def test_clock_jumps_future_timestamps_slow_responses_and_expiry_reject(self):
        base = self.response()
        for r, now, source in ((replace(base, elapsed_seconds=4), self.now, None),
                               (base, self.now - 1, None), (base, self.now + 6, None),
                               (base, self.now, self.now + 100),
                               (replace(base, requested_at=self.now - 10, elapsed_seconds=10), self.now, None)):
            self.assertFalse(assess(r, now, 5, source_at=source).usable)

    def test_exchange_timestamp_regression_rejects_current_response(self):
        t, candidates = self.confirmed()
        self.assertTrue(candidates)
        self.pbook['marketData']['transactTime'] = '2020-01-01T00:00:00Z'
        t.poll()
        self.assertIn('polymarket_us_exchange_timestamp_regressed', t.report['games'][0]['alert_blockers'])
        self.assertEqual(list(t.confirmed_candidates()), [])

    def test_future_source_does_not_poison_later_valid_polls(self):
        original = self.pbook['marketData']['transactTime']
        self.pbook['marketData']['transactTime'] = '2099-01-01T00:00:00Z'
        t, candidates = self.confirmed()
        self.assertEqual(candidates, [])
        self.pbook['marketData']['transactTime'] = original
        t.poll()
        self.assertTrue(list(t.confirmed_candidates()))

    def test_strict_policy_and_unconfirmed_account_do_not_alert(self):
        for settings in (replace(self.settings, alert_policy='strict'),
                         replace(self.settings, fee_profile='unknown')):
            t, candidates = self.confirmed(self.tracker(settings))
            self.assertEqual(candidates, [])
            self.assertFalse(t.report['games'][0]['alert_eligible'])

    def test_reviewed_rules_and_modified_clauses(self):
        t, _ = self.confirmed(); m = t.matches[0]
        self.assertEqual(template_hashes(m), REVIEWED)
        self.assertEqual(review(m, 'conditional'), [])
        self.assertEqual(review(m, 'strict'), ['independent_fair_price_settlement'])
        changed = replace(m, polymarket={**m.polymarket, 'description': m.polymarket['description'] + ' Extra clause.'})
        self.assertEqual(review(changed, 'conditional'), ['rules_changed_or_unreviewed'])

    def test_real_la_rule_labels_keep_lakers_and_clippers_distinct(self):
        data = json.loads((Path(__file__).parent / 'fixtures/nba_la_rules.json').read_text())
        matches, _ = match_nba([m['kalshi'] for m in data['markets']],
                              [m['polymarket_us'] for m in data['markets']],
                              data['captured_at'], 48, 20)
        self.assertEqual(len(matches), 2)
        for match in matches:
            self.assertEqual(review(match, 'conditional'), [])
            changed = deepcopy(match.polymarket)
            changed['description'] = changed['description'].replace('LA Lakers', 'LA Clippers').replace('CHA Hornets', 'CHA Lakers')
            self.assertEqual(review(replace(match, polymarket=changed), 'conditional'), ['rules_changed_or_unreviewed'])

    def test_metadata_change_outage_or_faded_price_aborts_second_check(self):
        for attribute in ('change_rules', 'fail_recheck', 'fade'):
            self.book_reads = {'kalshi': 0, 'polymarket_us': 0}
            setattr(self, attribute, True)
            t, candidates = self.confirmed()
            self.assertTrue(t.proposals, attribute)
            self.assertEqual(candidates, [], attribute)
            self.assertNotEqual(t.confirmations[0]['result'], 'confirmed')
            setattr(self, attribute, False)

    def test_second_check_does_not_turn_new_cdn_cache_into_fresh_data(self):
        t = self.tracker();t.poll()
        self.assertTrue(t.proposals)
        self.cache_age = 30
        self.assertEqual(list(t.confirmed_candidates()), [])

    def test_only_fresh_disappearance_rearms_a_returning_opportunity(self):
        tracker, candidates = self.confirmed()
        key = candidates[0].key
        store = Store(self.path / 'dedup.db')
        self.addCleanup(store.close)
        store.record(candidates, self.now, 10, D('.25'), deactivate_missing=False)
        self.cache_age = 30
        tracker.poll()
        self.assertNotIn(key, tracker.invalidated_keys)
        self.cache_age, self.fade = 0, True
        tracker.poll()
        self.assertIn(key, tracker.invalidated_keys)
        store.deactivate_keys(tracker.invalidated_keys)
        self.fade, self.now = False, self.now + 11
        tracker.poll()
        fresh = list(tracker.confirmed_candidates())
        self.assertEqual(len(store.record(fresh, self.now, 10, D('.25'), deactivate_missing=False)), 1)

    def test_precise_kalshi_documented_example_and_rebate_cap(self):
        fee, carry = kalshi_fill_fee(D('.055'), D(1), D('.07'), precision=D('.01'))
        self.assertEqual(fee, D('.005'))
        self.assertGreater(carry, 0)
        fee2, carry2 = kalshi_fill_fee(D('.5'), D(1), D('.07'), precision=D('.01'), carry=D('.009'))
        self.assertGreaterEqual(fee2, 0)
        self.assertLess(carry2, D('.01'))

    def test_fee_bound_covers_fractional_fragmentation_and_price_improvement(self):
        grid = price_grid(self.f['kalshi'])
        rng = random.Random(31)
        for side in ('yes', 'no'):
            for cap in (D('.10'), D('.30'), D('.50'), D('.80')):
                for _ in range(15):
                    remaining, total, carry = 1000, D(0), D(0)  # ten contracts
                    while remaining:
                        units = rng.randint(1, min(remaining, 80)); remaining -= units
                        price = D(rng.randint(1, int(cap * 100))) / 100
                        fee, carry = kalshi_fill_fee(price, D(units) / 100, D('.07'), carry=carry)
                        total += fee
                    bound = fee_ceiling('kalshi', D('.07'), cap, 10, grid=grid, side=side)
                    self.assertLessEqual(total, bound)
        # Every minimum-size fill, with no shared rebates, is also bounded.
        fee, _ = kalshi_fill_fee(D('.5'), D('.01'), D('.07'))
        self.assertLessEqual(fee * 10000, fee_ceiling('kalshi', D('.07'), D('.5'), 100, grid=grid))

    def test_polymarket_fee_ceiling_uses_max_tier_and_price_range(self):
        self.assertEqual(fee_ceiling('polymarket_us', D('.0695'), D('.8'), 100), D('2.38'))
        self.assertEqual(fee_ceiling('polymarket_us', D('.095'), D('.1'), 100), D('.86'))
        self.assertEqual(fee_ceiling('polymarket_us', D('.2'), D('.5'), 100), D('5.00'))

    def test_caps_budget_and_links_reach_conditional_notification(self):
        t, candidates = self.confirmed()
        c = candidates[0]; p = c.payload(); body, headers = message(p)
        self.assertEqual(c.quantity, 100)
        self.assertEqual(c.yes_limit, D('.30'))
        self.assertEqual(c.no_limit, D('.40'))
        self.assertLessEqual(c.cost, D(100))
        self.assertIn('CONDITIONAL', headers['Title'])
        self.assertIn('BOTH legs fill within limits', body)
        self.assertIn('Cancellation/postponement', body)
        self.assertNotIn('SIMULATION ONLY', body)
        actions = json.loads(headers['Actions'])
        self.assertEqual(len(actions), 2)
        self.assertIn('op_order_side=yes', actions[0]['url'])
        self.assertIn('outcomeId=', actions[1]['url'])
        with self.assertRaises(ValueError):
            message({**p, 'rechecked_at': None})

    def test_unsupported_price_grid_or_near_tipoff_never_qualifies(self):
        self.f['kalshi']['price_ranges'][0]['step'] = '0.03'
        t, candidates = self.confirmed()
        self.assertEqual(candidates, [])
        self.assertIn('fee_ceiling_or_price_grid_unverified', t.report['games'][0]['alert_blockers'])
        self.f['kalshi']['price_ranges'][0]['step'] = '0.01'
        self.now = t.matches[0].start_at - 30
        t, candidates = self.confirmed()
        self.assertEqual(candidates, [])
        self.assertIn('game_start_too_close', t.report['games'][0]['alert_blockers'])

    def test_daemon_records_rechecked_candidate_deduplicates_and_observer_is_silent(self):
        p = self.path / 'config.toml'
        p.write_text('source="live"\nrole="primary"\npoll_seconds=5\n[live]\n'
                     'alert_policy="conditional"\nfee_profile="standard_direct"\n'
                     '[notifications]\nntfy_url="https://ntfy.sh/test"')
        t = self.tracker()
        with patch('arbwatch.live.LiveTracker', return_value=t), patch('arbwatch.cli.time.time', return_value=self.now), \
             patch('arbwatch.cli.send') as sender, redirect_stdout(StringIO()):
            self.assertEqual(run(load(p), once=True), 0)
            self.assertEqual(run(load(p), once=True), 0)
            self.assertEqual(sender.call_count, 1)
            self.assertEqual(sender.call_args.args[2]['kind'], 'CONDITIONAL_OPPORTUNITY')
            self.assertIsNotNone(sender.call_args.args[2]['rechecked_at'])
        with closing(sqlite3.connect(self.path / 'data/arbwatch.db')) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM observations WHERE delivery="sent"').fetchone()[0], 1)
        p.write_text(p.read_text().replace('role="primary"','role="observer"').replace('[notifications]', 'data_dir="observer-data"\n[notifications]'))
        # Use a separate local data directory so a dedup row cannot hide a send.
        cfg = replace(load(p), data_dir=self.path / 'observer-data')
        with patch('arbwatch.live.LiveTracker', return_value=self.tracker()), patch('arbwatch.cli.time.time', return_value=self.now), \
             patch('arbwatch.cli.send') as sender, redirect_stdout(StringIO()):
            self.assertEqual(run(cfg, once=True), 0)
            sender.assert_not_called()

    def test_daemon_never_sends_expired_confirmation(self):
        cfg_path = self.path / 'config.toml'
        cfg_path.write_text('source="live"\nrole="primary"\npoll_seconds=5\n'
                            '[live]\nalert_policy="conditional"\nfee_profile="standard_direct"\n'
                            '[notifications]\nntfy_url="https://ntfy.sh/test"')
        tracker, candidates = self.confirmed()
        with patch('arbwatch.live.LiveTracker', return_value=tracker), \
             patch.object(tracker, 'confirmed_candidates', return_value=iter(candidates)), \
             patch('arbwatch.cli.time.time', return_value=self.now + 10), \
             patch('arbwatch.cli.send') as sender, redirect_stdout(StringIO()):
            self.assertEqual(run(load(cfg_path), once=True), 0)
            sender.assert_not_called()
        with closing(sqlite3.connect(self.path / 'data/arbwatch.db')) as db:
            self.assertEqual(db.execute('SELECT delivery FROM observations').fetchone()[0], 'expired')
