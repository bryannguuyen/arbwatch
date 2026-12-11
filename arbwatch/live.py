"""Continuous public NBA/NHL REST tracking. No credentials or order-write APIs.

Catalog matches describe the same game, not equivalent settlement contracts.
Returned Books retain the capture adapter's closed pure-arbitrage gates.
Explicitly opted-in conditional opportunities use separate qualification.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
import json
from pathlib import Path
import threading
import time
from urllib.parse import urlencode
import urllib.error

from .discovery import match_nba
from .leagues import LEAGUES, NBA, by_series
from .fees import estimated_fees, kalshi_coefficient, polymarket_coefficient
from .freshness import assess
from . import novig
from .marketdata import BASES, NOVIG_BASE, Response, get_public, normalize
from .opportunities import opportunity_key, size
from .rules import review
from .runtime import write_status

PM_EVENTS = 'https://gateway.polymarket.us/v2/leagues/nba/events'
PM_LEAGUE_EVENTS = 'https://gateway.polymarket.us/v2/leagues/{}/events'
ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError)
IN_PLAY_HOURS = 4  # A started game is watched this long; settled markets drop out sooner.
GOLIVE_SECONDS = 120  # No alerts from just before start until this long after (books reset).


@dataclass(frozen=True)
class LiveSettings:
    discovery_seconds: float = 60
    horizon_hours: float = 48
    max_games: int = 20
    alert_policy: str = 'strict'
    fee_profile: str = 'unknown'
    min_seconds_to_start: float = 60
    novig: bool = False  # Show Novig prices and comparisons.
    novig_alerts: bool = False  # Also allow conditional Novig alerts.
    leagues: tuple = ('nba', 'nhl', 'nfl')  # Leagues to match; max_games caps the total, soonest first.
    in_play: bool = False  # Also watch games that already started (up to IN_PLAY_HOURS after tipoff).
    kalshi_stream: bool = False  # Live Kalshi books over WebSocket (needs the Kalshi key in [keys]).
    polymarket_stream: bool = False  # Live Polymarket US books over WebSocket (needs its key in [keys]).
    novig_stream: bool = False  # Live Novig books over WebSocket (needs `keys --novig-stream-key` first).

    @property
    def since_seconds(self):
        return IN_PLAY_HOURS * 3600 if self.in_play else 0


class PublicClient:
    """At most 4 concurrent requests and 4 starts/sec per venue; 429 backoff.

    Requests and returned bodies remain bounded by get_public. A fresh client is
    scoped to the daemon lifetime so venue rate-limit state survives poll cycles.
    """
    def __init__(self, stop):
        self.stop = stop
        venues = (*BASES, 'novig')
        self.locks = {v: threading.Lock() for v in venues}
        self.next_at = {v: 0.0 for v in venues}
        self.blocked_until = {v: 0.0 for v in venues}

    def __call__(self, url):
        if url.startswith(BASES['kalshi'] + '/'):
            venue = 'kalshi'
        elif url.startswith(NOVIG_BASE + '/'):
            venue = 'novig'
        else:
            venue = 'polymarket_us'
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
        self.streams = {}  # venue -> KalshiStream / PolyStream, when turned on in [live].
        self.stream_reads = Counter()
        self.novig_stream = None  # NovigStream, when [live] novig_stream is on.
        self.matches = []
        self.discovery_at = None
        self.next_discovery = 0
        self.catalog_status = {}
        self.series, self.fee_changes = None, None
        self.fee_error = None
        self.report = {}
        self.proposals = []
        self.confirmations = []
        self.invalidated_keys = set()
        self._previous_exchange_times = {}
        self.novig_index, self.novig_status = {}, {}

    def discover(self):
        now = self.clock()
        # Only publish a complete new catalog. On failure invalidate old matches.
        self.matches = []
        self.discovery_at = None
        self.next_discovery = now + self.settings.discovery_seconds
        self.series = self.fee_changes = None
        self.fee_error = None
        kalshi_n = events_n = 0
        matches, stats, failures = [], {}, {}
        for i, key in enumerate(self.settings.leagues):
            league = LEAGUES[key]
            try:
                kalshi, events, polymarket = self.league_catalog(league)
            except ERRORS:
                if i == 0:
                    raise  # The first league keeps the old all-or-nothing behavior.
                failures[key] = 'catalog_unavailable'
                continue
            found, st = match_nba(kalshi, polymarket, self.clock(), self.settings.horizon_hours,
                                  self.settings.max_games, league, self.settings.since_seconds)
            matches.extend(found)
            kalshi_n, events_n = kalshi_n + len(kalshi), events_n + len(events)
            for k2, v in st.items():
                stats[k2] = stats.get(k2, 0) + v
        matches.sort(key=lambda m: (m.start_at, m.key))
        stats['games_over_limit'] = stats.get('games_over_limit', 0) + max(0, len(matches) - self.settings.max_games)
        self.matches = matches[:self.settings.max_games]
        for venue, stream in self.streams.items():
            stream.watch([m.kalshi['ticker'] if venue == 'kalshi' else m.polymarket['slug']
                          for m in self.matches])
        current_ids = {m.polymarket['slug'] for m in self.matches}
        self._previous_exchange_times = {key: value for key, value in self._previous_exchange_times.items()
                                         if key in current_ids}
        self.discovery_at = self.clock()
        self.catalog_status = {'kalshi_markets': kalshi_n, 'polymarket_events': events_n, **stats}
        if len(self.settings.leagues) > 1:
            self.catalog_status['leagues'] = {lg: sum(m.league == lg for m in self.matches) for lg in self.settings.leagues}
        if failures:
            self.catalog_status['league_errors'] = failures
        self.discover_novig()
        if self.novig_stream is not None:
            found = (novig.find(self.novig_index, m) for m in self.matches)
            self.novig_stream.watch(g['market']['marketId'] for g in found if g is not None)
        try:
            self.series = {lg: self.fetch(BASES['kalshi'] + '/series/' + LEAGUES[lg].kalshi_series).json()['series']
                           for lg in sorted({m.league for m in self.matches} or {'nba'})}
            self.fee_changes = pages(self.fetch, BASES['kalshi'] + '/events/fee_changes',
                                     'event_fee_changes', cursor=True, size=1000)
        except ERRORS as exc:
            self.series = self.fee_changes = None
            self.fee_error = type(exc).__name__

    def league_catalog(self, league):
        """Kalshi game markets and Polymarket US pregame markets for one league."""
        with ThreadPoolExecutor(max_workers=2) as pool:
            k = pool.submit(pages, self.fetch, BASES['kalshi'] +
                            f'/markets?series_ticker={league.kalshi_series}&status=open',
                            'markets', cursor=True, size=200)
            p = pool.submit(pages, self.fetch, (PM_EVENTS if league is NBA else PM_LEAGUE_EVENTS.format(league.key))
                            + '?type=sport', 'events', cursor=False, size=50)
            kalshi, events = k.result(), p.result()
        polymarket = []
        for e in events:
            if (e.get('active') is not True or e.get('closed') is not False
                    or e.get('archived') is not False
                    or (e.get('live', False) is not False and not self.settings.in_play)
                    or e.get('ended', False) is not False):
                continue
            markets = e.get('markets')
            if not isinstance(markets, list):
                raise ValueError('Missing event markets')
            polymarket.extend(markets)
        return kalshi, events, polymarket

    def series_for(self, match, series=None):
        """Kalshi fee series for this match's league (accepts the old single-series form)."""
        series = self.series if series is None else series
        if isinstance(series, dict) and match.league in series and isinstance(series[match.league], dict):
            return series[match.league]
        return series

    def discover_novig(self):
        # Failure here never blocks or alters the Kalshi/Polymarket pipeline.
        self.novig_index, self.novig_status = {}, {}
        if not self.settings.novig:
            return
        for key in self.settings.leagues:
            league = LEAGUES[key]
            try:
                events = novig.catalog(self.fetch, '/catalog/events', league=league.novig_league)
                markets = novig.catalog(self.fetch, '/catalog/markets', league=league.novig_league)
                index, status = novig.index_nba(markets, events, league, self.settings.in_play)
            except ERRORS as exc:
                if league is NBA:
                    self.novig_index, self.novig_status = {}, {'novig_discovery_error': type(exc).__name__}
                    return
                self.novig_status[f'novig_{key}_error'] = type(exc).__name__
                continue
            self.novig_index.update(index)
            for k2, v in status.items():
                self.novig_status[k2] = self.novig_status.get(k2, 0) + v

    def read_novig(self, match):
        game = novig.find(self.novig_index, match)
        if game is None:
            return None
        market_id = game['market']['marketId']
        response = self.novig_stream.response(market_id) if self.novig_stream is not None else None
        if self.novig_stream is not None:
            self.stream_reads[f"novig_{'stream' if response else 'rest'}"] += 1
        if response is None:  # Not provably current on the stream: ask REST.
            response = self.fetch(NOVIG_BASE + '/catalog/markets/' + market_id + '/book')
        # No exchange timestamp: request start is provenance only (healthy=False).
        books = novig.normalize(game, response.json(), match.long_team, match.short_team,
                                response.requested_at)
        return game, books, response

    def novig_watch(self, match, legs, result, error, now, main_blockers=(), fee_inputs=None):
        """Novig comparisons, plus conditional opportunities when explicitly enabled.

        Returns (report section, opportunities). Novig pairs inherit EVERY
        blocker of the Kalshi/Polymarket game, then add Novig's own checks.
        """
        if error:
            return {'error': error, 'alert_eligible': False}, []
        if result is None:
            return {'matched': False, 'alert_eligible': False}, []
        game, books, response = result
        market = game['market']
        proof = assess(response, now, self.limits.max_age_seconds)
        blockers = []
        if not self.settings.novig_alerts:
            blockers.append('novig_alerts_disabled')
        blockers.extend('main_' + b for b in main_blockers)
        blockers.extend('novig_' + b for b in proof.blockers)
        if market.get('voids') not in novig.REVIEWED_VOIDS:
            blockers.append('novig_settlement_unreviewed')
        blockers.extend(LEAGUES[match.league].novig_blockers)
        if not all(b.tradable for b in books):
            blockers.append('novig_not_tradable')
        if not any(b.levels for b in books):
            blockers.append('novig_empty_depth')
        try:
            coefs = {'novig': novig.coefficient(market, live=now + self.settings.min_seconds_to_start >= match.start_at)}
        except ERRORS:
            coefs = {}
            blockers.append('novig_fee_unknown')
        try:
            series, changes = fee_inputs if fee_inputs is not None else (self.series_for(match), self.fee_changes)
            if series is None or changes is None:
                raise ValueError('Fee metadata unavailable')
            coefs['kalshi'] = kalshi_coefficient(series, changes, match.kalshi['event_ticker'], now)
            coefs['polymarket_us'] = polymarket_coefficient(match.polymarket)
        except ERRORS:
            blockers.append('fee_schedule_unknown')
        alert_match = replace(match, rules_fingerprint=novig.fingerprint(match.rules_fingerprint, market))
        yes, no = books
        comparisons, opportunities, possible = [], [], set()
        skewed, checked_pairs = 0, 0
        for venue, leg in legs.items():
            if not leg:
                continue
            other_books, other_response = leg
            other_yes, other_no = other_books
            other_source = other_books[0].observed_at if venue == 'polymarket_us' else None
            other_proof = assess(other_response, now, self.limits.max_age_seconds, source_at=other_source)
            pair_blockers = []
            if (proof.snapshot_at is None or other_proof.snapshot_at is None
                    or abs(proof.snapshot_at - other_proof.snapshot_at) > self.limits.max_skew_seconds):
                pair_blockers.append('novig_snapshot_time_skew')
            checked_pairs += 1
            skewed += bool(pair_blockers)
            evidence = {'novig': proof, venue: other_proof}
            for a, b in ((yes, other_no), (other_yes, no)):
                c = self.compare(a, b, coefs if {a.venue, b.venue} <= set(coefs) else {})
                if c:
                    c['fee_basis'] = 'Novig: published per-market formula, unrounded estimate'
                    c['alert_blockers'] = sorted(set(blockers + pair_blockers))
                    comparisons.append(c)
                if blockers or pair_blockers:
                    continue
                # Only a pair that passed every check proves a disappearance.
                possible.add(opportunity_key(alert_match, a, b))
                try:
                    o = size(alert_match, a, b, coefs, evidence, self.limits)
                except ERRORS:
                    if c:
                        c['alert_blockers'] = ['fee_ceiling_or_price_grid_unverified']
                    continue
                if o is not None:
                    opportunities.append(o)
        if not blockers:
            # As in evaluate(): a clean read proves its own disappearance.
            self.invalidated_keys.update(possible - {o.key for o in opportunities})
        if checked_pairs and skewed == checked_pairs:
            # No pair can alert, so the section must not report "ALERTS ON".
            blockers.append('novig_snapshot_time_skew')
        section = {
            'matched': True, 'market_id': market['marketId'], 'voids': market.get('voids'),
            'requested_at': response.requested_at, 'received_at': response.received_at,
            'freshness': asdict(proof),
            'fee_coefficient': str(coefs['novig']) if 'novig' in coefs else None,
            'asks': {b.outcome: {'price': str(b.levels[0].price) if b.levels else None,
                                 'quantity': b.levels[0].quantity if b.levels else 0,
                                 'url': b.market_url} for b in books},
            'comparisons': comparisons, 'alert_blockers': sorted(set(blockers)),
            'alert_eligible': not blockers,
            'conditional_opportunities': [o.payload() for o in opportunities],
            'settlement_warning': 'Novig voids at fair market value (FMV); a void can settle differently from Kalshi/Polymarket',
        }
        return section, opportunities

    def reread_novig(self, match, market_id):
        """Fresh Novig metadata and book for a second check, by the proposal's market id."""
        meta = self.fetch(NOVIG_BASE + '/catalog/markets/' + market_id)
        if not assess(meta, self.clock(), 60).usable:
            raise ValueError('Novig metadata freshness unavailable')
        market = meta.json()
        event_response = self.fetch(NOVIG_BASE + '/catalog/events/' + str(market.get('eventId')))
        if not assess(event_response, self.clock(), 60).usable:
            raise ValueError('Novig event freshness unavailable')
        index, _ = novig.index_nba([market], [event_response.json()], LEAGUES[match.league], self.settings.in_play)
        game = novig.find(index, match)
        if game is None or game['market']['marketId'] != market_id:
            raise ValueError('Novig market identity changed')
        response = self.fetch(NOVIG_BASE + '/catalog/markets/' + market_id + '/book')
        books = novig.normalize(game, response.json(), match.long_team, match.short_team,
                                response.requested_at)
        return game, books, response

    def read_market(self, venue, market):
        market_id = market['ticker'] if venue == 'kalshi' else market['slug']
        endpoint = '/orderbook' if venue == 'kalshi' else '/book'
        stream = self.streams.get(venue)
        response = stream.response(market_id) if stream is not None else None
        if stream is not None:
            self.stream_reads[f"{venue}_{'stream' if response else 'rest'}"] += 1
        if response is None:  # Not provably current on the stream: ask REST.
            response = self.fetch(BASES[venue] + '/markets/' + market_id + endpoint)
        metadata = Response('catalog:' + venue, self.discovery_at, self.discovery_at,
                            json.dumps({'market': market}))
        books = normalize(venue, market_id, metadata, response)
        return books, response

    def poll(self):
        start = self.clock()
        self.proposals, self.confirmations = [], []
        self.invalidated_keys = set()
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
        selected = [m for m in self.matches if m.start_at > self.clock() - self.settings.since_seconds]
        results, raw, feed_errors, games_by_key = {}, {}, {}, {}
        matches_by_key = {m.key: m for m in selected}
        with ThreadPoolExecutor(max_workers=4) as pool:
            pending = {}
            for match in selected:
                for venue in BASES:
                    market = match.kalshi if venue == 'kalshi' else match.polymarket
                    if not self.stop.is_set():
                        pending[(match.key, venue)] = pool.submit(self.read_market, venue, market)
            novig_pending = {}
            if self.settings.novig and self.novig_index:
                for match in selected:
                    if not self.stop.is_set():
                        novig_pending[match.key] = pool.submit(self.read_novig, match)
            by_future = {future: key for key, future in pending.items()}
            for future in as_completed(by_future):
                key = by_future[future]
                try:
                    books, response = future.result()
                    results[key] = books, response
                    raw['|'.join(key)] = asdict(response)
                except ERRORS as exc:
                    feed_errors['|'.join(key)] = type(exc).__name__
                game_key, _ = key
                if all((game_key, v) in results for v in BASES):
                    # Evaluate each pair immediately, not after the slowest
                    # unrelated market completes the entire scan.
                    legs = {v: results[(game_key, v)] for v in BASES}
                    game, proposals = self.evaluate(matches_by_key[game_key], legs, self.clock())
                    games_by_key[game_key] = game
                    self.proposals.extend(proposals)
        novig_results = {}
        for key, future in novig_pending.items():
            try:
                novig_results[key] = (future.result(), None)
            except ERRORS as exc:
                novig_results[key] = (None, type(exc).__name__)
        now = self.clock()
        books, games = [], []
        for match in selected:
            # Never merge a failed poll with a previous successful book.
            legs = {v: results.get((match.key, v)) for v in BASES}
            for leg in legs.values():
                if leg:
                    books.extend(leg[0])
            if match.key in games_by_key:
                games.append(games_by_key[match.key])
            else:
                games.append(self.evaluate(match, legs, now)[0])
            if self.settings.novig:
                result, err = novig_results.get(match.key, (None, None))
                section, found = self.novig_watch(match, legs, result, err, now,
                                                  games[-1]['alert_blockers'])
                games[-1]['novig'] = section
                self.proposals.extend(found)
        blockers = Counter(b for g in games for b in g['alert_blockers'])
        state = 'degraded' if feed_errors else ('ok' if selected else 'idle')
        self.report = {
            **self.empty_report(now, state, None), 'games': games,
            'matched_games': len(selected), 'markets_received': len(results),
            'feed_errors': feed_errors, 'alert_blockers': dict(blockers),
            'cycle_seconds': round(now - start, 3),
            'last_successful_poll_at': now if results else None,
            'eligible_games_at_evaluation': sum(g['alert_eligible'] for g in games),
            'preliminary_opportunities': len(self.proposals),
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

    def all_streams(self):
        return {**self.streams, **({'novig': self.novig_stream} if self.novig_stream is not None else {})}

    def empty_report(self, now, state, blocker):
        return {
            'schema_version': 1, 'kind': 'LIVE_REST_RESEARCH', 'state': state,
            'updated_at': now, 'source': 'live',
            'transport': '+'.join([f'{v}_websocket' for v in self.all_streams()] + ['public_rest']),
            'streams': {v: dict(s.status) for v, s in self.all_streams().items()},
            'stream_reads': dict(self.stream_reads),
            'scope': ' and '.join(LEAGUES[k].name for k in self.settings.leagues)
                     + (' pregame and in-play' if self.settings.in_play else ' pregame') + ' full-game winners',
            'discovery_at': self.discovery_at,
            'catalog': {**self.catalog_status, **self.novig_status},
            'novig_watch': self.settings.novig, 'matched_games': 0, 'markets_received': 0,
            'games': [], 'alert_blockers': {blocker: 1} if blocker else {},
            'arbitrage_alerts_eligible': False, 'live_execution': False,
            'alert_policy': self.settings.alert_policy, 'fee_profile': self.settings.fee_profile,
            'conditional_alerts_enabled': (self.settings.alert_policy == 'conditional'
                                          and self.settings.fee_profile == 'standard_direct'),
            'eligible_games_at_evaluation': 0, 'preliminary_opportunities': 0,
        }

    def start_blockers(self, match, now):
        """Pregame games stop alerting min_seconds_to_start before tipoff. With in_play on,
        they resume GOLIVE_SECONDS after it (books and fees switch over at the start)."""
        if now + self.settings.min_seconds_to_start < match.start_at:
            return []
        if self.settings.in_play and now >= match.start_at + GOLIVE_SECONDS:
            return []
        return ['game_start_too_close']

    def evaluate(self, match, legs, now, fee_inputs=None):
        blockers = review(match, self.settings.alert_policy)
        if self.settings.fee_profile != 'standard_direct':
            blockers.append('account_fee_profile_unconfirmed')
        blockers.extend(self.start_blockers(match, now))
        if self.discovery_at is None or not 0 <= now - self.discovery_at <= self.settings.discovery_seconds * 2:
            blockers.append('catalog_stale')
        quotes, evidence = {}, {}
        for venue, leg in legs.items():
            if not leg:
                blockers.append(venue + '_feed_unavailable')
                continue
            books, response = leg
            source_at = books[0].observed_at if venue == 'polymarket_us' else None
            proof = assess(response, now, self.limits.max_age_seconds, source_at=source_at)
            evidence[venue] = proof
            blockers.extend(venue + '_' + b for b in proof.blockers)
            if source_at is not None and 'exchange_timestamp_in_future' not in proof.blockers:
                previous = self._previous_exchange_times.get(books[0].market_id)
                if previous is not None and source_at < previous:
                    blockers.append('polymarket_us_exchange_timestamp_regressed')
                else:
                    self._previous_exchange_times[books[0].market_id] = source_at
            if not all(b.tradable for b in books):
                blockers.append(venue + '_not_tradable')
            if not any(b.levels for b in books):
                blockers.append(venue + '_empty_depth')
            quotes[venue] = {
                'market_id': books[0].market_id, 'requested_at': response.requested_at,
                'received_at': response.received_at,
                'exchange_observed_at': books[0].observed_at if venue == 'polymarket_us' else None,
                'timestamp_basis': 'http_snapshot_age', 'freshness': asdict(proof),
                'asks': {b.outcome: {'price': str(b.levels[0].price) if b.levels else None,
                                    'quantity': b.levels[0].quantity if b.levels else 0,
                                    'url': b.market_url} for b in books},
            }
        coefficients = {}
        try:
            series, changes = fee_inputs if fee_inputs is not None else (self.series_for(match), self.fee_changes)
            if series is None or changes is None:
                raise ValueError('Fee metadata unavailable')
            coefficients['kalshi'] = kalshi_coefficient(
                series, changes, match.kalshi['event_ticker'], now)
            coefficients['polymarket_us'] = polymarket_coefficient(match.polymarket)
        except ERRORS:
            blockers.append('fee_schedule_unknown')
            coefficients = {}
        comparisons, opportunities = [], []
        if all(legs.values()):
            k, kr = legs['kalshi']
            p, pr = legs['polymarket_us']
            if all(e.snapshot_at is not None for e in evidence.values()) and abs(
                    evidence['kalshi'].snapshot_at - evidence['polymarket_us'].snapshot_at) > self.limits.max_skew_seconds:
                blockers.append('snapshot_time_skew')
            for yes, no in ((k[0], p[1]), (p[0], k[1])):
                comparison = self.compare(yes, no, coefficients)
                if comparison:
                    comparisons.append(comparison)
                if not blockers:
                    try:
                        opportunity = size(match, yes, no, coefficients, evidence, self.limits)
                        if opportunity is not None:
                            opportunities.append(opportunity)
                    except ERRORS:
                        blockers.append('fee_ceiling_or_price_grid_unverified')
        if blockers:
            opportunities = []
        else:
            # A healthy pair can prove its own opportunity disappeared even
            # when unrelated games are stale. Stale evidence never clears it.
            possible = {opportunity_key(match, k[0], p[1]), opportunity_key(match, p[0], k[1])}
            self.invalidated_keys.update(possible - {o.key for o in opportunities})
        game = {
            'key': match.key, 'title': match.title, 'start_at': match.start_at,
            'evaluated_at': now,
            'yes_team': match.long_team, 'no_team': match.short_team,
            'rules_fingerprint': match.rules_fingerprint, 'match_version': 'nba_identity_v1' if match.league == 'nba' else f'{match.league}_identity_v1',
            'quotes': quotes, 'fee_coefficients': {v: str(c) for v, c in coefficients.items()},
            'comparisons': comparisons, 'alert_blockers': sorted(set(blockers)),
            'alert_eligible': not blockers, 'preliminary_opportunities': len(opportunities),
            'conditional_opportunities': [o.payload() for o in opportunities],
            'settlement_warning': 'Profit depends on normal game settlement; cancellation prices can differ',
        }
        return game, opportunities

    def confirmed_candidates(self):
        """Re-read metadata, fees and both books before yielding each alert.

        The caller records/delivers each result immediately; other market reads
        cannot consume the successful candidate's remaining freshness window.
        """
        seen = set()
        for proposal in sorted(self.proposals, key=lambda c: c.profit, reverse=True):
            if proposal.match.key in seen or len(seen) >= 5 or self.stop.is_set():
                continue
            seen.add(proposal.match.key)
            # Novig proposals carry a pair fingerprint; recheck against the base match.
            match = next((m for m in self.matches if m.key == proposal.match.key), proposal.match)
            record = {'game': match.key, 'checked_at': self.clock(), 'result': 'rejected'}
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    kf = pool.submit(self.fetch, BASES['kalshi'] + '/markets/' + match.kalshi['ticker'])
                    pf = pool.submit(self.fetch, BASES['polymarket_us'] + '/market/slug/' + match.polymarket['slug'])
                    km, pm = kf.result(), pf.result()
                for response in (km, pm):
                    if not assess(response, self.clock(), 60).usable:
                        raise ValueError('Metadata freshness unavailable')
                matches, _ = match_nba([km.json()['market']], [pm.json()['market']], self.clock(),
                                       self.settings.horizon_hours, 1, LEAGUES[match.league])
                if (len(matches) != 1 or matches[0].key != match.key
                        or matches[0].long_team != match.long_team
                        or matches[0].rules_fingerprint != match.rules_fingerprint):
                    raise ValueError('Market identity or rules changed')
                current = matches[0]
                series_response = self.fetch(BASES['kalshi'] + '/series/' + LEAGUES[match.league].kalshi_series)
                if not assess(series_response, self.clock(), 60).usable:
                    raise ValueError('Fee schedule freshness unavailable')
                # Event-specific current overrides, including pending changes.
                def fresh_fee_page(url):
                    response = self.fetch(url)
                    if not assess(response, self.clock(), 60).usable:
                        raise ValueError('Fee override freshness unavailable')
                    return response
                changes = pages(fresh_fee_page, BASES['kalshi'] + '/events/fee_changes?' +
                                urlencode({'event_ticker': current.kalshi['event_ticker']}),
                                'event_fee_changes', cursor=True, size=1000)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    kf = pool.submit(self.read_market, 'kalshi', current.kalshi)
                    pf = pool.submit(self.read_market, 'polymarket_us', current.polymarket)
                    legs = {'kalshi': kf.result(), 'polymarket_us': pf.result()}
                checked = self.clock()
                game, candidates = self.evaluate(current, legs, checked,
                    (series_response.json()['series'], changes))
                record.update(checked_at=checked, blockers=game['alert_blockers'],
                              fresh_opportunities=len(candidates))
                # Only directions observed as profitable in the first pass.
                proposed_directions = {(p.yes.venue, p.no.venue) for p in self.proposals if p.match.key == match.key}
                candidates = [c for c in candidates if (c.yes.venue, c.no.venue) in proposed_directions]
                novig_proposals = [p for p in self.proposals if p.match.key == match.key
                                   and 'novig' in (p.yes.venue, p.no.venue)]
                if novig_proposals:
                    market_id = next(b.market_id for b in (novig_proposals[0].yes, novig_proposals[0].no)
                                     if b.venue == 'novig')
                    try:
                        fresh = self.reread_novig(current, market_id)
                        checked = self.clock()
                        section, found = self.novig_watch(
                            current, legs, fresh, None, checked, game['alert_blockers'],
                            (series_response.json()['series'], changes))
                        record['novig_blockers'] = section.get('alert_blockers')
                        # Same pair, same market and same Novig settlement terms only.
                        keys = {p.key for p in novig_proposals}
                        candidates.extend(c for c in found if c.key in keys)
                    except ERRORS as exc:
                        record['novig_error'] = type(exc).__name__
                record['result'] = 'confirmed' if candidates else 'faded_or_blocked'
                record['fresh_opportunities'] = len(candidates)
                write_status(self.data_dir / 'live-confirmation.json', {
                    **record, 'responses': {v: asdict(leg[1]) for v, leg in legs.items()},
                    'game': game, 'metadata': {'kalshi': asdict(km), 'polymarket_us': asdict(pm)},
                    'fee_series': asdict(series_response), 'fee_changes': changes,
                })
                yielded = 0
                for candidate in candidates:
                    if self.clock() <= candidate.expires_at:
                        yielded += 1
                        yield replace(candidate, rechecked_at=checked)
                record['fresh_opportunities'] = yielded
                if candidates and not yielded:
                    record['result'] = 'expired'
                self.confirmations.append(record)
            except ERRORS as exc:
                record['error'] = type(exc).__name__
                self.confirmations.append(record)
        self.report['confirmations'] = self.confirmations
        self.report['confirmed_opportunities'] = sum(r.get('fresh_opportunities', 0)
                                                    for r in self.confirmations if r['result'] == 'confirmed')
        write_status(self.data_dir / 'live.json', self.report)

    def compare(self, yes, no, coefficients):
        yc, nc = yes.costs(self.limits.max_contracts), no.costs(self.limits.max_contracts)
        if len(yc) < 2 or len(nc) < 2:
            return None
        def curve(book):
            fn = novig.estimated_fees if book.venue == 'novig' else estimated_fees
            return fn(book, coefficients[book.venue], self.limits.max_contracts)
        fees = (curve(yes), curve(no)) if coefficients else None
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
