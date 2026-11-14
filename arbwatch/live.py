"""Continuous public NBA REST tracking. No credentials or order-write APIs.

Catalog matches describe the same game, not equivalent settlement contracts.
Returned Books retain the capture adapter's closed eligibility gates. Research
comparisons are never passed off as eligible scanner candidates.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from decimal import Decimal
import json
from pathlib import Path
import threading
import time
from urllib.parse import urlencode
import urllib.error

from .discovery import match_nba, rule_blockers
from .fees import estimated_fees, kalshi_coefficient, polymarket_coefficient
from .marketdata import BASES, Response, get_public, normalize
from .runtime import write_status

PM_EVENTS = 'https://gateway.polymarket.us/v2/leagues/nba/events'
ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError)


@dataclass(frozen=True)
class LiveSettings:
    discovery_seconds: float = 60
    horizon_hours: float = 48
    max_games: int = 20


class PublicClient:
    """At most 4 concurrent requests and 4 starts/sec per venue; 429 backoff.

    Requests and returned bodies remain bounded by get_public. A fresh client is
    scoped to the daemon lifetime so venue rate-limit state survives poll cycles.
    """
    def __init__(self, stop):
        self.stop = stop
        self.locks = {v: threading.Lock() for v in BASES}
        self.next_at = {v: 0.0 for v in BASES}
        self.blocked_until = {v: 0.0 for v in BASES}

    def __call__(self, url):
        venue = 'kalshi' if url.startswith(BASES['kalshi'] + '/') else 'polymarket_us'
        with self.locks[venue]:
            now = time.monotonic()
            if now < self.blocked_until[venue]:
                raise OSError('Venue rate-limit cooldown')
            if self.stop.wait(max(0, self.next_at[venue] - now)):
                raise OSError('Stopping')
            self.next_at[venue] = time.monotonic() + 0.25
        try:
            return get_public(url)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                try:
                    wait = min(300, max(60, int(exc.headers.get('Retry-After', '60'))))
                except (TypeError, ValueError):
                    wait = 60
                with self.locks[venue]:
                    self.blocked_until[venue] = time.monotonic() + wait
            code = exc.code
            exc.close()
            raise OSError(f'Public feed HTTP {code}') from None


def pages(fetch, url: str, key: str, *, cursor: bool, size: int, max_pages=10):
    """Bounded complete pagination; never silently accept a truncated catalog."""
    items, seen, token = [], set(), ''
    for page in range(max_pages):
        params = {'limit': size}
        if cursor and token:
            params['cursor'] = token
        if not cursor:
            params['offset'] = page * size
        response = fetch(url + ('&' if '?' in url else '?') + urlencode(params))
        data = response.json()
        rows = data[key]
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ValueError('Malformed catalog')
        items.extend(rows)
        if cursor:
            token = data.get('cursor')
            if not isinstance(token, str):
                raise ValueError('Missing pagination cursor')
            if not token:
                return items
            if token in seen:
                raise ValueError('Repeated pagination cursor')
            seen.add(token)
        elif len(rows) < size:
            return items
        else:
            signature = json.dumps(rows, sort_keys=True)
            if signature in seen:
                raise ValueError('Repeated catalog page')
            seen.add(signature)
    raise ValueError('Catalog pagination limit reached')


class LiveTracker:
    def __init__(self, settings, limits, data_dir: Path, stop, fetch=None, clock=time.time):
        self.settings, self.limits, self.data_dir = settings, limits, data_dir
        self.stop, self.clock = stop, clock
        self.fetch = fetch or PublicClient(stop)
        self.matches = []
        self.discovery_at = None
        self.next_discovery = 0
        self.catalog_status = {}
        self.series, self.fee_changes = None, None
        self.fee_error = None
        self.report = {}

    def discover(self):
        now = self.clock()
        # Only publish a complete new catalog. On failure invalidate old matches.
        self.matches = []
        self.discovery_at = None
        self.next_discovery = now + self.settings.discovery_seconds
        self.series = self.fee_changes = None
        self.fee_error = None
        with ThreadPoolExecutor(max_workers=2) as pool:
            k = pool.submit(pages, self.fetch, BASES['kalshi'] +
                            '/markets?series_ticker=KXNBAGAME&status=open',
                            'markets', cursor=True, size=200)
            p = pool.submit(pages, self.fetch, PM_EVENTS + '?type=sport',
                            'events', cursor=False, size=50)
            kalshi, events = k.result(), p.result()
        polymarket = []
        for e in events:
            if (e.get('active') is not True or e.get('closed') is not False
                    or e.get('archived') is not False or e.get('live', False) is not False
                    or e.get('ended', False) is not False):
                continue
            markets = e.get('markets')
            if not isinstance(markets, list):
                raise ValueError('Missing event markets')
            polymarket.extend(markets)
        self.matches, stats = match_nba(kalshi, polymarket, self.clock(),
                                       self.settings.horizon_hours, self.settings.max_games)
        self.discovery_at = self.clock()
        self.catalog_status = {'kalshi_markets': len(kalshi), 'polymarket_events': len(events), **stats}
        try:
            self.series = self.fetch(BASES['kalshi'] + '/series/KXNBAGAME').json()['series']
            self.fee_changes = pages(self.fetch, BASES['kalshi'] + '/events/fee_changes',
                                     'event_fee_changes', cursor=True, size=1000)
        except ERRORS as exc:
            self.series = self.fee_changes = None
            self.fee_error = type(exc).__name__

    def read_market(self, venue, market):
        market_id = market['ticker'] if venue == 'kalshi' else market['slug']
        endpoint = '/orderbook' if venue == 'kalshi' else '/book'
        response = self.fetch(BASES[venue] + '/markets/' + market_id + endpoint)
        metadata = Response('catalog:' + venue, self.discovery_at, self.discovery_at,
                            json.dumps({'market': market}))
        books = normalize(venue, market_id, metadata, response)
        return books, response

    def poll(self):
        start = self.clock()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        error = None
        if self.discovery_at is not None and start < self.discovery_at:
            self.next_discovery = 0  # Clock rollback must invalidate metadata.
        if start >= self.next_discovery:
            try:
                self.discover()
            except ERRORS as exc:
                error = type(exc).__name__
                self.catalog_status = {'discovery_error': error}
        if self.discovery_at is None:
            self.report = self.empty_report(start, 'degraded', 'discovery_unavailable')
            write_status(self.data_dir / 'live.json', self.report)
            write_status(self.data_dir / 'live-raw.json', {'captured_at': start, 'responses': {}})
            return []

        # A game ages out at tipoff even between catalog refreshes.
        selected = [m for m in self.matches if m.start_at > self.clock()]
        results, raw, feed_errors = {}, {}, {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            pending = {}
            for match in selected:
                for venue in BASES:
                    market = match.kalshi if venue == 'kalshi' else match.polymarket
                    if not self.stop.is_set():
                        pending[(match.key, venue)] = pool.submit(self.read_market, venue, market)
            for key, future in pending.items():
                try:
                    books, response = future.result()
                    results[key] = books, response
                    raw['|'.join(key)] = asdict(response)
                except ERRORS as exc:
                    feed_errors['|'.join(key)] = type(exc).__name__
        now = self.clock()
        books, games = [], []
        for match in selected:
            # Never merge a failed poll with a previous successful book.
            legs = {v: results.get((match.key, v)) for v in BASES}
            for leg in legs.values():
                if leg:
                    books.extend(leg[0])
            games.append(self.describe_game(match, legs, now))
        blockers = Counter(b for g in games for b in g['alert_blockers'])
        state = 'degraded' if feed_errors else ('ok' if selected else 'idle')
        self.report = {
            **self.empty_report(now, state, None), 'games': games,
            'matched_games': len(selected), 'markets_received': len(results),
            'feed_errors': feed_errors, 'alert_blockers': dict(blockers),
            'cycle_seconds': round(now - start, 3),
            'last_successful_poll_at': now if results else None,
        }
        write_status(self.data_dir / 'live.json', self.report)
        # Bounded latest raw snapshot, including provenance and reviewed fields;
        # replaced each cycle. No unbounded unattended capture log.
        write_status(self.data_dir / 'live-raw.json', {
            'captured_at': now, 'responses': raw,
            'catalog_at': self.discovery_at, 'series': self.series,
            'fee_changes': self.fee_changes,
            'markets': [{'kalshi': m.kalshi, 'polymarket_us': m.polymarket} for m in selected],
        })
        return books

    def empty_report(self, now, state, blocker):
        return {
            'schema_version': 1, 'kind': 'LIVE_REST_RESEARCH', 'state': state,
            'updated_at': now, 'source': 'live', 'transport': 'public_rest',
            'scope': 'NBA pregame full-game winners', 'discovery_at': self.discovery_at,
            'catalog': self.catalog_status, 'matched_games': 0, 'markets_received': 0,
            'games': [], 'alert_blockers': {blocker: 1} if blocker else {},
            'arbitrage_alerts_eligible': False, 'live_execution': False,
        }

    def describe_game(self, match, legs, now):
        blockers = rule_blockers(match.kalshi, match.polymarket)
        blockers += ['kalshi_source_timestamp_unavailable', 'account_fees_unverified']
        if now >= match.start_at:
            blockers.append('game_started')
        quotes = {}
        for venue, leg in legs.items():
            if not leg:
                blockers.append(venue + '_feed_unavailable')
                continue
            books, response = leg
            if not 0 <= now - response.requested_at <= self.limits.max_age_seconds:
                blockers.append(venue + '_poll_stale')
            if not all(b.tradable for b in books):
                blockers.append(venue + '_not_tradable')
            if not all(b.levels for b in books):
                blockers.append(venue + '_empty_depth')
            if venue == 'polymarket_us' and not all(
                    b.healthy and 0 <= now - b.observed_at <= self.limits.max_age_seconds for b in books):
                blockers.append('polymarket_us_exchange_timestamp_stale_or_future')
            quotes[venue] = {
                'market_id': books[0].market_id, 'requested_at': response.requested_at,
                'received_at': response.received_at,
                'exchange_observed_at': books[0].observed_at if venue == 'polymarket_us' else None,
                'timestamp_basis': 'exchange_transactTime' if venue == 'polymarket_us' else 'request_start_only',
                'asks': {b.outcome: {'price': str(b.levels[0].price) if b.levels else None,
                                    'quantity': b.levels[0].quantity if b.levels else 0,
                                    'url': b.market_url} for b in books},
            }
        coefficients = {}
        try:
            if self.series is None or self.fee_changes is None:
                raise ValueError('Fee metadata unavailable')
            coefficients['kalshi'] = kalshi_coefficient(
                self.series, self.fee_changes, match.kalshi['event_ticker'], now)
            coefficients['polymarket_us'] = polymarket_coefficient(match.polymarket)
        except ERRORS:
            blockers.append('fee_schedule_unknown')
            coefficients = {}
        comparisons = []
        if all(legs.values()):
            k, kr = legs['kalshi']
            p, pr = legs['polymarket_us']
            if abs(kr.requested_at - pr.requested_at) > self.limits.max_skew_seconds:
                blockers.append('poll_time_skew')
            for yes, no in ((k[0], p[1]), (p[0], k[1])):
                comparison = self.compare(yes, no, coefficients)
                if comparison:
                    comparisons.append(comparison)
        return {
            'key': match.key, 'title': match.title, 'start_at': match.start_at,
            'yes_team': match.long_team, 'no_team': match.short_team,
            'rules_fingerprint': match.rules_fingerprint, 'match_version': 'nba_identity_v1',
            'quotes': quotes, 'fee_coefficients': {v: str(c) for v, c in coefficients.items()},
            'comparisons': comparisons, 'alert_blockers': sorted(set(blockers)),
            'alert_eligible': False,
        }

    def compare(self, yes, no, coefficients):
        yc, nc = yes.costs(self.limits.max_contracts), no.costs(self.limits.max_contracts)
        if len(yc) < 2 or len(nc) < 2:
            return None
        fees = (estimated_fees(yes, coefficients[yes.venue], self.limits.max_contracts),
                estimated_fees(no, coefficients[no.venue], self.limits.max_contracts)) if coefficients else None
        best = None
        for q in range(1, min(len(yc), len(nc))):
            gross = Decimal(q) - yc[q] - nc[q]
            fee = fees[0][q] + fees[1][q] if fees else None
            cost = yc[q] + nc[q] + (fee or 0)
            if cost > self.limits.max_cost:
                break
            net = gross - fee if fee is not None else None
            metric = net if net is not None else gross
            if best is None or metric > best[0]:
                best = metric, {
                    'yes_venue': yes.venue, 'no_venue': no.venue, 'quantity': q,
                    'yes_cost': str(yc[q]), 'no_cost': str(nc[q]),
                    'gross_profit_if_normal_settlement': str(gross),
                    'estimated_fees': str(fee) if fee is not None else None,
                    'estimated_net_if_normal_settlement': str(net) if net is not None else None,
                    'meets_price_thresholds': bool(net is not None and net > 0
                        and net >= self.limits.min_profit and net / cost >= self.limits.min_roi),
                    'alert_eligible': False,
                    'fee_basis': 'Public taker schedule estimate; account and fills unverified',
                }
        return best[1] if best else None
