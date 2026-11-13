import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from arbwatch.config import load
from arbwatch.links import nba_market_url
from arbwatch.marketdata import Response, book_dict, normalize
from arbwatch.sources import snapshot

FIXTURES = Path(__file__).parent / 'fixtures'


class LinkTests(unittest.TestCase):
    def test_captured_metadata_creates_outcome_specific_links(self):
        for venue in ('kalshi', 'polymarket_us'):
            capture = json.loads((FIXTURES / f'{venue}.json').read_text())
            responses = {name: Response(**raw) for name, raw in capture['responses'].items()}
            books = normalize(venue, capture['market_id'], responses['metadata'], responses['orderbook'])
            self.assertTrue(all(book.market_url for book in books))
            self.assertNotEqual(books[0].market_url, books[1].market_url)
            query = [parse_qs(urlsplit(book.market_url).query) for book in books]
            if venue == 'kalshi':
                self.assertEqual(query[0]['op_market_ticker'], [capture['market_id']])
                self.assertEqual(query[0]['op_order_side'], ['yes'])
                self.assertEqual(query[1]['op_order_side'], ['no'])
            else:
                self.assertEqual(query[0]['marketSlug'], [capture['market_id']])
                self.assertEqual(query[0]['outcomeId'], ['3921394'])
                self.assertEqual(query[1]['outcomeId'], ['3921395'])
            # Links survive capture -> snapshot; research gates remain closed.
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / 'books.json'
                path.write_text(json.dumps({'schema_version': 1, 'books': [book_dict(b) for b in books]}))
                replay = snapshot(path)
            self.assertEqual([b.market_url for b in replay], [b.market_url for b in books])
            self.assertTrue(all(not b.rules_verified and b.fee_per_contract is None for b in replay))

    def test_unknown_market_shapes_have_no_guessed_route(self):
        self.assertIsNone(nba_market_url('kalshi', {'ticker': 'KXOTHER-X', 'event_ticker': 'KXOTHER'}, 'yes'))
        self.assertIsNone(nba_market_url('polymarket_us', {'slug': 'nba-foo'}, 'yes'))
        capture = json.loads((FIXTURES / 'polymarket_us.json').read_text())
        market = json.loads(capture['responses']['metadata']['body'])['market']
        market['marketSides'].append(dict(market['marketSides'][0]))
        self.assertIsNone(nba_market_url('polymarket_us', market, 'yes'))

    def test_auth_defaults_fail_closed_and_anonymous_requires_config(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'config.toml'
            path.write_text('mode="paper"')
            self.assertEqual(load(path).ntfy_auth_mode, 'token')
            path.write_text('[notifications]\nauth_mode="anonymous"')
            self.assertEqual(load(path).ntfy_auth_mode, 'anonymous')
            path.write_text('[notifications]\nauth_mode="auto"')
            with self.assertRaises(ValueError): load(path)
