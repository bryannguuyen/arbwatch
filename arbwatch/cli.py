import argparse
from decimal import Decimal
from contextlib import contextmanager
import json
import logging
from pathlib import Path
from logging.handlers import RotatingFileHandler
import signal
import sqlite3
import threading
import time

from . import oddsfeed, sources
from .config import load
from .engine import Limits, scan, usable_book
from .notify import send
from .oddsapi import OddsApiError
from .runtime import instance_lock, write_status
from .store import Store
from .linewatch import is_quiet, notify_hits


@contextmanager
def daemon_context(cfg):
    """Acquire ownership before opening logs; restore caller state on every exit."""
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    with instance_lock(cfg.data_dir / "instance.lock"):
        handler = RotatingFileHandler(cfg.data_dir / "arbwatch.log", maxBytes=2_000_000,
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
        live = odds = None
        from .paper import Paper
        try:
            paper = Paper(cfg.data_dir / 'paper.db', cfg.paper)
        except (OSError, sqlite3.Error, ValueError) as exc:
            paper = None
            logger.warning('Paper trading off (%s)', type(exc).__name__)

        def paper_take(items):
            if paper is None or not items:
                return
            try:
                for r in paper.record(items):
                    logger.info('PAPER_TRADE %s', json.dumps(r))
            except (OSError, sqlite3.Error, ValueError, ArithmeticError) as exc:
                logger.warning('Paper trade failed (%s)', type(exc).__name__)
        def paper_digest():
            if paper is None or cfg.role != 'primary' or not cfg.ntfy_url:
                return
            try:
                text = paper.daily_digest()
                if text:
                    from .notify import publish
                    publish(cfg.ntfy_url, cfg.ntfy_token_env, text,
                            {'Title': 'Arbwatch paper trading: daily summary', 'Priority': 'low'},
                            auth_mode=cfg.ntfy_auth_mode)
                    logger.info('PAPER_DIGEST sent')
            except (OSError, sqlite3.Error, ValueError, ArithmeticError, RuntimeError) as exc:
                logger.warning('Paper daily summary failed (%s)', type(exc).__name__)

        def closing_take(groups):
            try:
                n = notify_hits(cfg, groups or [])
                if n:
                    logger.info('LINE_WATCH sent %d alert(s)', n)
            except (OSError, ValueError, ArithmeticError, TypeError, KeyError) as exc:
                logger.warning('Line watch check failed (%s)', type(exc).__name__)
            from .bets import track_closing
            try:
                n = track_closing(cfg.data_dir / "arbwatch.db", groups)
                if n:
                    logger.info('CLOSING_LINE updated %d logged bet(s)', n)
            except (OSError, sqlite3.Error, ValueError, ArithmeticError, TypeError, KeyError) as exc:
                logger.warning('Closing-line update failed (%s)', type(exc).__name__)
        if cfg.source in ('oddsapi', 'all'):
            from .oddsapi import OddsTracker
            odds = OddsTracker(cfg.oddsapi, cfg.limits, cfg.data_dir)
        shadow = None
        if odds is not None and cfg.shadow.enabled:
            from .shadow import Shadow
            shadow = Shadow(cfg.data_dir / 'shadow.db', odds, cfg.shadow)
            logger.info('Shadow mode on: rechecking arbs after %s s (read only)', cfg.shadow.delays)

        refresher = None
        if odds is not None and (cfg.oddsapi.prophetx_direct or cfg.source == 'all'):
            from .freerefresh import FreeRefresh
            refresher = FreeRefresh(odds)

        def free_step():
            """Between scans: fresh ProphetX + direct-feed prices on the last scan's games."""
            if refresher is None or odds.fresh:
                return
            try:
                alerts, found = refresher.run(live.report if live is not None else None)
            except (OSError, ValueError, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
                logger.warning('Free refresh failed (%s)', type(exc).__name__)
                return
            if found:
                logger.info('Free refresh: %d arb(s) on fresh ProphetX/direct prices', len(found))
                paper_take(found)
                shadow_step(found)
                pilot_step(found)
            if alerts:
                deliver(store.record(alerts, time.time(), cfg.cooldown_seconds, cfg.improvement,
                                     deactivate_missing=False))

        def shadow_step(new_arbs=()):
            if shadow is None:
                return
            try:
                shadow.add(new_arbs)
                shadow.run_due()
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, ArithmeticError) as exc:
                logger.warning('Shadow recheck failed (%s)', type(exc).__name__)
        pilot_run = make_pilot(cfg, logger) if odds is not None and cfg.pilot.enabled else None

        def pilot_step(new_arbs=()):
            if pilot_run is None or not new_arbs:
                return
            try:
                for r in pilot_run.take(new_arbs):
                    logger.info('PILOT %s %s (%s)', r['status'], r['title'], r['reason'] or r['profit'])
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, ArithmeticError) as exc:
                logger.warning('Pilot step failed (%s)', type(exc).__name__)
            pilot_alert(cfg, pilot_run, logger)
        if cfg.source in ('live', 'all'):
            from .live import LiveTracker
            live = LiveTracker(cfg.live, cfg.limits, cfg.data_dir, stop)

        def deliver(emitted):
            for row_id, payload in emitted:
                logger.info('%s %s', payload['kind'], json.dumps(payload))
                if cfg.role == 'primary' and cfg.ntfy_url:
                    if is_quiet(cfg.quiet_hours):
                        store.delivery(row_id, 'quiet_hours')
                        continue
                    delivery_at = time.time()
                    observed = payload.get('leg_observed_at') or [
                        payload[key] for key in ('yes_observed_at', 'no_observed_at')]
                    max_age = payload.get('max_age_seconds', cfg.limits.max_age_seconds)
                    if (not all(-5 <= delivery_at - at <= max_age for at in observed)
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
                paper_digest()
                odds_status = None
                if odds is not None and live is not None:
                    # source = "all": the Odds API scan (every venue, budget-spaced) runs
                    # first; its failure never stops the direct Kalshi/Polymarket/Novig feed.
                    try:
                        odds_status = odds_cycle(cfg, odds, store, deliver, logger)
                        if odds.fresh:
                            paper_take(getattr(odds, 'paper_candidates', []))
                            closing_take(odds.report.get('groups'))
                        shadow_step(getattr(odds, 'paper_candidates', []) if odds.fresh else ())
                        pilot_step(getattr(odds, 'paper_candidates', []) if odds.fresh else ())
                        free_step()
                    except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                        logger.warning('Odds API step failed (%s)', type(exc).__name__)
                        odds_status = {'state': 'degraded', 'error': type(exc).__name__}
                try:
                    if odds is not None and live is None:
                        status = odds_cycle(cfg, odds, store, deliver, logger)
                        if odds.fresh:
                            paper_take(getattr(odds, 'paper_candidates', []))
                            closing_take(odds.report.get('groups'))
                        shadow_step(getattr(odds, 'paper_candidates', []) if odds.fresh else ())
                        pilot_step(getattr(odds, 'paper_candidates', []) if odds.fresh else ())
                        free_step()
                        status["notifications_enabled"] = bool(cfg.role == "primary" and cfg.ntfy_url)
                        write_status(cfg.data_dir / "status.json", status)
                        if once:
                            print(json.dumps(status, indent=2))
                            return 0 if status["state"] in ('ok', 'idle', 'waiting') else 1
                        stop.wait(cfg.poll_seconds)
                        continue
                    if live is not None:
                        books = live.poll()
                    else:
                        books = sources.demo(now) if cfg.source == "demo" else sources.snapshot(cfg.snapshot_path)
                    now = time.time()
                    if live:
                        candidates = []
                        for candidate in live.confirmed_candidates():
                            candidates.append(candidate)
                            paper_take([candidate])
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
                            store.deactivate_missing(set(), scope='direct')
                        elif live.report['state'] == 'ok' and not live.report['alert_blockers']:
                            store.deactivate_missing(tracked_keys, scope='direct')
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
                        try:  # Local /v4 odds feed history; no credits.
                            oddsfeed.record_live(cfg.data_dir, live.report, now)
                        except (OSError, ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error) as exc:
                            logger.warning('Odds feed history unavailable (%s)', type(exc).__name__)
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
                if odds_status is not None:
                    status['source'] = 'all'
                    status['oddsapi'] = odds_status
                write_status(cfg.data_dir / "status.json", status)
                if once:
                    print(json.dumps(status, indent=2))
                    return 0 if status["state"] in ('ok', 'idle') else 1
                stop.wait(min(60, cfg.poll_seconds * (2 ** min(failures, 5))))
        finally:
            store.close()
            if paper is not None:
                paper.close()
            if shadow is not None:
                shadow.close()
            if pilot_run is not None:
                pilot_run.close()
            write_status(cfg.data_dir / "status.json", {**status, "state": "stopped",
                                                        "heartbeat_at": time.time()})
    return 0


def odds_cycle(cfg, odds, store, deliver, logger):
    """One Odds API step: scans only when the credit budget allows a call."""
    arbs = odds.poll()
    if odds.fresh:
        logger.info('Odds API scan: %s groups, %s arbs, credits left %s',
                    odds.report.get('markets_received'), odds.report.get('arbs_found'),
                    odds.report.get('budget', {}).get('remaining'))
        if arbs:
            deliver(store.record(arbs, time.time(), cfg.cooldown_seconds, cfg.improvement,
                                 deactivate_missing=False))
        if odds.report['state'] == 'ok':
            # A clean full scan proves which Odds API arbs are gone.
            store.deactivate_missing({a.key for a in arbs}, scope='odds')
        for sport, error in odds.report.get('errors', {}).items():
            logger.warning('Odds API %s: %s', sport, error)
    report = odds.report
    budget = report.get('budget') or {}
    state = report.get('state', 'idle')
    if report.get('waiting') and state == 'idle':
        state = 'waiting'
    return {
        'state': state, 'role': cfg.role, 'mode': 'paper', 'source': 'oddsapi',
        'heartbeat_at': time.time(), 'last_read_at': report.get('updated_at'),
        'waiting': report.get('waiting'), 'next_call_at': report.get('next_call_at'),
        'markets_received': report.get('markets_received', 0),
        'arbs_found': report.get('arbs_found', 0), 'candidates': len(arbs),
        'alerts_enabled': cfg.oddsapi.alerts, 'alert_blockers': report.get('alert_blockers', {}),
        'credits_remaining': budget.get('remaining'), 'credits_used_today': budget.get('credits_today'),
        'credits_per_scan': cfg.oddsapi.cost_per_cycle, 'live_execution': False,
    }


def make_pilot(cfg, logger):
    """Auto-arb pilot on play money; Novig legs go to Novig's paper exchange if set up."""
    from . import pilot, novig_paper
    venue = None
    if cfg.pilot.novig_paper:
        try:
            client = novig_paper.trading_client(cfg.data_dir / 'keys')
        except (OSError, ValueError, KeyError, IndexError):
            client = None
            logger.warning('Pilot: Novig paper trading key unreadable; Novig legs simulated')
        if client is not None:
            venue = pilot.NovigPaper(client)
        else:
            logger.info('Pilot: no Novig paper key yet (`pilot setup-novig`); Novig legs simulated')
    logger.info('Pilot on (play money): $%s bankroll, $%s per arb, stops at -$%s a day',
                cfg.pilot.bankroll, cfg.pilot.max_per_arb, cfg.pilot.daily_loss_stop)
    return pilot.Pilot(cfg.data_dir / 'pilot.db', cfg.pilot, venue)


def pilot_alert(cfg, p, logger):
    """One phone alert when the kill switch trips."""
    reason = p.killed()
    if not reason or p.meta('kill_alerted') == reason:
        return
    p.set_meta('kill_alerted', reason)
    logger.warning('PILOT STOPPED: %s', reason)
    if cfg.role == 'primary' and cfg.ntfy_url:
        from .notify import publish
        try:
            publish(cfg.ntfy_url, cfg.ntfy_token_env,
                    f'The play-money auto-arb pilot stopped: {reason}. '
                    'Run `python -m arbwatch pilot` to see why, `pilot resume` to restart.',
                    {'Title': 'Arbwatch pilot stopped', 'Priority': 'high'}, auth_mode=cfg.ntfy_auth_mode)
        except (OSError, ValueError, RuntimeError) as exc:
            logger.warning('Pilot stop alert failed (%s)', type(exc).__name__)


def pilot_command(cfg, config_path, action):
    """`pilot [status|stop|resume|reset|csv|setup-novig]`. Play money only."""
    from . import pilot, novig_paper
    if action == 'setup-novig':
        return setup_novig(cfg, config_path)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    p = pilot.Pilot(cfg.data_dir / 'pilot.db', cfg.pilot)
    try:
        if action == 'stop':
            p.stop()
        elif action == 'resume':
            p.resume()
            p.set_meta('kill_alerted', None)
        elif action == 'reset':
            p.reset()
        elif action == 'csv':
            out = cfg.data_dir / 'pilot.csv'
            out.write_text(pilot.to_csv(pilot.summary(p)), encoding='utf-8')
            print(f'Saved {out}')
            return 0
        print(pilot.describe(pilot.summary(p)))
        if not cfg.pilot.enabled:
            print('[pilot] enabled = false in config.toml: `run` will not take arbs.')
        return 0
    finally:
        p.close()


def setup_novig(cfg, config_path):
    import tomllib
    from . import accounts, novig_paper, signing
    with open(config_path, 'rb') as f:
        keys = accounts.keys_from(tomllib.load(f))
    key_id, key_file = keys.get('novig_paper_key_id'), keys.get('novig_paper_private_key_file')
    if not key_id or not key_file:
        print('Add novig_paper_key_id and novig_paper_private_key_file to [keys] first '
              '(a management key made on paper.novig.com > Profile > Settings > Novig API).')
        return 1
    key = signing.load_private_key(Path(key_file).expanduser().read_text(encoding='ascii'))
    mgmt = novig_paper.Client(key, key_id)
    fund = (cfg.pilot.bankroll / 4).quantize(Decimal('1'))
    try:
        out = novig_paper.setup(mgmt, cfg.data_dir / 'keys', fund)
    except novig_paper.NovigPaperError as exc:
        print(f'Novig paper setup failed: {exc}')
        return 1
    print(f"Novig PAPER subaccount ready (play money). Trading key saved in data/keys/. "
          f"Funding ${fund}: {out['transfer']}. Balance: {out['balance']}.")
    return 0


def keys_command(cfg, config_path, new_novig=False):
    """Check every venue key with one read-only call each; print cash. Never trades."""
    import tomllib
    from . import accounts, prophetx
    if new_novig:
        path, public = accounts.new_novig_key(cfg.data_dir / 'keys')
        print(f"Saved your private key to {path} (keep it secret, never share it).\n"
              "Paste this PUBLIC key into Novig when it asks for one:\n\n" + public)
        return 0
    with open(Path(config_path).expanduser(), 'rb') as f:
        keys = accounts.keys_from(tomllib.load(f))
    o = cfg.oddsapi
    session = None
    if getattr(o, 'prophetx_access_key', '') and getattr(o, 'prophetx_secret_key', ''):
        session = prophetx.session_for(o.prophetx_access_key, o.prophetx_secret_key, o.prophetx_sandbox)
    rows = accounts.check_all(keys, session)
    for row in rows:
        print(accounts.describe(row))
    total = sum(r['cash'] for r in rows if r['state'] == 'ok' and r.get('cash') is not None)
    print(f"Read only: nothing was bet or moved. Cash found: ${total:,.2f}")
    from . import balances
    if balances.save(cfg.data_dir, rows):
        print('Saved these balances for the board (move-money tips, paper start). Run `keys` again after deposits.')
    return 0 if all(r['state'] != 'failed' for r in rows) else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="Arbitrage research daemon; no real order submission")
    parser.add_argument("command", choices=["run", "check", "status", "markets", "capture", "notify-test", "notify-preview", "dashboard", "odds-sports", "practice", "keys", "shadow", "pilot"])
    parser.add_argument("action", nargs="?", default="status",
                        choices=["status", "stop", "resume", "reset", "csv", "setup-novig"],
                        help="pilot: what to do (default status)")
    parser.add_argument("--config", default="config.toml")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--port", type=int, default=8765, help="Local dashboard port")
    parser.add_argument("--venue", choices=["kalshi", "polymarket_us"])
    parser.add_argument("--market", help="Exact public market ticker or slug; never an account ID")
    parser.add_argument("--output", default="data/capture.json")
    parser.add_argument("--new-novig", action="store_true", help="keys: make an Ed25519 key for Novig")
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
        if args.command == "practice":
            from . import practice
            port = 8766 if args.port == 8765 else args.port  # Runs beside the real board.
            if args.once:
                r = practice.run(cfg, once=True)
                print(f"Practice scan: {r.get('markets_received')} markets, {r.get('arbs_found')} arbs, "
                      f"{r.get('ev_found')} +EV (fake prices)")
                return 0
            return practice.run(cfg, port)
        if args.command == "notify-test":
            if cfg.role != "primary" or not cfg.ntfy_url:
                raise ValueError("Notification test requires a primary and configured ntfy_url")
            from .notify import send_test
            send_test(cfg.ntfy_url, cfg.ntfy_token_env, auth_mode=cfg.ntfy_auth_mode,
                      yes_url=args.yes_url, no_url=args.no_url, source=cfg.source,
                      yes_venue=args.yes_venue, no_venue=args.no_venue)
            print("ntfy accepted the test. Confirm receipt and market-link routing on your phone.")
            return 0
        if args.command == "check":
            line = f"Config OK | mode=paper | role={cfg.role} | source={cfg.source}"
            if cfg.source in ('oddsapi', 'all'):
                o = cfg.oddsapi
                line += (f" | Odds API key set | {o.cost_per_cycle} credit(s) per scan, "
                         + (f"every {o.min_minutes_between_calls:g} min" if o.auto_scan else 'only on Scan now')
                         + f", max {o.max_credits_per_day}/day"
                         + (f" | props/extra markets: {'all' if o.extra_markets == ('all',) else ', '.join(o.extra_markets)}"
                            f" (up to {o.max_events_per_scan} games)" if o.extra_markets else '')
                         + f" | alerts {'ON' if o.alerts else 'off'}")
            if cfg.source in ('live', 'all'):
                lv = cfg.live
                direct = lv.alert_policy == 'conditional' and lv.fee_profile == 'standard_direct'
                line += (f" | direct Kalshi/Polymarket alerts {'ON' if direct else 'off (needs conditional + standard_direct)'}"
                         f" | Novig {'alerts ON' if direct and lv.novig_alerts else 'prices only' if lv.novig else 'off'}")
            if not cfg.ntfy_url:
                line += ' | ntfy_url empty: no phone alerts'
            print(line)
            return 0
        if args.command == "shadow":
            from . import shadow as shadow_mod
            print(shadow_mod.describe(shadow_mod.summary(cfg.data_dir / 'shadow.db')))
            return 0
        if args.command == "pilot":
            return pilot_command(cfg, args.config, args.action)
        if args.command == "keys":
            return keys_command(cfg, args.config, args.new_novig)
        if args.command == "odds-sports":
            from .oddsapi import Client, list_sports
            sports, quota = list_sports(Client(cfg.oddsapi.api_key))
            for sport in sports:
                print(f"{sport.get('key', ''):40} {sport.get('title', '')}")
            print(f"Key works. This check is free. Credits left this month: {quota.get('remaining', 'unknown')}")
            return 0
        if args.command in ('status', 'markets'):
            filename = ('oddsapi.json' if cfg.source == 'oddsapi' else 'live.json') \
                if args.command == 'markets' else 'status.json'
            status = json.loads((cfg.data_dir / filename).read_text(encoding="utf-8"))
            seen_at = status.get('updated_at' if args.command == 'markets' else 'heartbeat_at')
            age = None if seen_at is None else time.time() - seen_at
            status["heartbeat_age_seconds"] = None if age is None else round(age, 2)
            stale_after = max(90, cfg.poll_seconds * 3)
            if cfg.source == 'oddsapi' and args.command == 'markets':
                stale_after = cfg.oddsapi.min_minutes_between_calls * 60 + 300
            if age is None:
                status["state"] = "waiting"
            elif age < 0 or age > stale_after:
                status["state"] = "stale"
            print(json.dumps(status, indent=2))
            return 0 if status["state"] in ('ok', 'idle', 'waiting') else 1
        return run(cfg, args.once)
    except (OSError, ValueError, RuntimeError, ArithmeticError, KeyError, TypeError, OddsApiError) as exc:
        print(f"Cannot start: {type(exc).__name__}: {exc}")
        return 2
