# Local verification — November 13, 2026

This continues the archived HANDOFF.md; statements in that original handoff
about missing local verification/repository publication describe the prior state.

## Machine and build

- Apple Silicon arm64, macOS 27.0, build 26A425.
- Homebrew Python 3.14.8; system `/usr/bin/python3` is 3.9.6 and cannot run this project.
- Created `.venv`, installed editable package, ran syntax compilation and all 37 tests.
- Built `dist/arbwatch-0.1.0-py3-none-any.whl` with pip wheel.
- Installed that wheel without dependencies in a separate venv under
  `~/Library/Application Support/Arbwatch/venv`.
- Copied tests and fixtures to a temporary directory WITHOUT the package source;
  all 37 tests also passed using the installed wheel from that directory.

## Audit fixes

- macOS resolves `/var` temporary paths to `/private/var`; fixed the test's
  path comparison without changing correct config resolution.
- Closed the test SQLite connection explicitly; removed its ResourceWarning.
- Malformed snapshot roots, identities, timestamps, flags and levels now fail
  closed with controlled errors. Reads are bounded at the file handle, avoiding
  a stat/read race. Regression tests prove recovery after an invalid snapshot.
- Config tables, path values, timing types and malformed decimals are validated.
- Empty depth no longer counts as a usable book.
- The process acquires its lock before opening rotating logs and restores
  logging/signal state when run exits, including error paths.
- Unique temporary files make atomic output safe for concurrent capture writers.
- Notifications recheck quote expiration before delivery, including when earlier
  calculations or network delivery have used up the freshness window.

## Actual native lifecycle

The first LaunchAgent registration reported a running PID but produced no
heartbeat. macOS TCC logs showed access denied while the background Python
process accessed the development checkout in Documents. Registration was not
counted as a successful daemon test.

The service helper now supports a separate interpreter and working directory,
and verifies a fresh daemon heartbeat after registration. A non-editable wheel
runtime under Application Support started successfully without changing macOS
privacy settings. Paths to the interpreter, working directory and config contain
spaces and were exercised by launchd itself.

Verified:

- Healthy demo heartbeat and a persisted synthetic observation.
- A second process against the same data directory exits with the ownership error.
- `launchctl kill SIGKILL gui/<uid>/com.arbwatch.paper` causes automatic restart
  with a different PID and a fresh healthy heartbeat.
- SQLite still contains one observation after restart (persistent deduplication).
- Uninstall removes the launchd job and plist; graceful shutdown writes `stopped`.
- Reinstallation starts the daemon again from the built wheel.

At the end of the initial verification, the installed service was `com.arbwatch.paper`. It uses the runtime's
`config.toml` with `source="demo"`, `role="primary"`, and notifications disabled.
It was left running and registered to launch at user login. Later notification setup
is recorded in docs/notifications-verification.md. The development
checkout's `config.toml` is separate. Runtime data is outside the repository.
See operations.md for status, upgrades and uninstall commands.

## Public data evidence

Both capture commands successfully fetched public NBA market metadata and depth
without credentials. Captures are committed as offline test fixtures:

- Kalshi: `KXNBAGAME-26NOV18GSWDAL-GSW`.
- Polymarket US: `aec-nba-ny-ind-2026-11-13`.

These are different events, not a mapped pair. They cannot produce signals:
fees are unknown, rules are unverified, and settlement groups are venue-specific.
Kalshi REST also lacks a source observation timestamp and remains unhealthy for
scanner purposes. Captures establish public REST access and normalization only.

## Hosted checks and remaining verification

Private repository: https://github.com/iambadathis200/arbwatch

All 12 hosted jobs passed on commit `67f4923`: Linux/macOS/Windows with Python
3.11–3.14, each running the 37 tests, package installation, CLI config validation,
and wheel building. [Successful run](https://github.com/iambadathis200/arbwatch/actions/runs/43526556613).
The first run exposed a Unix-only path assertion in the original Windows test;
the corrected assertion passed on every platform. Simulated HTTP errors are also
closed explicitly to avoid a Python 3.14 test resource warning.

Not tested in this session: reboot/login, extended uptime, sleeping/waking,
Windows Task Scheduler registration, actual iPhone push receipt, persistent
secret storage, streaming sequence gaps, reviewed settlement matching, exact
venue fees, sandbox execution, or any live order. Public captures do not connect
accounts or confirm account/product eligibility.

Next implementation step: confirm the intended US account products before
credentials, add authenticated read-only streaming with replay/gap recovery,
and review versioned NBA winner mappings and exact fees. Continue keeping
unverified books excluded from candidate alerts.

## Dashboard UI smoke test (optional, Playwright)

```
pip install playwright && python -m playwright install chromium
python scripts/ui_smoke.py --out data/ui-smoke
```

Opens /board and /classic at desktop and phone widths on a throwaway config,
saves screenshots to `data/ui-smoke/` and exits non-zero on any browser console
error. It never presses Scan now, so it spends no Odds API credits.
