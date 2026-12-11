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
        runner = Runner(cfg, stop, logger)
        try:
            return runner.loop(once)
        finally:
            runner.close()


def streams_command(cfg, seconds=20):
    """Try every live price stream for a few seconds and say what came back. Read only."""
    import logging
    logger = logging.getLogger('arbwatch.streams')
    stop = threading.Event()
    checks = _start_direct_streams(cfg, stop, logger) + _start_odds_streams(cfg, stop, logger)
    if not checks:
        print('No stream keys found: Kalshi needs kalshi_key_id + kalshi_private_key_file in [keys]; '
              'Polymarket US needs polymarket_key_id + polymarket_secret_key in [keys]; '
              'ProphetX needs prophetx_access_key + prophetx_secret_key in [oddsapi]; '
              'Novig needs `keys --novig-stream-key`; Gemini needs an account- key in [keys].')
        return 1
    print(f'Listening for {seconds} seconds...')
    stop.wait(seconds)
    ok = True
    for name, stream, what in checks:
        st = stream.status
        alive = stream.state.alive_at if hasattr(stream, 'state') else None
        live = stream.live() if hasattr(stream, 'live') else alive is not None and time.time() - alive < 15
        ok &= live
        print(f"{name} stream: {'LIVE' if live else 'NOT live'}, {what(st)}, reconnects {st['reconnects']}"
              + (f", last error: {st['error']}" if st['error'] else ''))
    stop.set()
    return 0 if ok else 1


def _start_direct_streams(cfg, stop, logger):
    """Kalshi, Polymarket US and Novig, watching the direct feed's games."""
    from dataclasses import replace
    from .live import LiveTracker
    books = lambda st: f"{st['markets']} order book(s)"
    kalshi, poly = start_kalshi_stream(cfg, stop, logger), start_poly_stream(cfg, stop, logger)
    nv = start_novig_stream(cfg, stop, logger)
    if kalshi is None and poly is None and nv is None:
        return []
    tracker = LiveTracker(replace(cfg.live, novig=True), cfg.limits, cfg.data_dir, stop)
    tracker.streams = {v: s for v, s in (('kalshi', kalshi), ('polymarket_us', poly)) if s is not None}
    tracker.novig_stream = nv
    tracker.discover()
    print(f'Kalshi/Polymarket US/Novig: watching {len(tracker.matches)} game(s) from the direct feed'
          + (f" ({len(nv.wanted)} on Novig)" if nv is not None else ''))
    return [(n, s, books) for n, s in (('Kalshi', kalshi), ('Polymarket US', poly), ('Novig', nv)) if s is not None]


def _start_odds_streams(cfg, stop, logger):
    """ProphetX and Gemini, watching their own NBA/NHL games."""
    from . import gemini, prophetx
    from .freerefresh import FREE_SPORTS
    out, o = [], cfg.oddsapi
    if o.prophetx_access_key and o.prophetx_secret_key:
        px = start_prophetx_stream(cfg, stop, logger)
        session = prophetx.session_for(o.prophetx_access_key, o.prophetx_secret_key, o.prophetx_sandbox)
        raw = prophetx.fetch_raw(session, FREE_SPORTS)
        px.watch(e['event_id'] for e, _, _ in raw['rows'])
        print(f"ProphetX: watching {len(raw['rows'])} NBA/NHL game(s)")
        out.append(('ProphetX', px, lambda st: f"{st['games']} game channel(s), {st.get('pushes', 0)} price push(es)"))
    gm = start_gemini_stream(cfg, stop, logger)
    if gm is not None:
        pages = gemini.fetch_pages(gemini.public_fetch, FREE_SPORTS)
        gm.watch(gemini.symbols(pages))
        print(f'Gemini: watching {len(gm.wanted)} NBA/NHL game-winner contract(s)')
        out.append(('Gemini', gm, lambda st: f"{st['markets']} contract price(s)"))
    return out


def start_poly_stream(cfg, stop, logger):
    """Live Polymarket US books over WebSocket, signed with the [keys] Polymarket US key."""
    import tomllib
    from . import accounts, poly_stream
    try:
        with open(cfg.path, 'rb') as f:
            keys = accounts.keys_from(tomllib.load(f))
        if not (keys.get('polymarket_key_id') and keys.get('polymarket_secret_key')):
            logger.warning('Polymarket US stream off: add polymarket_key_id and polymarket_secret_key to [keys]')
            return None
        seed = poly_stream.seed(keys.get('polymarket_secret_key'))
    except (OSError, ValueError) as exc:
        logger.warning('Polymarket US stream off: key unreadable (%s)', type(exc).__name__)
        return None
    stream = poly_stream.PolyStream(keys.get('polymarket_key_id'), seed, stop)
    stream.start()
    logger.info('Polymarket US live order books on (WebSocket, read only)')
    return stream


def start_novig_stream(cfg, stop, logger):
    """Live Novig books, signed with the read-only key `keys --novig-stream-key` saved."""
    from . import novig_keys, novig_stream
    saved = novig_keys.load(cfg.data_dir / 'keys')
    if saved is None:
        logger.warning('Novig stream off: run `python -m arbwatch keys --novig-stream-key` first')
        return None
    stream = novig_stream.NovigStream(saved[0], saved[1], stop)
    stream.start()
    logger.info('Novig live order books on (WebSocket, read-only key)')
    return stream


def start_gemini_stream(cfg, stop, logger):
    """Live Gemini best prices, signed with the [keys] Gemini key (account- key, time based nonce)."""
    import tomllib
    from . import accounts, gemini_stream
    try:
        with open(cfg.path, 'rb') as f:
            keys = accounts.keys_from(tomllib.load(f))
    except (OSError, ValueError) as exc:
        logger.warning('Gemini stream off: keys unreadable (%s)', type(exc).__name__)
        return None
    key, secret = keys.get('gemini_api_key'), keys.get('gemini_api_secret')
    if not (key and secret):
        logger.warning('Gemini stream off: add gemini_api_key and gemini_api_secret to [keys]')
        return None
    if not str(key).startswith('account-'):
        logger.warning('Gemini stream off: needs an account- key with a time based nonce (master keys are refused)')
        return None
    stream = gemini_stream.GeminiStream(key, secret, stop)
    stream.start()
    logger.info('Gemini live prices on (WebSocket, read only)')
    return stream


def start_kalshi_stream(cfg, stop, logger):
    """Live Kalshi books over WebSocket, signed with the [keys] Kalshi key. None (REST
    only) when the key is missing or unreadable."""
    import tomllib
    from . import accounts, kalshi_stream
    try:
        with open(cfg.path, 'rb') as f:
            keys = accounts.keys_from(tomllib.load(f))
        if not (keys.get('kalshi_key_id') and keys.get('kalshi_private_key_file')):
            logger.warning('Kalshi stream off: add kalshi_key_id and kalshi_private_key_file to [keys]')
            return None
        key = accounts._read_pem(keys.get('kalshi_private_key_file'))
    except (OSError, ValueError, accounts.KeyCheckError) as exc:
        logger.warning('Kalshi stream off: %s', exc if isinstance(exc, accounts.KeyCheckError)
                       else type(exc).__name__)
        return None
    stream = kalshi_stream.KalshiStream(keys.get('kalshi_key_id'), key, stop)
    stream.start()
    logger.info('Kalshi live order books on (WebSocket, read only)')
    return stream


def start_prophetx_stream(cfg, stop, logger):
    """ProphetX price pushes over its WebSocket, with the [oddsapi] ProphetX keys."""
    from . import prophetx, prophetx_stream
    o = cfg.oddsapi
    session = prophetx.session_for(o.prophetx_access_key, o.prophetx_secret_key, o.prophetx_sandbox)
    stream = prophetx_stream.ProphetXStream(session, stop)
    stream.start()
    logger.info('ProphetX live prices on (WebSocket, read only)')
    return stream


class Runner:
    """One `run` daemon: Odds API scans, the free direct feed, and the paper, shadow and
    pilot steps that follow each find. Paper only: nothing here places a real order."""

    def __init__(self, cfg, stop, logger):
        self.cfg, self.stop, self.logger = cfg, stop, logger
        self.store = Store(cfg.data_dir / "arbwatch.db")
        from .history import History
        self.history = History(self.store.db)
        self.failures, self.history_healthy, self.last_ok, self.status = 0, True, None, {}
        logger.info("Starting PAPER research daemon role=%s source=%s", cfg.role, cfg.source)
        self.live = self.odds = self.shadow = self.refresher = None
        self.paper = self._open_paper()
        if cfg.source in ('oddsapi', 'all'):
            from .oddsapi import OddsTracker
            self.odds = OddsTracker(cfg.oddsapi, cfg.limits, cfg.data_dir)
        if self.odds is not None and cfg.shadow.enabled:
            from .shadow import Shadow
            self.shadow = Shadow(cfg.data_dir / 'shadow.db', self.odds, cfg.shadow)
            logger.info('Shadow mode on: rechecking arbs after %s s (read only)', cfg.shadow.delays)
        if self.odds is not None and (cfg.oddsapi.prophetx_direct or cfg.source == 'all'):
            from .freerefresh import FreeRefresh
            self.refresher = FreeRefresh(self.odds)
        if self.odds is not None and cfg.oddsapi.prophetx_stream:
            self.odds.prophetx_stream = start_prophetx_stream(cfg, stop, logger)
        if self.odds is not None and cfg.oddsapi.gemini_stream:
            self.odds.gemini_stream = start_gemini_stream(cfg, stop, logger)
        self.pilot_run = make_pilot(cfg, logger) if self.odds is not None and cfg.pilot.enabled else None
        if cfg.source in ('live', 'all'):
            from .live import LiveTracker
            self.live = LiveTracker(cfg.live, cfg.limits, cfg.data_dir, stop)
            for venue, on, starter in (('kalshi', cfg.live.kalshi_stream, start_kalshi_stream),
                                       ('polymarket_us', cfg.live.polymarket_stream, start_poly_stream)):
                stream = starter(cfg, stop, logger) if on else None
                if stream is not None:
                    self.live.streams[venue] = stream
            if cfg.live.novig_stream:
                self.live.novig_stream = start_novig_stream(cfg, stop, logger)

    def _open_paper(self):
        from .paper import Paper
        try:
            return Paper(self.cfg.data_dir / 'paper.db', self.cfg.paper)
        except (OSError, sqlite3.Error, ValueError) as exc:
            self.logger.warning('Paper trading off (%s)', type(exc).__name__)
            return None

    # --- What happens to each find -------------------------------------------------

    def paper_take(self, items):
        if self.paper is None or not items:
            return
        try:
            for r in self.paper.record(items):
                self.logger.info('PAPER_TRADE %s', json.dumps(r))
        except (OSError, sqlite3.Error, ValueError, ArithmeticError) as exc:
            self.logger.warning('Paper trade failed (%s)', type(exc).__name__)

    def paper_digest(self):
        cfg = self.cfg
        if self.paper is None or cfg.role != 'primary' or not cfg.ntfy_url:
            return
        try:
            text = self.paper.daily_digest()
            if text:
                from .notify import publish
                publish(cfg.ntfy_url, cfg.ntfy_token_env, text,
                        {'Title': 'Arbwatch paper trading: daily summary', 'Priority': 'low'},
                        auth_mode=cfg.ntfy_auth_mode)
                self.logger.info('PAPER_DIGEST sent')
        except (OSError, sqlite3.Error, ValueError, ArithmeticError, RuntimeError) as exc:
            self.logger.warning('Paper daily summary failed (%s)', type(exc).__name__)

    def closing_take(self, groups):
        try:
            n = notify_hits(self.cfg, groups or [])
            if n:
                self.logger.info('LINE_WATCH sent %d alert(s)', n)
        except (OSError, ValueError, ArithmeticError, TypeError, KeyError) as exc:
            self.logger.warning('Line watch check failed (%s)', type(exc).__name__)
        from .bets import track_closing
        try:
            n = track_closing(self.cfg.data_dir / "arbwatch.db", groups)
            if n:
                self.logger.info('CLOSING_LINE updated %d logged bet(s)', n)
        except (OSError, sqlite3.Error, ValueError, ArithmeticError, TypeError, KeyError) as exc:
            self.logger.warning('Closing-line update failed (%s)', type(exc).__name__)

    def shadow_step(self, new_arbs=()):
        if self.shadow is None:
            return
        try:
            self.shadow.add(new_arbs)
            self.shadow.run_due()
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, ArithmeticError) as exc:
            self.logger.warning('Shadow recheck failed (%s)', type(exc).__name__)

    def pilot_step(self, new_arbs=()):
        if self.pilot_run is None or not new_arbs:
            return
        self._retune_hourly()
        try:
            for r in self.pilot_run.take(new_arbs):
                self.logger.info('PILOT %s %s (%s)', r['status'], r['title'], r['reason'] or r['profit'])
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, ArithmeticError) as exc:
            self.logger.warning('Pilot step failed (%s)', type(exc).__name__)
        pilot_alert(self.cfg, self.pilot_run, self.logger)

    def _retune_hourly(self):
        """Pilot fills follow shadow mode's latest measurements (once an hour, local files only)."""
        from . import pilot
        now = time.time()
        if not self.cfg.pilot.self_tune or now - getattr(self, 'tuned_at', now) < 3600:
            self.tuned_at = getattr(self, 'tuned_at', now)
            return
        self.tuned_at = now
        rates = pilot.tuned_rates(retune(self.cfg, self.logger))
        if rates and hasattr(self.pilot_run.sim, 'rates'):
            self.pilot_run.sim.rates = rates

    def free_step(self):
        """Between scans: fresh ProphetX + direct-feed prices on the last scan's games."""
        if self.refresher is None or self.odds.fresh:
            return
        try:
            alerts, found = self.refresher.run(self.live.report if self.live is not None else None)
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
            self.logger.warning('Free refresh failed (%s)', type(exc).__name__)
            return
        if found:
            self.logger.info('Free refresh: %d arb(s) on fresh ProphetX/direct prices', len(found))
            self.paper_take(found)
            self.shadow_step(found)
            self.pilot_step(found)
        if alerts:
            self.deliver(self.store.record(alerts, time.time(), self.cfg.cooldown_seconds,
                                           self.cfg.improvement, deactivate_missing=False))

    def after_scan(self):
        """Paper, closing lines, shadow and pilot on a fresh scan's finds, then the free refresh."""
        fresh = getattr(self.odds, 'paper_candidates', []) if self.odds.fresh else []
        if self.odds.fresh:
            self.paper_take(fresh)
            self.closing_take(self.odds.report.get('groups'))
        self.shadow_step(fresh)
        self.pilot_step(fresh)
        self.free_step()

    def deliver(self, emitted):
        cfg = self.cfg
        for row_id, payload in emitted:
            self.logger.info('%s %s', payload['kind'], json.dumps(payload))
            if cfg.role != 'primary' or not cfg.ntfy_url:
                continue
            if is_quiet(cfg.quiet_hours):
                self.store.delivery(row_id, 'quiet_hours')
                continue
            if _expired(payload, cfg.limits.max_age_seconds, time.time()):
                self.store.delivery(row_id, 'expired')
                continue
            try:
                send(cfg.ntfy_url, cfg.ntfy_token_env, payload, auth_mode=cfg.ntfy_auth_mode)
                self.store.delivery(row_id, 'sent')
            except Exception as exc:
                self.store.delivery(row_id, 'failed_or_unknown')
                self.logger.warning('Notification failed (%s)', type(exc).__name__)

    # --- The loop ------------------------------------------------------------------

    def loop(self, once):
        cfg = self.cfg
        while not self.stop.is_set():
            now = time.time()
            self.paper_digest()
            odds_status = self.combined_odds_step() if self.odds is not None and self.live is not None else None
            if self.odds is not None and self.live is None:
                code = self.odds_only_step(once)
                if code is not None:
                    return code
                continue
            self.status = self.feed_step(now)
            self.status["notifications_enabled"] = bool(cfg.role == "primary" and cfg.ntfy_url)
            if odds_status is not None:
                self.status['source'] = 'all'
                self.status['oddsapi'] = odds_status
            write_status(cfg.data_dir / "status.json", self.status)
            if once:
                print(json.dumps(self.status, indent=2))
                return 0 if self.status["state"] in ('ok', 'idle') else 1
            self.stop.wait(min(60, cfg.poll_seconds * (2 ** min(self.failures, 5))))
        return 0

    def combined_odds_step(self):
        """source = "all": the Odds API scan (every venue, budget-spaced) runs first; its
        failure never stops the direct Kalshi/Polymarket/Novig feed."""
        try:
            self.odds.live_report = self.live.report  # Direct prices + depth go into the scan.
            odds_status = odds_cycle(self.cfg, self.odds, self.store, self.deliver, self.logger)
            self.after_scan()
            return odds_status
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
            self.logger.warning('Odds API step failed (%s)', type(exc).__name__)
            return {'state': 'degraded', 'error': type(exc).__name__}

    def odds_only_step(self, once):
        """source = "oddsapi": one scan cycle. Returns an exit code when `once`, else None."""
        cfg = self.cfg
        try:
            self.status = odds_cycle(cfg, self.odds, self.store, self.deliver, self.logger)
            self.after_scan()
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
            self.status = self._degraded(time.time(), exc)
            self.status["notifications_enabled"] = bool(cfg.role == "primary" and cfg.ntfy_url)
            write_status(cfg.data_dir / "status.json", self.status)
            if once:
                print(json.dumps(self.status, indent=2))
                return 1
            self.stop.wait(min(60, cfg.poll_seconds * (2 ** min(self.failures, 5))))
            return None
        self.status["notifications_enabled"] = bool(cfg.role == "primary" and cfg.ntfy_url)
        write_status(cfg.data_dir / "status.json", self.status)
        if once:
            print(json.dumps(self.status, indent=2))
            return 0 if self.status["state"] in ('ok', 'idle', 'waiting') else 1
        self.stop.wait(cfg.poll_seconds)
        return None

    def feed_step(self, now):
        """One read of the direct feed (or demo/snapshot books). Returns the status."""
        try:
            books = self.read_books(now)
            candidates = self.emit(books)
            now = time.time()
            if self.live:
                self.record_history(books, now)
            self.failures = self.failures + 1 if self.live and self.live.report['state'] == 'degraded' else 0
            if not self.live or self.live.report['markets_received']:
                self.last_ok = now
            return self.feed_status(books, candidates, now)
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
            # Do not reset deduplication state when input is unavailable.
            return self._degraded(now, exc)

    def read_books(self, now):
        if self.live is not None:
            return self.live.poll()
        return sources.demo(now) if self.cfg.source == "demo" else sources.snapshot(self.cfg.snapshot_path)

    def emit(self, books):
        cfg, store = self.cfg, self.store
        if not self.live:
            now = time.time()
            candidates = scan(books, cfg.limits, now)
            self.deliver(store.record(candidates, now, cfg.cooldown_seconds, cfg.improvement))
            return candidates
        candidates = []
        for candidate in self.live.confirmed_candidates():
            candidates.append(candidate)
            self.paper_take([candidate])
            # Deliver right after this pair's recheck; don't wait for unrelated ones.
            self.deliver(store.record([candidate], time.time(), cfg.cooldown_seconds,
                                      cfg.improvement, deactivate_missing=False))
        store.deactivate_keys(self.live.invalidated_keys - {c.key for c in candidates})
        # Keep dedup state through missing/stale feed evidence.
        # A known disappearance at tipoff is safe to deactivate.
        tracked_keys = {p.key for p in self.live.proposals} | {c.key for c in candidates}
        if self.live.report['state'] == 'idle':
            store.deactivate_missing(set(), scope='direct')
        elif self.live.report['state'] == 'ok' and not self.live.report['alert_blockers']:
            store.deactivate_missing(tracked_keys, scope='direct')
        return candidates

    def record_history(self, books, now):
        try:
            self.history.record(self.live, books, self.cfg.limits, now)
            self.history_healthy = True
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error) as exc:
            self.history_healthy = False
            self.logger.warning('History unavailable (%s)', type(exc).__name__)
        try:  # Local /v4 odds feed history; no credits.
            oddsfeed.record_live(self.cfg.data_dir, self.live.report, now)
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error) as exc:
            self.logger.warning('Odds feed history unavailable (%s)', type(exc).__name__)

    def feed_status(self, books, candidates, now):
        cfg = self.cfg
        usable = sum(usable_book(b, cfg.limits, now) for b in books)
        status = {"state": "ok" if usable >= 2 else "degraded", "role": cfg.role, "mode": "paper",
                  "source": cfg.source, "heartbeat_at": now,
                  "last_read_at": self.last_ok, "books": len(books),
                  "usable_books": usable, "candidates": len(candidates),
                  "history_recording": bool(self.live and self.history_healthy),
                  "live_execution": False}
        if self.live:
            status.update(self.live_status(len(candidates)))
        return status

    def live_status(self, confirmed):
        report, cfg = self.live.report, self.cfg
        return {
            'state': report['state'], 'tracking': 'live_prices',
            'transport': 'public_rest', 'scope': report['scope'],
            'matched_games': report['matched_games'],
            'markets_received': report['markets_received'],
            'discovery_at': report['discovery_at'],
            'alert_blockers': report['alert_blockers'],
            'arbitrage_alerts_eligible': False,
            'conditional_alerts_enabled': report['conditional_alerts_enabled'],
            'alert_policy': cfg.live.alert_policy,
            'fee_profile': cfg.live.fee_profile,
            'eligible_games_at_evaluation': report['eligible_games_at_evaluation'],
            'preliminary_opportunities': report['preliminary_opportunities'],
            'confirmed_opportunities': confirmed,
            'cycle_seconds': report.get('cycle_seconds'),
            'poll_delay_seconds': cfg.poll_seconds,
            'consecutive_failures': self.failures,
        }

    def _degraded(self, now, exc):
        self.failures += 1
        self.logger.warning("Source unavailable (%s); no candidates emitted", type(exc).__name__)
        return {"state": "degraded", "role": self.cfg.role, "mode": "paper",
                "source": self.cfg.source, "books": 0, "usable_books": 0, "candidates": 0,
                "heartbeat_at": now, "last_read_at": self.last_ok,
                "consecutive_failures": self.failures, "live_execution": False}

    def close(self):
        self.store.close()
        for part in (self.paper, self.shadow, self.pilot_run):
            if part is not None:
                part.close()
        write_status(self.cfg.data_dir / "status.json", {**self.status, "state": "stopped",
                                                         "heartbeat_at": time.time()})


def _expired(payload, default_max_age, delivery_at) -> bool:
    """Stale legs or a passed expiry: the alert is not sent."""
    observed = payload.get('leg_observed_at') or [
        payload[key] for key in ('yes_observed_at', 'no_observed_at')]
    max_age = payload.get('max_age_seconds', default_max_age)
    return (not all(-5 <= delivery_at - at <= max_age for at in observed)
            or delivery_at > payload.get('expires_at', float('inf')))


def report_command(cfg):
    """Print the paper results breakdown (by app, pair, league, market, hour)."""
    from .paper import Paper
    from .report import text
    path = cfg.data_dir / 'paper.db'
    if not path.exists():
        print('No paper trades yet. Leave `run` going and check back after some games.')
        return 0
    book = Paper(path, cfg.paper)
    try:
        print(text(book.report()))
    finally:
        book.close()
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
    logger.info('Pilot on (play money): $%s bankroll, $%s per arb, stops at -$%s a day, orders %s',
                cfg.pilot.bankroll, cfg.pilot.max_per_arb, cfg.pilot.daily_loss_stop,
                'both legs at once' if cfg.pilot.order_mode == 'together' else 'risky leg first')
    rates = None
    if cfg.pilot.self_tune:
        rates = pilot.tuned_rates(retune(cfg, logger))
        if rates:
            logger.info('Pilot: simulated fills tuned from shadow mode (pregame %.0f%%, live %.0f%% per leg)',
                        rates[False][0] * 100, rates[True][0] * 100)
    return pilot.Pilot(cfg.data_dir / 'pilot.db', cfg.pilot, venue, rates=rates)


def retune(cfg, logger=None):
    """Recompute data/tuning.json from shadow.db. Returns the tuning (or None)."""
    from . import pilot, tuning
    try:
        data = tuning.tune(cfg.data_dir / 'shadow.db', pilot.priors(cfg.paper), time.time())
        tuning.save(cfg.data_dir / 'tuning.json', data)
        return tuning.load(cfg.data_dir / 'tuning.json', now=time.time())
    except (OSError, ValueError, TypeError, ArithmeticError) as exc:
        if logger:
            logger.warning('Self-tuning skipped (%s)', type(exc).__name__)
        return None


def tune_command(cfg):
    from . import pilot, tuning
    data = retune(cfg)
    if data is None:
        print('Could not tune (shadow.db unreadable?). Estimates unchanged.')
        return 1
    print(tuning.describe(pilot.priors(cfg.paper), data))
    r = data['rates']
    if not any(m.get('n', 0) >= tuning.MIN_SAMPLES for m in data['measured'].values()):
        return 0
    print('\nTo use the measured miss rates for paper trading too, put these in [paper]:\n'
          f"  miss_rate = \"{r['pregame']['miss_rate']}\"\n  live_miss_rate = \"{r['live']['miss_rate']}\"")
    return 0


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


def novig_stream_key_command(cfg, config_path):
    """Make the read-only Novig key the price stream needs. Moves no money."""
    import tomllib
    from . import accounts, novig_keys
    with open(Path(config_path).expanduser(), 'rb') as f:
        keys = accounts.keys_from(tomllib.load(f))
    if keys.novig_env != 'production' or not keys.get('novig_key_id') or not keys.get('novig_private_key_file'):
        print('Needs your Novig management key in [keys] (novig_key_id, novig_private_key_file) '
              'with novig_env = "production". Run `keys` first to check it works.')
        return 1
    try:
        key = accounts._read_pem(keys.get('novig_private_key_file'))
        if key[0] != 'ed25519':
            raise accounts.KeyCheckError('Novig key must be Ed25519')
        meta = novig_keys.make_stream_key(key, keys.get('novig_key_id'), cfg.data_dir / 'keys')
    except (accounts.KeyCheckError, novig_keys.NovigKeyError, ValueError, OSError) as exc:
        print(f'Novig stream key not made: {exc}')
        return 1
    print(f"Read-only Novig stream key ready (scope {meta.get('scope')}). Saved in data/keys/"
          f"{novig_keys.PEM} and {novig_keys.META}.\nIt can read prices only: it can't place orders "
          "and no money was moved. Subaccount label: arbwatch-stream.")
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
    parser.add_argument("command", choices=["run", "check", "status", "markets", "capture", "notify-test", "notify-preview", "dashboard", "odds-sports", "practice", "keys", "shadow", "pilot", "report", "streams", "tune"])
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
    parser.add_argument("--novig-stream-key", action="store_true",
                        help="keys: make a read-only Novig key for the price stream")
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
        if args.command == "report":
            return report_command(cfg)
        if args.command == "streams":
            return streams_command(cfg)
        if args.command == "tune":
            return tune_command(cfg)
        if args.command == "pilot":
            return pilot_command(cfg, args.config, args.action)
        if args.command == "keys" and args.novig_stream_key:
            return novig_stream_key_command(cfg, args.config)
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
