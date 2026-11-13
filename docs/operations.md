# Continuous operation

## Native startup helpers

Keep the repository and `.venv` at a stable local path. Validate the foreground
run before installing a background job. Run the helper with that same venv.

### macOS

```bash
.venv/bin/python scripts/service.py
.venv/bin/python scripts/service.py --install
.venv/bin/python -m arbwatch status
```

Without `--install`, the helper only generates a plist under `data/`. Installing
writes `~/Library/LaunchAgents/com.arbwatch.paper.plist`, starts it now, and starts
it again at user login. launchd restarts it if the process exits, throttled to
avoid a tight restart loop. This is a **per-user login agent**, not a root daemon:
after a reboot, log in. FileVault may require unlocking before login.

Enable macOS's setting that prevents automatic sleep when the display is off
while connected to power. Display sleep is fine; computer sleep stops scanning.
Do not enable automatic login just to run this service. A boot-time system
service is a separate deployment option, not included here.

If using ntfy, the job needs the token in its launchd environment. A terminal's
`export` is not automatically inherited by launchd. For the current login
session, set `launchctl setenv ARBWATCH_NTFY_TOKEN "$ARBWATCH_NTFY_TOKEN"` after
securely loading it in the shell, then restart the job. This is not persistent
across reboot. For unattended notification delivery across logins, add a
Keychain-backed startup wrapper as a follow-up; do not commit the token or put
it into a shared plist. Scanning itself does not need that token.

Stop/uninstall:

```bash
.venv/bin/python scripts/service.py --uninstall
```

### Windows

```powershell
.\.venv\Scripts\python.exe scripts\service.py
.\.venv\Scripts\python.exe scripts\service.py --install
.\.venv\Scripts\python.exe -m arbwatch status
```

The helper installs `ArbwatchPaper` in Task Scheduler under your current user,
starts it now, and runs it at login. It uses least privilege, ignores duplicate
launches, removes the default run-duration limit, and requests restart on
failure. The task uses your interactive login; it does **not** run while logged
out. Configure Windows to stay awake on AC power. Locking the screen is fine.

A process-level PowerShell environment variable is not guaranteed to reach Task
Scheduler. A persistent user environment variable can provide the ntfy token
after a new login, but is plaintext in your user profile. A Windows Credential
Manager-backed wrapper is a stronger future option. Never commit secrets.

Stop/uninstall:

```powershell
.\.venv\Scripts\python.exe scripts\service.py --uninstall
```

## Health and logs

- `data/status.json`: atomic heartbeat, role, mode, source state, usable book count.
- `data/arbwatch.log`: 2 MB per file with three rotated backups.
- `data/arbwatch.db`: SQLite signal state and paper observations, retained 30 days.
- `data/instance.lock`: OS lock; the file can remain after exit without blocking.

Healthy demo mode proves the local loop works, not that exchanges are connected.
Snapshot mode becomes degraded if fewer than two fresh, verified, usable books
remain. The status command detects a dead process via heartbeat age. No separate
external watchdog exists yet; a dead daemon cannot send its own outage alert.

Stop the service before upgrading with `git pull` and reinstalling the package.
Restart and inspect health. Do not run a foreground instance against the same
data directory while the service owns it. Moving the repo/venv requires service
reinstallation. Back up configuration separately; database files are local and
are never pushed to GitHub.

## Dual-machine constraints

No automatic failover is implemented. For a future trading release, a heartbeat
alone is insufficient: network partitions can make two machines both believe
they are primary. Use one authoritative execution service, or a strongly
consistent lease with fencing enforced at the execution boundary. Never rely on
two local SQLite files to prevent duplicate exchange orders.
