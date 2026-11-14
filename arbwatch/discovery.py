"""Exact NBA event/side matching for research, NOT settlement equivalence.

No fuzzy title matching. A game must have the same Eastern calendar date and
two known NBA franchises. Unknown shapes and duplicate identities fail closed.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import json
import re

from .marketdata import timestamp
from .models import money

# Polymarket abbreviation -> (Kalshi ticker suffix, displayed city).
TEAMS = {
    'atl': ('ATL', 'Atlanta'), 'bos': ('BOS', 'Boston'),
    'bkn': ('BKN', 'Brooklyn'), 'cha': ('CHA', 'Charlotte'),
    'chi': ('CHI', 'Chicago'), 'cle': ('CLE', 'Cleveland'),
    'dal': ('DAL', 'Dallas'), 'den': ('DEN', 'Denver'),
    'det': ('DET', 'Detroit'), 'gs': ('GSW', 'Golden State'),
    'hou': ('HOU', 'Houston'), 'ind': ('IND', 'Indiana'),
    'lac': ('LAC', 'Los Angeles C'), 'lal': ('LAL', 'Los Angeles L'),
    'mem': ('MEM', 'Memphis'), 'mia': ('MIA', 'Miami'),
    'mil': ('MIL', 'Milwaukee'), 'min': ('MIN', 'Minnesota'),
    'no': ('NOP', 'New Orleans'), 'ny': ('NYK', 'New York'),
    'okc': ('OKC', 'Oklahoma City'), 'orl': ('ORL', 'Orlando'),
    'phi': ('PHI', 'Philadelphia'), 'pho': ('PHX', 'Phoenix'),
    'por': ('POR', 'Portland'), 'sac': ('SAC', 'Sacramento'),
    'sa': ('SAS', 'San Antonio'), 'tor': ('TOR', 'Toronto'),
    'uta': ('UTA', 'Utah'), 'was': ('WAS', 'Washington'),
}
MONTHS = {s: i + 1 for i, s in enumerate(
    ('JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'))}


@dataclass(frozen=True)
class Match:
    key: str
    title: str
    start_at: float
    kalshi: dict
    polymarket: dict
    long_team: str
    short_team: str
    rules_fingerprint: str


def rule_fingerprint(k: dict, p: dict) -> str:
    values = [k.get('rules_primary'), k.get('rules_secondary'),
              p.get('description'), p.get('gameStartTime')]
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def rule_blockers(k: dict, p: dict) -> list[str]:
    text = (str(k.get('rules_secondary', '')) + ' ' + str(p.get('description', ''))).lower()
    if 'fair price' in text or 'fair market price' in text:
        return ['independent_fair_price_settlement']
    return ['settlement_equivalence_unverified']


def kalshi_identity(m: dict):
    if (m.get('market_type') != 'binary' or m.get('status') != 'active'
            or money(m.get('notional_value_dollars')) != 1):
        raise ValueError('Not an active $1 binary market')
    match = re.fullmatch(r'KXNBAGAME-(\d{2})([A-Z]{3})(\d{2})([A-Z]+)-([A-Z]+)', m['ticker'])
    if not match or m.get('event_ticker') != m['ticker'].rsplit('-', 1)[0]:
        raise ValueError('Unsupported Kalshi NBA identity')
    year, month, day, combined, side = match.groups()
    day = date(2000 + int(year), MONTHS[month], int(day)).isoformat()
    teams = [(a, b) for a, _ in TEAMS.values() for b, _ in TEAMS.values()
             if a != b and a + b == combined]
    if len(teams) != 1 or side not in teams[0]:
        raise ValueError('Ambiguous NBA teams')
    # Require both structured identifier and displayed selection to agree.
    city = next(city for code, city in TEAMS.values() if code == side)
    if m.get('yes_sub_title') != city:
        raise ValueError('Team label disagrees with ticker')
    return (day, tuple(sorted(teams[0])), side)


def polymarket_identity(m: dict):
    if (m.get('sportsMarketType') != 'basketball_team_full_game_winner'
            or m.get('marketType') != 'moneyline' or m.get('active') is not True
            or m.get('closed') is not False or m.get('archived') is not False):
        raise ValueError('Not an active NBA full-game winner')
    match = re.fullmatch(r'aec-nba-([a-z]+)-([a-z]+)-(\d{4}-\d{2}-\d{2})', m['slug'])
    if not match:
        raise ValueError('Unsupported Polymarket US identity')
    first, second, day = match.groups()
    date.fromisoformat(day)
    if first == second or first not in TEAMS or second not in TEAMS:
        raise ValueError('Unknown NBA team')
    sides = m['marketSides']
    if (not isinstance(sides, list) or len(sides) != 2
            or any(type(s.get('long')) is not bool for s in sides)
            or {s['long'] for s in sides} != {True, False}):
        raise ValueError('Expected two unambiguous sides')
    by_side = {}
    for s in sides:
        team = s['team']
        abbreviation = team['abbreviation']
        if (team.get('league') != 'nba' or abbreviation not in (first, second)
                or s.get('identifier') != m['slug'] or s.get('tradable') is not True):
            raise ValueError('Side does not describe this NBA game')
        by_side[s['long']] = TEAMS[abbreviation][0]
    if by_side[True] == by_side[False]:
        raise ValueError('Same team on both sides')
    start = timestamp(m['gameStartTime'])
    # NBA game date in a slug is Eastern. Avoid a platform tzdata dependency:
    # any US Eastern offset must place this timestamp on the stated date.
    from datetime import timedelta
    utc = datetime.fromtimestamp(start, timezone.utc)
    if day not in {(utc - timedelta(hours=h)).date().isoformat() for h in (4, 5)}:
        raise ValueError('Game start disagrees with game date')
    return day, tuple(sorted(by_side.values())), by_side[True], by_side[False], start


def match_nba(kalshi: list[dict], polymarket: list[dict], now: float,
              horizon_hours: float, max_games: int) -> tuple[list[Match], dict]:
    index = defaultdict(list)
    rejected = 0
    for m in kalshi:
        try:
            index[kalshi_identity(m)].append(m)
        except (ValueError, KeyError, TypeError, AttributeError):
            rejected += 1
    potential = defaultdict(list)
    excluded = 0
    for m in polymarket:
        try:
            day, teams, long, short, start = polymarket_identity(m)
            if not now < start <= now + horizon_hours * 3600:
                excluded += 1
                continue
            potential[(day, teams)].append((m, long, short, start))
        except (ValueError, KeyError, TypeError, AttributeError):
            rejected += 1
    matches = []
    ambiguous = 0
    for (day, teams), choices in potential.items():
        if len(choices) != 1:
            ambiguous += 1
            continue
        p, long, short, start = choices[0]
        ks = index.get((day, teams, long), [])
        if len(ks) != 1:
            if ks:
                ambiguous += 1
            continue
        k = ks[0]
        matches.append(Match(f'nba:{day}:{teams[0]}:{teams[1]}',
                             f'{long} vs {short} ({day})', start, k, p, long, short,
                             rule_fingerprint(k, p)))
    matches.sort(key=lambda m: (m.start_at, m.key))
    return matches[:max_games], {
        'matched_games_available': len(matches), 'excluded_by_window': excluded,
        'rejected_identities': rejected, 'ambiguous_games': ambiguous,
        'games_over_limit': max(0, len(matches) - max_games),
    }
