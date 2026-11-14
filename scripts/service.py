"""Generate (or explicitly install) a per-user native background job."""
import argparse
from pathlib import Path
import os
import plistlib
import subprocess
import sys
import json
import time
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
LABEL = "com.arbwatch.paper"


def mac_plist(python: Path, config: Path, working_directory: Path = ROOT) -> bytes:
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [str(python), "-m", "arbwatch", "run", "--config", str(config)],
        "WorkingDirectory": str(working_directory), "RunAtLoad": True, "KeepAlive": True,
        "ThrottleInterval": 30,
        # Application owns bounded rotating logs; avoid unbounded supervisor files.
        "StandardOutPath": "/dev/null", "StandardErrorPath": "/dev/null",
    })


def windows_xml(python: Path, config: Path, user: str, working_directory: Path = ROOT) -> bytes:
    ns = "http://schemas.microsoft.com/windows/2004/02/mit/task"
    ET.register_namespace("", ns)
    def child(parent, tag, text=None, **attrs):
        element = ET.SubElement(parent, "{" + ns + "}" + tag, attrs)
        element.text = text
        return element
    root = ET.Element("{" + ns + "}Task", {"version": "1.2"})
    reg = child(root, "RegistrationInfo")
    child(reg, "Description", "Arbwatch paper scanner; starts at login")
    triggers = child(root, "Triggers")
    trigger = child(triggers, "LogonTrigger")
    child(trigger, "Enabled", "true")
    child(trigger, "UserId", user)
    principals = child(root, "Principals")
    principal = child(principals, "Principal", id="Author")
    child(principal, "UserId", user)
    child(principal, "LogonType", "InteractiveToken")
    child(principal, "RunLevel", "LeastPrivilege")
    settings = child(root, "Settings")
    child(settings, "MultipleInstancesPolicy", "IgnoreNew")
    child(settings, "DisallowStartIfOnBatteries", "false")
    child(settings, "StopIfGoingOnBatteries", "false")
    child(settings, "StartWhenAvailable", "true")
    child(settings, "ExecutionTimeLimit", "PT0S")
    restart = child(settings, "RestartOnFailure")
    child(restart, "Interval", "PT1M")
    child(restart, "Count", "999")
    actions = child(root, "Actions", Context="Author")
    action = child(actions, "Exec")
    child(action, "Command", str(python))
    child(action, "Arguments", subprocess.list2cmdline(
        ["-m", "arbwatch", "run", "--config", str(config)]))
    child(action, "WorkingDirectory", str(working_directory))
    return ET.tostring(root, encoding="utf-16", xml_declaration=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", default=str(ROOT / "config.toml"))
    p.add_argument("--install", action="store_true", help="Register and start the generated job")
    p.add_argument("--uninstall", action="store_true")
    p.add_argument("--python", default=sys.executable, help="Installed runtime interpreter (venv path preserved)")
    p.add_argument("--working-directory", default=str(ROOT), help="Runtime folder; avoid protected Documents on macOS")
    args = p.parse_args()
    if args.install and args.uninstall:
        p.error("Choose install or uninstall")
    config = Path(args.config).expanduser().resolve()
    python = Path(args.python).expanduser().absolute() # Preserve venv symlinks.
    working_directory = Path(args.working_directory).expanduser().resolve()
    if sys.platform == "darwin":
        target = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
        domain = f"gui/{os.getuid()}"
        if args.uninstall:
            subprocess.run(["launchctl", "bootout", domain + "/" + LABEL], check=False)
            target.unlink(missing_ok=True)
            return
        output = mac_plist(python, config, working_directory)
    elif sys.platform == "win32":
        if args.uninstall:
            subprocess.run(["schtasks", "/End", "/TN", "ArbwatchPaper"], check=False)
            subprocess.run(["schtasks", "/Delete", "/TN", "ArbwatchPaper", "/F"], check=True)
            return
        user = subprocess.check_output(["whoami"], text=True).strip()
        target = ROOT / "data/ArbwatchPaper.xml"
        output = windows_xml(python, config, user, working_directory)
    else:
        p.error("Native installers support macOS and Windows; run the CLI directly on Linux")
    if not config.is_file():
        p.error("Copy config.example.toml to config.toml first")
    # Validate config/imports using the exact interpreter the job will run.
    subprocess.run([str(python), "-m", "arbwatch", "check", "--config", str(config)],
                   cwd=working_directory, check=True)
    if not args.install:
        target = ROOT / "data" / target.name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(output)
    print("Generated:", target)
    if args.install:
        started = time.time()
        if sys.platform == "darwin":
            subprocess.run(["launchctl", "bootout", domain + "/" + LABEL], check=False)
            subprocess.run(["launchctl", "bootstrap", domain, str(target)], check=True)
        else:
            subprocess.run(["schtasks", "/Create", "/TN", "ArbwatchPaper",
                            "/XML", str(target), "/F"], check=True)
            subprocess.run(["schtasks", "/Run", "/TN", "ArbwatchPaper"], check=True)
        # Registration alone does not prove launchd/Task Scheduler can access
        # the working directory, interpreter, or config under OS permissions.
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            result = subprocess.run([str(python), "-m", "arbwatch", "status", "--config", str(config)],
                                    cwd=working_directory, capture_output=True, text=True, timeout=5)
            try:
                status = json.loads(result.stdout)
                if (isinstance(status, dict) and status.get("heartbeat_at", 0) >= started
                        and status.get("state") in ("ok", "degraded", "idle")):
                    print(f"Installed; fresh daemon heartbeat verified ({status['state']}).")
                    return
            except (ValueError, TypeError):
                pass
            time.sleep(.25)
        raise SystemExit("Job registered but no fresh heartbeat. Check runtime paths and OS permissions; "
                         "use --uninstall to remove it. On macOS prefer an installed runtime in Application Support.")


if __name__ == "__main__":
    main()
