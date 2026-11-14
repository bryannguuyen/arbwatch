# Architecture and invariants

`sources` supplies normalized books. `engine` evaluates complementary contracts.
`store` persists new or materially improved paper observations. `notify` publishes
only on a configured primary. `runtime` owns local locks and atomic health writes.
`execution.reconcile` is a standalone offline helper, not an execution service.

## Contract identity

`settlement_group` must represent the same binary proposition, full settlement
rules, unit payout, currency and time period. A team name or event title is not
sufficient. Verify overtime, cancellation, postponement, ties, corrections, and
special settlement clauses. The starter trusts a producer's `rules_verified`
flag; it does not independently verify legal rules. A production adapter must
derive this flag from a reviewed, versioned mapping. Changed rules invalidate it.

## Pricing

All positions are normalized to USD and $1 payout per winning unit. Only whole
units are supported in v0.1. Source odds formats and quantity units must be
converted before evaluation. `asks` are immediately buyable levels sorted by
price, not midpoints, bids, or last trades. Two branded apps sharing a liquidity
pool cannot independently contribute the same available quantity.

At each size q the engine adds actual level costs and synthetic per-unit fees,
then computes `q - all_in_cost` and `profit / all_in_cost`. It chooses the
largest-dollar-profit qualifying size up to configured cost/quantity limits.
Per-candidate limits do not reserve a shared bankroll. Different candidates may
reuse liquidity and must never all be blindly executed together.

## Time and failure handling

Quote age is measured using wall-clock timestamps in UTC seconds; local clocks
must be synchronized. Future timestamps, old quotes and excessive pair skew are
rejected. Production streaming adapters need sequence-gap recovery, transport
heartbeats and monotonic local receive times; a fresh receipt time alone must
not make old source data fresh. Snapshot producers must publish complete files
using an atomic rename, keeping original observation times intact.

Malformed snapshots pause detection. Expected source failures back off to at
most 60 seconds and do not clear deduplication state. Unexpected process failures
are left to the OS supervisor. HTTP publishing has a timeout and refuses redirects
so tokens are not sent to a new destination. Notification errors never include
secret-bearing exception URLs in logs.

## Conditional live qualification

Live books keep their original conservative scanner flags. `rules` validates
reviewed normal-settlement templates; `freshness` bounds complete REST snapshots
using request timing and HTTP cache evidence without overwriting source change
times. `opportunities` sizes against worst-case price limits and fee allowances.
This path requires explicit conditional policy and a standard direct-account
fee profile. It does not certify equivalent exceptional settlement.

`live` evaluates pairs as they arrive, then rereads metadata, fee schedules and
both books before yielding an opportunity to persistence/delivery. A healthy
pair can deactivate its disappeared signal without clearing other games' state
on stale evidence. Notification expiry is checked again before POST. Quotes can
change during delivery or manual order entry; there is no execution reservation.
See [live tracking](live-tracking.md) for the gates and evidence limits.

## Execution development

Future order states should distinguish prepared, submitted, acknowledged,
partially filled, filled, cancel requested, canceled, rejected, and unknown.
Unknown is not rejected: query/reconcile before retrying. Persist a unique client
order ID and intention before submission. Request timeouts and cancel responses
do not prove that no fill occurred. Only exchange-confirmed fills establish
positions. Cross-exchange orders are not atomic. FOK on each leg still permits
one exchange to fill while the other rejects. Enforce explicit recovery and loss
budgets, and never describe conditional settlement profit as realized profit.
