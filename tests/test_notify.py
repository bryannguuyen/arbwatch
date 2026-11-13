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
