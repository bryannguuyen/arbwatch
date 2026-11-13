"""Regression coverage for malformed input and native macOS audit findings."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import logging
from pathlib import Path
import signal
import tempfile
import unittest

from arbwatch.cli import main, run
from arbwatch.config import load
from arbwatch.engine import Limits, scan, usable_book
from arbwatch.sources import demo, snapshot

ROOT = Path(__file__).resolve().parents[1]


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name).resolve()
        self.config = self.path / 'config.toml'
        self.config.write_text('source="snapshot"\nsnapshot_path="books.json"')
        self.fixture = json.loads((ROOT / 'examples/books.json').read_text())

    def test_malformed_snapshots_fail_closed(self):
        malformed = [[], None, 7, {'schema_version': True, 'books': []}]
        for field, values in {
            'venue': [[], {}, 123, ''], 'observed_at': [True, '123', None],
            'asks': [None, {}, ['0.4'], [[None, 1]]],
        }.items():
            for value in values:
                item = deepcopy(self.fixture)
                item['books'][0][field] = value
                malformed.append(item)
        malformed.append({'schema_version': 1, 'books': [None]})
        for item in malformed:
            with self.subTest(item=item):
                (self.path / 'books.json').write_text(json.dumps(item))
                with redirect_stdout(StringIO()):
                    self.assertEqual(run(load(self.config), once=True), 1)
                status = json.loads((self.path / 'data/status.json').read_text())
                self.assertEqual(status['state'], 'stopped')
                self.assertEqual(status['consecutive_failures'], 1)

    def test_snapshot_read_size_is_bounded(self):
        path = self.path / 'books.json'
        path.write_bytes(b' ' * 2_000_001)
        with self.assertRaises(ValueError):
            snapshot(path)

    def test_bad_config_returns_controlled_error(self):
        for content in ['risk=1', 'notifications=[]', 'data_dir=4', 'poll_seconds=true',
                        '[notifications]\nntfy_url=1', '[risk]\nmax_cost="oops"']:
            with self.subTest(content=content):
                self.config.write_text(content)
                output = StringIO()
                with redirect_stdout(output):
                    self.assertEqual(main(['check', '--config', str(self.config)]), 2)
                self.assertIn('Cannot start:', output.getvalue())

    def test_empty_depth_is_not_usable(self):
        from dataclasses import replace
        book = replace(demo(1000)[0], levels=())
        self.assertFalse(usable_book(book, Limits(), 1000))
        self.assertEqual(scan([book, demo(1000)[1]], Limits(), 1000), [])

    def test_run_restores_logging_and_signal_handlers(self):
        self.config.write_text('source="demo"')
        signals = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
        logger = logging.getLogger('arbwatch')
        handlers, level = logger.handlers[:], logger.level
        with redirect_stdout(StringIO()):
            self.assertEqual(run(load(self.config), once=True), 0)
        self.assertEqual(logger.handlers, handlers)
        self.assertEqual(logger.level, level)
        self.assertEqual({s: signal.getsignal(s) for s in signals}, signals)

    def test_quote_expiring_during_calculation_is_not_pushed(self):
        from unittest.mock import patch
        from arbwatch.store import Store
        from contextlib import closing
        import sqlite3
        import time
        self.config.write_text('role="primary"\nsource="demo"\n[notifications]\nntfy_url="https://ntfy.sh/test"')
        record = Store.record

        def slow_record(store, candidates, now, cooldown, improvement):
            emitted = record(store, candidates, now, cooldown, improvement)
            for _, payload in emitted:
                payload['yes_observed_at'] = time.time() - 10
            return emitted

        with patch('arbwatch.cli.send') as sender, patch.object(Store, 'record', slow_record):
            with redirect_stdout(StringIO()):
                self.assertEqual(run(load(self.config), once=True), 0)
            sender.assert_not_called()
        with closing(sqlite3.connect(self.path / 'data/arbwatch.db')) as db:
            self.assertEqual(db.execute('select delivery from observations').fetchone()[0], 'expired')

    def test_daemon_recovers_after_bad_snapshot(self):
        import subprocess
        import sys
        import time
        self.config.write_text('source="snapshot"\nsnapshot_path="books.json"\npoll_seconds=0.1')
        (self.path / 'books.json').write_text('[]')
        process = subprocess.Popen([sys.executable, '-m', 'arbwatch', 'run', '--config', str(self.config)],
                                   cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        status_path = self.path / 'data/status.json'

        def wait_for_state(state):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if status_path.exists() and json.loads(status_path.read_text())['state'] == state:
                    return
                time.sleep(.05)
            self.fail(f'Daemon did not reach {state}')

        try:
            wait_for_state('degraded')
            for book in self.fixture['books']:
                book['observed_at'] = time.time()
            temp = self.path / 'books.tmp'
            temp.write_text(json.dumps(self.fixture))
            temp.replace(self.path / 'books.json')
            wait_for_state('ok')
            self.assertIsNone(process.poll())
        finally:
            process.terminate()
            process.wait(timeout=5)
