"""Bet log and bankroll: bets you placed yourself, entered by hand. Paper tool:
nothing here talks to a venue. Money is Decimal; amounts are dollars."""
from datetime import datetime
from decimal import Decimal
import json
import time

from .models import money

SCHEMA = '''
CREATE TABLE IF NOT EXISTS bets (
 id INTEGER PRIMARY KEY, created_at REAL NOT NULL, updated_at REAL NOT NULL,
 archived INTEGER NOT NULL DEFAULT 0, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bankroll (
 id INTEGER PRIMARY KEY, created_at REAL NOT NULL, archived INTEGER NOT NULL DEFAULT 0,
 payload TEXT NOT NULL
);
'''
VENUES = ('kalshi', 'polymarket_us', 'novig', 'prophetx', 'other')
KINDS = ('arb', 'ev', 'momentum', 'other')
STATUSES = ('open', 'won', 'lost', 'void', 'cashed_out')
CENT = Decimal('0.01')
MAX = Decimal('10000000')


def initialize(db):
    db.executescript(SCHEMA)


def _text(raw, key, maximum, required=False):
    value = raw.get(key, '')
    if not isinstance(value, str) or len(value) > maximum or (required and not value.strip()):
        raise ValueError(f'Invalid {key}')
    return value.strip()


def _amount(raw, key, low=Decimal(0), default='0', allow_negative=False):
    value = money(raw.get(key, default))
    if (not value.is_finite() or abs(value) > MAX or value != value.quantize(CENT)
            or (not allow_negative and value < low)):
        raise ValueError(f'Invalid {key}')
    return value


def _when(raw, key, now):
    try:
        date = datetime.fromisoformat(str(raw.get(key)).replace('Z', '+00:00'))
        if date.tzinfo is None or not 0 < date.timestamp() <= now + 300:
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        raise ValueError(f'Invalid {key}') from None
    return date.isoformat()


def validate_bet(raw, now=None):
    now = time.time() if now is None else now
    if not isinstance(raw, dict):
        raise ValueError('Expected a bet')
    bet = {'event': _text(raw, 'event', 200, True), 'market': _text(raw, 'market', 200),
           'pick': _text(raw, 'pick', 200, True), 'group': _text(raw, 'group', 60),
           'notes': _text(raw, 'notes', 1000), 'placed_at': _when(raw, 'placed_at', now),
           # Links a bet to an Odds API market so the closing line can be tracked (optional).
           'market_ref': _text(raw, 'market_ref', 300), 'outcome': _text(raw, 'outcome', 200)}
    starts = raw.get('commence_at')
    bet['commence_at'] = float(starts) if isinstance(starts, (int, float)) and 0 < starts < 1e11 else None
    for key in ('close_odds', 'close_source', 'close_at'):  # Written by track_closing, kept on edits.
        if raw.get(key) not in (None, ''):
            bet[key] = raw[key] if key != 'close_odds' else str(money(raw[key]))
    for key, allowed in (('venue', VENUES), ('kind', KINDS), ('status', STATUSES)):
        if raw.get(key) not in allowed:
            raise ValueError(f'Invalid {key}')
        bet[key] = raw[key]
    odds = money(raw.get('odds', '0'))
    if not odds.is_finite() or not Decimal('1.001') <= odds <= 1000:
        raise ValueError('Odds must be decimal odds above 1 (e.g. 1.91)')
    bet['odds'] = str(odds)
    stake = _amount(raw, 'stake')
    if stake <= 0:
        raise ValueError('Stake must be above 0')
    bet['stake'] = str(stake)
    bet['fee'] = str(_amount(raw, 'fee'))
    if bet['status'] == 'cashed_out':
        bet['cashout'] = str(_amount(raw, 'cashout'))
    elif raw.get('cashout') not in (None, '', '0', '0.00'):
        raise ValueError('Cash-out amount needs status cashed_out')
    return bet


def returned(bet) -> Decimal | None:
    """Money the venue paid back (stake included). None while open."""
    status, stake = bet['status'], money(bet['stake'])
    if status == 'open':
        return None
    if status == 'won':
        return (stake * money(bet['odds'])).quantize(CENT)
    if status == 'void':
        return stake
    if status == 'cashed_out':
        return money(bet['cashout'])
    return Decimal(0)


def profit(bet) -> Decimal | None:
    back = returned(bet)
    return None if back is None else back - money(bet['stake']) - money(bet['fee'])


def validate_transaction(raw, now=None):
    now = time.time() if now is None else now
    if not isinstance(raw, dict) or raw.get('venue') not in VENUES:
        raise ValueError('Invalid venue')
    if raw.get('kind') not in ('deposit', 'withdrawal', 'adjustment'):
        raise ValueError('Invalid kind')
    amount = _amount(raw, 'amount', allow_negative=True)
    if amount == 0 or (raw['kind'] != 'adjustment' and amount < 0):
        raise ValueError('Enter a positive amount (adjustments may be negative)')
    return {'venue': raw['venue'], 'kind': raw['kind'], 'amount': str(amount),
            'at': _when(raw, 'at', now), 'note': _text(raw, 'note', 300)}


def summary(bets: list, transactions: list, real=None) -> dict:
    """Balances per venue, realized P&L and results by kind (arb / +EV / ...).
    real: {'checked_at', 'cash': {venue: Decimal}} from `keys`; when given, move-money
    tips use your actual cash in each app instead of the hand-entered log."""
    venues = {v: {'deposits': Decimal(0), 'withdrawals': Decimal(0), 'adjustments': Decimal(0),
                  'staked': Decimal(0), 'returned': Decimal(0), 'open': Decimal(0)} for v in VENUES}
    for t in transactions:
        v, amount = venues[t['venue']], money(t['amount'])
        v[{'deposit': 'deposits', 'withdrawal': 'withdrawals', 'adjustment': 'adjustments'}[t['kind']]] += amount
    kinds = {k: {'bets': 0, 'settled': 0, 'won': 0, 'staked': Decimal(0), 'profit': Decimal(0)} for k in KINDS}
    for b in bets:
        v, k = venues[b['venue']], kinds[b['kind']]
        cost = money(b['stake']) + money(b['fee'])
        v['staked'] += cost
        k['bets'] += 1
        back = returned(b)
        if back is None:
            v['open'] += money(b['stake'])
            continue
        v['returned'] += back
        k['settled'] += 1
        k['won'] += b['status'] == 'won'
        k['staked'] += cost
        k['profit'] += back - cost
    out_venues, total = {}, Decimal(0)
    for name, v in venues.items():
        balance = v['deposits'] - v['withdrawals'] + v['adjustments'] - v['staked'] + v['returned']
        if any(v.values()):
            out_venues[name] = {**{k: str(x) for k, x in v.items()}, 'balance': str(balance)}
        total += balance
    realized = sum((k['profit'] for k in kinds.values()), Decimal(0))
    clvs = [c for c in (clv(b) for b in bets) if c is not None]
    # Expected profit if the closing fair price was right: stake x CLV. Compare with what happened.
    expected = sum((money(b['stake']) * clv(b) for b in bets if clv(b) is not None), Decimal(0))
    actual = sum((profit(b) for b in bets if clv(b) is not None and profit(b) is not None), Decimal(0))
    settled_stake = sum((k['staked'] for k in kinds.values()), Decimal(0))
    open_stake = sum((v['open'] for v in venues.values()), Decimal(0))
    return {
        'venues': out_venues, 'cash_balance': str(total), 'open_stake': str(open_stake),
        'bankroll': str(total + open_stake),  # Cash plus money tied up in open bets.
        'realized_profit': str(realized),
        'roi': None if not settled_stake else str(round(realized / settled_stake, 4)),
        'clv': {'bets': len(clvs), 'average': str(round(sum(clvs) / len(clvs), 4)) if clvs else None,
                'beat_close': sum(c > 0 for c in clvs), 'expected_profit': str(expected.quantize(Decimal('0.01'))),
                'actual_profit': str(actual.quantize(Decimal('0.01')))},
        'rebalance': rebalance({v: a for v, a in real['cash'].items() if v in VENUES} if real else
                               {n: money(v['balance']) for n, v in out_venues.items() if n != 'other'}),
        'real_cash': None if not real else {'checked_at': real['checked_at'],
                                            'cash': {v: str(a) for v, a in real['cash'].items()}},
        'by_kind': {k: {**v, 'staked': str(v['staked']), 'profit': str(v['profit'])}
                    for k, v in kinds.items() if v['bets']},
        'note': 'Self-reported; not reconciled with any venue account.',
    }


class Ledger:
    def __init__(self, db):
        self.db = db
        initialize(db)

    def list(self, archived=False, real=None):
        bets = [dict(id=r[0], updated_at=r[1], payload=json.loads(r[2])) for r in self.db.execute(
            'SELECT id,updated_at,payload FROM bets WHERE archived=? ORDER BY id DESC', (int(archived),))]
        for b in bets:
            p = profit(b['payload'])
            b['profit'] = None if p is None else str(p)
            c = clv(b['payload'])
            b['clv'] = None if c is None else str(c)
        txs = [dict(id=r[0], payload=json.loads(r[1])) for r in self.db.execute(
            'SELECT id,payload FROM bankroll WHERE archived=0 ORDER BY id DESC')]
        live = bets if not archived else [dict(payload=json.loads(r[0])) for r in self.db.execute(
            'SELECT payload FROM bets WHERE archived=0')]
        return {'bets': bets, 'transactions': txs,
                'summary': summary([b['payload'] for b in live], [t['payload'] for t in txs], real)}

    def save_bet(self, raw, oid=None):
        bet, now = validate_bet(raw), time.time()
        with self.db:
            if oid is None:
                oid = self.db.execute('INSERT INTO bets(created_at,updated_at,payload) VALUES (?,?,?)',
                                      (now, now, json.dumps(bet))).lastrowid
            elif not self.db.execute('UPDATE bets SET updated_at=?,payload=? WHERE id=? AND archived=0',
                                     (now, json.dumps(bet), oid)).rowcount:
                raise ValueError('Bet not found')
        return {'id': oid, 'payload': bet}

    def archive_bet(self, oid, archived):
        if type(archived) is not bool:
            raise ValueError('Invalid archive value')
        with self.db:
            if not self.db.execute('UPDATE bets SET archived=?,updated_at=? WHERE id=?',
                                   (int(archived), time.time(), oid)).rowcount:
                raise ValueError('Bet not found')
        return {'ok': True}

    def add_transaction(self, raw):
        tx = validate_transaction(raw)
        with self.db:
            oid = self.db.execute('INSERT INTO bankroll(created_at,payload) VALUES (?,?)',
                                  (time.time(), json.dumps(tx))).lastrowid
        return {'id': oid, 'payload': tx}

    def remove_transaction(self, oid):
        with self.db:
            if not self.db.execute('UPDATE bankroll SET archived=1 WHERE id=? AND archived=0', (oid,)).rowcount:
                raise ValueError('Transaction not found')
        return {'ok': True}


def rebalance(cash: dict, min_move=Decimal('25')) -> list:
    """Transfers that bring every app back to an even share of the cash (fewest moves first)."""
    cash = {k: money(v) for k, v in cash.items()}
    if len(cash) < 2:
        return []
    target = (sum(cash.values()) / len(cash)).quantize(Decimal('0.01'))
    give = sorted(((v - target, k) for k, v in cash.items() if v - target >= min_move), reverse=True)
    need = sorted(((target - v, k) for k, v in cash.items() if target - v >= min_move), reverse=True)
    moves, give, need = [], [list(x) for x in give], [list(x) for x in need]
    while give and need:
        amount = min(give[0][0], need[0][0]).quantize(Decimal('1'))
        if amount >= min_move:
            moves.append({'from': give[0][1], 'to': need[0][1], 'amount': str(amount)})
        give[0][0] -= amount
        need[0][0] -= amount
        if give[0][0] < min_move:
            give.pop(0)
        if need and need[0][0] < min_move:
            need.pop(0)
    return moves


def closing_price(group: dict, outcome: str):
    """Fair odds (no-vig FanDuel/DraftKings) for an outcome, else the best price anywhere."""
    p = (group.get('fair_probability') or {}).get(outcome)
    try:
        if p is not None and Decimal('0') < Decimal(str(p)) < 1:
            return (1 / Decimal(str(p))).quantize(Decimal('0.0001')), 'fair'
    except ArithmeticError:
        pass
    best = [Decimal(str(q['odds'])) for q in group.get('quotes', []) if q.get('outcome') == outcome
            and q.get('odds') not in (None, '')]
    return (max(best), 'best') if best else (None, None)


def clv(bet) -> Decimal | None:
    """Closing line value: how much better your odds were than the closing price."""
    if not bet.get('close_odds'):
        return None
    return (money(bet['odds']) / money(bet['close_odds']) - 1).quantize(Decimal('0.0001'))


def track_closing(db_path, groups, now=None) -> int:
    """After each scan: store the latest pre-game price for linked bets. The last one before
    the game starts is the closing line. Returns how many bets were updated."""
    import sqlite3
    from contextlib import closing
    now = time.time() if now is None else now
    by_ref = {f"{g.get('event_id')}|{g.get('market')}": g for g in groups or [] if isinstance(g, dict)}
    if not by_ref:
        return 0
    changed = 0
    with closing(sqlite3.connect(db_path, timeout=3)) as db:
        initialize(db)
        rows = db.execute('SELECT id,payload FROM bets WHERE archived=0').fetchall()
        with db:
            for oid, raw in rows:
                bet = json.loads(raw)
                g = by_ref.get(bet.get('market_ref') or '')
                starts = bet.get('commence_at') or (g or {}).get('commence_at')
                if not g or not bet.get('outcome') or (starts and now >= float(starts)):
                    continue
                price, source = closing_price(g, bet['outcome'])
                if price is None:
                    continue
                bet.update(close_odds=str(price), close_source=source, close_at=now)
                db.execute('UPDATE bets SET payload=? WHERE id=?', (json.dumps(bet), oid))
                changed += 1
    return changed
