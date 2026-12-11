# Arbwatch

A small, cross-platform foundation for researching prediction-market arbitrage.
Runs natively on macOS (including Apple Silicon), Windows, and Linux with Python
3.11+. No runtime packages, Docker, GPU, or paid data feed are needed for the demo.

**Status: live NBA tracking with opt-in conditional opportunity alerts.** Public
Kalshi and Polymarket US books are matched by game and team. Conditional alerts
require reviewed normal-settlement rules, confirmed standard direct-account
fees, conservative fee allowances, fresh price evidence and a second check.
They assume both legs fill within the displayed limits and the game settles
normally. Cancellation payouts can differ. Strict pure-arbitrage alerts remain
blocked for these contracts. No streaming feed or order placement is implemented.

## Included

- Decimal arithmetic, depth-aware whole-contract sizing, all-in cost/ROI limits.
- Rejection of stale/future quotes, unhealthy feeds, unknown fees, unverified
  settlement groups, and duplicate underlying liquidity pools.
- SQLite paper observations and persistent new/improved-opportunity deduplication.
- ntfy notifications with both market links: SIMULATION ONLY for demo/snapshot,
  CONDITIONAL OPPORTUNITY for qualified live pairs; token or random-topic setup.
- Primary/observer roles, local process locking, rotating logs, health status,
  bounded backoff, graceful shutdown, and 30-day observation retention.
- macOS LaunchAgent and Windows Task Scheduler generation/installation.
- Offline fill reconciliation for full, partial, and one-sided fills.
- GitHub Actions test matrix for macOS, Windows, Linux and Python 3.11–3.14.
- Live NBA discovery, bounded public polling, market links, comparison reports,
  explicit alert blockers, rate-limit backoff, and outage recovery.
- A local, Odds-API-shaped `/v4` odds feed with 30 days of history, built from
  the direct feeds and your own Odds API scans (no extra credits).

## Quick start: macOS

Install Python 3.11+ from python.org or your existing package manager, then open a
terminal in this repository:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
cp config.example.toml config.toml
.venv/bin/python -m arbwatch check
.venv/bin/python -m arbwatch run --once
.venv/bin/python -m arbwatch run
```

## Quick start: Windows PowerShell

Install Python 3.11+ from python.org. No PowerShell activation-policy change is
needed; call the virtual environment's Python directly:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
Copy-Item config.example.toml config.toml
.\.venv\Scripts\python.exe -m arbwatch check
.\.venv\Scripts\python.exe -m arbwatch run --once
.\.venv\Scripts\python.exe -m arbwatch run
```

The first synthetic candidate is 100 matched pairs costing $97.50 including
synthetic fees, with $2.50 conditional paper profit. These are fictional prices.
Unchanged candidates are not repeatedly announced. Press Ctrl+C to stop.

Check a background process with `python -m arbwatch status` using the same venv
and `--config` path. Exit codes: 0 healthy/success, 1 degraded/stopped/stale,
2 configuration/startup failure. Live `idle` (no pregame games in scope) also
exits 0. A `--once` run exits and leaves status `stopped`.

## Live price tracking

The free direct feed covers NBA, NHL and NFL full-game winners on Kalshi, Polymarket US and
(with `novig = true`) Novig. Teams are matched by exact per-league code tables; unknown
teams or rules text fail closed. `max_games` caps the total across leagues, soonest first.
Rules templates were re-reviewed on Dec 8, 2026 (both venues changed their NBA wording;
NHL and NFL added; NFL ties pay $0.50 per side on both Kalshi and Polymarket US, so their pairs still return $1. Novig NFL pairs stay watch-only until its tie rule is verified).

Set these **top-level** values in your runtime config and restart the service:

```toml
mode = "paper"
source = "live"
poll_seconds = 5

[live]
leagues = ["nba", "nhl", "nfl"]
discovery_seconds = 60
horizon_hours = 48
max_games = 20
alert_policy = "strict" # Opt in with "conditional" only if accepting its assumptions.
fee_profile = "unknown" # "standard_direct" for official apps with standard fees.
min_seconds_to_start = 60
```

No API keys or paid feeds are required. Each cycle requests complete books and checks their age;
five seconds is the delay **after** the cycle, not a streaming latency guarantee.
Games leave the watchlist at tipoff. Run `python -m arbwatch markets --config PATH`
to see tracked games, prices, market links, fee estimates, and alert blockers.
`status` separates feed health, `conditional_alerts_enabled`, qualified game
counts and confirmed opportunities. `arbitrage_alerts_eligible` remains false.
The example defaults to strict policy and an unknown fee profile; both conditional
settings must be explicitly selected before live opportunities can notify.

The latest report is `data/live.json`; bounded latest raw responses and metadata
are in `data/live-raw.json`. Neither file is committed. See
[live tracking details](docs/live-tracking.md) for scope and verification.

## All sports via The Odds API (opt-in)

`source = "oddsapi"` scans every sport through [The Odds API](https://the-odds-api.com)
and finds arbs across any number of venues: 2-way and 3-way moneylines, spreads and
totals. Bet legs are limited to Kalshi, Polymarket US, Novig and ProphetX. FanDuel and
DraftKings odds are fetched as **signals only** and are never a bet leg. Still paper only:
nothing is ever bet. It needs a key from the-odds-api.com (the free plan works).

```toml
source = "oddsapi"
poll_seconds = 5

[oddsapi]
api_key = "YOUR_KEY" # Stays in config.toml, which is never committed.
```

Then `python -m arbwatch odds-sports` (free, checks the key) and
`python -m arbwatch run --once`. `markets` shows the latest scan, closest-to-arb first.
Alerts stay off until `alerts = true`. See [The Odds API feed](docs/oddsapi.md) for the
credit budget, fee estimates and what can go wrong.

**Gemini Predictions (free extra venue).** Add `"gemini"` to `bet_venues` and every scan also
reads Gemini's public prices (NBA, college basketball, NHL, MLB) and adds them to the
matching games: game winners, plus full-game spreads and totals on the same lines the other
books post (half-point lines only, since Gemini has no push). That needs no key and costs no Odds API credits, because Gemini is never
requested from The Odds API. Fees use Gemini's taker formula (0.07 x price x (1 - price)).
Gemini arbs show on the board and go into paper trading (add `"gemini"` to `[paper] venues`),
and send phone alerts only for NBA and NHL game winners before tip-off/puck drop. Those use
Gemini's Win/Lose rules (final score incl. overtime; postponed games stay open; cancelled ->
last fair price), which match Kalshi and Polymarket closely enough. arbwatch checks each game's
terms file and wording, so if Gemini changes them, alerts stop until they're re-read. Spreads,
totals, college and MLB stay paper-only. REST prices carry no size, so check the depth before betting. Football and three-way games stay out until their tie rules are checked.
Each scan downloads a few MB from Gemini, since every game comes with its props attached.

**Free refresh and free mode (0 credits).** While `run` goes, every 20 seconds arbwatch
puts fresh ProphetX direct prices and the direct feed's Kalshi, Polymarket US and Novig
moneylines on the last scan's games and looks for arbs again. With no scan in the last
3 hours (scans off, or outside `scan_windows`), it starts from ProphetX's own NBA and NHL
game list instead, so ProphetX vs Kalshi/Polymarket US/Novig arbs keep coming in for free.
Needs `prophetx_direct = true` and `source = "all"`. FanDuel/DraftKings reference prices
and props still need Odds API scans.

**Results report.** `python -m arbwatch report` (or the board's Results page) breaks your
paper trades down by app, pair, league, market, pre-game vs in-play, hour and day. Arbs
returning over 8% are counted apart as "suspect" (almost always a stale price).

**ProphetX direct prices (your own key, read only).** The Odds API's ProphetX prices can lag.
Make a token in ProphetX (menu > API Integration > Create token; no approval needed), then set
`prophetx_direct = true` with `prophetx_access_key` and `prophetx_secret_key` under `[oddsapi]`
(or the `PROPHETX_ACCESS_KEY` / `PROPHETX_SECRET_KEY` environment variables). Each scan then
reads ProphetX's own full-game moneylines, spreads and totals for NBA, NHL and college
basketball and puts them in place of the Odds API's ProphetX prices on the matching games. No
extra credits. arbwatch can only call ProphetX's login and read-only market endpoints with that
key; it can't place, change or cancel an order. NFL stays on the Odds API's prices (ProphetX
settles ties at a price now, not yet reviewed), and only half-point spreads and totals are used.
Keep the keys in `config.toml` on your own computer; never commit or share them.

**Scan only during set hours.** With `auto_scan = true`, add `scan_windows = ["17:15-20:45"]`
under `[oddsapi]` and `run` only spends credits inside those hours (24-hour clock, your
computer's time zone; several windows are fine). Scans inside a window are spaced by
`min_minutes_between_calls` and still stop at `max_credits_per_day`. Scan now ignores the windows.

## Both feeds at once: `source = "all"`

`source = "all"` runs the two feeds in one tracker and sends phone alerts from both:

- **Direct books** (every few seconds): Kalshi, Polymarket US and, with `novig = true`,
  Novig NBA moneylines. These alert only with `alert_policy = "conditional"` and
  `fee_profile = "standard_direct"`; Novig pairs also need `novig_alerts = true`.
- **The Odds API** (spaced by your credit budget): every configured sport across Kalshi,
  Polymarket US, Novig and ProphetX, with FanDuel/DraftKings as signals only. These alert
  with `[oddsapi] alerts = true`.

Game lines: `markets = ["h2h", "spreads", "totals"]`. Player props, game props, quarter/half
lines and alternate lines: `extra_markets = "all"` (or a list of market keys). Those are fetched
per game, and only markets at least two bet venues offer are paid for. Outcome sets that aren't
complete (Over/Under, Yes/No, both teams, or both teams + Draw), like first-scorer lists, never
count as arbs.

**+EV bets.** The board's **+EV bets** list shows exchange prices that beat the no-vig fair
price from FanDuel/DraftKings by `ev_min` (default 2%) after fees. It uses data the scan already
pulls, so it costs no extra credits. +EV wins on average but any single bet can lose; it is not an
arb. Phone alerts for it are off unless `ev_alerts = true`.
`ev_reference` picks who sets the fair price. Add a low-vig exchange such as `"novig"` or
`"prophetx"` to use it as a sharp line; each venue is then priced only against the others.
`devig` sets how the vig is taken out of the reference prices: `multiplicative` (default),
`additive`, `power` (shades long shots a bit more), or `worst`, which uses the lowest fair
chance of all three so a bet only shows when every method agrees it's +EV.
`[oddsapi] fair_weights = { pinnacle = 3, novig = 2 }` tilts the fair price toward books you
trust more (0 to 10 each; a book not listed counts 1, and 0 leaves it out).

**Book optimizer.** Pick the app you bet at and every price it has, game lines and props, is
ranked by EV against the fair price, with the chance to hit, the fair odds and the same bet at
your other apps in columns. Turn off "+EV only" to see every line.

**Parlay builder.** Builds 2 to 6 leg parlays from +EV legs at one app, one leg per game, under
a max-odds cap you set. Parlay EV assumes the app pays every leg's odds multiplied together;
Kalshi combos and some exchanges price parlays their own way, so check the payout in the app.

**Price history and line alerts.** Each scan saves every price (kept 7 days in
`data/lines.db`, no extra credits), and every market's detail panel draws a chart of how each
app and the fair price moved. Under the chart, "Ping me when ... hits ..." sets a line alert:
one phone ping the first scan a side pays your price or better at a bet app. Manage them under
**Line alerts**. `[notifications] quiet_hours = "23:00-08:00"` mutes phone alerts in that
window (arb and +EV pings are skipped since they go stale; line alerts wait and ping after). "Hide this game" removes a game from every list on this device.

**More calculators.** Parlay (with optional EV), hedge an open bet (lock in or just cover your
stake), round robin and Poisson (goals, shots, runs) join no-vig, EV + Kelly, arb/hedge and the
odds converter.

**Momentum.** Each scan saves the FanDuel/DraftKings fair price and your apps' odds. On the next
scan (within `momentum_window_minutes`), a market where the sharp books moved `momentum_min`
(3 points) or more toward a side while one of your apps still shows its old price, and that old
price is now +EV, shows up under **Momentum**. Free: it reuses the scan's data. Alerts need
`momentum_alerts = true`.

**+EV panel.** A player-props view: the best +EV props on the board, then a player card with
every stat and line, the fair Over %, the best Over/Under on your apps and every book's prices.
Filter by sport, Overs/Unders, long shots and "my books" (saved in the browser).

**Middles.** Over at a lower line plus Under at a higher line (totals, spreads, player props and
their alternates) on any of your apps. Usually one bet wins and you pay a little; if the result
lands between the lines both win. `middle_max_loss` (5%) sets how costly a miss can be;
`middle_alerts = true` sends them to your phone.

**Fantasy props + Optimizer (pick'em).** PrizePicks, Underdog, DK Pick6 and ParlayPlay props come
from The Odds API (`dfs_venues`; they only join prop calls, so they don't cost extra; Dabble is
paid-only, Betr has no feed). Each
pick's hit chance is the no-vig FanDuel/DraftKings price on the same line; it is +EV when that beats
the slip's break-even. The optimizer builds the best slip for every Power/Flex size. Payouts start
from PrizePicks' standard table and can be edited per app on the page.

**Slip generator (pick'em).** Like DGFantasy's AI Slip Generator: it builds the top slips for one
app (or the best of every slip type) from the highest hit-chance picks and ranks them by profit
margin, the average return per $1 entry. Limits: one pick per player, picks per game (1, 2 or
any) and how many slips one pick can appear in. Each slip gets a correlation flag (Independent,
Stacked, Hedged or Mixed) from its same-game pairs; the EV itself treats picks as independent.
Save a slip you played to the tracker, mark the result after the games, and it adds up units,
profit, ROI and expected profit. Saved slips stay in your browser (localStorage `aw-slips`).

**Fantasy scores.** Turns each player's sportsbook props into an expected fantasy score with
PrizePicks scoring (NBA and NFL) and compares it with the pick'em apps' Fantasy Score lines. With
`extra_markets = "all"`, Fantasy Score lines (`player_fantasy_points`) are fetched when a pick'em
app posts them: about 1 extra credit per game. Missing props make the estimate run low; the page
says which ones are missing.

**Odds screen, prop discrepancies, steam chaser.** The odds screen puts every app's price side
by side. Prop discrepancies lists props where apps post different main lines. Steam chaser is the
Momentum list under a new name.

**Whale watch.** Big recent trades on Kalshi sports markets from Kalshi's public trade tape (no key,
no Odds API credits). Press Refresh; the dashboard fetches the latest 1,000 trades.

**FD/DK Predicts check.** FanDuel Predicts and DraftKings Predictions have no public price feed (and
are not on The Odds API), so they can't be scanned. Find the market, type the price you see in
their app, and the page applies their fee (FanDuel 2¢, DraftKings 1–2¢ per contract) and shows the
edge and any arb against your other apps.

**Low hold, promo converter, calculators.** Low hold (formerly Near misses) lists the cheapest
two-sided markets. The promo converter turns a bonus bet on one app into cash by hedging on
another. Calculators: no-vig fair odds, EV + Kelly stake, an arb/hedge calculator for 2 to 8 sides
with optional rounding, and an odds converter.

**Rounded stakes and time found.** The *Round* menu next to Stake rounds every leg to
$1, $5 or $10 so bets look like normal bets. Payouts are then a little uneven, so the
card shows the worst-case profit, and rounding never goes over a venue's bet limit.
Arb cards also show how long ago this device first saw that arb.

**Bets & bankroll.** Log bets (or press *Log these bets* on a card), settle them, and record
deposits and withdrawals per app. The page totals your bankroll, realized profit and ROI by
type, with a progress bar toward a goal. It is self-reported and stays in your local database.

Set `[oddsapi] auto_scan = false` to stop timed Odds API scans: credits are then only
spent when you press **Scan now** on the dashboard, and that scan sends phone alerts for
its arbs too (same dedup, so an unchanged arb doesn't ping twice).

Each feed only retires its own alerts, so one feed going quiet never re-sends the other's.
`python -m arbwatch check` lists which alert paths are on. Odds API alerts include up to
three **Open <venue>** buttons when the feed gives a link on that venue's own website.
When a venue's bet limit (reported by the feed, or your own `[oddsapi.max_stake]`) is
smaller than your `max_cost` split, the whole split shrinks to fit and the alert says
which limit capped it.

## Paper trading ($4,000 fake bankroll)

While `run` is going, and on every **Scan now**, arbwatch "takes" each arb it finds with a
fake bankroll (default $4,000, split evenly across Kalshi, Polymarket US, Novig and
ProphetX). It takes each arb at its full size (your `max_cost`), never
past an app's bet limit or the cash left in that app (optional caps: `max_stake_pct`,
`min_stake`), one position per market, 15% of arbs
marked missed (the price moved), and 0.5% of each stake lost to worse fills. Arbs settle a
few hours after the game starts; the winning leg is picked at random, weighted by its odds.

Open **Paper trading** on the board for bankroll, profit, per-day pace, a bankroll chart and
every trade, or download the spreadsheet (`/api/paper.csv`, opens in Excel or Google
Sheets) with running totals. Change the rules under `[paper]` in `config.toml`; the
**Reset paper bankroll** button starts over. Data lives in `data/paper.db`. Nothing is sent
to any venue.

Paper cash is evened out across apps every `rebalance_days` (like a weekly
withdraw-and-deposit), and the page suggests the transfers. Once a day after
`daily_summary_hour`, `run` sends a short paper summary to your phone.

**Closing line value (CLV).** Bets logged from a card ("Log these bets", or the +EV and
Steam chaser buttons) remember their market. Every scan before the game starts updates
the closing price (FanDuel/DraftKings no-vig fair price, else the best price anywhere),
and **Bets & bankroll** shows how much your odds beat it. Beating the close over many bets
is the best early sign your +EV bets are real. **Bets & bankroll** also suggests transfers
when one app's balance runs low.

## Practice mode (unlimited, no credits)

`python -m arbwatch practice` starts a board at http://127.0.0.1:8766 fed by a fake Odds
API. It replays the games and markets from your last real scan (or made-up NBA games if
there is none) with prices that drift every few seconds, so arbs, +EV bets, middles,
steam and paper trades come and go. It needs no key, spends no credits, sends no phone
alerts and keeps everything in `data/practice/`, apart from your real scans, bets and paper
ledger. The board shows a PRACTICE badge. Prices are made up: never bet from it.

## Kalshi maker arbs, pick'em boosts, Pinnacle

- **Kalshi maker arbs** lists near-arbs that become arbs if you post a Kalshi limit bid
  (default 1¢ under the ask) instead of taking the ask. Kalshi charges makers
  0.0175 × P × (1−P) per contract versus 0.07 for takers, and some series charge makers
  nothing. Post the bid first and hedge only after it fills.
- **Fantasy props / Optimizer** take a payout boost % (e.g. 30 for a Pick6 30% boost:
  6x becomes 7.8x on the full hit) and recompute break-evens and slip EV.
- Compare-only books (default, sharpest first): FanDuel, DraftKings, Pinnacle, BetOnline. Upside's
  two-year CLV study ranks Novig, then Kalshi, then FanDuel and DraftKings sharpest, and gives books
  that limit winners (BetMGM, BetRivers, Hard Rock, Fanatics) almost no weight; OddsJam and most sharp
  bettors devig against Pinnacle, BetOnline and Circa. Circa and Caesars need a paid plan.
- Credits: game-line calls send bet + compare books (8, one credit group). Pick'em apps only have
  props, so they join prop calls only, and prop calls keep as many compare books as still fit in 10
  (FanDuel and DraftKings with the 4 default apps). Neither call goes past one group by default.
- To weight the fair price like Upside: `ev_reference = ["novig", "kalshi", "fanduel", "draftkings",
  "pinnacle"]` and `fair_weights = { novig = 7.5, kalshi = 1.1, fanduel = 1.1, draftkings = 1, pinnacle = 1 }`.

## Local dashboard

With `source = "oddsapi"` or `"all"` the dashboard opens on the **arb board** (direct-feed alerts are under `/classic`): arbs and near misses
from the last Odds API scan, stakes split for the total you type, odds by venue, and
your credit budget. The page reads saved scan files only and never shows the API key.

Open **http://127.0.0.1:8765** on the Mac running Arbwatch. The dashboard provides
an overview, both-venue market details, searchable opportunity/scan history,
daily reports with CSV export, sampled follow-ups, and a manual trade journal.
Quotes, simulations and manually entered trading results are labeled separately.
No exchange orders can be placed from this interface.

Start it independently of the scanner:

```bash
python -m arbwatch dashboard --config /path/to/runtime/config.toml
```

The scanner writes history even while the browser/dashboard is closed. The
dashboard can remain open to inspect history when scanning is stopped. Install
its separate login service with `scripts/service.py --component dashboard
--install` using the same runtime/config arguments as the scanner. It binds only
to `127.0.0.1:8765`; this address is not phone or remote access. See
[dashboard usage and verification](docs/dashboard.md).

## Your own odds API (live + history)

The dashboard also answers The Odds API's v4 paths, built from prices arbwatch
already reads, so it costs no credits:

```
curl "http://127.0.0.1:8765/v4/sports"
curl "http://127.0.0.1:8765/v4/sports/basketball_nba/odds?markets=h2h&oddsFormat=american"
curl "http://127.0.0.1:8765/v4/sports/basketball_nba/events"
curl "http://127.0.0.1:8765/v4/sports/basketball_nba/events/<id>/odds"
curl "http://127.0.0.1:8765/v4/historical/sports/basketball_nba/odds?date=2026-12-10T02:00:00Z"
curl "http://127.0.0.1:8765/v4/historical/sports/basketball_nba/events?date=2026-12-10T02:00:00Z"
```

Supported parameters: `markets`, `bookmakers`, `eventIds`, `oddsFormat`
(decimal or american), `dateFormat` (iso or unix), `commenceTimeFrom`,
`commenceTimeTo`, `date` (historical). `apiKey` and `regions` are ignored.
`upcoming` works as the sport.

Where the data comes from (saved in `data/oddsfeed.db`, kept 30 days):

- `run` with the direct feed on: Kalshi, Polymarket US and Novig moneylines for
  NBA/NHL/NFL, saved once a minute. Prices are the best ask as decimal odds
  (1 / price) before fees; `bet_limit` is the contracts at that ask.
- Every Odds API scan you run (Scan now or auto scan): saved as returned, props
  included. Nothing extra is fetched.

Limits: it only knows books you already scan, history starts when you start
recording, and "current" odds leave out any source older than 10 minutes.
Direct-feed games don't say which team is home, so `home_team`/`away_team` are
null (see `teams`) unless an Odds API game for the same matchup fills them in.
Like the rest of the dashboard it only answers on 127.0.0.1.

## Run on your Mac mini and PC

Use the Mac mini as **primary** (`role = "primary"`) and the PC as **observer**
(`role = "observer"`). Both scan and record locally; only the primary sends ntfy
messages. You can reverse the roles if desired.

**This is a manual primary/observer convention, not distributed leader election
or automatic failover.** Two primaries can send duplicate alerts. Neither can
place real trades in this release. The process lock protects only one local data
directory; it does not coordinate two computers. Do not share the SQLite database
through iCloud, OneDrive, Dropbox, SMB, or a network drive.

To promote the PC, stop the Mac service first, change PC role to primary, and
restart the PC service. A machine that sleeps, logs out, loses power, or loses
network access cannot provide continuous service. See [24/7 operation](docs/operations.md).

## Notifications

The macOS LaunchAgent runs independently of Codex and Terminal. Keep the Mac
awake, logged in, and online. Display sleep/screen locking is fine. It notifies
on new or materially improved candidates; unchanged prices do not notify every poll.
With conditional alerts enabled, the primary sends only opportunities that pass
price, fee, rule and recheck gates. Cached or missing evidence blocks delivery.
Notification delivery tests remain available.

In the **runtime** `config.toml`, choose one notification mode:

```toml
[notifications]
ntfy_url = "https://ntfy.sh/YOUR_LONG_RANDOM_TOPIC"
auth_mode = "anonymous"
```

This free setup needs no account/token and works across service restarts. Treat
the random topic as a secret: anyone who knows it can subscribe or publish.
A token sent to an unreserved topic does not by itself make that topic private.
For an access-controlled topic use `auth_mode = "token"` (the default), with the
authorized token in the configured `token_env` environment variable. Never put
actual tokens or topic URLs in Git. See [operations](docs/operations.md) for the
limitations of token injection into login services.

Subscribe to the same server/topic in the ntfy iPhone app and allow notifications.
Then restart the service so it reloads configuration, and send an explicit test:

```bash
python -m arbwatch notify-preview
python -m arbwatch notify-test --config /path/to/runtime/config.toml
```

`notify-preview` displays the synthetic notification without sending anything.
`notify-test` bypasses candidate deduplication, sends a labeled delivery test,
and never places orders. Optional `--yes-url` (Kalshi) and `--no-url` (Polymarket
US) let you check phone navigation. Server acceptance does not prove phone receipt.
Observer mode never publishes, including delivery tests.

Conditional messages contain the game, teams, venues, quantity, per-leg price
limits, maximum total cost with fee allowances, conditional profit, recheck time
and quote expiry. One order per leg and standard direct fees are assumed.
Cancellation and partial-fill risks remain. Demo messages use fictional prices. When available,
**Open YES market** and **Open NO market** actions link to the two venue markets;
both URLs are also included in the text. Tapping the notification uses the YES
link (or the only available link). HTTPS links may open the installed exchange
app or the browser, depending on phone/app routing. They never submit an order
or set its amount. Recheck the selected side, quantity and current quote.

NBA winner captures now generate venue links with market/side selectors using
observed official website routes. Other snapshot producers may supply a reviewed
`market_url` per book. URLs must match the corresponding supported venue; no
Polymarket International substitution. Missing links produce no buttons, and the
fictional demo never links to a real pick. Links do not verify fees or settlement
rules: standalone captures remain excluded from signals. Continuous live
tracking uses a separate conditional qualification and revalidation path.

Delivery failures are recorded, and old alerts are not retried. Quote freshness
is checked again before sending. ntfy click/actions behavior follows its
[publishing documentation](https://docs.ntfy.sh/publish/#action-buttons).

## Shadow mode (read only)

Paper trading guesses how many arbs you'd really catch. Shadow mode measures it. With
`[shadow] enabled = true`, every arb a scan finds is checked again 15, 45 and 120 seconds
later (one Odds API call for just that game, market and the two apps; ProphetX legs come
from ProphetX's own API when `prophetx_direct` is on). `python -m arbwatch shadow` prints
what share were still arbs after each wait, by app pair, and live vs pregame:

```
Shadow mode: 24 arbs rechecked, 51 credits used.
After waiting:
  15s    still an arb 15/24 (62%)
  45s    still an arb 9/24 (37%)
  120s   still an arb 5/24 (20%)
```

Rechecks share `[oddsapi] max_credits_per_day` with scans but never delay the next scan.
Gemini legs are skipped (Gemini isn't on the Odds API). Nothing is ever bet.

## Auto-arb pilot (play money)

A practice run of a real auto-placer, before any real money. With `[pilot] enabled = true`,
`run` hands every two-way arb on Kalshi, Polymarket US, Novig and ProphetX to the pilot. It:

- sizes the arb to a small play bankroll ($200 split over the 4 apps, $20 per arb by default)
  and the cash left in each app, with money held until the game settles;
- places the leg most likely to fail first (a Novig paper order, else ProphetX);
- places the second leg, and if that misses, gets out of the first leg and books the loss;
- stops by itself on a daily loss limit, an order whose state it can't confirm, a leftover
  open position, or Novig refusing the key or location check.

Novig NBA/NHL pregame moneyline legs are **real orders on Novig's paper exchange** (play
money, `api.paper.novig.com`; the host is fixed in code). Every other leg is simulated with
the same fill odds as paper trading. Nothing is sent to Kalshi, Polymarket US or ProphetX.

One-time Novig paper setup: log in at paper.novig.com, open Profile > Settings > Novig API,
create a key (it downloads a .pem), put its id and file in `[keys]` as `novig_paper_key_id`
and `novig_paper_private_key_file`, then run `python -m arbwatch pilot setup-novig`. That opens
a paper subaccount with its own trading key (saved in `data/keys/`) and moves a quarter of the
pilot bankroll into it. Novig also needs a location check from its phone app in the last 3 days.

**Speed.** `[pilot] order_mode = "together"` sends both legs at the same moment instead of
waiting for the risky leg to fill first. Leg 2's price gets no time to move, but a miss on
either leg now means an unwind (with `risky_first`, a miss on leg 1 costs nothing). Every order
is timed: `pilot` shows the median price age when the bot acted, time per order and per arb,
and once both modes have been tried, how each one did.

**Self-tuning.** The fill and slippage odds for simulated legs start as estimates. With
`[pilot] self_tune = true` (the default) they follow what shadow mode measured on real arbs:
`run` re-tunes on start and every hour. Guardrails: nothing changes under 10 rechecks, each
number is blended with the old estimate (30 rechecks move it halfway), results are clamped,
and only the shortest recheck delay counts. `python -m arbwatch tune` shows old vs new and
suggests `[paper]` miss rates.

```
python -m arbwatch tune             # re-tune from shadow mode and show old vs new
python -m arbwatch pilot            # results, cash per app, kill switch state
python -m arbwatch pilot stop       # kill switch on
python -m arbwatch pilot resume     # kill switch off
python -m arbwatch pilot csv        # data/pilot.csv
python -m arbwatch pilot reset      # start the play bankroll over
```

## Live price streams (read only)

Opt-in WebSocket streams cut the time from a price change to an arb on the board:

- `[live] kalshi_stream = true`: Kalshi order books stay live (snapshot, then every change)
  instead of being asked for every few seconds. Signed with your Kalshi key from `[keys]`.
- `[live] polymarket_stream = true`: same for Polymarket US (it sends the whole top of book on
  every change). Signed with your Polymarket US key from `[keys]`.
- `[oddsapi] prophetx_stream = true` (needs `prophetx_direct`): ProphetX pushes each game's
  moneyline changes as they happen. A REST snapshot still comes every 30 s; while the stream
  is live, the free refresh runs every 5 s instead of every 20 s.

Both fail closed: a gap in Kalshi's message numbers, an error, or 12-15 s of silence drops
the stream's books and `run` falls back to REST until it reconnects. A ProphetX game only
uses pushed prices if its channel was confirmed before the REST snapshot it builds on, and a
pushed change to a spread or total drops that one market until the next snapshot.

- **Novig** (`[live] novig_stream = true`, needs `novig = true`): the `book` channel for each
  matched game, kept in order by `seq`. A skipped message, or Novig voiding the book (going live,
  closing, grading), drops that game until a fresh snapshot arrives; REST covers it meanwhile.
  It needs a subaccount key, because the management key can't open the stream.
  `python -m arbwatch keys --novig-stream-key` makes one for you: it opens one empty subaccount
  called "arbwatch-stream" with your management key and saves a `trading::read` key in
  `data/keys/novig-stream.pem`. That key can read prices but can't place orders, and no money moves.
- **Gemini** (`[oddsapi] gemini_stream = true`, needs "gemini" in `bet_venues`): best bid and ask
  for each game-winner contract. Needs an account key (starts `account-`, not `master-`) made with
  "Uses a time based nonce"; Auditor role is enough. With live prices on both of a game's
  contracts, Gemini can join in-play arbs on the board and in paper trading (its REST prices lag
  live games, so without the stream it stays pregame). Gemini alerts still stay pregame only.
  The free refresh re-reads Gemini's game list every 5 minutes; prices come from the stream.

`python -m arbwatch streams` tries them for 20 seconds and says whether they're live.

Running all day on a free server in San Jose: see [docs/server.md](docs/server.md).

## Venue API keys (read only)

`python -m arbwatch keys` checks each venue key you put in the `[keys]` table of
`config.toml` (ProphetX keys stay in `[oddsapi]`). It signs one read-only request per
venue and prints whether the key works and the cash in that account:

```
Kalshi         OK, $412.30 cash
Polymarket US  not set up
Novig          OK, key works (balance needs a management key)
Gemini         FAILED: /v1/balances: HTTP 401 (key id, key file or Mac clock is off)
ProphetX       OK, $250.00 cash
```

- Signing is built in (Ed25519, RSA-PSS, HMAC-SHA384) with no extra packages.
- Novig needs you to supply a public key: `python -m arbwatch keys --new-novig` makes an
  Ed25519 keypair, saves the private half to `data/keys/novig-ed25519.pem` (owner-only
  permissions) and prints the public half to paste into Novig.
- The clients can only reach balance, echo and login routes. They cannot place, change
  or cancel an order, or move money. Order placement is a later, separate step.

## Developing exchange integrations

Target venues: Kalshi, Polymarket US, ProphetX, Novig, FanDuel Predicts, and
DraftKings Predictions. Kalshi and Polymarket US have public live polling and
read-only REST capture adapters. Novig has an opt-in public price feed
(`[live] novig = true`) whose quotes and comparisons appear in the report and
dashboard. With `novig_alerts = true` as well, Novig pairs can send the same
CONDITIONAL alerts as Kalshi/Polymarket, behind the same checks plus Novig's own. The others remain planned. See
[integration plan](docs/integrations.md), [architecture](docs/architecture.md),
and [roadmap](docs/roadmap.md).

The `snapshot` source is a development seam for replay/adapter work. It consumes
an atomically replaced `data/books.json` using the schema in
[`examples/books.json`](examples/books.json). Original timestamps are preserved;
the checked-in example is intentionally stale. All monetary values are decimal
strings. Fees in this schema are synthetic per-contract assumptions, **not a
production fee engine**. Do not label replay output actionable.

## Public market-data capture

No exchange credentials are needed. Supply an exact public market ID:

```bash
.venv/bin/python -m arbwatch capture --venue kalshi --market YOUR_TICKER --output data/kalshi.json
.venv/bin/python -m arbwatch capture --venue polymarket_us --market YOUR_SLUG --output data/polymarket-us.json
```

Each command makes two public GET requests and atomically writes raw responses,
request/receipt times, and normalized whole-unit asks. Captures preserve exchange
timestamps when available. Kalshi REST lacks an observation timestamp, so its
capture is explicitly unhealthy for scanner purposes. All captured books have
unknown fees and unverified settlement rules; they cannot generate alerts.
Polymarket US NO prices represent collateral for a synthetic short position.
See [capture design and limitations](docs/integrations.md#public-rest-capture).

## Local verification

The local continuation built and installed a wheel on Apple Silicon macOS with
Python 3.14.8, exercised launchd crash recovery and uninstall, and captured NBA
books from both public APIs. See [verification evidence](docs/local-verification.md)
for exact scope and remaining checks. For unattended macOS use, install the wheel
under Application Support as documented in [operations](docs/operations.md);
launchd may be blocked from a development checkout in Documents.

## Tests

```bash
python -m unittest discover -s tests -v
```

Run with the venv Python shown above. CI tests are configured for all three
operating systems; actual hosted CI results, not this README, establish which
platform checks passed. Native service registration and phone push delivery need
on-device verification.

## Real-money execution boundary

`mode = "live"` is rejected. There are no exchange trading credentials or order
submission methods in this release. Before live execution, implement and test
venue-specific fee/settlement logic, eligibility checks, durable order tracking,
partial-fill recovery, and cross-machine coordination. A limit order controls
its price; it does not guarantee the other exchange fills. See the roadmap.
