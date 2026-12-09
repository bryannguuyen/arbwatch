# The Odds API feed

Opt-in source (`source = "oddsapi"`) built on The Odds API v4
(<https://the-odds-api.com/liveapi/guides/v4/>, checked Dec 2026). Paper only.

## What it does

1. For each named sport (not `upcoming`), checks the free `/events` list first
   and skips the paid odds call when no game is left to start.
2. Calls `GET /v4/sports/{sport}/odds/` with `bookmakers=` set to your bet venues
   plus signal venues, `oddsFormat=decimal`, `includeLinks=true` and
   `includeBetLimits=true`.
3. Groups each event's prices into outcome sets: a moneyline (2-way, or 3-way
   with a draw), one spread line (grouped by the home team's line) or one total line.
4. For each outcome, picks the best **fee-adjusted** odds among bet venues whose
   market `last_update` is within `max_quote_age_seconds`.
5. If the outcomes' implied probabilities add up to less than 100%, sizes an
   equal-payout split within `[risk] max_cost` and each leg's reported bet limit,
   then applies `[risk] min_profit` and `min_roi`. Each stake is rounded down to
   the cent, so the legs never add up to more than `max_cost`.

Results go to `data/oddsapi.json` (`python -m arbwatch markets`). With
`alerts = true`, qualifying arbs go to ntfy, with up to 3 venue buttons.

## Credits (free plan: 500 a month)

Cost per scan = sports x markets x (venue groups of 10). The defaults
(NBA, NHL, NFL, `h2h`, 6 venues) cost **up to 3 credits**; a sport with no games
left to start is skipped for free. `["upcoming"]` (next 8 games in any sport) costs
1 credit but is often mostly soccer the CA exchanges don't price. Calls are spaced by
`min_minutes_between_calls` (270), capped at `max_credits_per_day` (16) and stop
when the API reports fewer than `min_credits_left` (20). The budget is kept in
`data/oddsapi-budget.json`, so restarting the daemon cannot burst through it.
A failed call is never retried right away. `odds-sports` is free.

On a paid plan, lower `min_minutes_between_calls` and raise `max_credits_per_day`.
Exchange odds refresh about every 20s pregame on The Odds API side, so scanning
more often than once a minute gains little.

## Fees (conservative estimates)

| Venue | Model | Default |
| --- | --- | --- |
| Kalshi | coefficient x P x (1-P) per contract | 0.07 |
| Polymarket US | coefficient x P x (1-P) | 0.095 (highest standard tier) |
| Novig | coefficient x P x (1-P), takers | 0.03 pregame, 0.06 live |
| ProphetX | share of net winnings | 0.02 |

P = 1 / decimal odds. Override in `[oddsapi.fees]`. Rounding to cents per order
is not modeled; keep `min_roi` at 1% or more as a buffer.

## Fail-closed rules

- FanDuel/DraftKings (not legal to bet in California) can never be a leg.
- All legs on one venue is treated as bad data, not an arb.
- A soccer moneyline without a Draw price is skipped.
- Whole-number spreads and totals (e.g. 6, -3) are skipped: a result exactly on
  the line can push on one venue and lose on another. Half-point lines only.
- Games in progress are skipped unless `include_live = true`.
- Quotes older than `max_quote_age_seconds` are ignored.
- Links in alerts must be HTTPS on that venue's own website; others are dropped.

## Known limits

- Odds API prices are the venue's displayed odds, possibly rounded, and can be
  up to `max_quote_age_seconds` old. Always recheck each leg in the app.
- Bet limits are taken as dollars of stake where the API reports them.
- Venues can settle the "same" game differently (overtime, voids, postponements).
- The dashboard opens on the arb board for this source: arbs, near misses, all markets,
  a stake box that splits your total across the legs, odds by venue for each market,
  and credits/next scan. It reads `data/oddsapi.json`, so it shows the last scan, not
  live prices. **Scan now** runs one scan right away (skips the
  4.5-hour wait, keeps the daily cap and reserve, at most once a minute, never alerts).
  The older Kalshi × Polymarket view is at `/classic`.

## Key safety

The key is read from `ARBWATCH_ODDS_API_KEY` or `config.toml`. It is sent only in
the `x-api-key` header (never in a URL), and is not written to logs, reports,
status files or error messages. Tests check this.
