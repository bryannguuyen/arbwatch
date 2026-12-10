"""Gemini Predictions game winners, read from Gemini's public REST API (no key, read only).

Gemini runs its own CFTC exchange (Gemini Titan), so its prices can differ from Kalshi,
Polymarket US and Novig. arbwatch adds its game-winner asks as a "gemini" bookmaker on
the matching Odds API games at each scan, so arbs and +EV include it for free.

Fail closed: only two-team games with both sides open and priced; football and
anything with a draw stay out until their tie rules are reviewed; Gemini legs never
send phone alerts (settlement rules unreviewed). REST prices carry no size.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import re
import urllib.parse

BASE = 'https://api.gemini.com/v1/prediction-markets/events'
PAGE = 4  # Each game carries its nested spreads/totals/props: up to ~450 KB, under the 2 MB cap.
MAX_PAGES = 40  # Per league, per scan.
MATCH_WINDOW = 3 * 3600  # Seconds between Gemini's and the Odds API's start times.
SPORTS = {'basketball', 'baseball', 'hockey'}  # No ties in these game-winner markets.
# Odds API sport key -> Gemini ticker prefix (the search finds it). Football waits for a tie-rule review.
LEAGUES = {'basketball_nba': 'NBA', 'basketball_ncaab': 'NCAAM', 'icehockey_nhl': 'NHL', 'baseball_mlb': 'MLB'}


def parse_time(text):
    try:
        return datetime.fromisoformat(str(text).replace('Z', '+00:00')).astimezone(timezone.utc).timestamp()
    except ValueError:
        return None


def _price(value):
    try:
        p = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return p if p.is_finite() and 0 < p < 1 else None


def games(data) -> list[dict]:
    """Two-team game winners: {'home', 'away', 'start', 'asks': {team: best ask}, 'ticker'}."""
    out = []
    for e in (data or {}).get('data') or []:
        try:
            sm = e.get('sportsMarket') or {}
            if e.get('status') != 'active' or sm.get('type') != 'moneyline' or sm.get('sport') not in SPORTS:
                continue
            names = {p['side']: p['name'] for p in e.get('participants') or []}
            contracts = e.get('contracts') or []
            if set(names) != {'home', 'away'} or len(contracts) != 2:
                continue
            by_side = {c.get('sportsSide'): c for c in contracts}
            if set(by_side) != {'home', 'away'} or any(c.get('status') != 'active' or c.get('marketState') != 'open'
                                                        for c in contracts):
                continue
            asks = {}
            for side, other in (('home', 'away'), ('away', 'home')):
                # Backing a team: its Yes, or the other team's No (same payout).
                buys = [_price(by_side[side]['prices']['buy'].get('yes')), _price(by_side[other]['prices']['buy'].get('no'))]
                buys = [b for b in buys if b is not None]
                if buys:
                    asks[names[side]] = min(buys)
            start = parse_time(e.get('startTime'))
            if len(asks) == 2 and start is not None:
                out.append({'home': names['home'], 'away': names['away'], 'start': start, 'asks': asks,
                            'ticker': e.get('ticker')})
        except (AttributeError, KeyError, TypeError):
            continue
    return out


def fetch_games(fetch, sport_keys) -> list[dict]:
    """fetch(url) -> parsed JSON. Active game winners for the scanned leagues, bounded pages."""
    found = []
    for sport in dict.fromkeys(sport_keys):
        token = LEAGUES.get(sport)
        for page in range(MAX_PAGES if token else 0):
            query = urllib.parse.urlencode({'status': 'active', 'category': 'Sports', 'sports_market_type': 'moneyline',
                                            'search': token, 'limit': PAGE, 'offset': page * PAGE})
            data = fetch(f'{BASE}?{query}')
            found += [g for g in games(data) if str(g['ticker'] or '').startswith(token + '-')]
            total = ((data or {}).get('pagination') or {}).get('total')
            if not isinstance(total, int) or (page + 1) * PAGE >= total:
                break
    # Pages can shift while we read them: keep one copy of each game.
    return list({g['ticker'] or id(g): g for g in found}.values())


def norm(name):
    return re.sub(r'[^a-z0-9]', '', str(name).lower())


def attach(events: list, found: list, now: float) -> int:
    """Add a 'gemini' h2h bookmaker to each Odds API game with the same two teams and a
    start time within MATCH_WINDOW. Returns how many games matched."""
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    index = {}
    for g in found:
        index.setdefault(frozenset((norm(g['home']), norm(g['away']))), []).append(g)
    matched = 0
    for ev in events:
        try:
            if any(b.get('key') == 'gemini' for b in ev.get('bookmakers') or []):
                continue
            start = parse_time(ev['commence_time'])
            teams = {norm(ev['home_team']): ev['home_team'], norm(ev['away_team']): ev['away_team']}
            cands = [g for g in index.get(frozenset(teams), [])
                     if start is not None and abs(g['start'] - start) <= MATCH_WINDOW]
        except (KeyError, TypeError, AttributeError):
            continue
        if len(cands) != 1:
            continue  # None, or two Gemini games for one matchup: don't guess.
        g = cands[0]
        outcomes = [{'name': teams[norm(team)], 'price': str(1 / ask)} for team, ask in g['asks'].items()]
        ev.setdefault('bookmakers', []).append({'key': 'gemini', 'title': 'Gemini', 'last_update': stamp, 'markets': [
            {'key': 'h2h', 'last_update': stamp, 'outcomes': outcomes}]})
        matched += 1
    return matched


def public_fetch(url):
    from .marketdata import get_public  # Same bounded, timed-out, allow-listed GET as the other feeds.
    return get_public(url).json()
