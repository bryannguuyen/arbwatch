"""Auto-arb pilot on play money: run the whole bot loop before any real money.

For each arb the scan finds (no Gemini legs), the pilot does what a real auto-placer
would: sizes it to a small bankroll, places the first leg, then the second, and if the
second leg fails it gets out of the first one (an "unwind") and books the loss.

Where the orders go:
- Novig moneyline legs (NBA/NHL, pregame) are REAL orders on Novig's PAPER exchange
  (play money, api.paper.novig.com) when [pilot] novig_paper = true and the paper
  trading key exists (`python -m arbwatch pilot setup-novig`). This tests signing,
  order states, fill-or-kill and the unwind for real.
- Every other leg is simulated: it fills with the chance below. Nothing is sent to
  Kalshi, Polymarket US or ProphetX, and no real-money order code exists here.

Safety: a kill switch (`pilot stop`), a daily loss stop, a cap on arbs per day, a cap
per arb, and fail-closed stops on an unknown order state, a leftover unhedged
position, or Novig refusing the key or the location check.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, ROUND_FLOOR
import json
import statistics
import random
import sqlite3
import time

from . import novig as novig_mod
from . import novig_paper as np
from .leagues import NBA, NHL, code_for_name as _code
from .models import money

CENT = Decimal('0.01')
VENUES = ('kalshi', 'polymarket_us', 'novig', 'prophetx')
SPORTS = {'basketball_nba': NBA, 'icehockey_nhl': NHL}
# Estimates from the Dec 10 test until shadow mode measures them. Per leg, so both
# legs fill about 75% of the time pregame (0.87^2) and 50% live (0.71^2).
LEG_FILL = {False: 0.87, True: 0.71}
SLIPPAGE = {False: Decimal('0.005'), True: Decimal('0.01')}  # Share of payout lost.
UNWIND_COST = {False: Decimal('0.03'), True: Decimal('0.06')}  # Share of leg 1 lost getting out.
MAX_ROI = Decimal('0.08')  # Above this the price is almost surely stale.
MIN_ARB = Decimal('2')
HEDGE_SLACK = Decimal('0.08')  # Real Novig unwind pays at most 8 cents per $1 over even.
ORDER_MODES = ('risky_first', 'together')
# Timing columns added after the first release (older pilot.db files get them on open).
MIGRATIONS = {'pilot_arbs': {'mode': 'TEXT', 'quote_age_ms': 'INTEGER', 'took_ms': 'INTEGER'},
              'pilot_orders': {'ms': 'INTEGER'}}
SCHEMA = """
CREATE TABLE IF NOT EXISTS pilot_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pilot_arbs (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, market_key TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
  market TEXT NOT NULL, live INTEGER NOT NULL, status TEXT NOT NULL, reason TEXT,
  cost TEXT NOT NULL, profit TEXT NOT NULL, legs TEXT NOT NULL, settle_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS pilot_orders (
  id INTEGER PRIMARY KEY, arb_id INTEGER, at REAL NOT NULL, venue TEXT NOT NULL, mode TEXT NOT NULL,
  outcome TEXT NOT NULL, price TEXT, qty INTEGER, cost TEXT NOT NULL, status TEXT NOT NULL,
  order_id TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS pilot_cash (
  id INTEGER PRIMARY KEY, venue TEXT NOT NULL, amount TEXT NOT NULL, effective_at REAL NOT NULL,
  note TEXT NOT NULL);
"""


@dataclass(frozen=True)
class PilotSettings:
    enabled: bool = False
    bankroll: Decimal = Decimal('200')  # Split evenly over the 4 apps.
    max_per_arb: Decimal = Decimal('20')  # Both legs together.
    daily_loss_stop: Decimal = Decimal('25')  # Stops for the day past this loss.
    max_arbs_per_day: int = 30
    novig_paper: bool = True  # Real orders on Novig's play-money exchange.
    settle_hours: float = 3
    # "risky_first": the leg most likely to miss goes first, the second only after it fills
    # (a miss on leg 1 costs nothing). "together": both legs at the same moment (faster, so
    # leg 2's price has no time to move, but a miss on either leg means an unwind).
    order_mode: str = 'risky_first'
    self_tune: bool = True  # Use data/tuning.json (measured by shadow mode) for simulated legs.


def load_settings(raw) -> PilotSettings:
    table = raw.get('pilot', {}) if isinstance(raw, dict) else {}
    if not isinstance(table, dict):
        raise ValueError('[pilot] must be a TOML table')
    d = PilotSettings()
    unknown = set(table) - set(PilotSettings.__dataclass_fields__)
    if unknown:
        raise ValueError(f'Unknown [pilot] setting: {sorted(unknown)[0]}')
    for name in ('enabled', 'novig_paper', 'self_tune'):
        if type(table.get(name, False)) is not bool:
            raise ValueError(f'[pilot] {name} must be true or false')

    def dec(name, low, high):
        value = money(table.get(name, str(getattr(d, name))))
        if not value.is_finite() or not Decimal(low) <= value <= Decimal(high):
            raise ValueError(f'[pilot] {name} must be from {low} to {high}')
        return value
    per_day = table.get('max_arbs_per_day', d.max_arbs_per_day)
    if type(per_day) is not int or not 1 <= per_day <= 500:
        raise ValueError('[pilot] max_arbs_per_day must be a whole number from 1 to 500')
    hours = table.get('settle_hours', d.settle_hours)
    if type(hours) not in (int, float) or not 0.5 <= hours <= 48:
        raise ValueError('[pilot] settle_hours must be from 0.5 to 48')
    mode = table.get('order_mode', d.order_mode)
    if mode not in ORDER_MODES:
        raise ValueError('[pilot] order_mode must be "risky_first" or "together"')
    return PilotSettings(table.get('enabled', False), dec('bankroll', '20', '100000'),
                         dec('max_per_arb', '2', '10000'), dec('daily_loss_stop', '1', '100000'),
                         per_day, table.get('novig_paper', True), float(hours), mode,
                         table.get('self_tune', True))


def _day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).astimezone().strftime('%Y-%m-%d')


def _cents(v):
    return Decimal(v).quantize(CENT, ROUND_FLOOR)


class Stop(Exception):
    """Something the pilot can't safely carry on from: trips the kill switch."""


# ---------- where each leg goes ----------
class Simulated:
    """A pretend order: fills with LEG_FILL odds and loses SLIPPAGE of its payout."""
    mode = 'sim'

    def __init__(self, rand=random.random, rates=None):
        self.rand = rand
        # {live: (leg fill, slippage)}: tuned from shadow mode when available.
        self.rates = rates or {live: (LEG_FILL[live], SLIPPAGE[live]) for live in (False, True)}

    def buy(self, leg, live):
        fill, slip = self.rates[live]
        filled = self.rand() < fill
        payout = _cents(leg['stake'] * leg['odds'] * (1 - slip))
        return {'ok': filled, 'cost': leg['stake'], 'payout': payout, 'mode': self.mode,
                'status': 'FILLED' if filled else 'MISSED', 'price': None, 'qty': None}

    def unwind(self, leg, fill, live):
        loss = _cents(fill['cost'] * UNWIND_COST[live])
        return {'hedged': True, 'loss': loss, 'refund_now': fill['cost'] - loss,
                'refund_later': Decimal(0), 'status': 'SOLD_BACK', 'mode': self.mode}


class NovigPaper:
    """Real orders on Novig's play-money exchange for pregame NBA/NHL moneylines."""
    mode = 'novig_paper'

    def __init__(self, client, fetch=None, clock=time.time):
        self.client, self.fetch = client, fetch or np.public_fetch
        self.clock, self.cache = clock, {}

    def market(self, group, outcome):
        """(outcome id, other outcome id, fee coefficient) or None to simulate."""
        league = SPORTS.get(group.sport)
        if league is None or league.novig_blockers or group.market != 'h2h' \
                or self.clock() >= group.commence_at:
            return None
        codes = [_code(league, name) for name in group.outcomes]
        mine = _code(league, outcome)
        if None in codes or mine is None or len(set(codes)) != 2:
            return None
        hit = self._find(league, tuple(sorted(codes)), group.commence_at)
        if hit is None:
            return None
        other = next(c for c in codes if c != mine)
        return hit['outcomes'][mine], hit['outcomes'][other], novig_mod.coefficient(hit['market'])

    def _find(self, league, teams, start):
        at, index = self.cache.get(league.key, (0, None))
        if index is None or self.clock() - at > 600:
            events = novig_mod.catalog(self.fetch, '/catalog/events', league=league.novig_league, base=np.PUBLIC)
            markets = novig_mod.catalog(self.fetch, '/catalog/markets', league=league.novig_league, base=np.PUBLIC)
            index, _ = novig_mod.index_nba(markets, events, league)
            self.cache[league.key] = (self.clock(), index)
        for day in novig_mod.eastern_dates(start):
            hit = index.get((day, teams) if league is NBA else (league.key, day, teams))
            if hit is not None and abs(hit['start_at'] - start) <= 3 * 3600:
                return hit
        return None

    def buy(self, leg, live):
        outcome_id, _, coef = leg['novig']
        price = np.order_price(leg['quoted'])
        qty = int((leg['stake'] * leg['odds'] * 100).to_integral_value(ROUND_FLOOR))
        if price is None or qty < 1:
            return {'ok': False, 'cost': Decimal(0), 'payout': Decimal(0), 'mode': self.mode,
                    'status': 'NO_PRICE', 'price': None, 'qty': None}
        r = self._order(outcome_id, price, qty, 'FOK')
        if 0 < r['filled'] < qty:  # Fill-or-kill can't do this; if it does, nothing is safe to assume.
            raise Stop(f"Novig paper FOK filled only part ({r['filled']} of {qty}); check paper.novig.com")
        ok = r['status'] == 'FILLED' and r['filled'] == qty
        cost = qty * price / 100 + np.fee(coef, price, qty) if ok else Decimal(0)
        return {'ok': ok, 'cost': cost, 'payout': Decimal(qty) / 100 if ok else Decimal(0),
                'mode': self.mode, 'status': r['status'], 'price': price, 'qty': qty,
                'order_id': r.get('orderId'), 'detail': r.get('detail')}

    def unwind(self, leg, fill, live):
        """Buy the other side: together they pay $1 per 100 contracts whoever wins."""
        _, other_id, coef = leg['novig']
        qty = fill['qty']
        price = np.snap_down(min(Decimal('0.999'), 1 - fill['price'] + HEDGE_SLACK))
        r = self._order(other_id, price, qty, 'IOC')
        got = r['filled']
        hedge = got * price / 100 + np.fee(coef, price, got)  # Worst case: filled at the cap.
        loss = fill['cost'] + hedge - Decimal(got) / 100
        return {'hedged': got == qty, 'loss': _cents(loss) if got == qty else Decimal(0),
                'refund_now': -hedge, 'refund_later': Decimal(got) / 100,
                'status': r['status'], 'mode': self.mode, 'price': price, 'qty': qty,
                'order_id': r.get('orderId'), 'left': qty - got}

    def _order(self, outcome_id, price, qty, tif):
        try:
            r = self.client.place(outcome_id, price, qty, tif)
        except np.NovigPaperError as exc:
            if exc.code in np.STOP_CODES:
                raise Stop(f'Novig paper refused the key or location: {exc}') from None
            return {'status': 'REFUSED', 'filled': 0, 'detail': str(exc)}
        if r['status'] == 'UNKNOWN':
            raise Stop(f"Novig paper order state unknown ({r.get('detail')}); check paper.novig.com")
        return r


def priors(paper=None) -> dict:
    """The starting estimates, in tuning.py's shape."""
    miss = {False: 0.25, True: 0.5} if paper is None else {False: float(paper.miss_rate),
                                                          True: float(paper.live_miss_rate)}
    return {('live' if live else 'pregame'): {'leg_fill': LEG_FILL[live], 'slippage': float(SLIPPAGE[live]),
                                              'miss_rate': miss[live]} for live in (False, True)}


def tuned_rates(data) -> dict | None:
    """Simulated() rates from a tuning.json, or None to keep the estimates."""
    if not data:
        return None
    out = {}
    for live in (False, True):
        r = data['rates'].get('live' if live else 'pregame') or {}
        out[live] = (float(r.get('leg_fill', LEG_FILL[live])),
                     Decimal(str(r.get('slippage', SLIPPAGE[live]))))
    return out


# ---------- the pilot ----------
class Pilot:
    def __init__(self, path, settings: PilotSettings, novig=None, sim=None, clock=time.time,
                 rand=random.random, rates=None):
        self.settings, self.clock, self.rand = settings, clock, rand
        self.novig = novig if settings.novig_paper else None
        self.sim = sim or Simulated(rand, rates)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for table, cols in MIGRATIONS.items():
            have = {r['name'] for r in self.db.execute(f'PRAGMA table_info({table})')}
            for col, kind in cols.items():
                if col not in have:
                    self.db.execute(f'ALTER TABLE {table} ADD COLUMN {col} {kind}')
        self.db.commit()
        if self.meta('bankroll') is None:
            self.reset()

    def close(self):
        self.db.close()

    def meta(self, k):
        row = self.db.execute('SELECT v FROM pilot_meta WHERE k=?', (k,)).fetchone()
        return None if row is None else row['v']

    def set_meta(self, k, v):
        with self.db:
            if v is None:
                self.db.execute('DELETE FROM pilot_meta WHERE k=?', (k,))
            else:
                self.db.execute('INSERT OR REPLACE INTO pilot_meta VALUES (?,?)', (k, str(v)))

    def reset(self):
        start, now = self.settings.bankroll, self.clock()
        with self.db:
            for table in ('pilot_meta', 'pilot_arbs', 'pilot_orders', 'pilot_cash'):
                self.db.execute(f'DELETE FROM {table}')
            self.db.execute("INSERT INTO pilot_meta VALUES ('bankroll', ?)", (str(start),))
            share = _cents(start / len(VENUES))
            self.db.executemany('INSERT INTO pilot_cash (venue, amount, effective_at, note) VALUES (?,?,?,?)',
                                [(v, str(share), now, 'start') for v in VENUES])

    # ----- kill switch -----
    def killed(self):
        return self.meta('killed')

    def stop(self, reason='stopped by you'):
        self.set_meta('killed', reason)

    def resume(self):
        self.set_meta('killed', None)

    def cash(self, now=None):
        now = self.clock() if now is None else now
        out = {v: Decimal(0) for v in VENUES}
        for r in self.db.execute('SELECT venue, amount FROM pilot_cash WHERE effective_at <= ?', (now,)):
            out[r['venue']] += Decimal(r['amount'])
        return out

    def today(self, now):
        rows = self.db.execute('SELECT at, status, profit FROM pilot_arbs').fetchall()
        rows = [r for r in rows if _day(r['at']) == _day(now) and r['status'] != 'skipped']
        return len(rows), sum((Decimal(r['profit']) for r in rows), Decimal(0))

    def _guard(self, now):
        """Reason to take nothing now, or None."""
        if self.killed():
            return self.killed()
        count, pnl = self.today(now)
        if pnl <= -self.settings.daily_loss_stop:
            self.stop(f'daily loss stop hit (${-pnl:.2f} today)')
            return self.killed()
        if count >= self.settings.max_arbs_per_day:
            return 'max arbs per day reached'
        return None

    # ----- taking arbs -----
    def take(self, arbs) -> list[dict]:
        if not self.settings.enabled:
            return []
        out = []
        for arb in arbs:
            now = self.clock()
            if self._guard(now):
                break
            if not _eligible(arb) or self._seen(arb):
                continue
            try:
                out.append(self._run(arb, now))
            except Stop as exc:
                self.stop(str(exc))
                break
        return out

    def _seen(self, arb):
        return self.db.execute('SELECT 1 FROM pilot_arbs WHERE market_key=?', (_market_key(arb),)).fetchone()

    def _size(self, arb, cash):
        cost = sum((l.stake for l in arb.legs), Decimal(0))
        scale = min(Decimal(1), self.settings.max_per_arb / cost)
        for l in arb.legs:
            scale = min(scale, max(Decimal(0), cash[l.quote.venue]) / l.stake)
        return [{'venue': l.quote.venue, 'outcome': l.quote.outcome, 'odds': l.effective_odds,
                 'quoted': l.quote.odds, 'stake': _cents(l.stake * scale)} for l in arb.legs]

    def _route(self, arb, legs):
        """Pick real Novig paper or simulated for each leg; the leg most likely to fail goes first."""
        for leg in legs:
            leg['novig'] = None
            if leg['venue'] == 'novig' and self.novig is not None:
                try:
                    leg['novig'] = self.novig.market(arb.group, leg['outcome'])
                except (np.NovigPaperError, ValueError, KeyError, TypeError):
                    leg['novig'] = None  # Paper catalog unreadable: simulate this leg.
        rank = lambda l: (0 if l['novig'] else 1 if l['venue'] == 'prophetx' else 2)
        return sorted(legs, key=rank)

    def _run(self, arb, now):
        g = arb.group
        live = now >= g.commence_at
        legs = self._route(arb, self._size(arb, self.cash(now)))
        settle_at = g.commence_at + self.settings.settle_hours * 3600
        seen = [l.quote.observed_at for l in arb.legs if l.quote.observed_at]
        row = {'market_key': _market_key(arb), 'title': g.title, 'market': g.label, 'live': live,
               'settle_at': settle_at, 'legs': legs, 'mode': self.settings.order_mode,
               'started': time.monotonic(),
               # How old the oldest price was when the bot acted on it.
               'quote_age_ms': int(max(0, now - min(seen)) * 1000) if seen else None}
        if sum(l['stake'] for l in legs) < MIN_ARB:
            low = min(self.cash(now).items(), key=lambda kv: kv[1])
            return self._record(row, now, 'skipped', f'not enough cash (lowest: {low[0]} ${low[1]:.2f})')
        spent = []
        try:
            if self.settings.order_mode == 'together':
                return self._together(row, now, legs, live, spent)
            return self._legs(row, now, legs, live, spent)
        except Exception as exc:  # Keep a record of what was bought, then stop (fail closed).
            stop = exc if isinstance(exc, Stop) else Stop(
                f'unexpected error mid-arb ({type(exc).__name__}); check `pilot` before resuming')
            if self._seen(arb):
                raise stop from None
            self._record(row, now, 'stopped', str(stop), sum(f['cost'] for _, f in spent),
                         Decimal(0), [(l['venue'], -f['cost'], now, 'stake') for l, f in spent])
            raise stop from None

    def _legs(self, row, now, legs, live, spent):
        first = self._buy(legs[0], live)
        self._order(row, legs[0], first, now)
        if not first['ok']:
            return self._record(row, now, 'missed', f"{legs[0]['venue']} leg did not fill ({first['status']})")
        spent.append((legs[0], first))
        if first['mode'] == 'novig_paper':  # Contracts are whole: match leg 2 to the real payout.
            legs[1]['stake'] = _cents(first['payout'] / legs[1]['odds'])
        if legs[1]['stake'] > self.cash(now)[legs[1]['venue']]:  # Never bet cash the app doesn't have.
            short = {'ok': False, 'cost': Decimal(0), 'payout': Decimal(0), 'mode': 'sim',
                     'status': 'NO_CASH', 'price': None, 'qty': None}
            self._order(row, legs[1], short, now)
            return self._unwind(row, now, legs[0], first, live)
        second = self._buy(legs[1], live)
        self._order(row, legs[1], second, now)
        if second['ok']:
            return self._done(row, now, legs, (first, second))
        return self._unwind(row, now, legs[0], first, live)

    def _exec(self, leg):
        return self.novig if leg.get('novig') else self.sim

    def _buy(self, leg, live):
        """One order, timed (ms from send to answer)."""
        t = time.monotonic()
        fill = self._exec(leg).buy(leg, live)
        return {**fill, 'ms': int((time.monotonic() - t) * 1000)}

    def _together(self, row, now, legs, live, spent):
        """Both legs sent at the same moment. Both in: done. One in: unwind it. None: missed."""
        if any(l['stake'] > self.cash(now)[l['venue']] for l in legs):
            return self._record(row, now, 'skipped', 'not enough cash for both legs at once')
        with ThreadPoolExecutor(max_workers=len(legs)) as pool:
            futures = [pool.submit(self._buy, leg, live) for leg in legs]
            results, error = [], None
            for f in futures:  # Wait for every leg, even if one fails, so nothing is lost.
                try:
                    results.append(f.result())
                except Exception as exc:  # noqa: BLE001 - recorded, then fail closed below
                    results.append(None)
                    error = error or exc
        for leg, fill in zip(legs, results):
            if fill is not None:
                self._order(row, leg, fill, now)
                if fill['ok']:
                    spent.append((leg, fill))
        if error is not None:
            raise error
        filled = [(l, f) for l, f in zip(legs, results) if f['ok']]
        if len(filled) == len(legs):
            return self._done(row, now, legs, tuple(results))
        if not filled:
            return self._record(row, now, 'missed', 'neither leg filled')
        if len(filled) > 1:
            raise Stop('more than one leg filled without the rest; check `pilot`')
        leg, fill = filled[0]
        return self._unwind(row, now, leg, fill, live)

    def _done(self, row, now, legs, fills):
        cost = sum(f['cost'] for f in fills)
        profit = _cents(min(f['payout'] for f in fills) - cost)
        weights = [1 / l['odds'] for l in legs]
        u, acc, winner = self.rand() * float(sum(weights)), 0.0, len(legs) - 1
        for i, w in enumerate(weights):
            acc += float(w)
            if u < acc:
                winner = i
                break
        cash = [(l['venue'], -f['cost'], now, 'stake') for l, f in zip(legs, fills)]
        cash.append((legs[winner]['venue'], fills[winner]['payout'], row['settle_at'], 'payout'))
        return self._record(row, now, 'done', None, cost, profit, cash)

    def _unwind(self, row, now, leg, fill, live):
        t = time.monotonic()
        out = self._exec(leg).unwind(leg, fill, live)
        out = {**out, 'ms': int((time.monotonic() - t) * 1000)}
        self._order(row, {**leg, 'outcome': f"unwind {leg['outcome']}"},
                    {**out, 'cost': out['loss'] if out['mode'] == 'sim' else -out['refund_now']}, now)
        cash = [(leg['venue'], -fill['cost'], now, 'stake'),
                (leg['venue'], out['refund_now'], now, 'unwind')]
        if out['refund_later']:
            cash.append((leg['venue'], out['refund_later'], row['settle_at'], 'hedged payout'))
        if not out['hedged']:
            self._record(row, now, 'unhedged', f"{out.get('left')} Novig paper contracts left open",
                         fill['cost'], Decimal(0), cash)
            raise Stop('an unwind left an open position; see `pilot` and paper.novig.com')
        return self._record(row, now, 'unwound', f"second leg missed; got out of {leg['venue']}",
                            fill['cost'], -out['loss'], cash)

    # ----- storage -----
    def _order(self, row, leg, fill, now):
        self._orders = getattr(self, '_orders', [])
        self._orders.append((now, leg['venue'], fill.get('mode', 'sim'), leg['outcome'],
                             None if fill.get('price') is None else str(fill['price']), fill.get('qty'),
                             str(fill.get('cost', Decimal(0))), fill['status'], fill.get('order_id'),
                             fill.get('detail'), fill.get('ms')))

    def _record(self, row, now, status, reason, cost=Decimal(0), profit=Decimal(0), cash=()):
        legs = [{k: (str(v) if isinstance(v, Decimal) else v) for k, v in l.items()
                 if k not in ('novig', 'started')}
                for l in row['legs']]
        took = int((time.monotonic() - row['started']) * 1000) if row.get('started') else None
        with self.db:
            cur = self.db.execute(
                'INSERT INTO pilot_arbs (at, market_key, title, market, live, status, reason, cost, profit,'
                ' legs, settle_at, mode, quote_age_ms, took_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (now, row['market_key'], row['title'], row['market'], int(row['live']), status, reason,
                 str(_cents(cost)), str(profit), json.dumps(legs), row['settle_at'], row.get('mode'),
                 row.get('quote_age_ms'), took))
            self.db.executemany('INSERT INTO pilot_orders (arb_id, at, venue, mode, outcome, price, qty, cost,'
                                ' status, order_id, detail, ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                                [(cur.lastrowid, *o) for o in getattr(self, '_orders', [])])
            self.db.executemany('INSERT INTO pilot_cash (venue, amount, effective_at, note) VALUES (?,?,?,?)',
                                [(v, str(a), t, n) for v, a, t, n in cash])
        self._orders = []
        return {'status': status, 'reason': reason, 'title': row['title'], 'profit': str(profit)}


def _eligible(arb):
    legs = getattr(arb, 'legs', ())
    if len(legs) != 2 or any(l.quote.venue not in VENUES for l in legs):
        return False  # Two-way arbs on the 4 pilot apps only (never Gemini).
    cost = sum((l.stake for l in legs), Decimal(0))
    if cost <= 0:
        return False
    roi = min(l.stake * l.effective_odds for l in legs) / cost - 1
    return 0 < roi <= MAX_ROI


def _market_key(arb):
    g = arb.group
    return f'{g.event_id}|{g.market}|{g.line}'


# ---------- report ----------
def summary(p: Pilot, now=None) -> dict:
    now = p.clock() if now is None else now
    arbs = [dict(r) for r in p.db.execute('SELECT * FROM pilot_arbs ORDER BY at')]
    orders = [dict(r) for r in p.db.execute('SELECT * FROM pilot_orders ORDER BY at, id')]
    counts = {}
    for a in arbs:
        counts[a['status']] = counts.get(a['status'], 0) + 1
    tried = [a for a in arbs if a['status'] != 'skipped']
    real = [o for o in orders if o['mode'] == 'novig_paper']
    cash, later = p.cash(now), p.cash(float('inf'))
    count, pnl = p.today(now)
    return {'killed': p.killed(), 'counts': counts, 'tried': len(tried),
            'profit': sum((Decimal(a['profit']) for a in arbs), Decimal(0)),
            'unwind_loss': -sum((Decimal(a['profit']) for a in arbs if a['status'] == 'unwound'), Decimal(0)),
            'today_arbs': count, 'today_profit': pnl, 'cash_now': cash, 'cash_after_settle': later,
            'bankroll': Decimal(p.meta('bankroll')),
            'novig_orders': len(real), 'novig_filled': sum(o['status'] == 'FILLED' for o in real),
            'timing': timing(tried, orders), 'by_mode': by_mode(tried),
            'arbs': arbs, 'orders': orders}


def _median(values):
    vals = [v for v in values if v is not None]
    return int(statistics.median(vals)) if vals else None


def timing(arbs, orders) -> dict:
    """Medians in ms: price age when the bot acted, one order, a whole arb start to finish."""
    return {'quote_age_ms': _median(a.get('quote_age_ms') for a in arbs),
            'order_ms': _median(o.get('ms') for o in orders if not str(o['outcome']).startswith('unwind')),
            'arb_ms': _median(a.get('took_ms') for a in arbs)}


def by_mode(arbs) -> dict:
    """risky_first vs together, once both have been tried: share with both legs in, profit."""
    out = {}
    for a in arbs:
        m = out.setdefault(a.get('mode') or 'risky_first', {'tried': 0, 'done': 0, 'unwound': 0,
                                                             'profit': Decimal(0)})
        m['tried'] += 1
        m['done'] += a['status'] == 'done'
        m['unwound'] += a['status'] == 'unwound'
        m['profit'] += Decimal(a['profit'])
    return out


def describe(s: dict) -> str:
    c = s['counts']
    both = c.get('done', 0)
    lines = [f"Pilot (play money): {s['tried']} arbs tried, {both} with both legs in"
             + (f" ({both / s['tried']:.0%})" if s['tried'] else '') + '.',
             f"  Leg 1 missed (no loss): {c.get('missed', 0)}. Unwound after leg 2 missed: "
             f"{c.get('unwound', 0)} (cost ${s['unwind_loss']:.2f}). Skipped for cash: {c.get('skipped', 0)}.",
             f"  Profit locked: ${s['profit']:.2f} on a ${s['bankroll']:.0f} bankroll. "
             f"Today: {s['today_arbs']} arbs, ${s['today_profit']:.2f}.",
             f"  Real Novig paper orders: {s['novig_orders']} sent, {s['novig_filled']} filled.",
             _timing_line(s['timing']),
             '  Cash now: ' + ', '.join(f'{v} ${a:.2f}' for v, a in s['cash_now'].items()),
             '  After games settle: ' + ', '.join(f'{v} ${a:.2f}' for v, a in s['cash_after_settle'].items())]
    if len(s['by_mode']) > 1:
        for mode, m in sorted(s['by_mode'].items()):
            lines.append(f"  {mode}: {m['tried']} tried, {m['done']} both in, {m['unwound']} unwound, "
                         f"${m['profit']:.2f}")
    for status in ('unhedged', 'stopped'):
        if c.get(status):
            lines.append(f'  WARNING: {c[status]} arb(s) {status}. Check paper.novig.com.')
    lines.append(f"Kill switch: ON ({s['killed']}). `pilot resume` to restart." if s['killed']
                 else 'Kill switch: off (running when [pilot] enabled = true). `pilot stop` to stop.')
    return '\n'.join(lines)


def _timing_line(t):
    def ms(v):
        return 'n/a' if v is None else f'{v / 1000:.1f} s' if v >= 1000 else f'{v} ms'
    return (f"  Speed (median): prices {ms(t['quote_age_ms'])} old when the bot acted, "
            f"{ms(t['order_ms'])} per order, {ms(t['arb_ms'])} per arb start to finish.")


def to_csv(s: dict) -> str:
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['time', 'game', 'market', 'live', 'status', 'reason', 'cost', 'profit', 'legs', 'order_mode',
                'price_age_ms', 'took_ms'])
    for a in s['arbs']:
        legs = '; '.join(f"{l['venue']} {l['outcome']} ${l['stake']} @ {l['odds']}" for l in json.loads(a['legs']))
        w.writerow([datetime.fromtimestamp(a['at']).strftime('%Y-%m-%d %H:%M:%S'), a['title'], a['market'],
                    'yes' if a['live'] else 'no', a['status'], a['reason'] or '', a['cost'], a['profit'], legs,
                    a.get('mode') or '', a.get('quote_age_ms') or '', a.get('took_ms') or ''])
    return buf.getvalue()
