# Test plan

| layer | how | result 2026-12-09 |
|---|---|---|
| Money math, fair weights, line history, watches, quiet hours | `python -m unittest discover -s tests` | 260 pass |
| Screens render, no console errors, desktop + phone | `python scripts/ui_smoke.py` | pass |
| Flows F01-F05 click-through at 1440 and 390 wide (arbs, +EV filters, book optimizer, parlay, line alert add/remove incl. bad target) | `python scripts/e2e_flows.py` against practice mode (port 8766) | 0 problems |
| Contrast | `contrast.py replica/design/tokens.json` | 0 AA failures |
| Visual parity vs reference | `imgdiff.py` + `parity.py` | 80.9 overall (features 94.0, layout 28.3; Upside's reference is a marketing mockup) |
