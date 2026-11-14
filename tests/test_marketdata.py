"""Public API normalization, failure and replay tests; no network in CI."""
from copy import deepcopy
from decimal import Decimal as D
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

from arbwatch.engine import Limits, scan
from arbwatch.marketdata import BASES, MAX_BYTES, Response, capture, get_public, levels, normalize
from arbwatch.sources import snapshot

FIXTURES = Path(__file__).parent / 'fixtures'


def response(value, at=1000):
    return Response('https://example.invalid/fixture', at, at + .1, json.dumps(value))


class MarketDataTests(unittest.TestCase):
    def setUp(self):
        self.kmeta = {'market': {'ticker': 'NBA-TEST', 'market_type': 'binary',
                                'notional_value_dollars': '1.0000', 'status': 'active'}}
        self.kbook = {'orderbook_fp': {'yes_dollars': [['0.45', '20.00']],
                                     'no_dollars': [['0.51', '10.90'], ['0.54', '3.40']]}}
        self.pmeta = {'market': {'slug': 'nba-test', 'active': True, 'closed': False, 'archived': False}}
        self.pbook = {'marketData': {'marketSlug': 'nba-test', 'state': 'MARKET_STATE_OPEN',
                                    'transactTime': '1970-01-01T00:16:40Z',
                                    'bids': [{'px': {'value': .51, 'currency': 'USD'}, 'qty': '5.75'}],
                                    'offers': [{'px': {'value': .52, 'currency': 'USD'}, 'qty': '8'}]}}

    def kalshi(self):
        return normalize('kalshi', 'NBA-TEST', response(self.kmeta), response(self.kbook))

    def poly(self):
        return normalize('polymarket_us', 'nba-test', response(self.pmeta), response(self.pbook))

    def test_kalshi_complements_opposite_bids_and_floors_depth(self):
        yes, no = self.kalshi()
        self.assertEqual([(x.price, x.quantity) for x in yes.levels], [(D('.46'), 3), (D('.49'), 10)])
        self.assertEqual(no.levels[0].price, D('.55'))
        self.assertEqual(yes.observed_at, 1000)
        self.assertFalse(yes.healthy)  # REST cannot establish source timestamp.
        self.assertIsNone(yes.fee_per_contract)
        self.assertFalse(yes.rules_verified)
        self.assertEqual(scan([yes, no], Limits(), 1000), [])

    def test_polymarket_offers_and_synthetic_no_use_decimal(self):
        yes, no = self.poly()
        self.assertEqual((yes.levels[0].price, no.levels[0].price), (D('.52'), D('.49')))
        self.assertEqual(no.levels[0].quantity, 5)
        self.assertEqual(yes.observed_at, 1000)
        self.assertTrue(yes.healthy and yes.tradable)
        self.assertIsNone(yes.fee_per_contract)
        self.assertFalse(yes.rules_verified)

    def test_suspended_closed_unknown_or_archived_markets_fail_closed(self):
        for state in ['MARKET_STATE_SUSPENDED', 'MARKET_STATE_HALTED', 'UNKNOWN', None]:
            with self.subTest(state=state):
                self.pbook['marketData']['state'] = state
                self.assertFalse(self.poly()[0].tradable)
        self.pbook['marketData']['state'] = 'MARKET_STATE_OPEN'
        for key, value in [('active', False), ('closed', True), ('archived', True), ('active', 'true')]:
            saved = deepcopy(self.pmeta)
            self.pmeta['market'][key] = value
            self.assertFalse(self.poly()[0].tradable)
            self.pmeta = saved
        self.kmeta['market']['status'] = 'closed'
        self.assertFalse(self.kalshi()[0].tradable)

    def test_timestamp_is_not_refreshed_by_receipt_or_replay(self):
        old = self.poly()[0]
        later = normalize('polymarket_us', 'nba-test', response(self.pmeta, 2000), response(self.pbook, 2000))[0]
        self.assertEqual(old.observed_at, later.observed_at)
        self.pbook['marketData']['transactTime'] = '2099-01-01T00:00:00Z'
        self.assertFalse(self.poly()[0].healthy)
        self.pbook['marketData']['transactTime'] = '2026-11-13T00:00:00'
        with self.assertRaises(ValueError):
            self.poly()

    def test_bad_identity_payout_currency_and_depth_are_rejected(self):
        self.kmeta['market']['notional_value_dollars'] = '100'
        with self.assertRaises(ValueError): self.kalshi()
        self.pbook['marketData']['marketSlug'] = 'wrong'
        with self.assertRaises(ValueError): self.poly()
        for rows in [[['0.5', '-2']], [['0.5', 'NaN']], [['0.5', '2'], ['0.5', '2']], None]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                levels(rows)
        with self.assertRaises(ValueError):
            levels([{'px': {'value': '0.5', 'currency': 'EUR'}, 'qty': '2'}], polymarket=True)
        self.assertEqual(levels([]), ())
        self.assertEqual(levels([['0.5', '0.9']]), ())

    def test_public_get_is_bounded_decimal_and_unauthenticated(self):
        opener = MagicMock()
        raw = opener.open.return_value.__enter__.return_value
        raw.status = 200
        raw.read.return_value = b'{"price":0.123456789012345678901234}'
        with patch('arbwatch.marketdata.urllib.request.build_opener', return_value=opener):
            result = get_public(BASES['kalshi'] + '/markets/TEST')
        self.assertEqual(result.json()['price'], '0.123456789012345678901234')
        req = opener.open.call_args.args[0]
        self.assertEqual(req.method, 'GET')
        self.assertIsNone(req.get_header('Authorization'))
        raw.read.assert_called_once_with(MAX_BYTES + 1)
        self.assertEqual(opener.open.call_args.kwargs['timeout'], 10)
        raw.read.return_value = b'x' * (MAX_BYTES + 1)
        with patch('arbwatch.marketdata.urllib.request.build_opener', return_value=opener):
            with self.assertRaises(ValueError):
                get_public(BASES['kalshi'] + '/markets/TEST')
        with self.assertRaises(ValueError): get_public('https://other.example/markets/TEST')

    def test_unsupported_kalshi_precision_cannot_undermine_fee_bound(self):
        for rows in ([['0.12345', '10.00']], [['0.1234', '10.001']]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                levels(rows)
        self.assertEqual(levels([['0.1234', '10.01']])[0].quantity, 10)

    def test_capture_outage_preserves_old_file_and_reconnect_replaces_book(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'books.json'
            with patch('arbwatch.marketdata.get_public', side_effect=[response(self.kmeta), response(self.kbook)]):
                capture('kalshi', 'NBA-TEST', output)
            previous = output.read_bytes()
            for failure in [URLError('offline'), TimeoutError(), HTTPError(BASES['kalshi'], 429, 'rate limit', {}, None)]:
                if isinstance(failure, HTTPError):
                    self.addCleanup(failure.close)
                with patch('arbwatch.marketdata.get_public', side_effect=failure):
                    with self.assertRaises(OSError): capture('kalshi', 'NBA-TEST', output)
                self.assertEqual(output.read_bytes(), previous)
            self.kbook['orderbook_fp'] = {'yes_dollars': [], 'no_dollars': []}
            with patch('arbwatch.marketdata.get_public', side_effect=[response(self.kmeta, 2000), response(self.kbook, 2000)]):
                capture('kalshi', 'NBA-TEST', output)
            self.assertEqual(snapshot(output)[0].levels, ())
            self.assertEqual(snapshot(output)[0].observed_at, 2000)

    def test_live_captured_fixtures_replay_without_freshening(self):
        for filename in ['kalshi.json', 'polymarket_us.json']:
            data = json.loads((FIXTURES / filename).read_text())
            inputs = {key: Response(**value) for key, value in data['responses'].items()}
            books = normalize(data['venue'], data['market_id'], inputs['metadata'], inputs['orderbook'])
            self.assertEqual([b.observed_at for b in books], [b['observed_at'] for b in data['books']])
            self.assertEqual(scan(books, Limits(), data['captured_at']), [])
            self.assertTrue(all(b.fee_per_contract is None and not b.rules_verified for b in books))
