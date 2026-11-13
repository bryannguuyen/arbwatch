# Arbwatch

A small, cross-platform foundation for researching prediction-market arbitrage.
Runs natively on macOS (including Apple Silicon), Windows, and Linux with Python
3.11+. No runtime packages, Docker, GPU, or paid data feed are needed for the demo.

**Status: paper research starter.** Continuous scanning uses synthetic data or
normalized JSON snapshots. A public REST capture command now reads Kalshi and
Polymarket US books for adapter research. Streaming feeds, verified cross-venue
matching, and order placement remain unimplemented; this does not yet find
actionable opportunities on your accounts.

## Included

- Decimal arithmetic, depth-aware whole-contract sizing, all-in cost/ROI limits.
- Rejection of stale/future quotes, unhealthy feeds, unknown fees, unverified
  settlement groups, and duplicate underlying liquidity pools.
- SQLite paper observations and persistent new/improved-opportunity deduplication.
- Optional authenticated ntfy notifications, labeled SIMULATION ONLY.
- Primary/observer roles, local process locking, rotating logs, health status,
  bounded backoff, graceful shutdown, and 30-day observation retention.
- macOS LaunchAgent and Windows Task Scheduler generation/installation.
- Offline fill reconciliation for full, partial, and one-sided fills.
- GitHub Actions test matrix for macOS, Windows, Linux and Python 3.11–3.14.

## Quick start: macOS

Install Python 3.11+ from python.org or your existing package manager, then open a
terminal in this repository:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
cp config.example.toml config.toml
.venv/bin/python -m arbwatch check
.venv/bin/python -m arbwatch run --once
.venv/bin/python -m arbwatch run
```

## Quick start: Windows PowerShell

Install Python 3.11+ from python.org. No PowerShell activation-policy change is
needed; call the virtual environment's Python directly:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
Copy-Item config.example.toml config.toml
.\.venv\Scripts\python.exe -m arbwatch check
.\.venv\Scripts\python.exe -m arbwatch run --once
.\.venv\Scripts\python.exe -m arbwatch run
```

The first synthetic candidate is 100 matched pairs costing $97.50 including
synthetic fees, with $2.50 conditional paper profit. These are fictional prices.
Unchanged candidates are not repeatedly announced. Press Ctrl+C to stop.

Check a background process with `python -m arbwatch status` using the same venv
and `--config` path. Exit codes: 0 healthy/success, 1 degraded/stopped/stale,
2 configuration/startup failure. A `--once` run exits and leaves status `stopped`.

## Run on your Mac mini and PC

Use the Mac mini as **primary** (`role = "primary"`) and the PC as **observer**
(`role = "observer"`). Both scan and record locally; only the primary sends ntfy
messages. You can reverse the roles if desired.

**This is a manual primary/observer convention, not distributed leader election
or automatic failover.** Two primaries can send duplicate alerts. Neither can
place real trades in this release. The process lock protects only one local data
directory; it does not coordinate two computers. Do not share the SQLite database
through iCloud, OneDrive, Dropbox, SMB, or a network drive.

To promote the PC, stop the Mac service first, change PC role to primary, and
restart the PC service. A machine that sleeps, logs out, loses power, or loses
network access cannot provide continuous service. See [24/7 operation](docs/operations.md).

## Notifications

In `config.toml`, set `notifications.ntfy_url` to an HTTPS private topic URL and
put a token authorized for that topic in `ARBWATCH_NTFY_TOKEN` in the process
environment. No real credentials belong in Git. For foreground execution:

```bash
export ARBWATCH_NTFY_TOKEN='YOUR_TOKEN'
```

```powershell
$env:ARBWATCH_NTFY_TOKEN = 'YOUR_TOKEN'
```

Observer mode never publishes. Empty `ntfy_url` disables notifications. A missing
token fails delivery, not scanning. Delivery failure is recorded, and old alerts
are not retried: replaying stale prices would be misleading. A network timeout
can mean delivery is unknown. `sent` means ntfy accepted it, not that an iPhone
displayed it. Hosted ntfy is the easiest initial iOS path; self-hosting requires
the documented upstream push configuration.

## Developing exchange integrations

Target venues: Kalshi, Polymarket US, ProphetX, Novig, FanDuel Predicts, and
DraftKings Predictions. Kalshi and Polymarket US have read-only REST capture adapters; the others remain planned. See
[integration plan](docs/integrations.md), [architecture](docs/architecture.md),
and [roadmap](docs/roadmap.md).

The `snapshot` source is a development seam for replay/adapter work. It consumes
an atomically replaced `data/books.json` using the schema in
[`examples/books.json`](examples/books.json). Original timestamps are preserved;
the checked-in example is intentionally stale. All monetary values are decimal
strings. Fees in this schema are synthetic per-contract assumptions, **not a
production fee engine**. Do not label replay output actionable.

## Public market-data capture

No exchange credentials are needed. Supply an exact public market ID:

```bash
.venv/bin/python -m arbwatch capture --venue kalshi --market YOUR_TICKER --output data/kalshi.json
.venv/bin/python -m arbwatch capture --venue polymarket_us --market YOUR_SLUG --output data/polymarket-us.json
```

Each command makes two public GET requests and atomically writes raw responses,
request/receipt times, and normalized whole-unit asks. Captures preserve exchange
timestamps when available. Kalshi REST lacks an observation timestamp, so its
capture is explicitly unhealthy for scanner purposes. All captured books have
unknown fees and unverified settlement rules; they cannot generate alerts.
Polymarket US NO prices represent collateral for a synthetic short position.
See [capture design and limitations](docs/integrations.md#public-rest-capture).

## Local verification

The local continuation built and installed a wheel on Apple Silicon macOS with
Python 3.14.8, exercised launchd crash recovery and uninstall, and captured NBA
books from both public APIs. See [verification evidence](docs/local-verification.md)
for exact scope and remaining checks. For unattended macOS use, install the wheel
under Application Support as documented in [operations](docs/operations.md);
launchd may be blocked from a development checkout in Documents.

## Tests

```bash
python -m unittest discover -s tests -v
```

Run with the venv Python shown above. CI tests are configured for all three
operating systems; actual hosted CI results, not this README, establish which
platform checks passed. Native service registration and phone push delivery need
on-device verification.

## Real-money execution boundary

`mode = "live"` is rejected. There are no exchange trading credentials or order
submission methods in this release. Before live execution, implement and test
venue-specific fee/settlement logic, eligibility checks, durable order tracking,
partial-fill recovery, and cross-machine coordination. A limit order controls
its price; it does not guarantee the other exchange fills. See the roadmap.
