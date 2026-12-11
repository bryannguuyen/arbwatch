"""Results report: the paper ledger broken down so you can see what actually works.

`python -m arbwatch report` prints it; the board's "Results" page shows the same thing.
Everything is paper (fake money). "Suspect" arbs (a return over 8%, almost always a stale
price, like Gemini's last-trade prices on Dec 10) are counted apart so they can't
inflate the clean numbers.
"""
from datetime import datetime, timezone
from decimal import Decimal

from .leagues import LEAGUES, code_for_name
from .oddsapi import VENUE_NAMES

SUSPECT_ROI = Decimal('0.08')
SPORT_NAMES = {'basketball_nba': 'NBA', 'icehockey_nhl': 'NHL', 'americanfootball_nfl': 'NFL',
               'basketball_ncaab': 'NCAAB', 'baseball_mlb': 'MLB'}
PLACED = ('open', 'settled')


def _d(value) -> Decimal:
    try:
        return Decimal(str(value))
    except (ArithmeticError, ValueError):
        return Decimal(0)


def league(t) -> str:
    """League from the stored sport, else from the team names in the title."""
    if t.get('sport'):
        return SPORT_NAMES.get(t['sport'], t['sport'])
    teams = str(t.get('title') or '').replace(' vs ', ' @ ').split(' @ ')
    hits = [lg.name for lg in LEAGUES.values()
            if len(teams) == 2 and all(code_for_name(lg, name.strip()) for name in teams)]
    return hits[0] if len(hits) == 1 else 'Other'  # 'Detroit' is NBA and NHL: don't guess.


def timing(t, settle_hours) -> str:
    start = float(t['settle_at']) - settle_hours * 3600
    return 'In-play' if float(t['created_at']) >= start else 'Pre-game'


def _bucket():
    return {'arbs': 0, 'stake': Decimal(0), 'profit': Decimal(0), 'basis': Decimal(0)}


def _add(table, key, t, stake=None):
    """stake: this app's leg only (by-app table). Return is always profit / whole arb cost."""
    b = table.setdefault(key, _bucket())
    b['arbs'] += 1
    b['stake'] += _d(t['cost']) if stake is None else stake
    b['profit'] += _d(t['profit'])
    b['basis'] += _d(t['cost'])


def _rows(table, names=None) -> list:
    out = []
    for key, b in table.items():
        roi = b['profit'] / b['basis'] if b['basis'] else None
        out.append({'key': key, 'name': (names or {}).get(key, key), 'arbs': b['arbs'],
                    'stake': str(b['stake'].quantize(Decimal('0.01'))),
                    'profit': str(b['profit'].quantize(Decimal('0.01'))),
                    'roi': None if roi is None else str(round(roi, 4))})
    return sorted(out, key=lambda r: (-r['arbs'], -_d(r['stake'])))


def _summary(rows) -> dict:
    staked = sum((_d(t['cost']) for t in rows), Decimal(0))
    profit = sum((_d(t['profit']) for t in rows), Decimal(0))
    return {'arbs': len(rows), 'staked': str(staked.quantize(Decimal('0.01'))),
            'profit': str(profit.quantize(Decimal('0.01'))),
            'roi': str(round(profit / staked, 4)) if staked else None}


def suspect(t) -> bool:
    cost = _d(t['cost'])
    return cost > 0 and _d(t['profit']) / cost > SUSPECT_ROI


def build(trades, settle_hours=3) -> dict:
    placed = [t for t in trades if t['status'] in PLACED]
    clean = [t for t in placed if not suspect(t)]
    tables = {k: {} for k in ('app', 'pair', 'league', 'market', 'timing', 'hour', 'day')}
    for t in clean:
        legs = t.get('legs') or []
        for leg in legs:
            _add(tables['app'], leg['venue'], t, _d(leg.get('stake')))
        _add(tables['pair'], ' + '.join(VENUE_NAMES.get(v, v) for v in sorted({leg['venue'] for leg in legs})), t)
        _add(tables['league'], league(t), t)
        market = str(t.get('market') or '?')
        _add(tables['market'], market[:1].upper() + market[1:], t)
        _add(tables['timing'], timing(t, settle_hours), t)
        local = datetime.fromtimestamp(float(t['created_at']), timezone.utc).astimezone()
        _add(tables['hour'], local.strftime('%H:00'), t)
        _add(tables['day'], local.strftime('%Y-%m-%d'), t)
    total = _summary(placed)
    count = lambda s: sum(t['status'] == s for t in trades)
    return {
        'paper': True,
        'totals': {'placed': len(placed), 'settled': count('settled'), 'open': count('open'),
                   'missed': count('missed'), 'skipped': count('skipped'),
                   'staked': total['staked'], 'profit': total['profit'], 'roi': total['roi']},
        'clean': _summary(clean),
        'suspect': _summary([t for t in placed if suspect(t)]),
        'by_app': _rows(tables['app'], VENUE_NAMES),  # Stake = that app's legs; profit = whole arbs.
        'by_pair': _rows(tables['pair']),
        'by_league': _rows(tables['league']),
        'by_market': _rows(tables['market']),
        'by_timing': _rows(tables['timing']),
        'by_hour': sorted(_rows(tables['hour']), key=lambda r: r['key']),
        'by_day': sorted(_rows(tables['day']), key=lambda r: r['key']),
    }


def _pct(roi) -> str:
    return '—' if roi is None else f'{Decimal(roi) * 100:.1f}%'


def text(r) -> str:
    t, c, s = r['totals'], r['clean'], r['suspect']
    lines = ['Paper results (fake money)',
             f"Placed {t['placed']} (settled {t['settled']}, open {t['open']}), missed {t['missed']}, "
             f"skipped {t['skipped']}",
             f"Clean: {c['arbs']} arb{'' if c['arbs'] == 1 else 's'}, ${c['staked']} staked, ${c['profit']} profit ({_pct(c['roi'])})"]
    if s['arbs']:
        lines.append(f"Suspect (over 8% return, likely stale prices): {s['arbs']} arb{'' if s['arbs'] == 1 else 's'}, ${s['profit']} not counted")
    for title, key in (('By app (legs)', 'by_app'), ('By pair', 'by_pair'), ('By league', 'by_league'),
                       ('By market', 'by_market'), ('Pre-game vs in-play', 'by_timing'), ('By hour', 'by_hour')):
        lines += ['', title]
        lines += [f"  {row['name']:<24} {row['arbs']:>4} arb{'' if row['arbs'] == 1 else 's'}  ${row['stake']:>9}  ${row['profit']:>8}  {_pct(row['roi'])}"
                  for row in r[key]] or ['  (none yet)']
    return '\n'.join(lines)
