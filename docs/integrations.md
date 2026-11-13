# Exchange integration plan

Research checked 2026-11-13. These links establish potential integration routes,
not a claim that this repository has live adapters. Verify the current API before
implementation; API schemas and fees change.

| Venue | Official starting point | Current repository status |
|---|---|---|
| Kalshi | [Order books](https://docs.kalshi.com/getting_started/orderbook_responses), [WebSocket](https://docs.kalshi.com/websockets/orderbook-updates), [API index](https://docs.kalshi.com/llms.txt) | Planned |
| Polymarket US | [Documentation](https://docs.polymarket.us/), [Orders](https://docs.polymarket.us/api-reference/orders/create-order) | Planned; US product only |
| ProphetX | [Integration guide](https://docs.prophetx.co/docs/integration), [API access](https://docs.prophetx.co/docs/getting-api-keys) | Planned |
| Novig | [Developer docs](https://docs.novig.com/), [Fees](https://support.novig.com/en/articles/16195057-fees-on-novig) | Planned; eligibility required |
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
