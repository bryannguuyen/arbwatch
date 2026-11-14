# Roadmap

## v0.1 — included foundation

- [x] Portable daemon with demo and normalized snapshot sources.
- [x] Decimal calculations and order-book depth sizing.
- [x] Freshness, feed health, fee presence and rules-verification gates.
- [x] Persistent paper observations and ntfy notification support.
- [x] Primary/observer convention and local process locking.
- [x] Native startup helpers and cross-platform CI definition.
- [x] Offline matched/partial-fill reconciliation tests.

## v0.2 — useful live research

- [x] Public Kalshi/Polymarket US REST capture, raw fixtures and conservative normalization.
- [x] Installed-wheel macOS deployment with heartbeat verification and native lifecycle evidence.
- [x] Continuous public NBA pregame discovery/polling, identity matching and explicit alert blockers.
- [x] Depth-sensitive public fee estimates; these are not verified account fees.

- [ ] Read-only Kalshi and Polymarket US streaming adapters.
- [x] Versioned NBA normal-settlement templates; unknown/changed clauses block conditional alerts.
- [x] Opt-in conditional notifications, conservative standard direct-account fee bounds,
      CDN age checks, per-pair rechecks and expiring opportunities with pick links.
- [ ] Settlement mappings compatible in cancellation/exception scenarios.
- [ ] Exact fee engines validated against order previews.
- [ ] Secret storage using macOS Keychain / Windows Credential Manager.
- [ ] Capture/replay stream and opportunity-survival measurements.
- [x] Local opportunity/history/report dashboard with expiry labels and both venue links.
- [x] Persistent scan metrics, bounded detailed samples and sampled 5/15/30-second follow-ups.
- [x] Manual fill journal with separate simulations, Decimal P&L, revisions and archive/restore.
- [ ] Outage watchdog independent from the scanner.
- [ ] ProphetX and eligible Novig integrations.
- [ ] Verify authorized FanDuel Predicts / DraftKings Predictions feeds.

## v0.3 — controlled execution research

- [ ] Sandbox execution adapters; order-state persistence and reconciliation.
- [ ] Idempotent submission and timeout/duplicate-fill recovery.
- [ ] Balance reservations across simultaneous candidates.
- [ ] Approved venue eligibility and exact settlement exception handling.
- [ ] Explicit partial-fill recovery policies and loss/exposure budgets.
- [ ] Single authoritative execution service or properly fenced coordination.
- [ ] User-approved live configuration and operating limits before enabling any
      real order submission; none is enabled by a mere config toggle today.

No target profitability or completion date is promised. Cross-platform unit
tests do not substitute for prolonged feed, network-failure and execution tests.
