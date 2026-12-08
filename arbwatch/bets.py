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
           'notes': _text(raw, 'notes', 1000), 'placed_at': _when(raw, 'placed_at', now)}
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


def summary(bets: list, transactions: list) -> dict:
    """Balances per venue, realized P&L and results by kind (arb / +EV / ...)."""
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
    settled_stake = sum((k['staked'] for k in kinds.values()), Decimal(0))
    open_stake = sum((v['open'] for v in venues.values()), Decimal(0))
    return {
        'venues': out_venues, 'cash_balance': str(total), 'open_stake': str(open_stake),
        'bankroll': str(total + open_stake),  # Cash plus money tied up in open bets.
        'realized_profit': str(realized),
        'roi': None if not settled_stake else str(round(realized / settled_stake, 4)),
        'by_kind': {k: {**v, 'staked': str(v['staked']), 'profit': str(v['profit'])}
                    for k, v in kinds.items() if v['bets']},
        'note': 'Self-reported; not reconciled with any venue account.',
    }


class Ledger:
    def __init__(self, db):
        self.db = db
        initialize(db)

    def list(self, archived=False):
        bets = [dict(id=r[0], updated_at=r[1], payload=json.loads(r[2])) for r in self.db.execute(
            'SELECT id,updated_at,payload FROM bets WHERE archived=? ORDER BY id DESC', (int(archived),))]
        for b in bets:
            p = profit(b['payload'])
            b['profit'] = None if p is None else str(p)
        txs = [dict(id=r[0], payload=json.loads(r[1])) for r in self.db.execute(
            'SELECT id,payload FROM bankroll WHERE archived=0 ORDER BY id DESC')]
        live = bets if not archived else [dict(payload=json.loads(r[0])) for r in self.db.execute(
            'SELECT payload FROM bets WHERE archived=0')]
        return {'bets': bets, 'transactions': txs,
                'summary': summary([b['payload'] for b in live], [t['payload'] for t in txs])}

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
