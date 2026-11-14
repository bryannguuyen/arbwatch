# Live NBA tracking, v0.2

Implemented November 13, 2026 (Pacific): continuous unauthenticated public REST
tracking for Kalshi and Polymarket US. No exchange accounts, keys or trading
methods are used. `source="live"` selects real feeds; `mode="paper"` remains
mandatory because the application cannot execute orders.

## Discovery and matching

Every 60 seconds by default, paginate the Kalshi KXNBAGAME open-market catalog
and Polymarket US NBA league events. Pagination is bounded; repeats, malformed
pages and incomplete catalogs invalidate the watchlist. Match the date, two
known franchises, market type, Kalshi YES selection and Polymarket long/short
team identities. Ambiguous duplicates and unknown shapes are excluded. This is
identity matching, not a settlement-equivalence certificate.

Track up to 20 earliest pregame games starting within 48 hours. Both limits are
configurable within bounds; counts disclose exclusions and overflow. Game start
comes from `gameStartTime`, not market `endDate`. Live/ended events are excluded,
and games age out at tipoff between discovery refreshes. There is no in-game,
spread, totals, player-prop or other-league tracking yet.

## Polling and health

Read full depth, using opposite bids to derive binary asks; preserve whole-unit
depth and Decimal prices. Four worker threads and at most four request starts
per second per venue bound load. A cycle is followed by the configured delay
(minimum five seconds). HTTP 429 imposes a venue cooldown of at least 60 seconds;
errors never reuse an old book as current. Subsequent successful polls recover
automatically. Suspensions, missing depth, old/future timestamps and excessive
cross-venue polling skew are visible blockers.

`status` describes transport health: `ok` means selected books were received,
`idle` means no pregame games are selected, `degraded` means a feed/discovery
failure. None of these states implies tradable arbitrage. The separate
`arbitrage_alerts_eligible=false` field makes that distinction explicit.

`markets` prints the latest JSON report. `live.json` and `live-raw.json` are
atomically replaced, not appended indefinitely. Raw data preserves original
request/receipt times, response bodies, metadata and a rules fingerprint. These
are latest snapshots, not a long-term stream archive or survival study.

## Why pick alerts remain blocked

- `independent_fair_price_settlement`: the current NBA rules allow each exchange
  to determine its own fair settlement price for certain canceled/postponed
  games. Cross-exchange opposite selections therefore do not guarantee a $1
  combined payout in every settlement scenario. Missing or changed rules remain
  unverified; a fingerprint records the text used for each comparison.
- `kalshi_source_timestamp_unavailable`: REST order books have no exchange
  observation timestamp. Request time is recorded but is not relabeled as an
  exchange timestamp. Polymarket `transactTime` is preserved even when old.
- `account_fees_unverified`: estimates use public metadata, not a validated
  account order preview. Unknown fee models yield no net-profit estimate.

Research comparisons include both directions, depth-aware size, gross and
estimated net results **if the game settles normally**. A positive number or
`meets_price_thresholds=true` does not make it eligible for notification.
Normalized live books retain `rules_verified=false` and unknown verified fees;
the existing scanner rejects them. There is no switch to silently bypass these
checks, and no live-price comparison is sent to ntfy as a pick.

## Fee estimates

Kalshi estimates use its quadratic taker coefficient multiplied by the current
series multiplier, applying effective event overrides when present. Unknown
types/overrides fail closed. The estimate rounds cumulative modeled fees up to
cents; actual account precision and fill-level accumulator effects are not
reconstructed. See [Kalshi fee rounding](https://docs.kalshi.com/getting_started/fee_rounding)
and [fee schedule](https://kalshi.com/fee-schedule).

Polymarket US estimates use market `feeCoefficient` and cumulative
`coefficient * quantity * price * (1-price)`, rounded half-even to cents.
The published default coefficient was 0.095 when checked; account tiers and
overrides may differ. No future rebates are counted. See
[Polymarket US fees](https://docs.polymarket.us/fees).

## Official endpoints and remaining work

- [Kalshi markets](https://docs.kalshi.com/api-reference/market/get-markets),
  [series](https://docs.kalshi.com/api-reference/market/get-series),
  [event fee changes](https://docs.kalshi.com/api-reference/events/get-event-fee-changes).
- [Polymarket NBA events](https://docs.polymarket.us/api-reference/sports/get-events-by-league-slug)
  and [market books](https://docs.polymarket.us/api-reference/markets/get-market-book).
- [Kalshi basketball terms](https://assets.kalshi.com/contract_terms/BASKETBALLGAMEWIN.pdf)
  and [Polymarket sports settlement](https://docs.polymarket.us/faqs/sports-faqs).

Authenticated streaming requires locally provisioned API credentials and tested
reconstruction/gap handling; public polling does not provide stream continuity.
Streaming alone cannot fix differing settlement terms. Actionable pure-arbitrage
alerts still require compatible settlement contracts, trustworthy freshness,
and validated fees. No account secrets were requested or collected.

## Local verification

- All 63 unit/process tests passed on Python 3.14.8/macOS, then passed again
  against a wheel installed in an isolated environment without the source package.
  Tests include an apparently profitable spread that still cannot notify,
  malformed/duplicate matching, tipoff expiry, fee rounding/overrides, pagination,
  429 backoff, suspension, stale quotes, and outage recovery.
- All 12 hosted macOS/Windows/Linux × Python 3.11–3.14 jobs passed tests,
  installation, config checks and wheel builds for implementation commit
  `ee46e797bd9a735a2438563146c796dbd0c020e6`:
  [GitHub Actions run](https://github.com/iambadathis200/arbwatch/actions/runs/43547612079).
- Built `arbwatch-0.2.0-py3-none-any.whl`; SHA-256
  `c8ea888c2a3e357862a566e7886b98036c71e83768c1941dea3525111556f20e`.
- Installed that wheel into the existing Application Support runtime and changed
  its local config to `source="live"`, preserving the private ntfy configuration.
- Native launchd read 32 real market books across 16 matched pregame games.
  The exact count changes with discovery and tipoff. Notifications were configured,
  but zero books were eligible for arbitrage alerts.
- Killed the live daemon process to test recovery. launchd started a new process
  (83386 → 83497), which produced a fresh live heartbeat with 16 games/32 books.
  Runtime evidence is in the ignored `data/live-verification.json`.
- No reboot, authenticated stream, real order preview, or order submission was
  performed. Existing phone link/delivery verification remains separate.
