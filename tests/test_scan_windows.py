"""Auto-scans only inside the scan_windows hours; Scan now always works."""
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from arbwatch.engine import Limits
from arbwatch.oddsapi import OddsSettings, OddsTracker, in_window, load_settings, scan_windows

from test_oddsapi import KEY, NOW, FakeClient


def minute_of(ts):
    t = datetime.fromtimestamp(ts)
    return t.hour * 60 + t.minute


class Windows(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(scan_windows(['17:15-20:45', '9:00-13:00']), ((1035, 1245), (540, 780)))
        for bad in (['20:45-17:15'], ['5pm-8pm'], '17:15-20:45', ['24:00-25:00']):
            with self.assertRaises(ValueError):
                scan_windows(bad)
        self.assertEqual(load_settings({'api_key': KEY, 'scan_windows': ['17:15-20:45']},
                                       required=True).scan_windows, ((1035, 1245),))

    def test_in_window(self):
        m = minute_of(NOW)
        self.assertTrue(in_window((), NOW))
        self.assertTrue(in_window(((m, m + 1),), NOW))
        self.assertFalse(in_window(((m + 1, m + 2),), NOW))

    def test_auto_scan_waits_outside_but_scan_now_runs(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        m = minute_of(NOW)
        outside = ((m + 1, m + 2),) if m < 1437 else ((0, 1),)
        s = OddsSettings(api_key=KEY, sports=('basketball_nba',), auto_scan=True, scan_windows=outside,
                         min_minutes_between_calls=1, max_credits_per_day=100)
        client = FakeClient([])
        client.games = {'basketball_nba': []}
        t = OddsTracker(s, Limits(min_profit=Decimal('0.01')), Path(d.name), client, clock=lambda: NOW)
        t.poll()
        self.assertEqual(t.report['waiting'], 'outside_scan_window')
        self.assertEqual(client.calls, [])
        t.poll(manual=True)
        self.assertNotEqual(t.report.get('waiting'), 'outside_scan_window')


if __name__ == '__main__':
    unittest.main()
