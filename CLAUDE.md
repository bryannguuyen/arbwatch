@AGENTS.md

# Tools to use in this repo

Plugins listed in `.claude/settings.json` load for every Claude Code session
that opens this folder (Mac or cloud). Use them like this:

- **Graphify** (connector): before editing, run `graphify_impact` / `graphify_tests_for`
  on the symbols you touch, and `query_graph` for "where is X handled". The graph
  indexes the default branch only; read the file directly for anything changed
  since its `commitSha`.
- **Playwright**: after any change under `arbwatch/web/` or `dashboard.py`, run
  `python scripts/ui_smoke.py` (desktop + phone screenshots of /board and /classic,
  fails on console errors). Look at the screenshots before saying a UI change works.
- **Impeccable**: use its design commands for board/classic UI polish. Keep the
  existing dark theme and the CSP (no inline scripts, no external fonts or CDNs).
- **Ponytail**: default to the smallest change that works. arbwatch has zero
  runtime dependencies; don't add one without asking.
- **Superpowers / Agent Skills**: TDD for money math, fee, staking and alert logic
  (write the failing test in `tests/` first), systematic debugging for bugs,
  verification before claiming done.
- **Complexity checks**: keep new functions small; split anything that grows
  past ~50 lines or deep nesting, especially in `oddsapi.py` and `dashboard.py`.
- **grill** (`/grill:roast`): before merging a large PR, especially anything that
  touches alerts, staking or venue links.
- **Perplexity** (`perplexity_search` / `perplexity_ask`): current venue rules, fee
  schedules and API docs. Needs `PERPLEXITY_API_KEY` in the environment (never in the
  repo); without it the server just doesn't start.
- **humanizer**: README, docs and ntfy alert wording should read plainly.

Not used here: OmniRoute (arbwatch makes no LLM calls), caveman (Bryan wants
thorough explanations).
