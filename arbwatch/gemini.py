"""Gemini Predictions game winners, read from Gemini's public REST API (no key, read only).

Gemini runs its own CFTC exchange (Gemini Titan), so its prices can differ from Kalshi,
Polymarket US and Novig. arbwatch adds its game-winner asks, plus full-game spreads and
totals on the lines other books post, as a "gemini" bookmaker on the matching Odds API
games at each scan, so arbs and +EV include it for free. Only .5 lines (no pushes).

Fail closed: pregame only (REST prices lag live games); only prices backed by a resting
order (bestAsk / bestBid; prices.buy falls back to the last trade on an empty book);
only two-team games with both sides open and priced; football and
anything with a draw stay out until their tie rules are reviewed. REST prices carry no size.

Alerts: only NBA/NHL pregame game winners whose terms file and wording match the
Win/Lose class rules reviewed on Dec 11, 2026 (final score incl. overtime/shootout,
postponed games stay open, cancelled -> last fair price, like Kalshi/Polymarket).
A new terms file, other wording, spreads/totals and other leagues stay paper-only.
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
_TERMS = 'https://assets.gemini.com/predictions/terms_and_conditions/Terms_and_Conditions_'
REVIEWED_TERMS = {  # Ticker prefix -> the exact class terms file read on Dec 11, 2026.
    'NBA': _TERMS + 'NBA_Win_Lose_Class_925aa13e-b255-4ef8-85e0-534a6f0a9012.pdf',
    'NHL': _TERMS + 'NHL_Win_Lose_Class_f11866d9-f4df-4a25-b727-a0d488f72f5d.pdf',
}
REVIEWED_TEXT = re.compile(r'^If .+ wins the Pro (Basketball|Hockey) game between .+ originally scheduled for ')
REVIEWED_FLAG = 'gemini_h2h_reviewed'  # Set on an Odds API event whose Gemini winner terms are reviewed.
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


def book_asks(contract):
    """(yes ask, no ask) backed by a resting order, else None for that side.

    Gemini's prices.buy falls back to the last trade price when a side of the book is
    empty (common late in live games), which looks like a real ask but can't be bought.
    Only bestAsk (buy Yes) and bestBid (buy No at 1 - bid) are real orders."""
    prices = (contract or {}).get('prices') or {}
    yes = _price(prices.get('bestAsk'))
    bid = _price(prices.get('bestBid'))
    return yes, (None if bid is None else 1 - bid)


def _text(node) -> str:
    """Plain text of Gemini's rich-text description (or a plain string)."""
    if isinstance(node, str):
        return node
    if isinstance(node, dict):
        return str(node.get('value') or '') + ''.join(_text(c) for c in node.get('content') or [])
    return ''


def reviewed(event) -> bool:
    """True only when every contract carries the reviewed terms file and wording."""
    url = REVIEWED_TERMS.get(str(event.get('ticker') or '').split('-')[0])
    contracts = event.get('contracts') or []
    return bool(url and contracts) and all(
        c.get('termsAndConditionsUrl') == url and REVIEWED_TEXT.match(_text(c.get('description')).strip())
        for c in contracts)


def alertable(group, reviewed_ids, now) -> bool:
    """May an arb with a Gemini leg on this market send a phone alert?"""
    return group.market == 'h2h' and group.event_id in reviewed_ids and now < group.commence_at


def _live_prices(contracts, live):
    """Contracts with stream prices in place of REST ones, and whether all had one."""
    if live is None:
        return contracts, False
    out, fresh = [], True
    for c in contracts:
        q = live(c.get('instrumentSymbol')) if isinstance(c, dict) else None
        if q is None:
            fresh = False
            out.append(c)
        else:
            bid, ask = q
            out.append({**c, 'prices': {'bestBid': bid, 'bestAsk': ask}})
    return out, fresh


def games(data, live=None) -> list[dict]:
    """Two-team game winners: {'home', 'away', 'start', 'asks': {team: best ask}, 'ticker'}.

    live(symbol) -> (best bid, best ask) or None: a GeminiStream's prices replace the REST
    ones, and a game whose two contracts both have one is marked 'live' (in-play OK)."""
    out = []
    for e in (data or {}).get('data') or []:
        try:
            sm = e.get('sportsMarket') or {}
            if e.get('status') != 'active' or sm.get('type') != 'moneyline' or sm.get('sport') not in SPORTS:
                continue
            names = {p['side']: p['name'] for p in e.get('participants') or []}
            contracts, fresh = _live_prices(e.get('contracts') or [], live)
            if set(names) != {'home', 'away'} or len(contracts) != 2:
                continue
            by_side = {c.get('sportsSide'): c for c in contracts}
            if set(by_side) != {'home', 'away'} or any(c.get('status') != 'active' or c.get('marketState') != 'open'
                                                        for c in contracts):
                continue
            asks = {}
            for side, other in (('home', 'away'), ('away', 'home')):
                # Backing a team: its Yes, or the other team's No (same payout).
                buys = [book_asks(by_side[side])[0], book_asks(by_side[other])[1]]
                buys = [b for b in buys if b is not None]
                if buys:
                    asks[names[side]] = min(buys)
            start = parse_time(e.get('startTime'))
            if len(asks) == 2 and start is not None:
                aliases = {}
                for side, c in by_side.items():
                    for key in (c.get('label'), c.get('abbreviatedName')):
                        aliases[norm(key)] = names[side]
                for p in e.get('participants') or []:
                    aliases[norm(p.get('abbreviation'))] = aliases[norm(p['name'])] = p['name']
                out.append({'home': names['home'], 'away': names['away'], 'start': start, 'asks': asks,
                            'ticker': e.get('ticker'), 'reviewed': reviewed(e), 'live': fresh,
                            'lines': lines(e.get('events') or [], aliases, names)})
        except (AttributeError, KeyError, TypeError):
            continue
    return out


SPREAD = re.compile(r'^(.+?) wins by more than ')


def _half(value):
    """A .5 line, or None: whole lines lose on the exact number here but push at sportsbooks."""
    try:
        v = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return v if v.is_finite() and v > 0 and v % 1 == Decimal('0.5') else None


def lines(nested, aliases, names) -> dict:
    """Full-game spreads and totals from a game's nested markets, as asks:
    spreads {(team, point): ask}, totals {('Over'|'Under', point): ask}."""
    out = {'spreads': {}, 'totals': {}}
    other = {names['home']: names['away'], names['away']: names['home']}

    def put(table, key, ask):
        if ask is not None and (key not in table or ask < table[key]):
            table[key] = ask
    for n in nested:
        sm = (n or {}).get('sportsMarket') or {}
        kind = {'spread': 'spreads', 'total': 'totals'}.get(sm.get('type'))
        if not kind or n.get('status') != 'active' or (sm.get('scope') or {}).get('type') != 'full_contest':
            continue
        for c in n.get('contracts') or []:
            try:
                strike = c.get('strike') or {}
                v = _half(strike.get('value'))
                if strike.get('type') != 'over' or v is None or c.get('status') != 'active' or c.get('marketState') != 'open':
                    continue
                yes, no = book_asks(c)
                if kind == 'totals':
                    put(out['totals'], ('Over', v), yes)
                    put(out['totals'], ('Under', v), no)
                    continue
                m = SPREAD.match(str(c.get('label') or ''))
                team = aliases.get(norm(m.group(1))) if m else None
                if team is None:
                    continue  # Can't tell which team: skip rather than guess.
                put(out['spreads'], (team, -v), yes)
                put(out['spreads'], (other[team], v), no)
            except (AttributeError, KeyError, TypeError):
                continue
    return out


def fetch_pages(fetch, sport_keys) -> list:
    """fetch(url) -> parsed JSON. [(league token, page)] of active game winners, bounded."""
    out = []
    for sport in dict.fromkeys(sport_keys):
        token = LEAGUES.get(sport)
        for page in range(MAX_PAGES if token else 0):
            query = urllib.parse.urlencode({'status': 'active', 'category': 'Sports', 'sports_market_type': 'moneyline',
                                            'search': token, 'limit': PAGE, 'offset': page * PAGE})
            data = fetch(f'{BASE}?{query}')
            out.append((token, data))
            total = ((data or {}).get('pagination') or {}).get('total')
            if not isinstance(total, int) or (page + 1) * PAGE >= total:
                break
    return out


def from_pages(pages, live=None) -> list[dict]:
    found = []
    for token, data in pages:
        found += [g for g in games(data, live) if str(g['ticker'] or '').startswith(token + '-')]
    # Pages can shift while we read them: keep one copy of each game.
    return list({g['ticker'] or id(g): g for g in found}.values())


def fetch_games(fetch, sport_keys) -> list[dict]:
    return from_pages(fetch_pages(fetch, sport_keys))


def symbols(pages) -> list[str]:
    """instrumentSymbol of every game-winner contract in these pages (what the stream watches)."""
    out = []
    for _, data in pages:
        for e in (data or {}).get('data') or [] if isinstance(data, dict) else []:
            for c in (e.get('contracts') or []) if isinstance(e, dict) else []:
                sym = c.get('instrumentSymbol') if isinstance(c, dict) else None
                if isinstance(sym, str):
                    out.append(sym)
    return out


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
        in_play = g['start'] <= now
        if in_play and not g.get('live'):
            continue  # In play: Gemini's REST prices lag live games. Only stream prices count.
        markets = [{'key': 'h2h', 'last_update': stamp,
                    'outcomes': [{'name': teams[norm(team)], 'price': str(1 / ask)} for team, ask in g['asks'].items()]}]
        posted = posted_lines(ev)
        for key in () if in_play else ('spreads', 'totals'):  # Lines come from REST only.
            outcomes = [{'name': teams.get(norm(name), name), 'price': str(1 / ask), 'point': str(point)}
                        for (name, point), ask in sorted((g.get('lines') or {}).get(key, {}).items())
                        if (norm(name) if key == 'spreads' else name, point) in posted[key]]
            if outcomes:
                markets.append({'key': key, 'last_update': stamp, 'outcomes': outcomes})
        if g.get('reviewed'):
            ev[REVIEWED_FLAG] = True
        ev.setdefault('bookmakers', []).append({'key': 'gemini', 'title': 'Gemini', 'last_update': stamp, 'markets': markets})
        matched += 1
    return matched


def posted_lines(ev) -> dict:
    """The spread and total lines other books post for this game; Gemini adds only those."""
    out = {'spreads': set(), 'totals': set()}
    for b in ev.get('bookmakers') or []:
        for m in b.get('markets') or []:
            if m.get('key') not in out:
                continue
            for o in m.get('outcomes') or []:
                try:
                    point = Decimal(str(o['point']))
                except (KeyError, InvalidOperation, ValueError):
                    continue
                name = norm(o.get('name')) if m['key'] == 'spreads' else o.get('name')
                out[m['key']].add((name, point))
    return out


def public_fetch(url):
    from .marketdata import get_public  # Same bounded, timed-out, allow-listed GET as the other feeds.
    return get_public(url).json()
