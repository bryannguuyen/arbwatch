# Components (replica-design)

Tokens: `tokens.json` (mirrors `board.css :root`). Contrast: 14 pairs, 0 AA failures after
raising `--dim` to #74849a and giving form fields their own `--input` border (#56687d, 3.1:1).

- **Nav item**: default, hover, on (accent tint + count in accent). Real `<button>`.
- **Chip / book chip**: off, on (accent border). Used for app pickers and filters.
- **Venue chip**: 2-3 letter badge per venue, colour per venue role.
- **Card (arb / +EV / momentum)**: ROI block, event block, legs; selected, hover, focus.
- **Table (otable)**: header caps 11px, rows hover, numbers tabular; scrolls sideways on phones.
- **EV pill**: positive (green tint) / negative (red tint).
- **Detail panel**: header, legs, outcomes, odds-by-venue grid, price chart, alert form.
- **Price chart**: SVG lines per venue (fixed colour per venue), dashed white fair line, legend.
- **Empty state**: title + one-line reason + optional jump button. Every view has one.
- **Toast**: good / warn.
