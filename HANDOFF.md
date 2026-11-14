# Arbwatch — handoff to a local coding session

Prepared November 13, 2026. Read this file and AGENTS.md, inspect the code, then
continue implementation in the user's actual local checkout. Do not assume the
cloud environment or its browser login is available locally.

## User's goal and accepted scope

Build a personal OddsJam-like sports arbitrage scanner. The user is in California
and named Kalshi, Polymarket, ProphetX, Novig, FanDuel, and DraftKings. They narrowed
the scope to **pure arbitrage**, not +EV predictions, tipping, or sports forecasting.
They want timely ntfy notifications and asked whether order placement can eventually
be automated. They requested a GitHub repository and native operation on both an
always-on Mac mini and a Windows PC. They now want local development so the code
can be built and tested on actual target systems.

The working assumption is Polymarket **US**, FanDuel **Predicts**, and DraftKings
**Predictions**. This was an assistant assumption based on location, not explicit
confirmation of the exact account products. Verify before connecting accounts.
API data budget was described as flexible; no paid service has been purchased.

## What is actually delivered

This is a **paper research starter**, not a functional live arbitrage trader.
The existing code cannot submit real orders, and no exchange credentials were
collected. It can run continuously, evaluate fictional or supplied normalized
books, persist observations, and optionally publish simulated alerts.

| Component | Implemented state |
|---|---|
| Runtime | Python 3.11+, standard library only at runtime |
| Input | Synthetic demo plus complete timestamped JSON snapshot files |
| Detection | Two complementary binary contracts with $1 winning payout; whole units only |
| Sizing | Decimal arithmetic, depth-aware costs, max quantity/cost and minimum profit/ROI |
| Filters | Quote age/skew, future timestamps, health, tradability, known fees, verified group |
| Pool handling | Rejects pairs labeled as the same underlying liquidity pool |
| Persistence | SQLite WAL, signal deduplication, paper observations, 30-day retention |
| Notifications | Authenticated HTTPS ntfy POST; primary only; simulation labels |
| Reliability | Local OS file lock, rotating logs, status heartbeat, bounded backoff |
| Startup | Generator/installer for macOS LaunchAgent and Windows Scheduled Task |
| Execution | Offline fill reconciliation helper only; no order execution state machine |
| Tests | 22 unittest cases; cross-platform GitHub Actions definition |
| Documentation | README plus operations, architecture, integrations and roadmap |

Important distinctions:

- `source="demo"` fabricates fresh fictional prices on each iteration. A healthy
  demo proves the daemon loop works, not that an exchange connection works.
- `source="snapshot"` reads an external producer's JSON file. No exchange producer
  exists yet. It preserves source observation times and rejects stale data.
- `fee_per_contract` is a synthetic fee assumption. Real exchanges need exact
  size-dependent, market-specific fees and rounding. Never reuse it uncritically.
- `rules_verified=true` is trusted input. There is no implemented rule-verification
  system. A production mapping must be reviewed, versioned and invalidated on change.
- Per-candidate budget limits are not shared bankroll reservations. Different
  candidates can reuse the same liquidity in their hypothetical calculations.
- `execution.reconcile()` computes exposures and outcome P&L for provided fills.
  It is not integrated into the daemon and does not simulate venue matching queues.
- No dashboard, live market discovery, streaming adapter, survival analysis,
  automatic failover, balance integration, or real trade placement exists.

## Code map

- `arbwatch/models.py`: normalized Book/Level types and Decimal parsing.
- `arbwatch/engine.py`: candidate generation, sizing, payloads, stable identity.
- `arbwatch/config.py`: TOML configuration and paper-only mode guard.
- `arbwatch/sources.py`: demo and normalized snapshot input.
- `arbwatch/store.py`: SQLite observations and persistent notification deduplication.
- `arbwatch/notify.py`: ntfy publishing; refuses redirects and requires token.
- `arbwatch/runtime.py`: local process lock and atomic status-file replacement.
- `arbwatch/cli.py`: run/check/status commands, loop and shutdown handling.
- `arbwatch/execution.py`: offline full/partial fill reconciliation.
- `scripts/service.py`: macOS plist / Windows task XML generation and installation.
- `tests/`: calculation, validation, notification, state and process-lifecycle tests.
- `.github/workflows/test.yml`: 3 OS × 3 Python versions (3.11–3.13).

## Evidence from the cloud session

All 22 tests passed on **Linux with Python 3.12.14**. The test suite included an
actual background process launch, heartbeat check, deduplication and termination.
A Python wheel built successfully with:

```bash
python3 -m unittest discover -s tests -v
python3 -m pip wheel --no-build-isolation --no-deps . --wheel-dir /tmp/arbwatch-wheels
```

The wheel produced was `arbwatch-0.1.0-py3-none-any.whl`.

Not verified yet:

- Execution on real macOS or Windows.
- Actual LaunchAgent or Task Scheduler registration/restart behavior.
- Actual iPhone ntfy receipt or persistent secret injection across reboot.
- Real network outages, exchange reconnections, data quality or rate limits.
- GitHub-hosted CI. The workflow is a definition, not proof of a successful run.
- Any exchange order, sandbox trade, credential or live-feed integration.

Python does not require a native executable compilation step. Validate syntax,
build the package, install it in a clean venv, run tests, and exercise the native
service lifecycle. Do not present a successful wheel build as proof that the
OS-specific service installer works.

## Local startup and verification

Extract the supplied ZIP. Its top-level folder is `arbwatch`. Open that folder
as the workspace in the local coding session. First inspect local OS, Python,
Git state, and AGENTS.md. Do not overwrite an existing user checkout or config.

macOS, from the project folder:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
cp config.example.toml config.toml
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m compileall -q arbwatch scripts tests
.venv/bin/python -m pip wheel --no-deps . --wheel-dir dist
.venv/bin/python -m arbwatch check
.venv/bin/python -m arbwatch run --once
.venv/bin/python -m arbwatch run
```

Windows PowerShell, from the project folder:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
Copy-Item config.example.toml config.toml
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m compileall -q arbwatch scripts tests
.\.venv\Scripts\python.exe -m pip wheel --no-deps . --wheel-dir dist
.\.venv\Scripts\python.exe -m arbwatch check
.\.venv\Scripts\python.exe -m arbwatch run --once
.\.venv\Scripts\python.exe -m arbwatch run
```

Skip the config copy if `config.toml` already exists. No shell activation or
PowerShell execution-policy changes are necessary. Use a second terminal to
check `python -m arbwatch status` with the same venv. A one-shot run intentionally
leaves status `stopped` after exit. Continuous demo mode should record one
unchanged candidate rather than notify every poll. Stop with Ctrl+C.

Next generate service configuration without installing it:

```text
<venv-python> scripts/service.py
```

Inspect the generated file and use `--install` when the user is ready to run the
paper daemon persistently. Verify paths containing spaces, restart after process
failure, behavior at login, and uninstall. Report which OS was actually tested.
Access to one machine does not imply access to the other; use hosted CI and a
second local validation session where necessary.

## Dual-machine / 24-hour operation

The proposed arrangement is Mac mini primary, Windows observer, reversible at
the user's preference. The observer scans and records but never sends ntfy.
This is a manually configured convention, **not distributed locking**. Two
primaries can send duplicate notifications. Current code cannot duplicate trades
because it cannot place any trades.

Keep each machine's SQLite files on its own local disk. Do not sync a live database
through iCloud, OneDrive, Dropbox or a network share. Manually stop the former
primary before promoting the observer. Both included supervisors run after user
login, not before login. The machines must remain awake and connected. Screen
locking/display sleep are distinct from computer sleep. Do not enable automatic
login or weaken OS security to get background execution.

The existing ntfy implementation reads an environment variable. Persistent OS
secret integration is unfinished: terminal exports may not reach login services
and the macOS launchctl environment approach in operations.md is session-scoped.
Implement Keychain/Credential Manager integration if reliable push delivery
across reboot is required. Do not put real tokens in the repo or ask for them in chat.

## GitHub status and next action

The GitHub integration was connected and verified the account `iambadathis200`.
**No remote repository was created and no code was pushed.** The working repo name
is `arbwatch`; private visibility was the assistant's conservative default. The
user authorized creating a GitHub repo for this project.

The cloud environment had Git and gh installed but gh was unauthenticated. The
connected GitHub tools could write files but had no create-repository operation.
A browser fallback reached Google verification and did not complete. Do not
reuse old verification numbers or assume that cloud browser authentication
carries over to the local machine.

Original code baseline commit in the cloud: `0fb3d91` (before this handoff file).
The delivered ZIP is a source export and intentionally does not contain `.git`,
credentials, local config, databases, logs, virtualenv, or build output. Establish
fresh local history if needed; that original hash will not exist in the ZIP.

Locally, check `gh auth status` and the intended owner. If authentication exists
and the target repo does not already exist, initialize the checkout and create
a private `arbwatch` repo with the user's authorized source. If the name exists,
inspect it and do not overwrite it. Use supported login if authentication is
missing; never request a personal access token in chat. After publication,
verify remote contents and the actual CI outcomes.

## Priority next work

1. Audit the existing code before extending it. Run the local verification above
   and fix actual issues. Add meaningful tests for discovered problems.
2. Publish the private repository and run the macOS/Windows/Linux matrix. Test
   the native service on the machine actually available locally.
3. Add read-only Kalshi and Polymarket US adapters using current official API
   documentation. Use reviewed NBA pregame winner markets first. Capture fixtures
   and validate fresh book reconstruction, gaps, suspensions and reconnects.
4. Implement exact fees and robust settlement matching, then measure how long
   candidates remain executable at their quoted size. Add ProphetX and eligible
   Novig later. Verify legitimate prediction-product feeds for FanDuel/DraftKings.
5. Only after live research is reliable, develop sandbox order handling and
   durable execution reconciliation. Define funds, loss/exposure limits and
   recovery behavior with the user before enabling actual trading. Asking whether
   automation is possible did not authorize spending funds in this session.

## Research and known design traps

Current official links are collected in `docs/integrations.md`. Recheck them before
implementation, especially API versions and fee schedules. Kalshi's API index
had moved order creation to V2; avoid copying older removed order-write paths.

Novig documentation researched during the cloud session had inconsistent live-fee
coefficients between its fee table and later VWAP example. Resolve with the venue
or current order previews; do not silently pick one. Novig's published minimum age
was 21. Check eligibility for each venue without bypassing any restrictions.

Do not mistake a midpoint, last trade or displayed probability for an executable
ask. Do not double-count the same exchange liquidity exposed through two apps.
Whole-contract and payout-unit normalization matter when mixing price formats.
Different cancellation/void/refund rules can destroy apparent complementarity.

Cross-exchange orders are not atomic. Two fill-or-kill requests can still yield
one filled leg and one rejected leg. Persist intentions and unique order IDs;
an HTTP timeout is unknown, not necessarily a rejection. Cancel requests may race
with fills. Recovery can lose money. There is no implemented recovery engine or
distributed fencing in this starter. Conditional settlement P&L is not realized
profit, and this project has not demonstrated a profitable live opportunity.

## Communication preference

Be clear and explanatory, like a tutor. Act on the authorized repo/development
work, state what actually ran, and ask only for missing details that materially
affect the implementation. Do not claim live integrations, real execution or
platform verification that have not happened. The user specifically moved to a
local session for practical building, debugging and testing, not another design-only answer.

## Local continuation

The archive above is preserved as historical context. See
[local verification](docs/local-verification.md) for the November 13 local audit,
37-test suite, installed-wheel deployment, native launchd evidence, public REST
capture adapters, and private GitHub repository. Operations and integration docs
now describe the current implementation and remaining limitations.

The later v0.2 continuation replaced the installed demo with continuous public
NBA pregame polling. See [live tracking](docs/live-tracking.md) for matching,
fee estimates, 63-test/wheel/native restart evidence, and the explicit blockers
that still prevent these live price comparisons from becoming pure-arbitrage
alerts. The user has no API keys; no secrets or trading authorization were added.


The v0.2.1 continuation adds opt-in **conditional** opportunity alerts. The user
explicitly accepted normal-settlement/fill assumptions and confirmed the official
Kalshi and Polymarket US apps with standard direct fees. The local runtime may
therefore use `alert_policy="conditional"` and `fee_profile="standard_direct"`.
The repository example stays strict/unknown. Conservative fees, exact reviewed
rule templates, HTTP cache-age evidence and a second metadata/book check gate
these alerts; strict pure arbitrage is still blocked by exceptional settlement.
See [live tracking](docs/live-tracking.md) for implementation and current evidence.
No API keys, order-preview validation or real order submission were added.


The v0.2.2 continuation adds a local dashboard at `http://127.0.0.1:8765`, served
by a separate `com.arbwatch.dashboard` login agent on macOS. The scanner keeps
recording while the browser is closed. See [dashboard documentation](docs/dashboard.md)
for history retention, sampled follow-up semantics, manual journal boundaries,
local API protection and native service commands. The new `history.py`,
`dashboard.py`, `journal.py` and packaged `web/` assets add no runtime dependencies.
This does not add streaming, remote access or order submission.

Installed v0.2.2 dashboard and scanner on 2026-11-14. Local URL: http://127.0.0.1:8765. Installed-wheel tests: 92 passing; dashboard kill/restart verified while scanner continued. Runtime config preserved; database backup and verification JSON are in private runtime data. See `docs/dashboard.md` for capabilities, retention, and validation.
