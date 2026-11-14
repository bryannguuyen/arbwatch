# Continuous operation

## Native startup helpers

Keep the repository and `.venv` at a stable local path. Validate the foreground
run before installing a background job. Run the helper with that same venv.

### macOS

A checkout in Documents/Desktop/Downloads can run in a terminal yet be blocked
by macOS privacy controls when launched by launchd. Use a separately installed
wheel in Application Support for background operation. Keep development in the
checkout. From the checkout, with a supported Python 3.11+:

```bash
.venv/bin/python -m pip wheel --no-deps . --wheel-dir dist
ARBWATCH_RUNTIME="$HOME/Library/Application Support/Arbwatch"
.venv/bin/python -m venv "$ARBWATCH_RUNTIME/venv"
"$ARBWATCH_RUNTIME/venv/bin/python" -m pip install --no-deps dist/arbwatch-0.2.2-py3-none-any.whl
# Copy only on first install; preserve an existing runtime config.
test -f "$ARBWATCH_RUNTIME/config.toml" || cp config.example.toml "$ARBWATCH_RUNTIME/config.toml"
.venv/bin/python scripts/service.py --install \
  --python "$ARBWATCH_RUNTIME/venv/bin/python" \
  --working-directory "$ARBWATCH_RUNTIME" \
  --config "$ARBWATCH_RUNTIME/config.toml"
"$ARBWATCH_RUNTIME/venv/bin/python" -m arbwatch status --config "$ARBWATCH_RUNTIME/config.toml"
```

This uses a non-editable wheel: later source edits do not change the service.
The runtime has its own config, data, logs, and SQLite database. Relative snapshot
paths resolve there; configure producers accordingly. Do not copy live databases.
No OS privacy/security setting needs to be changed for this layout.

Omit `--install` to generate a plist under the checkout's `data/`. Installing
writes `~/Library/LaunchAgents/com.arbwatch.paper.plist`, starts it now, and starts
it again at user login. The installer waits for a fresh scanner heartbeat and
fails visibly if registration succeeds but the application does not start.
launchd restarts it on process exit, with a 30-second throttle. This is a per-user
login agent, not a root daemon: after a reboot, log in. FileVault may require
unlocking before login. Login/reboot behavior still needs on-device testing.

Enable macOS's setting that prevents automatic sleep when the display is off
while connected to power. Display sleep is fine; computer sleep stops scanning.
Do not enable automatic login just to run this service. A boot-time system
service is a separate deployment option, not included here.

For the free random-topic setup, set `notifications.auth_mode="anonymous"` and
`ntfy_url` in the runtime config; no environment token is needed. Subscribe in
ntfy on the phone, then restart the service. The topic is a bearer secret, not
an access-controlled private topic. Never use a generic guessable topic.

If using token authentication, the job needs the token in its launchd environment. A terminal's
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

- `data/status.json`: atomic heartbeat, role, mode, source state, usable book count,
  and `notifications_enabled` (configured to publish; not proof of phone delivery).
- `data/arbwatch.log`: 2 MB per file with three rotated backups.
- `data/arbwatch.db`: SQLite signal state and paper observations, retained 30 days.
- `data/instance.lock`: OS lock; the file can remain after exit without blocking.

Healthy demo mode proves the local loop works, not that exchanges are connected.
Snapshot mode becomes degraded if fewer than two fresh, verified, usable books
remain. The status command detects a dead process via heartbeat age. No separate
external watchdog exists yet; a dead daemon cannot send its own outage alert.

Stop the service before upgrading. Rebuild the wheel and install it into the
runtime venv with `pip install --force-reinstall --no-deps dist/arbwatch-0.2.2-py3-none-any.whl`,
then rerun the installation command above and inspect health. Do not run a foreground instance against the same
data directory while the service owns it. Moving the repo/venv requires service
reinstallation. Back up configuration separately; database files are local and
are never pushed to GitHub.

## Dual-machine constraints

No automatic failover is implemented. For a future trading release, a heartbeat
alone is insufficient: network partitions can make two machines both believe
they are primary. Use one authoritative execution service, or a strongly
consistent lease with fencing enforced at the execution boundary. Never rely on
two local SQLite files to prevent duplicate exchange orders.


## Dashboard service

The dashboard has an independent per-user service. From the checkout, install
it against the same Application Support runtime:

```bash
.venv/bin/python scripts/service.py --component dashboard --install \
  --python "$ARBWATCH_RUNTIME/venv/bin/python" \
  --working-directory "$ARBWATCH_RUNTIME" \
  --config "$ARBWATCH_RUNTIME/config.toml"
```

On macOS this installs `com.arbwatch.dashboard`; on Windows it installs
`ArbwatchDashboard`. Readiness checks the local HTTP health response rather than
the scanner heartbeat. The default scanner component remains unchanged.
`--component dashboard --uninstall` removes only the dashboard service.
Stop both services before upgrading their shared runtime, then reinstall both.
See [dashboard details](dashboard.md) for access and data behavior.
