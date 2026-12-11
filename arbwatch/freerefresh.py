"""Free re-checks between Odds API scans (no credits).

Every REFRESH_SECONDS, `run` takes the last Odds API scan's games and puts fresh prices
on them from two free places:
- ProphetX's own API (with [oddsapi] prophetx_direct): moneylines, spreads, totals.
- The direct feed (source = "all"): Kalshi, Polymarket US and Novig moneylines, seconds old.

Free mode: with no scan in the last 3 hours (Odds API off, or outside scan_windows), the
game list comes from ProphetX itself (NBA, NHL), so ProphetX vs Kalshi/Polymarket US/Novig
arbs keep coming for 0 credits.

Then it looks for arbs the normal way. Quotes older than max_quote_age_seconds (60 s by
default) are never used, so the minutes-old Odds API prices from the last scan can't
pair with a fresh price: every arb found here is made only of fresh quotes.
"""
import copy
from decimal import Decimal
import time

from . import arbscan
from .leagues import LEAGUES, code_for_name
from .oddsapi import gemini_blocked, gemini_reviewed, groups
from .oddsfeed import live_book

REFRESH_SECONDS = 20
FAST_SECONDS = 5  # With a live ProphetX stream: no ProphetX calls between snapshots.
MAX_SCAN_AGE = 3 * 3600  # Past this the game list itself is too old to reuse.
DIRECT = ('kalshi', 'polymarket_us', 'novig')
SPORTS = {'basketball_nba': 'nba', 'icehockey_nhl': 'nhl', 'americanfootball_nfl': 'nfl'}
MATCH_WINDOW = 3 * 3600
FREE_SPORTS = ('basketball_nba', 'icehockey_nhl')  # Leagues ProphetX direct reads.


class FreeRefresh:
    def __init__(self, tracker, clock=time.time):
        self.tracker, self.clock = tracker, clock
        self.last_at = 0.0
        self.stats = {}

    def scan_usable(self, now):
        t = self.tracker
        return bool(getattr(t, 'last_events', None)) and now - t.last_scan_at <= MAX_SCAN_AGE

    def free_mode(self):
        """No recent scan needed: ProphetX's own game list is the starting point."""
        s = self.tracker.settings
        return s.prophetx_direct and 'prophetx' in s.bet_venues

    def interval(self, now):
        stream = getattr(self.tracker, 'prophetx_stream', None)
        return FAST_SECONDS if stream is not None and stream.live(now) else REFRESH_SECONDS

    def due(self, now):
        return now - self.last_at >= self.interval(now) and (self.scan_usable(now) or self.free_mode())

    def run(self, live_report=None):
        """Returns (alert-ready arbs, every qualifying arb). Empty when not due."""
        now = self.clock()
        if not self.due(now):
            return [], []
        self.last_at = now
        t, s = self.tracker, self.tracker.settings
        scanned = self.scan_usable(now)
        events, errors = (copy.deepcopy(t.last_events) if scanned else []), {}
        if self.free_mode():
            t.add_prophetx(events, errors, sport_keys=FREE_SPORTS, add_missing=True)
        direct = overlay_direct(events, live_report, s.bet_venues) if live_report else 0
        if getattr(t, 'gemini_stream', None) is not None:
            t.refresh_gemini(events, errors)
        alerts, found = find_arbs(t, events, self.clock())
        stream = getattr(t, 'prophetx_stream', None)
        self.stats = {'at': now, 'mode': 'scan' if scanned else 'free', 'games': len(events),
                      'prophetx': t.prophetx_stats, 'direct_games': direct, 'arbs': len(found),
                      'errors': errors, 'every_seconds': self.interval(now),
                      'prophetx_stream': dict(stream.status) if stream is not None else None,
                      'gemini': t.gemini_stats if getattr(t, 'gemini_stream', None) is not None else None}
        return alerts, found


def find_arbs(tracker, events, now):
    s, limits = tracker.settings, tracker.limits
    try:
        found, _ = groups(events, s)
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return [], []
    scan = s.scan_settings()
    reviewed = gemini_reviewed(events)
    alerts, candidates = [], []
    for g in found:
        arb = arbscan.find_arb(g, scan, limits.max_cost, now)
        if arb is None or not arbscan.qualifies(arb, limits.min_profit, limits.min_roi):
            continue
        candidates.append(arb)
        if not s.alerts:
            continue
        if gemini_blocked(arb, g, reviewed, now):  # Gemini rules unreviewed here: no alert.
            alerts.extend(tracker._arb_without_gemini(g, scan, now))
        else:
            alerts.append(arb)
    return alerts, candidates


def overlay_direct(events, report, bet_venues) -> int:
    """Put direct-feed Kalshi/Polymarket US/Novig moneylines on matching scan games."""
    games = _direct_games(report)
    matched = 0
    for ev in events:
        league = LEAGUES.get(SPORTS.get(ev.get('sport_key')))
        if league is None:
            continue
        names = {code_for_name(league, ev.get(k)): ev.get(k) for k in ('home_team', 'away_team')}
        if None in names or len(names) != 2:
            continue
        start = _start(ev)
        hits = [g for g in games.get((league.key, frozenset(names)), [])
                if start is not None and abs(g['start_at'] - start) <= MATCH_WINDOW]
        if len(hits) != 1:
            continue  # None, or two games for one matchup: don't guess.
        g = hits[0]
        teams = [names[g['yes_team']], names[g['no_team']]]
        books = {b.get('key'): b for b in ev.setdefault('bookmakers', []) if isinstance(b, dict)}
        for venue, (asks, at) in _asks(g).items():
            if venue not in bet_venues:
                continue
            book = live_book(venue, asks, at, teams)
            if book is None:
                continue
            for o in book['markets'][0]['outcomes']:
                o['price'] = str(o['price'])
                o['bet_limit'] = _dollars(asks, 'yes' if o['name'] == teams[0] else 'no')
            old = books.get(venue)
            if old is not None:  # Keep its other markets, replace the moneyline.
                old['markets'] = [m for m in old.get('markets') or [] if m.get('key') != 'h2h'] + book['markets']
                old['last_update'] = book['last_update']
            else:
                ev['bookmakers'].append(book)
        matched += 1
    return matched


def _direct_games(report):
    out = {}
    for g in (report or {}).get('games') or []:
        league = str(g.get('match_version', 'nba_identity_v1')).split('_', 1)[0]
        if g.get('yes_team') and g.get('no_team') and g.get('start_at'):
            out.setdefault((league, frozenset((g['yes_team'], g['no_team']))), []).append(g)
    return out


def _asks(g):
    at = g.get('evaluated_at')
    out = {v: (q.get('asks'), q.get('received_at') or at) for v, q in (g.get('quotes') or {}).items()
           if v in DIRECT and q.get('asks')}
    nv = g.get('novig') or {}
    if nv.get('asks'):
        out['novig'] = (nv['asks'], nv.get('received_at') or at)
    return out


def _dollars(asks, side):
    """The direct feed's depth is in $1 contracts; a bet limit is dollars staked."""
    a = (asks or {}).get(side) or {}
    try:
        return str((Decimal(str(a.get('quantity') or 0)) * Decimal(str(a.get('price')))).quantize(Decimal('0.01')))
    except (TypeError, ValueError, ArithmeticError):
        return '0'


def _start(ev):
    from .oddsfeed import parse_iso
    try:
        return parse_iso(ev['commence_time'])
    except (KeyError, ValueError, TypeError):
        return None
