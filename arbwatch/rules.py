"""Versioned NBA/NHL/NFL normal-settlement review. Cancellation risk is never waived.

Only exact reviewed text templates qualify for CONDITIONAL opportunities.
Changes or extra clauses invalidate the review instead of trusting keywords.
"""
from datetime import datetime, timedelta, timezone
import hashlib

from .discovery import Match
from .leagues import LEAGUES

MONTH_NAMES = ('January', 'February', 'March', 'April', 'May', 'June',
               'July', 'August', 'September', 'October', 'November', 'December')
PROFILE = 'nba_normal_settlement_2026_11_14_v1'
# Hashes of whitespace-normalized templates after replacing only the validated
# game participants and scheduled date/time. Reviewed against official rules.
REVIEWED = (
    '1b2ff5c791ae78962a2bff000b52fb71a374df883b3c9c19966b93cbaa3fcbe9',
    '9a5e40e96a1f8ff668e1eeeeffe790bc11dc2ffb2e21fb29299b8acc0b0ba3f6',
    'cded5a66f7a52ad14ab3255cbb6094106441a631c8b2c4cc96f2757a6cccde52',
)
# Every reviewed (Kalshi primary, Kalshi secondary, Polymarket description) template, by league.
# Dec 8, 2026 re-review: Kalshi dropped "Pro Basketball" and names the teams in the postponement
# clause; Polymarket says "48 hours" instead of "two days". Same normal-settlement meaning:
# official winner incl. overtime (and NHL shootout); not played within 48h -> fair price.
REVIEWED_BY_LEAGUE = {
    'nba': {REVIEWED, (
        '1b2ff5c791ae78962a2bff000b52fb71a374df883b3c9c19966b93cbaa3fcbe9',
        '209e8f8718dad52efa6070622c0f25a818de2af0435e23b2675710de6cd96949',
        '8b1c5d7703eb1eb3c91232714ce47e77adb7b11c9e91a3d0abb192da1a38e22f')},
    # NFL ties: both venues pay $0.50 per side, so a Kalshi/Polymarket pair still returns $1.
    'nfl': {(
        'ad7a62cd7764d0e4ddb942a81411170d2dbfa45c003f7d78d0f1feededd5b885',
        '134eb7dfa6bae7f9cf238e6922d3ffab71f28b4d61a4b6b058881cfabe2ef45b',
        '640101d4b78951bc92785ce8c84cefaf2cdb30f0f979377fb55395cc5fda00df')},
    'nhl': {(
        '89ed2178ab76132b5add77758dbfad2f1c08fe10f523a8717ececfb6ebaa96d3',
        'a1af6f132837aaecb814329f3052f52ccd251636fa42eb4ae0ace9aba8794d22',
        'f8993fdfb2aac1ca0eeac1b8c2f40dba517b208b98c1d8cc5be291157ada4969')},
}


def eastern_time(seconds):
    utc = datetime.fromtimestamp(seconds, timezone.utc)
    if not 2007 <= utc.year <= 2099:
        raise ValueError('Unsupported Eastern calendar rules')
    march = datetime(utc.year, 3, 1, 7, tzinfo=timezone.utc)
    november = datetime(utc.year, 11, 1, 6, tzinfo=timezone.utc)
    dst_start = march + timedelta(days=(6 - march.weekday()) % 7 + 7)
    dst_end = november + timedelta(days=(6 - november.weekday()) % 7)
    return utc - timedelta(hours=4 if dst_start <= utc < dst_end else 5)


def template_hashes(match: Match):
    k, p = match.kalshi, match.polymarket
    et = eastern_time(match.start_at)
    if et.date().isoformat() != match.key.split(':')[1]:
        raise ValueError('Eastern game date mismatch')
    day = f'{MONTH_NAMES[et.month - 1][:3]} {et.day}, {et.year}'
    pm_start = (f'{MONTH_NAMES[et.month - 1]} {et.day}, {et.year} at '
                f'{et.hour % 12 or 12}:{et.minute:02d}{"AM" if et.hour < 12 else "PM"} ET')
    league = LEAGUES[getattr(match, 'league', 'nba')]
    TEAMS = league.teams
    sides = {s['team']['abbreviation']: s['team'] for s in p['marketSides']}
    away, home = p['slug'].split('-')[2:4]
    # The venue's text prefix per team (e.g. both LA NBA teams read "LA"); the
    # validated team name after it keeps teams apart.
    def label(abbreviation):
        name = sides[abbreviation][league.poly_name_field]
        if not league.poly_prefix:
            return name
        return f'{league.poly_labels.get(abbreviation, abbreviation.upper())} {name}'
    teams = f'{label(away)} vs {label(home)}'
    kalshi_teams = f'{TEAMS[away][1]} vs {TEAMS[home][1]}'
    selected = next(city for code, city in TEAMS.values() if code == match.long_team)
    primary = k['rules_primary']
    if not primary.startswith(f'If {selected} wins the {kalshi_teams} '):
        raise ValueError('Kalshi rule selection does not match this game')
    primary = primary.replace(f'If {selected} wins', 'If {SELECTED} wins', 1)
    primary = primary.replace(kalshi_teams, '{TEAMS}', 1).replace(day, '{DATE}', 1)
    description = p['description']
    if teams not in description or pm_start not in description:
        raise ValueError('Polymarket rules disagree with the scheduled game')
    description = description.replace(teams, '{TEAMS}', 1).replace(pm_start, '{START}', 1)
    # Newer Kalshi texts repeat the teams (and NFL the date) in the secondary rules.
    secondary = k['rules_secondary'].replace(kalshi_teams, '{TEAMS}').replace(day, '{DATE}')
    values = (primary, secondary, description)
    return tuple(hashlib.sha256(' '.join(v.split()).encode()).hexdigest() for v in values)


def review(match: Match, policy: str) -> list[str]:
    if policy == 'strict':
        return ['independent_fair_price_settlement']
    if policy != 'conditional':
        return ['unknown_alert_policy']
    try:
        if template_hashes(match) not in REVIEWED_BY_LEAGUE.get(getattr(match, 'league', 'nba'), ()):
            return ['rules_changed_or_unreviewed']
    except (KeyError, ValueError, TypeError, AttributeError):
        return ['rules_changed_or_unreviewed']
    return []
