# Public NBA capture fixtures

Captured November 13, 2026 using `arbwatch capture` against the public official
Kalshi and Polymarket US APIs. Each JSON file contains exact HTTP response bodies
as strings, the source URLs, request/receipt times, and normalized research books.
No authentication headers, account data or credentials were used or recorded.

These are historical snapshots, not reviewed complementary contracts. Kalshi is
Golden State/Dallas on November 18; Polymarket US is New York/Indiana on November
13. They must never be paired. Every book has unknown fees, unverified rules, and
an isolated settlement group. Replay does not update observation timestamps.

`test_marketdata.py` separately creates small synthetic responses for error and
normalization tests. The capture format uses decimal strings after normalization;
the raw HTTP body retains the venue's original numeric representation.
# Continuous live tracking fixture

`nba_live.json` contains one matched pregame NBA market from each public API,
their raw order books and public fee metadata captured on this Mac on November
13, 2026 Pacific. Request/receipt times and original exchange timestamps remain
unchanged. No credentials or account data are included. The fixture establishes
identity matching and decoding, not equivalent settlement or executable profit.
# Novig public API fixture

`novig.json` holds trimmed real responses from Novig's unauthenticated public
routes (`/v3/public/catalog/events`, `/catalog/markets`, `/catalog/markets/{id}/book`),
captured December 7, 2026 without any key. Order lists are shortened; prices,
quantities and IDs are unchanged. `captured_at` is approximate. Novig is
watch-only in arbwatch: these books are never alert-eligible.
