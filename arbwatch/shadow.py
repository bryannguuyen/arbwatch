"""Shadow mode: would a bot have caught the arb? (read only, never bets)

When a scan finds an arb, shadow mode looks at the same two legs again a few seconds
later (15 s, 45 s and 120 s by default), the way an auto-placer would see them when it
went to bet. Each recheck is one Odds API call for just that game, market and the two
apps (1 credit), plus ProphetX's own API for ProphetX legs (free, fresher).

It records, per recheck: whether both legs are still offered, their new odds, whether
it is still an arb after fees and how much it is worth now. `python -m arbwatch shadow`
summarizes it: what share of arbs survive 15/45/120 s, by app pair, live vs pregame.

Credits come out of the same daily cap as scans ([oddsapi] max_credits_per_day), but a
recheck never pushes back the next scan. [shadow] max_credits_per_day caps it further.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import time

from . import arbscan

DEFAULT_DELAYS = (15, 45, 120)
REPEAT_SECONDS = 600  # The same arb is rechecked again only after 10 minutes.


@dataclass(frozen=True)
class ShadowSettings:
    enabled: bool = False
    delays: tuple = DEFAULT_DELAYS
    max_credits_per_day: int = 60


def load_settings(raw) -> ShadowSettings:
    table = raw.get('shadow', {}) if isinstance(raw, dict) else {}
    if not isinstance(table, dict):
        raise ValueError('[shadow] must be a TOML table')
    unknown = set(table) - {'enabled', 'delays', 'max_credits_per_day'}
    if unknown:
        raise ValueError(f'Unknown [shadow] setting: {sorted(unknown)[0]}')
    enabled = table.get('enabled', False)
    delays = table.get('delays', list(DEFAULT_DELAYS))
    cap = table.get('max_credits_per_day', 60)
    if not isinstance(enabled, bool):
        raise ValueError('[shadow] enabled must be true or false')
    if (not isinstance(delays, list) or not 1 <= len(delays) <= 5
            or any(type(d) is not int or not 1 <= d <= 900 for d in delays)):
        raise ValueError('[shadow] delays must be 1-5 whole seconds from 1 to 900')
    if type(cap) is not int or not 0 <= cap <= 100000:
        raise ValueError('[shadow] max_credits_per_day must be a whole number')
    return ShadowSettings(enabled, tuple(sorted(set(delays))), cap)


@dataclass
class Pending:
    arb: object
    found_at: float
    due: float
    delay: int


@dataclass
class Shadow:
    path: Path
    tracker: object  # OddsTracker: client, settings, budget, add_prophetx
    settings: ShadowSettings
    clock: object = time.time
    pending: list = field(default_factory=list)
    seen: dict = field(default_factory=dict)

    def __post_init__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.execute('''CREATE TABLE IF NOT EXISTS shadow_checks (
            arb_key TEXT, found_at REAL, checked_at REAL, delay INTEGER, game TEXT, market TEXT,
            line TEXT, venues TEXT, live INTEGER, roi_found TEXT, roi_now TEXT, still_arb INTEGER,
            legs_found TEXT, legs_now TEXT, credits INTEGER, error TEXT)''')
        self.db.execute('CREATE TABLE IF NOT EXISTS shadow_day (day TEXT PRIMARY KEY, credits INTEGER)')
        self.db.commit()

    def close(self):
        self.db.close()

    # ---------- scheduling ----------
    def add(self, arbs, now=None):
        now = self.clock() if now is None else now
        for arb in arbs:
            if any(leg.quote.venue == 'gemini' for leg in arb.legs):
                continue  # Gemini isn't on the Odds API; its legs can't be rechecked this way yet.
            if now - self.seen.get(arb.key, -1e18) < REPEAT_SECONDS:
                continue
            self.seen[arb.key] = now
            for d in self.settings.delays:
                self.pending.append(Pending(arb, now, now + d, d))

    def run_due(self, now=None) -> int:
        """Run every recheck that is due. Returns how many ran."""
        now = self.clock() if now is None else now
        due = [p for p in self.pending if p.due <= now]
        self.pending = [p for p in self.pending if p.due > now]
        for p in due:
            self._record(p, *self.recheck(p.arb))
        return len(due)

    # ---------- one recheck ----------
    def credits_today(self):
        row = self.db.execute('SELECT credits FROM shadow_day WHERE day=?', (_today(self.clock()),)).fetchone()
        return row[0] if row else 0

    def recheck(self, arb):
        """-> (fresh quotes by venue/outcome, credits spent, error or None)."""
        t, g = self.tracker, arb.group
        venues = [leg.quote.venue for leg in arb.legs]
        direct = bool(getattr(t.settings, 'prophetx_direct', False))
        via_api = sorted({v for v in venues if not (v == 'prophetx' and direct)})
        events, credits = [], 0
        if via_api:
            if (self.credits_today() + 1 > self.settings.max_credits_per_day
                    or not t.budget.allows(1)):
                return {}, 0, 'credit_cap'
            try:
                data, quota, _, _ = t.client.get(f'/v4/sports/{g.sport}/events/{g.event_id}/odds', {
                    'markets': g.market, 'bookmakers': ','.join(via_api), 'oddsFormat': 'decimal',
                    'dateFormat': 'iso', 'includeBetLimits': 'true'})
            except Exception as exc:  # noqa: BLE001 - one failed recheck never stops the run
                return {}, 0, type(exc).__name__
            credits = int(quota.get('last', 1)) if isinstance(quota, dict) else 1
            t.budget.spend(credits, quota if isinstance(quota, dict) else {}, touch=False)
            self._spend(credits)
            if isinstance(data, dict):
                events = [data]
        if 'prophetx' in venues and direct:
            if not events:
                events = [_skeleton(g)]
            errors = {}
            t.add_prophetx(events, errors)
            if errors.get('prophetx'):
                return {}, credits, 'prophetx: ' + str(errors['prophetx'])
        return fresh_quotes(events, t.settings, g), credits, None

    def _spend(self, credits):
        day = _today(self.clock())
        self.db.execute('INSERT INTO shadow_day(day, credits) VALUES(?, ?) ON CONFLICT(day) '
                        'DO UPDATE SET credits = credits + excluded.credits', (day, credits))
        self.db.commit()

    def _record(self, p, fresh, credits, error):
        arb, now = p.arb, self.clock()
        g = arb.group
        scan = self.tracker.settings.scan_settings()
        in_play = now >= g.commence_at
        legs_now, implied = [], Decimal(0)
        for leg in arb.legs:
            q = fresh.get((leg.quote.venue, leg.quote.outcome))
            if q is None or leg.quote.venue not in scan.fees:
                implied = None
                legs_now.append(None)
                continue
            e = scan.fees[leg.quote.venue].effective_odds(q.odds, in_play)
            legs_now.append(str(q.odds))
            if implied is not None:
                implied += 1 / e
        roi_now = None if implied is None else (1 / implied) - 1
        self.db.execute('INSERT INTO shadow_checks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (
            arb.key, p.found_at, now, p.delay, g.title, g.market, g.line,
            '+'.join(sorted(leg.quote.venue for leg in arb.legs)), int(p.found_at >= g.commence_at),
            str(round(arb.roi, 6)), None if roi_now is None else str(round(roi_now, 6)),
            int(roi_now is not None and roi_now > 0),
            json.dumps([str(leg.quote.odds) for leg in arb.legs]), json.dumps(legs_now), credits, error))
        self.db.commit()


def _today(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%d')


def _skeleton(group):
    away, _, home = group.title.partition(' @ ')
    start = datetime.fromtimestamp(group.commence_at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return {'id': group.event_id, 'sport_key': group.sport, 'home_team': home, 'away_team': away,
            'commence_time': start, 'bookmakers': []}


def fresh_quotes(events, settings, group) -> dict:
    """{(venue, outcome): Quote} for the same market and line as the original arb."""
    from .oddsapi import groups  # Late import: oddsapi imports nothing from here.
    try:
        found, _ = groups(events, settings)
    except (ValueError, TypeError, KeyError):
        return {}
    out = {}
    for g in found:
        if g.market == group.market and g.line == group.line:
            for q in g.quotes:
                out[(q.venue, q.outcome)] = q
    return out


# ---------- summary ----------
def summary(path: Path) -> dict:
    if not path.exists():
        return {'arbs': 0}
    db = sqlite3.connect(path)
    try:
        rows = db.execute('SELECT arb_key, delay, venues, live, still_arb, error, credits FROM shadow_checks').fetchall()
    finally:
        db.close()
    out = {'arbs': len({r[0] for r in rows}), 'credits': sum(r[6] or 0 for r in rows),
           'by_delay': {}, 'by_pair': {}, 'by_timing': {}}
    for key, delay, venues, live, still, error, _ in rows:
        if error:
            continue
        for bucket, name in ((out['by_delay'], f'{delay}s'), (out['by_pair'], venues),
                             (out['by_timing'], 'live' if live else 'pregame')):
            b = bucket.setdefault(name, [0, 0])
            b[0] += still
            b[1] += 1
    return out


def describe(s: dict) -> str:
    if not s.get('arbs'):
        return 'Shadow mode: no rechecks yet. Turn it on with [shadow] enabled = true.'
    lines = [f"Shadow mode: {s['arbs']} arbs rechecked, {s['credits']} credits used."]

    def block(title, data):
        lines.append(title)
        for name, (still, n) in sorted(data.items(), key=lambda kv: (len(kv[0]), kv[0])):
            lines.append(f'  {name:28} still an arb {still}/{n} ({100 * still // n}%)')
    block('After waiting:', s['by_delay'])
    block('By app pair (all rechecks):', s['by_pair'])
    block('Live vs pregame (all rechecks):', s['by_timing'])
    return '\n'.join(lines)
