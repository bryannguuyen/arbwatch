import os
import unittest
from unittest.mock import MagicMock, patch

from arbwatch.engine import Limits, scan
from arbwatch.notify import NoRedirect, send
from arbwatch.sources import demo


class NotificationTests(unittest.TestCase):
    def test_authenticated_simulation_message(self):
        payload = scan(demo(1000), Limits(), 1000)[0].payload()
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.status = 200
        with patch.dict(os.environ, {"TEST_TOKEN": "not-a-real-token"}), \
             patch("arbwatch.notify.urllib.request.build_opener", return_value=opener):
            send("https://ntfy.sh/test-topic", "TEST_TOKEN", payload)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer not-a-real-token")
        self.assertIn(b"SIMULATION ONLY", request.data)
        self.assertNotIn(b"not-a-real-token", request.data)
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 5)

    def test_missing_token_does_not_send(self):
        with patch.dict(os.environ, {}, clear=True), \
             patch("arbwatch.notify.urllib.request.build_opener") as build:
            with self.assertRaises(ValueError):
                send("https://ntfy.sh/test", "TEST_TOKEN", scan(demo(1), Limits(), 1)[0].payload())
            build.assert_not_called()

    def test_redirect_is_refused(self):
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, "", {}, "https://other.test"))

    def test_anonymous_mode_is_explicit_and_does_not_forward_token(self):
        payload = scan(demo(1000), Limits(), 1000)[0].payload()
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.status = 200
        with patch.dict(os.environ, {'TEST_TOKEN': 'not-a-real-token'}), \
             patch('arbwatch.notify.urllib.request.build_opener', return_value=opener):
            send('https://ntfy.sh/test', 'TEST_TOKEN', payload, auth_mode='anonymous')
        self.assertIsNone(opener.open.call_args.args[0].get_header('Authorization'))

    def test_payload_links_reach_click_actions_and_body(self):
        import json
        from dataclasses import replace
        from arbwatch.notify import message
        books = demo(1000)
        yes_url = 'https://kalshi.com/markets/example/event?op_order_side=yes'
        no_url = 'https://polymarket.us/sports/nba/example?outcomeId=2'
        books[0] = replace(books[0], venue='kalshi', market_url=yes_url)
        books[1] = replace(books[1], venue='polymarket_us', market_url=no_url)
        payload = scan(books, Limits(), 1000)[0].payload()
        body, headers = message(payload)
        self.assertEqual(headers['Click'], yes_url)
        actions = json.loads(headers['Actions'])
        self.assertEqual([a['url'] for a in actions], [yes_url, no_url])
        self.assertEqual([a['label'] for a in actions], ['Open YES market', 'Open NO market'])
        self.assertIn(yes_url, body)
        self.assertIn(no_url, body)
        self.assertIn('$97.50', body)
        self.assertIn('$2.50', body)

    def test_demo_does_not_invent_market_links(self):
        from arbwatch.notify import message
        body, headers = message(scan(demo(1000), Limits(), 1000)[0].payload())
        self.assertNotIn('Actions', headers)
        self.assertNotIn('Click', headers)
        self.assertIn('no real pick', body)

    def test_untrusted_or_mismatched_links_are_rejected(self):
        from arbwatch.links import market_url
        for url in ['https://kalshi.com.evil.test/market', 'http://kalshi.com/market',
                    'https://user:password@kalshi.com/market', 'javascript:alert(1)',
                    'https://polymarket.com/event/example', 'https://kalshi.com/market\r\nX-Actions: bad',
                    'https://kalshi.com/', 'https://kalshi.com:444/market']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                market_url('kalshi', url)

    def test_delivery_test_is_not_a_candidate(self):
        from arbwatch.notify import send_test
        with patch('arbwatch.notify.publish') as publish:
            send_test('https://ntfy.sh/test', 'TEST_TOKEN', auth_mode='anonymous')
        body, headers = publish.call_args.args[2:]
        self.assertIn('TEST ONLY', body)
        self.assertIn('not live picks', body)
        self.assertEqual(headers['Title'], 'Arbwatch delivery test')
        self.assertNotIn('Conditional paper profit', body)
