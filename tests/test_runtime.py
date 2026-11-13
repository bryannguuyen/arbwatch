from dataclasses import replace
from decimal import Decimal as D
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET

from arbwatch.config import load
from arbwatch.engine import scan, Limits
from arbwatch.runtime import instance_lock
from arbwatch.sources import demo, snapshot
from arbwatch.store import Store
from scripts.service import mac_plist, windows_xml

ROOT = Path(__file__).resolve().parents[1]


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name).resolve()

    def tearDown(self):
        self.tmp.cleanup()

    def test_persistent_dedup_and_reappearance(self):
        candidates = scan(demo(1000), Limits(), 1000)
        store = Store(self.path / "test.db")
        self.assertEqual(len(store.record(candidates, 1000, 60, D("1"))), 1)
        store.close()
        store = Store(self.path / "test.db")
        try:
            self.assertEqual(store.record(candidates, 1100, 60, D("1")), [])
            store.record([], 1101, 60, D("1"))
            self.assertEqual(len(store.record(candidates, 1102, 60, D("1"))), 1)
        finally:
            store.close()

    def test_improvement_and_cooldown(self):
        candidates = scan(demo(1000), Limits(), 1000)
        better = [replace(candidates[0], yes_cost=D("40"))]
        store = Store(self.path / "test.db")
        try:
            store.record(candidates, 1000, 60, D("1"))
            self.assertEqual(store.record(better, 1001, 60, D("1")), [])
            self.assertEqual(len(store.record(better, 1060, 60, D("1"))), 1)
        finally:
            store.close()

    def test_process_lock_and_release(self):
        lock = self.path / "instance.lock"
        code = "from arbwatch.runtime import instance_lock; import sys\nwith instance_lock(__import__('pathlib').Path(sys.argv[1])): pass"
        with instance_lock(lock):
            result = subprocess.run([sys.executable, "-c", code, str(lock)], cwd=ROOT, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
        result = subprocess.run([sys.executable, "-c", code, str(lock)], cwd=ROOT, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_live_config_and_nan(self):
        for config in ['mode="live"', 'poll_seconds=nan', '[risk]\nmax_contracts=true']:
            path = self.path / "config.toml"
            path.write_text(config)
            with self.assertRaises(ValueError):
                load(path)

    def test_config_paths_are_relative_to_config(self):
        path = self.path / "config.toml"
        path.write_text('mode="paper"\ndata_dir="state"')
        self.assertEqual(load(path).data_dir, self.path / "state")

    def test_snapshot_does_not_refresh_old_quotes(self):
        book = {"venue": "A", "liquidity_pool": "A", "market_id": "x",
                "settlement_group": "s", "outcome": "yes", "observed_at": 10,
                "asks": [["0.46", 100]], "fee_per_contract": "0", "rules_verified": True,
                "healthy": True, "tradable": True}
        path = self.path / "books.json"
        path.write_text(json.dumps({"schema_version": 1, "books": [book]}))
        self.assertEqual(snapshot(path)[0].observed_at, 10)
        book["healthy"] = "false"
        path.write_text(json.dumps({"schema_version": 1, "books": [book]}))
        with self.assertRaises(ValueError):
            snapshot(path)

    def test_service_files_support_spaces(self):
        python = Path("/path with spaces/python")
        config = Path("/path with spaces/config.toml")
        payload = plistlib.loads(mac_plist(python, config))
        self.assertEqual(payload["ProgramArguments"][-1], str(config))
        runtime = Path("/Application Support/Arbwatch")
        self.assertEqual(plistlib.loads(mac_plist(python, config, runtime))["WorkingDirectory"], str(runtime))
        root = ET.fromstring(windows_xml(python, config, "desktop\\user"))
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        self.assertEqual(root.find(".//t:ExecutionTimeLimit", ns).text, "PT0S")
        self.assertEqual(root.find(".//t:Command", ns).text, str(python))
        self.assertIn('"/path with spaces/config.toml"', root.find(".//t:Arguments", ns).text)

    def test_cli_smoke(self):
        path = self.path / "config.toml"
        path.write_text((ROOT / "config.example.toml").read_text())
        result = subprocess.run([sys.executable, "-m", "arbwatch", "run", "--config", str(path), "--once"],
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"live_execution": false', result.stdout)
        self.assertTrue((self.path / "data/arbwatch.db").exists())

    def test_observer_never_notifies(self):
        from unittest.mock import patch
        from arbwatch.cli import run
        path = self.path / "config.toml"
        path.write_text('role="observer"\n[notifications]\nntfy_url="https://ntfy.sh/example"')
        with patch("arbwatch.cli.send") as sender:
            self.assertEqual(run(load(path), once=True), 0)
            sender.assert_not_called()

    def test_background_daemon_heartbeat_and_dedup(self):
        import sqlite3
        path = self.path / "config.toml"
        path.write_text('role="observer"\npoll_seconds=0.1')
        process = subprocess.Popen([sys.executable, "-m", "arbwatch", "run", "--config", str(path)],
                                   cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 5
            health = self.path / "data/status.json"
            while not health.exists() and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertTrue(health.exists(), "Daemon did not become ready")
            time.sleep(.25)
            self.assertEqual(json.loads(health.read_text())["state"], "ok")
            from contextlib import closing
            with closing(sqlite3.connect(self.path / "data/arbwatch.db")) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 1)
        finally:
            process.terminate()
            process.wait(timeout=5)
        if os.name != "nt":
            self.assertEqual(json.loads(health.read_text())["state"], "stopped")
