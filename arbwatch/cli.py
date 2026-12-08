import argparse
from contextlib import contextmanager
import json
import logging
from pathlib import Path
from logging.handlers import RotatingFileHandler
import signal
import sqlite3
import threading
import time

from . import sources
from .config import load
from .engine import Limits, scan, usable_book
from .notify import send
from .runtime import instance_lock, write_status
from .store import Store


@contextmanager
def daemon_context(cfg, name="arbwatch"):
    """Acquire ownership before opening logs; restore caller state on every exit."""
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    with instance_lock(cfg.data_dir / ("instance.lock" if name == "arbwatch" else f"{name}.lock")):
        handler = RotatingFileHandler(cfg.data_dir / f"{name}.log", maxBytes=2_000_000,
                                      backupCount=3, encoding="utf-8")
        console = logging.StreamHandler()
        formatter = logging.Formatter("%(asctime)sZ %(levelname)s %(message)s")
        formatter.converter = time.gmtime
        logger = logging.getLogger("arbwatch")
        old_handlers, old_level, old_propagate = logger.handlers[:], logger.level, logger.propagate
        logger.handlers = [handler, console]
        logger.setLevel(logging.INFO)
        logger.propagate = False
        for output in logger.handlers:
            output.setFormatter(formatter)
        stop = threading.Event()
        previous = {}
        try:
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous[sig] = signal.signal(sig, lambda *_: stop.set())
            yield stop, logger
        finally:
            for sig, original in previous.items():
                signal.signal(sig, original)
            logger.handlers = old_handlers
            logger.setLevel(old_level)
            logger.propagate = old_propagate
            handler.close()
            console.close()


def run(cfg, once=False):
    with daemon_context(cfg) as (stop, logger):
        store = Store(cfg.data_dir / "arbwatch.db")
        from .history import History
        history = History(store.db)
        failures = 0
        history_healthy = True
        last_ok = None
        status = {}
        logger.info("Starting PAPER research daemon role=%s source=%s", cfg.role, cfg.source)
        live = None
        if cfg.source == 'live':
            from .live import LiveTracker
            live = LiveTracker(cfg.live, cfg.limits, cfg.data_dir, stop)

        def deliver(emitted):
            for row_id, payload in emitted:
                logger.info('%s %s', payload['kind'], json.dumps(payload))
                if cfg.role == 'primary' and cfg.ntfy_url:
                    delivery_at = time.time()
                    if (not all(0 <= delivery_at - payload[key] <= cfg.limits.max_age_seconds
                                for key in ('yes_observed_at', 'no_observed_at'))
                            or delivery_at > payload.get('expires_at', float('inf'))):
                        store.delivery(row_id, 'expired')
                        continue
                    try:
                        send(cfg.ntfy_url, cfg.ntfy_token_env, payload, auth_mode=cfg.ntfy_auth_mode)
                        store.delivery(row_id, 'sent')
                    except Exception as exc:
                        store.delivery(row_id, 'failed_or_unknown')
                        logger.warning('Notification failed (%s)', type(exc).__name__)
        try:
            while not stop.is_set():
                now = time.time()
                try:
                    if live is not None:
                        books = live.poll()
                    else:
                        books = sources.demo(now) if cfg.source == "demo" else sources.snapshot(cfg.snapshot_path)
                    now = time.time()
                    if live:
                        candidates = []
                        for candidate in live.confirmed_candidates():
                            candidates.append(candidate)
                            # Deliver immediately after this pair's recheck. Do
                            # not wait for unrelated opportunities to be read.
                            emitted = store.record([candidate], time.time(), cfg.cooldown_seconds,
                                                   cfg.improvement, deactivate_missing=False)
                            deliver(emitted)
                        store.deactivate_keys(live.invalidated_keys - {c.key for c in candidates})
                        # Keep dedup state through missing/stale feed evidence.
                        # A known disappearance at tipoff is safe to deactivate.
                        tracked_keys = {p.key for p in live.proposals} | {c.key for c in candidates}
                        if live.report['state'] == 'idle':
                            store.deactivate_missing(set())
                        elif live.report['state'] == 'ok' and not live.report['alert_blockers']:
                            store.deactivate_missing(tracked_keys)
                    else:
                        candidates = scan(books, cfg.limits, now)
                        emitted = store.record(candidates, now, cfg.cooldown_seconds, cfg.improvement)
                        deliver(emitted)
                    now = time.time()
                    if live:
                        try:
                            history.record(live, books, cfg.limits, now)
                            history_healthy = True
                        except (OSError, ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error) as exc:
                            history_healthy = False
                            logger.warning('History unavailable (%s)', type(exc).__name__)
                    failures = failures + 1 if live and live.report['state'] == 'degraded' else 0
                    if not live or live.report['markets_received']:
                        last_ok = now
                    usable = sum(usable_book(b, cfg.limits, now) for b in books)
                    state = "ok" if usable >= 2 else "degraded"
                    status = {"state": state, "role": cfg.role, "mode": "paper",
                              "source": cfg.source, "heartbeat_at": now,
                              "last_read_at": last_ok, "books": len(books),
                              "usable_books": usable, "candidates": len(candidates),
                              "history_recording": bool(live and history_healthy),
                              "live_execution": False}
                    if live:
                        status.update({
                            'state': live.report['state'], 'tracking': 'live_prices',
                            'transport': 'public_rest', 'scope': live.report['scope'],
                            'matched_games': live.report['matched_games'],
                            'markets_received': live.report['markets_received'],
                            'discovery_at': live.report['discovery_at'],
                            'alert_blockers': live.report['alert_blockers'],
                            'arbitrage_alerts_eligible': False,
                            'conditional_alerts_enabled': live.report['conditional_alerts_enabled'],
                            'alert_policy': cfg.live.alert_policy,
                            'fee_profile': cfg.live.fee_profile,
                            'eligible_games_at_evaluation': live.report['eligible_games_at_evaluation'],
                            'preliminary_opportunities': live.report['preliminary_opportunities'],
                            'confirmed_opportunities': len(candidates),
                            'cycle_seconds': live.report.get('cycle_seconds'),
                            'poll_delay_seconds': cfg.poll_seconds,
                            'consecutive_failures': failures,
                        })
                except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                    failures += 1
                    # Do not reset deduplication state when input is unavailable.
                    logger.warning("Source unavailable (%s); no candidates emitted", type(exc).__name__)
                    status = {"state": "degraded", "role": cfg.role, "mode": "paper",
                              "source": cfg.source, "books": 0, "usable_books": 0, "candidates": 0,
                              "heartbeat_at": now, "last_read_at": last_ok,
                              "consecutive_failures": failures, "live_execution": False}
                status["notifications_enabled"] = bool(cfg.role == "primary" and cfg.ntfy_url)
                write_status(cfg.data_dir / "status.json", status)
                if once:
                    print(json.dumps(status, indent=2))
                    return 0 if status["state"] in ('ok', 'idle') else 1
                stop.wait(min(60, cfg.poll_seconds * (2 ** min(failures, 5))))
        finally:
            store.close()
            write_status(cfg.data_dir / "status.json", {**status, "state": "stopped",
                                                        "heartbeat_at": time.time()})
    return 0


def run_screen(cfg, once=False):
    """All-sports exchange screen via The Odds API. Alerts only; never bets."""
    import os
    from .notify import publish
    from .oddsapi import Client
    from .screen import Screener, evaluate, message
    s = cfg.screen
    key = os.environ.get(s.api_key_env, '').strip()
    if not key:
        raise ValueError(f'Set the {s.api_key_env} environment variable to your Odds API key')
    if not s.bettable:
        raise ValueError('No screen venue has a fee coefficient in [screen.fees]')
    screener = Screener(s, Client(key))
    with daemon_context(cfg, 'screen') as (stop, logger):
        store = Store(cfg.data_dir / 'screen.db')
        logger.info('Starting odds screen: sports=%s venues=%s legs=%s alerts=%s',
                    ','.join(s.sports), ','.join(s.venues), ','.join(s.bettable), s.alerts)
        failures = 0
        try:
            while not stop.is_set():
                started = time.time()
                try:
                    quotes, report = screener.sweep(started)
                    now = time.time()
                    arbs, near = evaluate(quotes, s, now)
                    emitted = store.record(arbs, now, cfg.cooldown_seconds, cfg.improvement)
                    for row_id, payload in emitted:
                        logger.info('SCREEN_ARB %s', json.dumps(payload))
                        if s.alerts and cfg.role == 'primary' and cfg.ntfy_url:
                            try:
                                body, headers = message(payload, s.timezone)
                                publish(cfg.ntfy_url, cfg.ntfy_token_env, body, headers,
                                        auth_mode=cfg.ntfy_auth_mode)
                                store.delivery(row_id, 'sent')
                            except Exception as exc:
                                store.delivery(row_id, 'failed_or_unknown')
                                logger.warning('Notification failed (%s)', type(exc).__name__)
                    failures = failures + 1 if report['errors'] and not quotes else 0
                    status = {'state': 'degraded' if failures else 'ok', 'source': 'the-odds-api',
                              'heartbeat_at': now, 'arbs': len(arbs), 'new_alerts': len(emitted),
                              'alerts_enabled': bool(s.alerts and cfg.ntfy_url), **report,
                              'live_execution': False}
                    for error in report['errors']:
                        logger.warning('Odds API: %s', error)
                    if report['budget_stopped']:
                        logger.warning('Stopped early to keep %d credits in reserve', s.reserve_credits)
                except (OSError, ValueError, KeyError, TypeError, ArithmeticError, RuntimeError) as exc:
                    failures += 1
                    arbs, near = [], []
                    logger.warning('Screen sweep failed (%s: %s)', type(exc).__name__, exc)
                    status = {'state': 'degraded', 'source': 'the-odds-api', 'heartbeat_at': time.time(),
                              'error': f'{type(exc).__name__}: {exc}', 'live_execution': False}
                write_status(cfg.data_dir / 'screen.json', status)
                if once:
                    print(json.dumps(status, indent=2))
                    for label, rows in (('ARBS', arbs), ('CLOSEST MISSES', near)):
                        print(f'\n{label}: {len(rows)}')
                        for arb in rows[:10]:
                            body, _ = message(arb.payload(), s.timezone)
                            print(body if label == 'ARBS' else
                                  f'{arb.payload()["title"]} | {arb.market_label} | implied '
                                  f'{arb.implied_sum:.4f} | ' + ', '.join(
                                      f'{l.label} {l.quote.venue} {l.quote.decimal}' for l in arb.legs))
                            print('-')
                    return 0 if status['state'] == 'ok' else 1
                stop.wait(min(3600, s.poll_seconds * (2 ** min(failures, 3))))
        finally:
            store.close()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Arbitrage research daemon; no real order submission")
    parser.add_argument("command", choices=["run", "check", "status", "markets", "capture", "notify-test", "notify-preview", "dashboard", "screen"])
    parser.add_argument("--config", default="config.toml")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--port", type=int, default=8765, help="Local dashboard port")
    parser.add_argument("--venue", choices=["kalshi", "polymarket_us"])
    parser.add_argument("--market", help="Exact public market ticker or slug; never an account ID")
    parser.add_argument("--output", default="data/capture.json")
    parser.add_argument("--yes-url", help="Optional YES-leg market URL for the delivery test")
    parser.add_argument("--no-url", help="Optional NO-leg market URL for the delivery test")
    parser.add_argument("--yes-venue", default="kalshi", choices=["kalshi", "polymarket_us", "novig"])
    parser.add_argument("--no-venue", default="polymarket_us", choices=["kalshi", "polymarket_us", "novig"])
    args = parser.parse_args(argv)
    try:
        if args.command == "capture":
            if not args.venue or not args.market:
                parser.error("capture requires --venue and --market")
            from .marketdata import capture
            result = capture(args.venue, args.market, Path(args.output).expanduser().resolve())
            print(f"Captured {len(result['books'])} unverified books to {args.output}; alerts disabled")
            return 0
        if args.command == "notify-preview":
            from .notify import message
            body, headers = message(scan(sources.demo(1000), Limits(), 1000)[0].payload())
            print(headers['Title'] + '\n' + body)
            return 0
        cfg = load(args.config)
        if args.command == "dashboard":
            from .dashboard import serve
            return serve(cfg, args.port)
        if args.command == "notify-test":
            if cfg.role != "primary" or not cfg.ntfy_url:
                raise ValueError("Notification test requires a primary and configured ntfy_url")
            from .notify import send_test
            send_test(cfg.ntfy_url, cfg.ntfy_token_env, auth_mode=cfg.ntfy_auth_mode,
                      yes_url=args.yes_url, no_url=args.no_url, source=cfg.source,
                      yes_venue=args.yes_venue, no_venue=args.no_venue)
            print("ntfy accepted the test. Confirm receipt and market-link routing on your phone.")
            return 0
        if args.command == "screen":
            return run_screen(cfg, args.once)
        if args.command == "check":
            print(f"Config OK | mode=paper | role={cfg.role} | source={cfg.source}")
            return 0
        if args.command in ('status', 'markets'):
            filename = 'live.json' if args.command == 'markets' else 'status.json'
            status = json.loads((cfg.data_dir / filename).read_text(encoding="utf-8"))
            age = time.time() - status['updated_at' if args.command == 'markets' else 'heartbeat_at']
            status["heartbeat_age_seconds"] = round(age, 2)
            if age < 0 or age > max(90, cfg.poll_seconds * 3):
                status["state"] = "stale"
            print(json.dumps(status, indent=2))
            return 0 if status["state"] in ('ok', 'idle') else 1
        return run(cfg, args.once)
    except (OSError, ValueError, RuntimeError, ArithmeticError, KeyError, TypeError) as exc:
        print(f"Cannot start: {type(exc).__name__}: {exc}")
        return 2
