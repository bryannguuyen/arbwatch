"""Versioned NBA normal-settlement review. Cancellation risk is never waived.

Only exact reviewed text templates qualify for CONDITIONAL opportunities.
Changes or extra clauses invalidate the review instead of trusting keywords.
"""
from datetime import datetime, timedelta, timezone
import hashlib

from .discovery import Match, TEAMS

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
    sides = {s['team']['abbreviation']: s['team'] for s in p['marketSides']}
    away, home = p['slug'].split('-')[2:4]
    # Both LA franchises use "LA" in the venue's text, while their structured
    # IDs remain distinct. The validated nickname prevents mixing the teams.
    def label(abbreviation):
        prefix = 'LA' if abbreviation in ('lal', 'lac') else abbreviation.upper()
        return f'{prefix} {sides[abbreviation]["safeName"]}'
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
    values = (primary, k['rules_secondary'], description)
    return tuple(hashlib.sha256(' '.join(v.split()).encode()).hexdigest() for v in values)


def review(match: Match, policy: str) -> list[str]:
    if policy == 'strict':
        return ['independent_fair_price_settlement']
    if policy != 'conditional':
        return ['unknown_alert_policy']
    try:
        if template_hashes(match) != REVIEWED:
            return ['rules_changed_or_unreviewed']
    except (KeyError, ValueError, TypeError, AttributeError):
        return ['rules_changed_or_unreviewed']
    return []
