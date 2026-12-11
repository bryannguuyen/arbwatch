"""Paper trading: pretend to take every arb arbwatch finds with a fake bankroll.

Nothing is ever sent to a venue. Sizing tries to look like what a real person
with this bankroll would do: money is split across the apps up front, each arb
risks at most a slice of the bankroll, a leg can't use more cash than that app
holds, money stays locked until the game settles, some arbs are missed (gone
before both bets go in) and each placed arb loses a little to slippage.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_FLOOR
import csv
import hashlib
import io
import json
import math
import sqlite3
import time

from .bets import rebalance
from .models import money

CENT = Decimal('0.01')
VENUES = ('kalshi', 'polymarket_us', 'novig', 'prophetx')
ALLOWED = VENUES + ('gemini',)  # Add "gemini" to [paper] venues to paper-trade its arbs.
SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS paper_trades (
  id INTEGER PRIMARY KEY, market_key TEXT NOT NULL UNIQUE, arb_key TEXT NOT NULL,
  created_at REAL NOT NULL, source TEXT NOT NULL, title TEXT NOT NULL, market TEXT NOT NULL,
  settle_at REAL NOT NULL, status TEXT NOT NULL, reason TEXT, cost TEXT NOT NULL,
  slippage TEXT NOT NULL, profit TEXT NOT NULL, legs TEXT NOT NULL, winner INTEGER,
  settled_at REAL);
CREATE TABLE IF NOT EXISTS paper_transfers (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, src TEXT NOT NULL, dst TEXT NOT NULL, amount TEXT NOT NULL);
"""


@dataclass(frozen=True)
class PaperSettings:
    enabled: bool = True
    bankroll: Decimal = Decimal('4000')
    venues: tuple = VENUES  # Starting bankroll is split evenly across these apps.
    # Optional caps, off by default: each arb is taken at its own size ([risk] max_cost),
    # limited only by the apps' bet limits and the cash you have in each app.
    max_stake_pct: Decimal | None = None  # e.g. 0.05 = never more than 5% of the bankroll.
    min_stake: Decimal = Decimal('0')  # e.g. 20 = skip arbs under $20 after sizing.
    # Pregame vs in-play, from the Dec 10 live test (estimates until shadow mode measures them):
    # live prices move in seconds and scan data can be ~60 s old, so far more live arbs vanish.
    slippage: Decimal = Decimal('0.005')  # Pregame: lost per placed arb (worse fills), share of stake.
    miss_rate: Decimal = Decimal('0.25')  # Pregame: share of arbs gone before both bets are in.
    settle_hours: float = 3  # Game start + this = settled.
    rebalance_days: float = 7  # Even out cash across apps this often, like a weekly transfer. 0 = never.
    daily_summary_hour: int = 22  # Local hour for a once-a-day phone summary while `run` goes. -1 = off.
    live_slippage: Decimal = Decimal('0.01')  # In-play fills are worse.
    live_miss_rate: Decimal = Decimal('0.5')  # In-play: about half are gone by the time you bet.
    max_roi: Decimal = Decimal('0.08')  # Above this the price is almost surely stale: skip it.


def load_settings(raw) -> PaperSettings:
    if not isinstance(raw, dict):
        raise ValueError('paper must be a TOML table')
    unknown = set(raw) - set(PaperSettings.__dataclass_fields__)
    if unknown:
        raise ValueError('Unknown paper setting: ' + ', '.join(sorted(unknown)))
    d = PaperSettings()

    def dec(name, low, high):
        value = money(raw.get(name, str(getattr(d, name))))
        if not value.is_finite() or not Decimal(low) <= value <= Decimal(high):
            raise ValueError(f'paper.{name} must be from {low} to {high}')
        return value
    enabled = raw.get('enabled', True)
    if type(enabled) is not bool:
        raise ValueError('paper.enabled must be true or false')
    venues = raw.get('venues', list(d.venues))
    if (not isinstance(venues, list) or not venues or len(set(venues)) != len(venues)
            or any(v not in ALLOWED for v in venues)):
        raise ValueError('paper.venues must list some of ' + ', '.join(ALLOWED))
    hours = raw.get('settle_hours', d.settle_hours)
    if type(hours) not in (int, float) or not math.isfinite(hours) or not 0.5 <= hours <= 48:
        raise ValueError('paper.settle_hours must be from 0.5 to 48')
    days = raw.get('rebalance_days', d.rebalance_days)
    if type(days) not in (int, float) or not math.isfinite(days) or not 0 <= days <= 90:
        raise ValueError('paper.rebalance_days must be from 0 (never) to 90')
    hour = raw.get('daily_summary_hour', d.daily_summary_hour)
    if type(hour) is not int or not -1 <= hour <= 23:
        raise ValueError('paper.daily_summary_hour must be a whole hour 0-23, or -1 for off')
    return PaperSettings(enabled, dec('bankroll', '100', '10000000'), tuple(venues),
                         dec('max_stake_pct', '0.005', '1') if 'max_stake_pct' in raw else None,
                         dec('min_stake', '0', '100000'),
                         dec('slippage', '0', '0.05'), dec('miss_rate', '0', '0.9'), float(hours),
                         float(days), hour, dec('live_slippage', '0', '0.05'),
                         dec('live_miss_rate', '0', '0.95'), dec('max_roi', '0.005', '10'))


def _unit(*parts) -> float:
    """Deterministic 0..1 from text: the same arb always gets the same luck."""
    h = hashlib.sha256('|'.join(map(str, parts)).encode()).hexdigest()
    return int(h[:12], 16) / float(16 ** 12)


def plan(item, now: float, settle_hours: float) -> dict | None:
    """Normalize an Odds API arb or a direct-feed opportunity payload."""
    if hasattr(item, 'legs') and hasattr(item, 'group'):  # arbscan.OddsArb
        g = item.group
        legs = [{'venue': l.quote.venue, 'outcome': l.quote.outcome, 'stake': l.stake,
                 'odds': l.effective_odds, 'limit': l.quote.bet_limit} for l in item.legs]
        return {'arb_key': item.key, 'market_key': f'odds|{g.event_id}|{g.market}|{g.line}',
                'source': 'oddsapi', 'title': g.title, 'market': g.label, 'sport': g.sport,
                'settle_at': g.commence_at + settle_hours * 3600, 'legs': legs,
                'max_scale': None}  # Prices are quotes: size up to the bankroll rule.
    p = item.payload() if hasattr(item, 'payload') else item
    if not isinstance(p, dict) or p.get('kind') != 'CONDITIONAL_OPPORTUNITY':
        return None
    q = Decimal(p['quantity'])
    legs = []
    for side, team in (('yes', p.get('yes_team')), ('no', p.get('no_team'))):
        cost = q * money(p[f'{side}_limit_price']) + money(p[f'{side}_fee_ceiling'])
        if cost <= 0:
            return None
        legs.append({'venue': p[f'{side}_venue'], 'outcome': f'{team or side} ({side})', 'stake': cost,
                     'odds': q / cost})
    start = p.get('expires_at') or now
    return {'arb_key': getattr(item, 'key', None) or p['settlement_group'],
            'market_key': f"direct|{p['settlement_group']}", 'source': 'direct',
            'sport': _direct_sport(p['settlement_group']),
            'title': p.get('title') or p['settlement_group'], 'market': 'moneyline',
            'settle_at': float(start) + settle_hours * 3600, 'legs': legs,
            'max_scale': Decimal(1)}  # Sized to the order book depth already.


def _direct_sport(group):
    """Odds API sport key for a direct-feed settlement group like 'nba:...'."""
    return {'nba': 'basketball_nba', 'nhl': 'icehockey_nhl', 'nfl': 'americanfootball_nfl'}.get(
        str(group).split(':', 1)[0])


class Paper:
    def __init__(self, path, settings: PaperSettings = PaperSettings(), clock=time.time):
        self.settings, self.clock = settings, clock
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute('PRAGMA table_info(paper_trades)')}
        if 'sport' not in cols:  # Added Dec 11, 2026 for the results report; old rows stay NULL.
            with self.db:
                self.db.execute('ALTER TABLE paper_trades ADD COLUMN sport TEXT')
        if self.meta('bankroll') is None:
            self.reset(settings.bankroll)

    def close(self):
        self.db.close()

    def meta(self, k):
        row = self.db.execute('SELECT v FROM paper_meta WHERE k=?', (k,)).fetchone()
        return None if row is None else row['v']

    def reset(self, bankroll: Decimal | None = None, start_cash: dict | None = None):
        """Start over. start_cash ({venue: Decimal}) starts each app at that amount
        instead of an even split of the bankroll."""
        if start_cash is not None:
            bankroll = sum(start_cash.values(), Decimal(0))
        bankroll = money(str(bankroll or self.settings.bankroll))
        if not bankroll.is_finite() or not 100 <= bankroll <= 10_000_000:
            raise ValueError('Bankroll must be from $100 to $10,000,000')
        meta = [('bankroll', str(bankroll)), ('started_at', str(self.clock())),
                ('venues', json.dumps(list(self.settings.venues)))]
        if start_cash is not None:
            meta.append(('start_cash', json.dumps({v: str(a) for v, a in start_cash.items()})))
        with self.db:
            self.db.execute('DELETE FROM paper_trades')
            self.db.execute('DELETE FROM paper_meta')
            self.db.execute('DELETE FROM paper_transfers')
            self.db.executemany('INSERT INTO paper_meta VALUES (?,?)', meta)
        return self.summary()

    def reset_from_real(self, data_dir):
        """Start paper trading from your real cash per app (saved by `keys`)."""
        from .balances import load
        real = load(data_dir)
        if real is None:
            raise ValueError('No recent real balances: run `python -m arbwatch keys` first')
        cash = {v: real['cash'].get(v, Decimal(0)) for v in self.settings.venues}
        total = sum(cash.values(), Decimal(0))
        if total < 100:
            raise ValueError(f'Your apps hold ${total:,.2f} in total; paper needs at least $100. '
                             'Deposit first, or reset with a pretend bankroll.')
        return self.reset(start_cash=cash)

    # ---------- state ----------
    def trades(self):
        rows = [dict(r) for r in self.db.execute('SELECT * FROM paper_trades ORDER BY created_at, id')]
        for r in rows:
            r['legs'] = json.loads(r['legs'])
        return rows

    def balances(self, rows=None):
        venues = json.loads(self.meta('venues') or '[]') or list(self.settings.venues)
        start = (money(self.meta('bankroll')) / len(venues)).quantize(CENT, ROUND_FLOOR)
        cash = {v: start for v in venues}
        if self.meta('start_cash'):  # Started from real balances.
            cash = {v: money(a) for v, a in json.loads(self.meta('start_cash')).items() if v in venues}
            cash.update({v: Decimal(0) for v in venues if v not in cash})
        locked = {v: Decimal(0) for v in venues}
        for t in rows if rows is not None else self.trades():
            if t['status'] not in ('open', 'settled'):
                continue
            for i, leg in enumerate(t['legs']):
                stake = Decimal(leg['stake'])
                cash[leg['venue']] -= stake
                if t['status'] == 'open':
                    locked[leg['venue']] += stake
                elif i == t['winner']:
                    cash[leg['venue']] += Decimal(leg['payout']) - Decimal(t['slippage'])
        for src, dst, amount in self.db.execute('SELECT src,dst,amount FROM paper_transfers'):
            if src in cash and dst in cash:
                cash[src] -= Decimal(amount)
                cash[dst] += Decimal(amount)
        return cash, locked

    def daily_digest(self, now: float | None = None) -> str | None:
        """Once a day after daily_summary_hour (local time): a short text for the phone."""
        now = self.clock() if now is None else now
        hour = self.settings.daily_summary_hour
        local = datetime.fromtimestamp(now, timezone.utc).astimezone()
        today = local.strftime('%Y-%m-%d')
        if not self.settings.enabled or hour < 0 or local.hour < hour or self.meta('digest_day') == today:
            return None
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO paper_meta VALUES ('digest_day', ?)", (today,))
        s = self.summary(now)
        day = next((x for x in s['series'] if x['day'] == today), None)
        made_today = Decimal(day['profit']) if day else Decimal(0)
        placed_today = sum(1 for t in s['trades'] if t['status'] in ('open', 'settled') and
                           datetime.fromtimestamp(t['created_at'], timezone.utc).astimezone().strftime('%Y-%m-%d') == today)
        sign = lambda v: ('+' if v >= 0 else '-') + f'${abs(v):,.2f}'
        lines = [f"Paper today: {sign(made_today)} settled, {placed_today} new arb{'s' if placed_today != 1 else ''}.",
                 f"Bankroll ${Decimal(s['bankroll']):,.2f} (started ${Decimal(s['start_bankroll']):,.2f}), "
                 f"{sign(Decimal(s['realized_profit']))} total, about {sign(Decimal(s['projected_30_days']))} per 30 days.",
                 f"{s['counts']['open']} open, {s['counts']['missed']} missed. Fake money; nothing was bet."]
        if s['rebalance']:
            m = s['rebalance'][0]
            lines.append(f"Cash is uneven: e.g. move ${m['amount']} from {m['from']} to {m['to']}.")
        return '\n'.join(lines)

    def transfers(self):
        return [dict(r) for r in self.db.execute('SELECT * FROM paper_transfers ORDER BY at DESC, id DESC LIMIT 100')]

    def rebalance(self, now: float | None = None) -> list:
        """Move paper cash so every app holds an even share again (like withdrawing and re-depositing)."""
        now = self.clock() if now is None else now
        cash, _ = self.balances()
        moves = rebalance({k: max(Decimal(0), v) for k, v in cash.items()})
        with self.db:
            self.db.executemany('INSERT INTO paper_transfers (at, src, dst, amount) VALUES (?,?,?,?)',
                                [(now, m['from'], m['to'], m['amount']) for m in moves])
            self.db.execute("INSERT OR REPLACE INTO paper_meta VALUES ('rebalanced_at', ?)", (str(now),))
        return moves

    def _auto_rebalance(self, now: float):
        days = self.settings.rebalance_days
        if days <= 0:
            return
        last = float(self.meta('rebalanced_at') or self.meta('started_at') or now)
        if now - last >= days * 86400:
            self.rebalance(now)

    # ---------- placing ----------
    def record(self, items, now: float | None = None) -> list[dict]:
        if not self.settings.enabled:
            return []
        now = self.clock() if now is None else now
        self.settle(now)
        self._auto_rebalance(now)
        placed = []
        for item in items:
            try:
                p = plan(item, now, self.settings.settle_hours)
            except (KeyError, ValueError, TypeError, ArithmeticError):
                continue
            if p is None or self.db.execute('SELECT 1 FROM paper_trades WHERE market_key=?',
                                            (p['market_key'],)).fetchone():
                continue  # One position per market, like you'd do by hand.
            placed.append(self._place(p, now))
        return placed

    def _place(self, p, now):
        s = self.settings
        cash, locked = self.balances()
        total = sum(cash.values()) + sum(locked.values())
        legs = p['legs']
        cost = sum(l['stake'] for l in legs)
        status, reason = 'open', None
        if cost <= 0:
            scale = Decimal(0)
        else:
            scale = Decimal(1) if s.max_stake_pct is None else (total * s.max_stake_pct) / cost
        if p.get('max_scale') is not None:
            scale = min(scale, p['max_scale'])
        for l in legs:
            if l.get('limit') is not None and l['stake'] > 0:
                scale = min(scale, l['limit'] / l['stake'])  # The app's bet limit.
            if l['venue'] not in cash:
                status, reason = 'skipped', f"no {l['venue']} account in the paper bankroll"
                break
            if l['stake'] > 0:
                scale = min(scale, max(Decimal(0), cash[l['venue']]) / l['stake'])
        live = now >= p['settle_at'] - s.settle_hours * 3600
        miss_rate, slippage = (s.live_miss_rate, s.live_slippage) if live else (s.miss_rate, s.slippage)
        roi = (min(l['stake'] * l['odds'] for l in legs) / cost - 1) if cost > 0 else Decimal(0)
        if status == 'open' and roi > s.max_roi:
            status, reason = 'skipped', f'{roi:.0%} return is too good to be real (stale price?)'
        if status == 'open' and _unit('miss', p['arb_key']) < float(miss_rate):
            status, reason = 'missed', 'price moved before both bets were in (simulated)'
        sized = [{**l, 'stake': (l['stake'] * scale).quantize(CENT, ROUND_FLOOR)} for l in legs]
        for l in sized:
            l['payout'] = (l['stake'] * l['odds']).quantize(CENT, ROUND_FLOOR)
        new_cost = sum(l['stake'] for l in sized)
        slip = (new_cost * slippage).quantize(CENT)
        profit = min(l['payout'] for l in sized) - new_cost - slip
        if status == 'open' and (new_cost <= 0 or new_cost < s.min_stake):
            low = min(cash, key=cash.get)
            capped = [l['venue'] for l in legs if l.get('limit') is not None and l['limit'] <= 0]
            status, reason = 'skipped', (f'no size at this price on {capped[0]}' if capped else
                                         f'not enough cash (lowest: {low} ${cash[low]:.2f})')
        elif status == 'open' and profit <= 0:
            status, reason = 'skipped', 'profit gone after slippage'
        winner = None
        if status == 'open':
            weights = [1 / l['odds'] for l in sized]
            u, acc = _unit('winner', p['arb_key']) * float(sum(weights)), 0.0
            for i, w in enumerate(weights):
                acc += float(w)
                if u <= acc:
                    winner = i
                    break
            winner = len(sized) - 1 if winner is None else winner
            profit = sized[winner]['payout'] - new_cost - slip  # what this paper result actually paid
        if status != 'open':
            new_cost, slip, profit = Decimal(0), Decimal(0), Decimal(0)
        stored = [{'venue': l['venue'], 'outcome': l['outcome'], 'stake': str(l['stake'] if status == 'open' else 0),
                   'odds': str(round(l['odds'], 4)), 'payout': str(l['payout'] if status == 'open' else 0)} for l in sized]
        with self.db:
            self.db.execute(
                'INSERT INTO paper_trades (market_key, arb_key, created_at, source, title, market, settle_at,'
                ' status, reason, cost, slippage, profit, legs, winner, sport)'
                ' VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (p['market_key'], p['arb_key'], now, p['source'], p['title'], p['market'], p['settle_at'],
                 status, reason, str(new_cost), str(slip), str(profit.quantize(CENT)), json.dumps(stored), winner,
                 p.get('sport')))
        return {'status': status, 'reason': reason, 'title': p['title'], 'cost': str(new_cost),
                'profit': str(profit.quantize(CENT))}

    def settle(self, now: float | None = None) -> int:
        now = self.clock() if now is None else now
        with self.db:
            return self.db.execute("UPDATE paper_trades SET status='settled', settled_at=settle_at "
                                   "WHERE status='open' AND settle_at<=?", (now,)).rowcount

    # ---------- reporting ----------
    def summary(self, now: float | None = None) -> dict:
        now = self.clock() if now is None else now
        self.settle(now)
        rows = self.trades()
        cash, locked = self.balances(rows)
        start = money(self.meta('bankroll'))
        started = float(self.meta('started_at'))
        settled = [t for t in rows if t['status'] == 'settled']
        realized = sum((Decimal(t['profit']) for t in settled), Decimal(0))
        pending = sum((Decimal(t['profit']) for t in rows if t['status'] == 'open'), Decimal(0))
        days = {}
        for t in settled:
            day = datetime.fromtimestamp(t['settled_at'], timezone.utc).astimezone().strftime('%Y-%m-%d')
            days[day] = days.get(day, Decimal(0)) + Decimal(t['profit'])
        running, series = start, []
        for day in sorted(days):
            running += days[day]
            series.append({'day': day, 'profit': str(days[day]), 'bankroll': str(running)})
        elapsed_days = max(1.0, (now - started) / 86400)
        per_day = realized / Decimal(str(round(elapsed_days, 4)))
        count = lambda s: sum(t['status'] == s for t in rows)
        staked = sum((Decimal(t['cost']) for t in settled), Decimal(0))
        return {
            'paper': True, 'live_execution': False, 'started_at': started, 'start_bankroll': str(start),
            'bankroll': str(sum(cash.values()) + sum(locked.values())), 'realized_profit': str(realized),
            'pending_profit': str(pending), 'roi_on_bankroll': str(round(realized / start, 6)),
            'avg_profit_per_arb': str((realized / len(settled)).quantize(CENT)) if settled else None,
            'avg_return_per_arb': str(round(realized / staked, 6)) if staked else None,
            'per_day': str(per_day.quantize(CENT)), 'projected_30_days': str((per_day * 30).quantize(CENT)),
            'days_running': round(elapsed_days, 2),
            'counts': {'placed': count('open') + count('settled'), 'open': count('open'), 'settled': count('settled'),
                       'missed': count('missed'), 'skipped': count('skipped')},
            'venues': {v: {'cash': str(cash[v]), 'locked': str(locked[v])} for v in cash},
            'rebalance': rebalance({k: max(Decimal(0), v) for k, v in cash.items()}),
            'transfers': self.transfers(),
            'series': series, 'settings': {k: None if v is None else str(v) for k, v in self.settings.__dict__.items()},
            'trades': [{**t, 'legs': t['legs']} for t in rows[-300:]][::-1],
        }

    def report(self, now: float | None = None) -> dict:
        """Breakdown by app, pair, league, market, timing and hour (see report.py)."""
        from .report import build
        self.settle(self.clock() if now is None else now)
        return build(self.trades(), self.settings.settle_hours)

    def csv(self, now: float | None = None) -> str:
        """Spreadsheet: one row per arb, with running totals."""
        now = self.clock() if now is None else now
        self.settle(now)
        start = money(self.meta('bankroll'))
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(['Placed (local time)', 'Settles', 'Status', 'Source', 'Game', 'Market', 'Legs',
                    'Total stake', 'Slippage', 'Profit', 'Running profit (settled)', 'Bankroll after',
                    'Note'])
        running = Decimal(0)
        fmt = lambda t: datetime.fromtimestamp(t, timezone.utc).astimezone().strftime('%Y-%m-%d %H:%M')
        for t in self.trades():
            if t['status'] == 'settled':
                running += Decimal(t['profit'])
            legs = '; '.join(f"${l['stake']} {l['outcome']} @ {l['venue']} (pays ${l['payout']})" for l in t['legs'])
            w.writerow([fmt(t['created_at']), fmt(t['settle_at']), t['status'], t['source'], t['title'],
                        t['market'], legs, t['cost'], t['slippage'], t['profit'], str(running),
                        str(start + running), t['reason'] or ''])
        return out.getvalue()
