# Notification setup — November 13, 2026

The user requested continuous phone notifications and links into Kalshi and
Polymarket US. A random 128-bit topic was generated, saved only in the ignored
local runtime config, and subscribed to in the user's ntfy iPhone app. The old
generic `arbitrage` topic is not used by Arbwatch.

Free ntfy publishing is explicitly configured with `auth_mode="anonymous"`.
This does not require a token or shell environment across restarts. Anyone who
knows the topic can read or publish, so the actual topic is not recorded here.
The default for other configurations remains token authentication.

A labeled delivery test with NBA market links was accepted by ntfy. The user
confirmed receipt and that both links opened correctly. The user did not specify
whether the destinations opened inside native exchange apps or in the browser,
so native-app routing is not separately claimed.

The test was navigation-only, with no suggested stake, quoted opportunity or
order submission. The continuously running source remains fictional demo data.
Unchanged candidates are deduplicated; enabling notifications does not create a
continuous stream of repeated demo alerts or make the live captures actionable.

Changes include:

- Explicit anonymous publishing, retaining authenticated mode as the default.
- Validated `market_url` through normalized books, snapshots and candidates.
- Two ntfy view actions and text URLs, with a default click destination.
- NBA winner-specific market/side links generated from venue metadata.
- `notify-preview` and `notify-test` commands; observers cannot send tests.
- A `notifications_enabled` heartbeat field indicating configured publishing.

45 tests cover delivery mode, missing tokens, URL validation, propagation to
notification actions, no fabricated demo links, metadata-side mapping, snapshot
round trips, and the existing scanner/runtime behavior.

The Mac's AC power configuration reported `sleep=0` during setup. Background
scanning does not require Codex or Terminal to remain open. Logout, shutdown,
manual sleep and network loss still interrupt this per-user service. Display
locking is fine; reboot/login behavior has not been reverified.
