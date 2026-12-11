"""Self-tuning: the pilot's guesses replaced by what shadow mode actually measured.

The pilot started from estimates (each leg fills 87% pregame / 71% live, fills lose 0.5% /
1%). Shadow mode rechecks real arbs a few seconds after they were found. From those
rechecks this works out, separately for pregame and live:

- leg fill: share of legs still offered at (nearly) the price we saw,
- slippage: how much worse the price got on legs that were still there,
- miss rate (for [paper]): share of arbs no longer an arb.

Guardrails, so a small or odd sample can't swing the bot:
- Only the shortest recheck delay counts (closest to how fast a bot acts).
- Each number is a blend: n / (n + PRIOR_WEIGHT) of the measurement and the rest of the
  old estimate, so 30 rechecks move it halfway and it takes hundreds to fully trust them.
- Fewer than MIN_SAMPLES rechecks: no change at all.
- Results are clamped to sane ranges (LIMITS).
- Unwind cost isn't measurable from rechecks, so it keeps its estimate.

`python -m arbwatch tune` writes data/tuning.json and shows old vs new. `run` re-tunes on
start and every hour; the pilot uses the file when [pilot] self_tune = true (the default).
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sqlite3

MIN_SAMPLES = 10
PRIOR_WEIGHT = 30
TOLERANCE = Decimal('0.005')  # A price within 0.5% of the one we saw still counts as there.
LIMITS = {'leg_fill': (0.30, 0.98), 'slippage': (0.0, 0.05), 'miss_rate': (0.05, 0.90)}
VERSION = 1


def _d(text):
    try:
        out = Decimal(str(text))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return out if out.is_finite() and out > 1 else None


def _rows(path: Path):
    if not Path(path).exists():
        return []
    db = sqlite3.connect(path)
    try:
        return db.execute('SELECT delay, live, still_arb, legs_found, legs_now, error FROM shadow_checks').fetchall()
    except sqlite3.Error:
        return []
    finally:
        db.close()


def measure(rows) -> dict:
    """{'pregame'|'live': {'n', 'delay', 'leg_fill', 'slippage', 'miss_rate'}} from raw rechecks."""
    out = {}
    for live in (False, True):
        mine = [r for r in rows if bool(r[1]) == live and not r[5]]
        if not mine:
            continue
        delay = min(r[0] for r in mine)
        mine = [r for r in mine if r[0] == delay]
        legs = there = 0
        drops = []
        for _, _, _, found, now, _ in mine:
            try:
                found, now = json.loads(found), json.loads(now)
            except (TypeError, ValueError):
                continue
            for a, b in zip(found, now):
                a, b = _d(a), _d(b)
                if a is None:
                    continue
                legs += 1
                if b is not None and b >= a * (1 - TOLERANCE):
                    there += 1
                if b is not None:
                    drops.append(max(Decimal(0), (a - b) / a))
        out['live' if live else 'pregame'] = {
            'n': len(mine), 'delay': delay,
            'leg_fill': float(there / legs) if legs else None,
            'slippage': float(sum(drops) / len(drops)) if drops else None,
            'miss_rate': 1 - sum(r[2] for r in mine) / len(mine)}
    return out


def blend(old: float, measured, n: int, name: str) -> float:
    if measured is None or n < MIN_SAMPLES:
        return old
    w = n / (n + PRIOR_WEIGHT)
    low, high = LIMITS[name]
    return round(min(high, max(low, w * measured + (1 - w) * old)), 4)


def tune(shadow_path: Path, priors: dict, now: float) -> dict:
    """priors: {'pregame'|'live': {'leg_fill', 'slippage', 'miss_rate'}} (the current estimates)."""
    measured = measure(_rows(shadow_path))
    out = {'version': VERSION, 'updated_at': now, 'measured': measured, 'rates': {}}
    for timing, prior in priors.items():
        m = measured.get(timing, {})
        n = m.get('n', 0)
        out['rates'][timing] = {name: blend(prior[name], m.get(name), n, name) for name in prior}
        out['rates'][timing]['n'] = n
    return out


def save(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=2), encoding='utf-8')
    tmp.replace(path)


def load(path: Path, max_age_days=14, now=None):
    """Tuned rates, or None when missing, unreadable, from another version, or stale."""
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get('version') != VERSION or not isinstance(data.get('rates'), dict):
        return None
    if now is not None and not 0 <= now - float(data.get('updated_at') or 0) <= max_age_days * 86400:
        return None
    for timing in data['rates'].values():
        for name, (low, high) in LIMITS.items():
            if name in timing and not (isinstance(timing[name], (int, float)) and low <= timing[name] <= high):
                return None
    return data


def describe(old: dict, new: dict) -> str:
    lines = ['Self-tuning from shadow-mode rechecks (pilot uses these; [paper] lines are suggestions):']
    for timing in ('pregame', 'live'):
        m = new['measured'].get(timing)
        r = new['rates'].get(timing, {})
        if not m:
            lines.append(f'  {timing}: no rechecks yet, estimates unchanged.')
            continue
        note = '' if m['n'] >= MIN_SAMPLES else f' (need {MIN_SAMPLES}+ to change anything)'
        lines.append(f"  {timing}: {m['n']} rechecks at {m['delay']} s{note}")
        for name, label, pct in (('leg_fill', 'each leg fills', True), ('slippage', 'price lost on a fill', True),
                                 ('miss_rate', 'arb gone (paper miss rate)', True)):
            before, after = old[timing][name], r.get(name, old[timing][name])
            lines.append(f'    {label:28} {before:.1%} -> {after:.1%}')
    stamp = datetime.fromtimestamp(new['updated_at'], timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    lines.append(f'Saved {stamp}. Unwind cost keeps its estimate (rechecks cannot measure it).')
    return '\n'.join(lines)
