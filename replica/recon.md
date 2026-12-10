# Recon map: Upside + OddsJam + PickTheOdds (web)

Scope: the money-finding tools (arbitrage, +EV, steam, middles, pick'em, parlays,
alerts, calculators). Not their community, coaching or content.
For: Bryan's personal arbitrage/+EV board, California-legal venues only
(Kalshi, Polymarket US, Novig, ProphetX; FanDuel/DraftKings as reference prices).
Date: 2026-12-09

Rules followed: public pages only, read one at a time (no crawler loops), no
logins, no paywall tricks, no JavaScript bundles or private APIs. Screenshots
in `replica/screens/` are reference only and stay out of git.

## Sources

| # | source | URL | notes |
| --- | --- | --- | --- |
| 1 | Upside home | https://upside.tools/ | six strategies, tool list |
| 2 | Upside tools index | https://upside.tools/tools | every tool, plans, fair-odds weighting |
| 3 | Upside +EV Sniper | https://upside.tools/tools/ev-sniper | ranking, sort, filters, book-by-book |
| 4 | Upside Sports Betting Optimizer | https://upside.tools/tools/sports-betting-optimizer | pick-your-book board (S01) |
| 5 | Upside Prediction Markets | https://upside.tools/tools/prediction-markets | fee-inclusive prices, whale orders |
| 6 | Upside Prop Discrepancies | https://upside.tools/tools/esports-discrepancies | line gaps, book count |
| 7 | OddsJam home | https://oddsjam.com/ | tool list, calculators list |
| 8 | OddsJam +EV | https://oddsjam.com/betting-tools/positive-ev | flow: find, place, track |
| 9 | OddsJam Parlay Builder | https://oddsjam.com/betting-tools/parlay-builder | legs, max odds, sports |
| 10 | OddsJam Projections | https://oddsjam.com/betting-tools/projections | Sharpr model (skip) |
| 11 | OddsJam Prediction Traders | https://oddsjam.com/prediction/traders | copy-trading (skip) |
| 12 | PickTheOdds public pages | https://picktheodds.app/ | crawled 2026-12-09 for PR 8 (see project notes) |

## Core loop

Scan prices across apps, show the bets priced better than fair (or both sides
for a sure profit), size the stake, open the app to bet, log it.

## Screens (originals)

| ID | screen | purpose | key components | states seen |
| --- | --- | --- | --- | --- |
| S01 | Upside Optimizer | rank one book's lines by EV | book picker, EV pill, to-hit %, fair odds, book columns | filled |
| S02 | Upside +EV Sniper | live +EV board, all books | rows, expand to book-by-book, sort, filters | filled |
| S03 | Upside Whale Watch | big prediction-market bets + better prices elsewhere | whale card, "still pays" | filled |
| S04 | Upside Steam Chaser | sharp move + stale books | move, chart, book odds | filled |
| S05 | Upside Prop Discrepancies | line gaps between pick'em apps | gap, easiest over/under | filled |
| S06 | Upside Fantasy Props / Optimizer | pick'em hit % vs break-even | slip builder | filled |
| S07 | OddsJam Arbitrage | two sides, stake split | arb card, bet buttons | filled |
| S08 | OddsJam Parlay Builder | +EV parlays | legs, max odds, wager/profit | filled |
| S09 | OddsJam calculators | 13 calculators | forms | filled |
| S10 | PickTheOdds alerts/settings | line alerts, quiet hours, hide events | forms | filled |

## Flows

```
F01 Find and bet an arb
    S07 list -> card -> open both apps -> log bets
    happy path clicks: 4 (arbwatch: card, Open x2, Log = 4)
F02 Find a +EV bet at my app
    S01 pick book -> top row -> open app
    happy path clicks: 3
F03 Build a +EV parlay
    S08 choose legs/max odds -> best parlay -> open app
F04 Get pinged when a line hits my number
    S10 pick market + side + price -> wait -> phone ping
F05 Check a price by hand
    S09 calculator
```

## Inferred data model (arbwatch side)

```
Market group  event, market, line, outcomes, quotes per venue, fair probability
              evidence: every tool row shows these; confidence: high
Quote         venue, outcome, odds, after-fee odds, age, limit, link
Line point    market, venue|outcome, time, odds   (price history; S04 chart)
Watch         market, side, target odds, venue?, done   (F04)
Bet           market, venue, stake, odds, close odds (CLV)
```

## Feature matrix

See `features.csv`. 53 rows: must 8, should 22, could 23; 7 skip.

## Out of scope

Sharpr projections (licensed model), copy-trading (needs trader identities),
Newsroom (paid X API), sportsbooks not legal to bet in CA, esports, their
coaching/Discord/content, native apps.

## Size

Most of it already existed in arbwatch from earlier rounds. Remaining: +EV
sort/filters (S), whale watch beyond Kalshi (M, needs a public trade feed per
venue), order-book liquidity (M). Size: S for this round.
