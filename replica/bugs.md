# Bugs found during the replica pass (all fixed)

1. Dim text and input borders failed WCAG AA contrast -> raised `--dim` and added `--input`.
2. Sidebar cut off new nav items on short screens -> `overflow-y:auto`.
3. Two venues drew the same chart colour -> fixed colour per venue.
4. Book optimizer table too wide on phones -> hide avatars, min column width under 700px.
5. +EV view had no sort or filter (Upside has both) -> sort by EV/start/books, sport, lines vs props, min books.
6. +EV prices didn't say how old they were (review: "stale lines") -> price age in the detail panel.
