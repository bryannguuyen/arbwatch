# All-sports odds screen (The Odds API)

`python -m arbwatch screen` is an OddsJam-style arbitrage screener for the
exchanges a California resident can use: Kalshi, Polymarket US, Novig and
ProphetX. It covers every in-season sport The Odds API lists, plus moneyline,
spread and total markets.

It is separate from the strict NBA `run` daemon. It keeps its own lock, log
(`data/screen.log`), database (`data/screen.db`) and status file
(`data/screen.json`), so both can run at the same time.

## What it does each sweep

1. Lists in-season sports and their games in the next `horizon_hours`. Both
   calls are free and don't use quota.
2. Buys odds only for sports that have games, at a cost of one credit per
   market per sport (up to 10 venues count as one region).
3. Groups the same game, market and line across venues. That means the same
   moneyline, the same spread with opposite points, or the same total. It then
   picks the best price for each outcome after fees.
4. If the fee-adjusted implied probabilities add up to less than 1, it splits
   `stake` across the legs, rounds each leg to `round_to`, and keeps the hit
   when it's still profitable after a $0.01-per-leg rounding allowance.
5. New or improved hits are logged and, if `alerts = true`, sent to ntfy with
   up to three tap-to-open buttons when the feed gives official venue links.

## What it does not do

- It doesn't place bets. Every alert says so.
- It doesn't see depth. Prices are snapshots that are 10 to 60 seconds old,
  and the size may be tiny. Always check every leg in the apps first.
- It doesn't check settlement rules. Two venues can settle the same game
  differently (overtime, postponement, push rules). The alert notes this.
- Venues without a fee coefficient in `[screen.fees]` are never used as legs.
  Novig and ProphetX are blank by default until you confirm their fees.
- It doesn't cover FanDuel Predicts or DraftKings Predictions, because The Odds
  API doesn't list them.

## Credits

| Plan | Credits/month | Full sweep (about 10 sports x 3 markets = 30) |
|---|---|---|
| Free | 500 | about 16 sweeps a month |
| $30 | 20,000 | about 22 a day |
| $59 | 100,000 | about 1 every 13 minutes |
| $119 | 5,000,000 | as often as every minute |

To make credits last longer, narrow `sports`, drop `spreads`/`totals`, or
raise `poll_seconds`. A sweep stops early instead of spending below
`reserve_credits`. `data/screen.json` shows `credits_remaining`.

## Setup on a Mac

```bash
cd ~/arbwatch
export ARBWATCH_ODDS_API_KEY="paste-your-key-here"   # this terminal only
.venv/bin/python -m arbwatch screen --once
```

To keep the key across terminals, add the `export` line to `~/.zshrc`. Don't
put the key in `config.toml` or commit it anywhere.

`--once` runs one sweep and prints the status, any arbs, and the five closest
misses (useful when there are no arbs). To leave it running, use
`.venv/bin/python -m arbwatch screen`. To get phone alerts, set `alerts = true`
under `[screen]` in `config.toml`. It uses your existing `[notifications]` ntfy
topic.
