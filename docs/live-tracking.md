# Live NBA tracking and conditional alerts, v0.2.1

Implemented November 13, 2026 (Pacific). `source="live"` continuously reads
public Kalshi and Polymarket US NBA pregame books. No exchange keys or order-write
methods are used. `mode="paper"` remains mandatory: the application cannot trade.

The user explicitly accepted **conditional opportunities** and confirmed official
apps with standard direct-account fees. Their runtime can use:

```toml
[live]
alert_policy = "conditional"
fee_profile = "standard_direct"
min_seconds_to_start = 60
```

The repository example remains `strict`/`unknown`. Conditional profit assumes
one order per leg, both fully filled within the quoted price caps, the reviewed
standard fee schedules, and normal game settlement. It is not guaranteed profit.

## Matching and rule review

Every 60 seconds, paginate Kalshi KXNBAGAME open markets and Polymarket NBA events.
Malformed, repeated or incomplete pages invalidate the watchlist. Match the
Eastern game date, two known franchises, market type, Kalshi YES selection and
Polymarket long/short identities. Unknown/duplicate identities are excluded.
Track up to 20 earliest games within 48 hours; both limits have bounded settings.
Game start comes from `gameStartTime`. Games leave at tipoff, and cannot alert
within 60 seconds of it. There is no in-game, spread, totals or other-league scan.

`rules.py` pins three reviewed text-template hashes under
`nba_normal_settlement_2026_11_14_v1`. Only validated participants and scheduled
date/time are normalized. Exact remaining text must match; additions or changed
clauses block alerts. The original rules fingerprint is preserved and must match
again during confirmation. Lakers and Clippers remain separate identities even
though the Polymarket descriptions label both cities “LA”. Eastern date/time
validation uses the US DST rules for 2007–2099 without an external tzdata package.

These contracts agree on the ordinary completed-game winner, including overtime.
They retain independent fair-price provisions for exceptional settlement. The
conditional profile does not waive that risk. `strict` policy always blocks
these pairings. See [Kalshi basketball terms](https://assets.kalshi.com/contract_terms/BASKETBALLGAMEWIN.pdf)
and [Polymarket sports settlement](https://docs.polymarket.us/faqs/sports-faqs).

## Freshness and confirmation

Full depth is read with four workers, at most four request starts/second/venue.
Each cycle is followed by a minimum five-second delay. HTTP 429 starts a venue
cooldown of at least 60 seconds; failed reads never reuse old books as current.
Pairs are evaluated as soon as both responses arrive, without waiting for the
slowest unrelated game. Suspensions and unusable depth block qualification.

The public Polymarket book was observed returning `Cache-Control: public,
max-age=30` and `Age: 30`, even with a no-cache request. Receipt alone is therefore
insufficient. Qualification uses a conservative lower bound on snapshot time:
`min(request_start - Age - 1 second, HTTP Date)`. The extra second covers integer
header precision. Missing/malformed dates, stale/revalidated cache responses,
excessive response time, wall/monotonic-clock disagreement, future times and
cross-venue snapshot skew block alerts. Defaults are five seconds maximum age
and two seconds maximum skew. Keep the computer clock synchronized.

A cache HIT missing `Age` requires independent recent producer-time evidence;
otherwise it is rejected. The producer time remains unchanged. An old
`transactTime` may be the last book change, so a newly served complete snapshot
can be current without changing that field. Kalshi still has no exchange book
timestamp: its evidence is explicitly HTTP snapshot age. This bounds REST
freshness under the documented current-snapshot contract; it provides neither
stream continuity nor guaranteed executable prices.

For each preliminary opportunity (at most five games per cycle), reread both
market descriptions, the Kalshi series/event fee schedule, then both full books.
Metadata must have HTTP freshness evidence within 60 seconds. Identity, rule
fingerprint, trading status, prices, depth, fees, age, skew and profit thresholds
must still pass. A failed/faded recheck yields no alert. Each confirmed result
is persisted/delivered immediately, and expiry is checked again before POST.

Public caching and polling can miss brief opportunities. Notifications may also
arrive after prices move. The message includes recheck time and quote expiry;
the recipient must verify prices, size and sides in both apps. Streaming with
locally provisioned credentials and tested gap recovery remains future work.

## Conservative price and fee allowances

Whole-contract depth is rounded down at each price level. For each size, reserve
all contracts at the worst required price on each leg, plus fee ceilings. This
is more conservative than summing displayed level costs. Select the qualifying
size with greatest conditional dollar profit within configured limits. Defaults
are 100 pairs, $100 total cost, $1 minimum profit and 1% minimum ROI.

Kalshi uses the current quadratic series coefficient and effective event
modifiers. Unknown fee types fail closed. The direct-account model uses $0.0001
balance precision, six-decimal trade-fee rounding and minimum 0.01-contract fills.
Its allowance bounds fragmentation by splitting into minimum units, omitting
rebates, and taking the maximum fee over all valid prices up to the limit.
Ceiling subadditivity makes this conservative; price improvement can increase
fees, so evaluating only the limit price would be insufficient. Published price
grids and fixed-point precision are validated. See [fee rounding](https://docs.kalshi.com/getting_started/fee_rounding)
and [fixed-point quantities/grids](https://docs.kalshi.com/getting_started/fixed_point_migration).

Polymarket uses the higher of the market coefficient and maximum standard tier
(0.095), the maximum quadratic fee over prices up to the limit, and half-even
cent rounding. The documented cumulative aggressive-order fee cap covers fill
fragmentation within one order. Rebates are not counted. This assumes standard
retail fees without a special override; splitting a leg across multiple orders
requires a new fee allowance. See [Polymarket US fees](https://docs.polymarket.us/fees),
checked against the schedule effective November 14, 2026 ET.

These are conservative allowances derived from published schedules, not
account-authenticated order previews. The fee profile must remain unknown for
broker-accessed or nonstandard accounts. Public estimates in `comparisons` are
retained as separate research data and never directly generate a pick.

## Reports and delivery

`status` separates transport from qualification. `ok` means selected books were
received; `idle` means no pregame games; `degraded` means feed/catalog failure.
`conditional_alerts_enabled` describes the policy/profile, not current profit.
`eligible_games_at_evaluation` counts pairs passing gates at their evaluation
time; `preliminary_opportunities` and `confirmed_opportunities` count qualifying
spreads. `arbitrage_alerts_eligible` remains false for strict pure arbitrage.

`markets` prints `data/live.json`. `live-raw.json` holds the latest public bodies,
whitelisted HTTP headers, request/receipt/monotonic times, fee data and metadata.
`live-confirmation.json` holds the latest completed recheck evidence; its timestamp
must be inspected before use. Files are atomically replaced and kept local.
They are not a long-term capture archive or an opportunity-survival study.

The primary sends `Arbwatch CONDITIONAL opportunity`, with teams/sides, quantity,
price limits, fee-inclusive maximum cost, conditional profit, recheck time,
expiry and both venue pick links. One tap opens the first leg; both actions/URLs
remain available. Links do not submit orders or fill order amounts. Observer
mode never sends. New/improved signals are deduplicated in SQLite; fresh evidence
that a pair disappeared rearms it after cooldown, while stale data preserves
state. Failed/unknown deliveries are recorded without retrying a stale pick.

Normalized capture Books still have unknown verified fees/rules and remain
ineligible for the original pure/synthetic scanner. Conditional opportunities
use a separate qualified type and must carry a recheck timestamp before sending.

## Official public endpoints

- [Kalshi markets](https://docs.kalshi.com/api-reference/market/get-markets),
  [series](https://docs.kalshi.com/api-reference/market/get-series),
  [event fee changes](https://docs.kalshi.com/api-reference/events/get-event-fee-changes).
- [Polymarket NBA events](https://docs.polymarket.us/api-reference/sports/get-events-by-league-slug),
  [market metadata](https://docs.polymarket.us/api-reference/markets/get-market-by-slug),
  [market books](https://docs.polymarket.us/api-reference/markets/get-market-book).
- Novig (watch-only, opt-in): public catalog events, markets and market book
  from the [official OpenAPI spec](https://docs.novig.com/). See
  [integration notes](integrations.md#novig-watch-only-feed).

## v0.2.1 verification

All 84 tests pass locally on Python 3.14.8/macOS, including an end-to-end mocked
conditional delivery, observer silence, deduplication/reappearance, expired and
faded rechecks, rule changes, cache age, clock faults, timestamp regression and
fragmented-fee bounds. No fabricated opportunity was sent to the phone.

A live trial received 28 books across 14 pregame games. Its last cycle accepted
two pairs through the freshness/rule/fee gates; the others failed cache-age/skew
checks. Zero opportunities met the profit thresholds. Actual metadata and fee
recheck endpoints passed their freshness checks. Counts vary with each cycle.
The same 84 tests passed against the installed wheel in an isolated environment
without the source package. Built `arbwatch-0.2.1-py3-none-any.whl`, SHA-256
`8d8ba717be1b3b0a30faf26d4bb3ccce70a9c35403be86c022f00373707508b5`.

Installed that wheel in Application Support, preserving notification settings
and backing up the local config before enabling conditional/standard-direct
policy. The native daemon reported both notifications and conditional alerts
enabled. Killing process 5417 caused launchd to start replacement 5517; four
subsequent healthy scans received all 28 books across 14 games. Zero to three
pairs per cycle passed freshness/rule/fee gates; none met profit thresholds.
Evidence is stored locally in ignored `data/conditional-verification.json`.
The machine's current AC-power sleep setting is zero; login and connectivity
remain necessary. No OS power settings were changed.

All 12 macOS/Windows/Linux × Python 3.11–3.14 CI jobs passed tests, package
installation, config checks and wheel builds for implementation commit
`48c904e410622ffc143d0cf13e9f7687c8c46507`:
[GitHub Actions run](https://github.com/iambadathis200/arbwatch/actions/runs/43571692184).

No qualifying real pick was observed or sent during verification. No account
preview, authenticated stream, order submission or reboot was tested.

## Historical v0.2 verification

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
