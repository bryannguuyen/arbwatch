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
