# Exchange integration plan

Research checked 2026-11-13. Live public NBA polling is now implemented; see
[live tracking](live-tracking.md). These links establish potential integration routes,
not proof of streaming connectivity or executable prices. Verify the current API before
implementation; API schemas and fees change.

| Venue | Official starting point | Current repository status |
|---|---|---|
| Kalshi | [Order books](https://docs.kalshi.com/getting_started/orderbook_responses), [WebSocket](https://docs.kalshi.com/websockets/orderbook-updates), [API index](https://docs.kalshi.com/llms.txt) | Public NBA polling/capture implemented; streaming planned |
| Polymarket US | [Documentation](https://docs.polymarket.us/), [Orders](https://docs.polymarket.us/api-reference/orders/create-order) | Public NBA polling/capture implemented; US product only |
| ProphetX | [Integration guide](https://docs.prophetx.co/docs/integration), [API access](https://docs.prophetx.co/docs/getting-api-keys) | Planned |
| Novig | [Developer docs](https://docs.novig.com/), [Fees](https://support.novig.com/en/articles/16195057-fees-on-novig) | Public NBA moneyline polling (opt-in); conditional alerts with `novig_alerts` |
| FanDuel Predicts | [Product](https://www.fanduel.com/predicts) | Authorized data/trading access unverified |
| DraftKings Predictions | [Product](https://predictions.draftkings.com/en) | Authorized data/trading access unverified |

Do not substitute FanDuel Sportsbook or DraftKings Sportsbook quotes for the
prediction products. Identify the actual exchange and contract behind each
offering. Polymarket International is not the Polymarket US API.

## Adapter acceptance checklist

1. User has an eligible account and permitted API access. Do not bypass age,
   jurisdiction, location or account restrictions. Novig's published minimum
   age is 21; keep ineligible venues disabled.
2. Discover events and map reviewed contract rules for one league first.
3. Build a consistent order book from snapshot and incremental updates. Detect
   sequence gaps and resynchronize before emitting usable data.
4. Normalize ask price, payout and available quantity without using midpoint or
   last-trade data. Kalshi complementary bids require explicit conversion;
   ProphetX REST data can use American odds and its own quantity semantics.
5. Replace the synthetic fee input with exact venue/market/order-size fees,
   rounding rules and intermediary charges. Unknown fees block actionable output.
6. Check fees against current account order previews. The researched Novig fee
   page contains inconsistent live-fee coefficients between its table and later
   VWAP example; reconcile that with the venue before live calculations.
7. Capture raw fixtures with secrets removed and test disconnects, suspensions,
   corrections, duplicate updates, out-of-order messages and empty books.
8. Measure opportunity survival at 5/15/30 seconds; recording a quote does not
   prove it was executable. Queue position and concurrent trades matter.

Use official APIs/authorized feeds. Browser click automation is not part of this
project. Keep keys in OS secret storage or environment injection, never in Git.

Notifications: [ntfy publishing](https://docs.ntfy.sh/publish/) and
[iOS configuration](https://docs.ntfy.sh/config/#ios-instant-notifications).

## Public REST capture

`arbwatch capture --venue kalshi|polymarket_us --market ID --output data/capture.json`
implements an initial read-only research step, using these official schemas
(rechecked November 13, 2026):

- Kalshi [market metadata](https://docs.kalshi.com/api-reference/market/get-market)
  and [fixed-point order book](https://docs.kalshi.com/api-reference/market/get-market-orderbook).
  Opposite-side bids are complemented to asks. Payout must explicitly equal $1.
- Polymarket US [metadata by slug](https://docs.polymarket.us/api-reference/markets/get-market-by-slug)
  and [market book](https://docs.polymarket.us/api-reference/markets/get-market-book).
  YES uses offers; synthetic NO uses `1 - bid`. This expresses short-position
  collateral, consistent with the [single-instrument model](https://docs.polymarket.us/learn/trading/basics/buying-yes-vs-selling-no).
- [Polymarket US authentication](https://docs.polymarket.us/api-reference/authentication)
  distinguishes public market data from authenticated trading/WebSocket access.

The adapters use fixed HTTPS hosts, GET only, no credentials, no redirects,
10-second request timeouts, a 2 MB response/capture limit, and Decimal parsing.
They floor fractional quantities at each level, reject malformed/duplicate
levels, verify identity, and propagate suspended/closed states. A successful
capture fully replaces the previous file; it never merges with old liquidity.
On timeout, rate limiting, or invalid responses, it exits nonzero without
refreshing the previous file. Retry is explicit through another capture command.

Raw response bodies and original request/receipt times are stored with the
normalized books. Polymarket `transactTime` remains the observation timestamp,
including when old. Kalshi REST provides no observation timestamp; its request
start time is labeled unverified and `healthy=false`. Metadata status may be
cached. REST calls are not atomic and do not provide gap detection or streaming
continuity. These constraints are intentionally not hidden by a fresh local clock.

All captures hardcode `fee_per_contract=null`, `rules_verified=false`, and a
venue-specific unreviewed settlement group. No cross-venue equivalence or exact
fees have been established. The scanner therefore rejects them even if prices
look profitable. Never flip the flags to manufacture actionable output.

`tests/fixtures/` contains public NBA response captures made on this Mac, without
credentials. Tests replay them offline and exercise synthetic malformed depth,
suspension, old/future timestamps, network failure, and full-book replacement.
Streaming gaps/reconnects remain future work, not a property of this REST adapter.

## Notification navigation links

NBA winner captures include `market_url` for each YES/NO book. Kalshi uses the
market/event identifiers with `op_market_ticker` and `op_order_side`; Polymarket
US uses the sports event route with `marketSlug` and its matching `marketSides.id`
selected using the boolean `long` field. The patterns were observed on the
[Kalshi NBA page](https://kalshi.com/markets/kxnbagame/x/kxnbagame-26nov13nykind?op_market_ticker=KXNBAGAME-26NOV13NYKIND-IND&op_order_side=yes)
and [Polymarket US website](https://polymarket.us/sports/nba/nba-ny-ind-2026-11-13)
on November 13, 2026. These are website navigation conventions, not a guaranteed
stable order-entry API. App versions may handle the links differently.

Unknown shapes or ambiguous side IDs receive no generated URL. User-supplied
snapshot URLs are validated against the venue's HTTPS hostname but the producer
still owns correct market/side mapping. Links do not mark rules or fees verified,
do not prefill dollar amounts, and cannot execute trades.

## Novig feed and alerts

Checked December 7, 2026 against the official OpenAPI spec
(`docs.novig.com/api-reference/spec-files/openapi-v3.json`). Enable with
`[live] novig = true`. It is off by default.

- Uses only the unauthenticated `/v3/public/catalog/{events,markets}` and
  `/v3/public/catalog/markets/{id}/book` routes. No key, signing, account or
  order route is used, and `get_public` refuses every other Novig path. Novig
  says these replies are edge-cached and can be a few seconds old.
- Novig still blocks some states by IP (Arizona, Michigan, Nevada at time of
  writing) and rejects VPNs. Do not route around that.
- Games are matched to an existing Kalshi/Polymarket match by Eastern date and
  the Kalshi-style team codes Novig uses as outcome names, with start times
  within 3 hours. Only open pregame `MONEY` markets with `strike` 0 are used.
- The book holds bids only. The ask to buy team A is `1 - bid` on team B,
  sized by team B's resting quantity. One Novig contract pays $0.01, so
  quantities are divided by 100 and floored to $1 contracts.
- Fees use the per-market `fee.preGame` terms: `coefficient * P * (1 - P)` per
  contract. Per-fill rounding is not documented, so the estimate is unrounded.
- NBA moneylines currently report `voids: FMV` (fair-market-value settlement on
  a void), which differs from a refund. Settlement equivalence is unreviewed.
- Novig books have `rules_verified=false`, `healthy=false` and no fee, so the
  pure-arbitrage scanner rejects them. Comparisons go in each game's `novig`
  section. A Novig outage never changes the main tracker state.

### Conditional Novig alerts (`novig_alerts = true`)

Off by default and requires `novig = true`, `alert_policy = "conditional"` and
`fee_profile = "standard_direct"`. A Novig pair (Novig vs Kalshi or Polymarket US,
both directions) can alert only when:

- the Kalshi/Polymarket game has no blockers at all (reviewed rules, fresh
  feeds, known fees, not too close to tipoff), reported as `main_*` blockers;
- Novig's book passes the same HTTP freshness check, both legs' snapshots are
  within `max_skew_seconds`, and the market is open with depth;
- Novig's `voids` value is `FMV` or `PUSH`. Anything else blocks until reviewed;
- the per-market fee is known. The fee ceiling uses the worst price at or below
  the cap and rounds UP to the cent, because Novig doesn't document rounding.

Each Novig opportunity's fingerprint includes Novig's market id, type, strike
and void terms. Before delivery the second check re-reads Novig's market, event
and book, and only a candidate with the same fingerprint is sent. Novig alerts
link to `https://novig.com/events/{outcomeId}`, which opens Novig's order slip
for that team (web route observed December 7, 2026; nothing is prefilled). Follow-up sampling records Novig alerts as `unknown`.
