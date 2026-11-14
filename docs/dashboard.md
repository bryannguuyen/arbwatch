# Local dashboard, v0.2.2

The dashboard runs at **http://127.0.0.1:8765** on the scanner's Mac. It is a
local browser application, with no hosted Site or remote/phone access. Its own
login service runs separately from `com.arbwatch.paper`, so closing the browser
or stopping the dashboard does not stop scanning or history collection.

## Screens

- **Overview:** scanner heartbeat, current NBA watchlist, data qualification,
  delivered conditional alerts, and manually recorded realized P&L. Hourly
  coverage bars use stored scan data; there are no generated performance curves.
- **Opportunities:** current watchlist, both comparison directions, per-side
  venue links, preliminary/confirmed distinctions, and expired-quote labels.
  Recorded profit assumes both legs fill within limits and normal settlement.
- **History:** separate conditional/simulation filters, matchup search and
  pagination. Minute scan samples expose blocked comparisons and their causes.
  Record details preserve their original timestamps and links.
- **Reports:** rolling 1/7/30-day summaries, UTC daily rows, CSV export, blocker
  counts and sampled follow-ups. Evaluation counts are not unique opportunities;
  unknown follow-ups are excluded from availability percentages.
- **Trade journal:** manually enter actual or simulated fills, quantities,
  prices, fees and closing proceeds. Edit, archive and restore entries. Revisions
  remain stored locally. These entries are not reconciled with venue accounts.
- **Settings:** read-only source, role, limits, fee profile, notification status
  and retention policy. Credentials and the private ntfy topic are never exposed.

A fresh daemon heartbeat means the scanner is running, not that all quotes are
fresh. The app distinguishes stale/offline state and shows snapshot prices as
historical research. Public REST polling remains the data source; no streaming
credentials were added by this release.

## Persistent data and sampled follow-ups

SQLite remains local and uses WAL for scanner/dashboard concurrency. Schema
creation is additive; existing observations and deduplication state are retained.
Each completed live cycle records a compact summary. Full game reports are
compressed and sampled at most once per minute. Cleanup runs about every 15
minutes: summaries have 30-day/300,000-row bounds, detailed samples have
7-day/50,000-row bounds. These bounds can slightly lag between cleanup passes.
Journal entries and revision history are retained separately and never purged by
scanner retention. Archiving hides entries from active totals and is reversible.

New conditional observations get follow-up checks targeting +5, +15 and +30
seconds. Public polling cannot sample exact instants: the actual delay is recorded
and visible in each opportunity. Checks use the original quantity, current depth,
price caps and conservative fees. Changed rules, failed freshness checks and
missed sampling windows are **unknown**, not evidence that the price survived.
A check more than 15 seconds after its target is unknown. A restart/outage beyond
the 24-hour follow-up recovery window can leave a check missing. No check asserts
that either order would actually have filled.

History begins with this release's recording. Old detailed scans were not saved
and cannot be reconstructed. Existing paper observations remain visible under
the simulation filter, excluded from live opportunity totals.

## Journal accounting

Entry cost = YES filled quantity × average price + NO filled quantity × average
price + entered entry fees. For closed entries only, recorded realized P&L =
closing proceeds − entry cost − exit fees. Closing proceeds must include the total
from exits/settlement for the recorded position before exit fees. Open positions
have unknown realized P&L; unmatched quantities are shown explicitly. Decimal
arithmetic is used, and negative/nonfinite amounts, out-of-range prices and
inconsistent dates are rejected. Simulations and archived entries are excluded
from the actual-result summary. Taxes, transfers and unentered costs are not
inferred. No exchange order or notification is triggered by a journal entry.

## Local access

The HTTP server binds only to 127.0.0.1. Host and Origin checks reject cross-site
API access and DNS rebinding hosts; journal writes require a random per-process
CSRF token and bounded JSON. Responses prohibit framing, use a restrictive
same-origin content policy and are not cached. Static paths are an explicit
allowlist. There are no scanner-control, credential, order-write or arbitrary
file endpoints. This is a local trusted-user interface, not a multi-user server
or an authenticated remote deployment. Other processes/users on this computer
can reach loopback. Do not expose it through a public proxy or change the bind
address to obtain phone access.

## Startup

Foreground: `python -m arbwatch dashboard --config PATH` (optional `--port`).
The native service uses port 8765. Install with the existing service helper:

```text
python scripts/service.py --component dashboard --install --config PATH --python VENV_PYTHON --working-directory RUNTIME
```

The default component is still the scanner. Dashboard registration checks
`/api/health`; scanner registration checks its own fresh heartbeat. Both run
at login and depend on the Mac being awake and online for live tracking.

## Verification

Verified on this Apple Silicon Mac on 2026-11-14:

- All 92 tests passed from a clean venv containing the built wheel, with no source
  package in the test directory. Packaged web assets and real HTTP requests were
  exercised. JavaScript syntax and `git diff --check` passed.
- Browser QA covered history filters and scan details, venue links, report periods
  and CSV download, journal creation/editing, exact P&L, archive and restore.
  Journal QA used an isolated preview database, never the real runtime.
- v0.2.2 was installed in the Application Support runtime after a SQLite backup.
  Runtime config remained byte-for-byte unchanged. Live history collection and
  the empty actual journal were verified through the installed dashboard.
- Both LaunchAgents were running. After terminating only the dashboard process,
  launchd restarted it within about five seconds; the scanner PID stayed the same,
  its heartbeat advanced and another scan was stored. This tests process recovery,
  not a reboot or sleep/wake cycle. Runtime evidence is in local ignored data.

Wheel SHA-256: `ac53d6a1a29a992a78abe9a436921b1b4b57885dc63cea2e8ff30d6375fb3236`.
