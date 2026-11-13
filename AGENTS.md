# Development instructions

- Python 3.11+; maintain macOS, Windows and Linux portability.
- Run `python -m unittest discover -s tests -v` after logic changes.
- v0.1 is paper-only. Never silently enable real exchange order submission.
- Use Decimal for money. Normalize price, quantity and payout explicitly.
- Unknown fees, unverified rules, stale data or unknown order state fail closed.
- Do not make snapshot timestamps fresh merely because a file was reread.
- Do not treat per-process locks as cross-machine trade coordination.
- Never commit tokens, private keys, local config, logs, database files or balances.
- Keep README capability claims aligned with actual integrations.
- Production execution work requires current official API docs, simulated
  failure tests, user-defined operating limits and a reviewed recovery policy.
