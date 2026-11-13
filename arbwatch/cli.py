import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import signal
import threading
import time

from . import sources
from .config import load
from .engine import scan
from .notify import send
from .runtime import instance_lock, write_status
from .store import Store


def run(cfg, once=False):
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(cfg.data_dir / "arbwatch.log", maxBytes=2_000_000,
                                  backupCount=3, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)sZ %(levelname)s %(message)s",
                        handlers=[handler, logging.StreamHandler()], force=True)
    logging.Formatter.converter = time.gmtime
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    with instance_lock(cfg.data_dir / "instance.lock"):
        store = Store(cfg.data_dir / "arbwatch.db")
        failures = 0
        last_ok = None
        status = {}
        logging.info("Starting PAPER research daemon role=%s source=%s", cfg.role, cfg.source)
        try:
            while not stop.is_set():
                now = time.time()
                try:
                    books = sources.demo(now) if cfg.source == "demo" else sources.snapshot(cfg.snapshot_path)
                    candidates = scan(books, cfg.limits, now)
                    emitted = store.record(candidates, now, cfg.cooldown_seconds, cfg.improvement)
                    failures = 0
                    last_ok = now
                    for row_id, payload in emitted:
                        logging.info("PAPER %s", json.dumps(payload))
                        if cfg.role == "primary" and cfg.ntfy_url:
                            try:
                                send(cfg.ntfy_url, cfg.ntfy_token_env, payload)
                                store.delivery(row_id, "sent")
                            except Exception as exc:
                                # Never log URL/token-bearing exception text. Do not
                                # retry a potentially stale opportunity notification.
                                store.delivery(row_id, "failed_or_unknown")
                                logging.warning("Notification failed (%s)", type(exc).__name__)
                    usable = sum(b.healthy and b.tradable and b.rules_verified
                                 and b.fee_per_contract is not None
                                 and 0 <= now - b.observed_at <= cfg.limits.max_age_seconds
                                 for b in books)
                    state = "ok" if usable >= 2 else "degraded"
                    status = {"state": state, "role": cfg.role, "mode": "paper",
                              "source": cfg.source, "heartbeat_at": now,
                              "last_read_at": last_ok, "books": len(books),
                              "usable_books": usable, "candidates": len(candidates),
                              "live_execution": False}
                except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                    failures += 1
                    # Do not reset deduplication state when input is unavailable.
                    logging.warning("Source unavailable (%s); no candidates emitted", type(exc).__name__)
                    status = {"state": "degraded", "role": cfg.role, "mode": "paper",
                              "heartbeat_at": now, "last_read_at": last_ok,
                              "consecutive_failures": failures, "live_execution": False}
                write_status(cfg.data_dir / "status.json", status)
                if once:
                    print(json.dumps(status, indent=2))
                    return 0 if status["state"] == "ok" else 1
                stop.wait(min(60, cfg.poll_seconds * (2 ** min(failures, 5))))
        finally:
            store.close()
            write_status(cfg.data_dir / "status.json", {**status, "state": "stopped",
                                                        "heartbeat_at": time.time()})
            handler.close()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Arbitrage research daemon; no real order submission")
    parser.add_argument("command", choices=["run", "check", "status"])
    parser.add_argument("--config", default="config.toml")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    try:
        cfg = load(args.config)
        if args.command == "check":
            print(f"Config OK | mode=paper | role={cfg.role} | source={cfg.source}")
            return 0
        if args.command == "status":
            status = json.loads((cfg.data_dir / "status.json").read_text(encoding="utf-8"))
            age = time.time() - status["heartbeat_at"]
            status["heartbeat_age_seconds"] = round(age, 2)
            if age < 0 or age > max(90, cfg.poll_seconds * 3):
                status["state"] = "stale"
            print(json.dumps(status, indent=2))
            return 0 if status["state"] == "ok" else 1
        return run(cfg, args.once)
    except (OSError, ValueError, RuntimeError, ArithmeticError) as exc:
        print(f"Cannot start: {type(exc).__name__}: {exc}")
        return 2
