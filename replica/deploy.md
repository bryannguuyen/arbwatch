# Deploy

"Deploy" = update Bryan's Mac copy. Never deployed publicly, never needs keys
from Claude. Steps (keeps config.toml, data/ and .venv):

    cd ~ && curl -L -o aw.tar.gz https://github.com/bryannguuyen/arbwatch/archive/refs/heads/replica-gaps.tar.gz \
      && tar xzf aw.tar.gz \
      && rsync -a --exclude config.toml --exclude data --exclude .venv arbwatch-replica-gaps/ ~/arbwatch/

Then restart the two Terminal windows (`dashboard` and `run`). After PR 9 is
merged, swap `replica-gaps` for `main` in both places.

Pre-deploy checks: unit tests, `scripts/ui_smoke.py`, `scripts/e2e_flows.py`,
brand sweep (0 user-visible hits).
