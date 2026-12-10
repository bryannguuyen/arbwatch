# What OddsJam users hate, and what arbwatch does about it

Sample: 50 App Store reviews (OddsJam iOS app, id 6448072108, Apple's public
customer-reviews RSS feed, newest first, pulled 2026-12-09). One source only,
so every theme below is **thin** by the skill's rule. Trustpilot's OddsJam page
(https://www.trustpilot.com/review/oddsjam.com) showed 111 reviews and a 3.1
score on the same day; those reviews were read but not copied into the sheet,
so they are not counted. Upside and PickTheOdds have no App Store reviews in
this sample. Full ranking: `feedback.md`.

## 1. What they hate

1. **Billing, cancelling and refunds.** 20 of 50 reviews (40%), avg 1.0 star.
   - "Refuse to refund people." https://itunes.apple.com/us/rss/customerreviews/page=1/id=6448072108/sortBy=mostRecent/json#13075394551
   - "free trial. it’ll charge you for a free trial don’t recommend." https://itunes.apple.com/us/rss/customerreviews/page=1/id=6448072108/sortBy=mostRecent/json#13824101082
2. **Price and paywalls.** 11 reviews (22%), avg 2.1.
   - "Moved every single feature to premium!" https://itunes.apple.com/us/rss/customerreviews/page=1/id=6448072108/sortBy=mostRecent/json#13315287980
3. **Support that does not answer / is rude.** 5 reviews (plus 2 more in the by-hand list).
   - "Unauthorized billing and awful customer support." https://itunes.apple.com/us/rss/customerreviews/page=1/id=6448072108/sortBy=mostRecent/json#14805543540
4. **Stale lines shown as edges.** 1 review (thin), but it is the one that matters for a tool like this.
   - "Fake edges, not true +EV. Title says it all, the edges are just stale lines that do not get updated." https://itunes.apple.com/us/rss/customerreviews/page=1/id=6448072108/sortBy=mostRecent/json#14218343354
5. **App broken / won't open.** 2 reviews (thin).
   - "App doesn’t even open past the splash screen." https://itunes.apple.com/us/rss/customerreviews/page=1/id=6448072108/sortBy=mostRecent/json#13621533808

## 2. What is missing

- One request by name: "Please add a shin multiplicative production model" (5*) https://itunes.apple.com/us/rss/customerreviews/page=1/id=6448072108/sortBy=mostRecent/json#14296790772 — reads like a devig method request (Shin). arbwatch has multiplicative, additive, power and worst-case; Shin is not built.

## 3. What is unsolved

- **A personal, no-subscription setup.** Every top theme is about paying (charges, trials, price, refunds). Nobody in the sample complains about missing features nearly as much as about the bill.
- **California-only venues.** Not in this sample; OddsJam lists books a CA user can't bet. Already solved in arbwatch (bet venues = Kalshi, Polymarket US, Novig, ProphetX; FD/DK as reference only).

## Fix plan

| # | fix | size | skill | evidence | status |
|---|---|---|---|---|---|
| 1 | No subscription, no trial, no card: runs on Bryan's Mac with his own Odds API key and a hard daily credit cap | S | launch | billing 20, price 11 | already true (max_credits_per_day) |
| 2 | Show how old each +EV price was when scanned, next to the fair price | S | build | stale lines 1 (thin) | **built** (detail panel, board.js) |
| 3 | Fail closed on stale quotes: fair price and +EV need every reference book inside `max_quote_age_seconds` (60s default) | S | backend | stale lines 1 | already true |
| 4 | "Prices are hours old" banner on the scan bar | S | build | stale lines 1 | already true |
| 5 | Shin devig method | M | backend | 1 request (thin) | not built; next candidate |
| 6 | Middles view works at phone width | S | test | "Middles option doesn't work on the app" seen while reading reviews by hand (not in the sheet, thin) | board middles view renders at 390px in the ui_smoke phone screenshot; no dedicated e2e step yet |

Pricing complaints go to launch: for a personal tool the answer is "no price".

## The angle

- A: For bettors who got charged after a "free" trial, arbwatch is a local tool you own: no account, no subscription, a credit cap you set. Evidence: billing + price, 31 reviews, 1 source.
- B: For bettors burned by stale "edges", arbwatch refuses to show an edge unless every price is under a minute old, and tells you how old it was. Evidence: 1 review (thin).
- C: For California bettors, arbwatch only suggests venues you can legally use in CA. Evidence: none in this sample (from our own legality research).

**Recommended: A**, with B as the second line. It is personal-use only, so this is about how Bryan judges it, not marketing copy.
