# Architecture: arbwatch (replica-architect)

arbwatch already has a stack, so the pack's default (Next.js, Supabase, Stripe) does not
apply. Kept on purpose:

| layer | choice | why |
| --- | --- | --- |
| app | Python 3.11 stdlib, `python -m arbwatch` | zero dependencies, runs on Bryan's Mac |
| web | static HTML/JS/CSS served by `dashboard.py`, strict CSP | no build step, no CDN |
| data | SQLite (`data/arbwatch.db`, `data/lines.db`, `data/paper.db`) + JSON status files | one machine, one user |
| odds | The Odds API (paid key, his) + direct Kalshi / Polymarket US / Novig public feeds | official public APIs only |
| alerts | ntfy topic | free phone push |
| auth / payments | none | local, single-user, paper-only |

## Tables added this round
- `lines(gid, side, at, odds)`, index (gid, side, at) and (at); points kept 7 days; a row is only
  written when the price changed (`linewatch.record_lines`).
- `data/watches.json`: line alerts `{id, gid, outcome, venue?, target, done}`; max 100 active.

## Routes added
| method path | does | input | output |
| --- | --- | --- | --- |
| GET /api/lines?gid= | price history for one market | gid (hex) | {sides: {venue\|outcome: [{at, odds}]}} |
| GET /api/watches | list line alerts | - | {watches, quiet_hours} |
| POST /api/watches | add a line alert (CSRF) | gid, outcome, target, venue? | {ok, watch} |
| POST /api/watches/{id}/remove | delete one (CSRF) | - | {ok} |

## Parts that bite
- Time zones: quiet hours use the Mac's local clock; history times are epoch seconds.
- Duplicates: a watch fires once (marked done before the ping); arb/+EV alerts keep the store's dedup.
- Rate limits / cost: nothing here spends Odds API credits; history and alerts reuse each scan.
- Fail closed: no fair price if any reference book can't be devigged or all weights are 0.
