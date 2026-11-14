"""Bounded scan history and sampled follow-ups. Never evidence of actual fills."""
from dataclasses import asdict
from decimal import Decimal
import json
import sqlite3
import time
import zlib

from .fees import fee_ceiling, price_grid
from .models import money
from .opportunities import caps

SCHEMA = '''
CREATE INDEX IF NOT EXISTS observations_time ON observations(created_at);
CREATE TABLE IF NOT EXISTS scan_cycles (
 id INTEGER PRIMARY KEY, at REAL NOT NULL, state TEXT NOT NULL,
 games INTEGER NOT NULL, received INTEGER NOT NULL, eligible INTEGER NOT NULL,
 preliminary INTEGER NOT NULL, confirmed INTEGER NOT NULL, duration REAL,
 blockers TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS scan_cycles_time ON scan_cycles(at);
CREATE TABLE IF NOT EXISTS market_samples (
 id INTEGER PRIMARY KEY, at REAL NOT NULL, game_key TEXT NOT NULL,
 title TEXT NOT NULL, payload BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS market_samples_time ON market_samples(at);
CREATE TABLE IF NOT EXISTS followups (
 observation_id INTEGER NOT NULL, target_seconds INTEGER NOT NULL,
 checked_at REAL NOT NULL, result TEXT NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(observation_id,target_seconds)
);
CREATE TABLE IF NOT EXISTS journal (
 id INTEGER PRIMARY KEY, created_at REAL NOT NULL, updated_at REAL NOT NULL,
 archived INTEGER NOT NULL DEFAULT 0, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS journal_revisions (
 id INTEGER PRIMARY KEY, entry_id INTEGER NOT NULL, at REAL NOT NULL, payload TEXT NOT NULL
);
'''


def initialize(db):
    db.executescript(SCHEMA)


def unpack(value):
    return json.loads(zlib.decompress(value))


class History:
    def __init__(self, db):
        self.db = db
        initialize(db)
        row = db.execute('SELECT MAX(at) FROM market_samples').fetchone()
        self.last_sample = row[0] or 0
        self.last_prune = 0

    def record(self, tracker, books, limits, now):
        report = tracker.report
        by_game = {g['key']: g for g in report.get('games', [])}
        matches = {m.key: m for m in tracker.matches}
        by_book = {(b.venue, b.market_id, b.outcome): b for b in books}
        with self.db:
            self.db.execute('''INSERT INTO scan_cycles
                (at,state,games,received,eligible,preliminary,confirmed,duration,blockers)
                VALUES (?,?,?,?,?,?,?,?,?)''', (now, report['state'], report['matched_games'],
                report['markets_received'], report['eligible_games_at_evaluation'],
                report['preliminary_opportunities'], report.get('confirmed_opportunities', 0),
                report.get('cycle_seconds'), json.dumps(report.get('alert_blockers', {}))))
            # A minute of samples provides bounded research context. Alerts and
            # follow-ups have their own timestamps and are not downsampled.
            if now - self.last_sample >= 60 or now < self.last_sample:
                self.db.executemany('INSERT INTO market_samples(at,game_key,title,payload) VALUES (?,?,?,?)',
                    [(g['evaluated_at'], g['key'], g['title'], zlib.compress(json.dumps(g).encode()))
                     for g in by_game.values()])
                self.last_sample = now
            rows = self.db.execute('SELECT id,created_at,payload FROM observations WHERE created_at>=? AND (SELECT COUNT(*) FROM followups WHERE observation_id=observations.id)<3',
                                   (now - 86400,)).fetchall()
            for oid, at, raw in rows:
                p = json.loads(raw)
                if p.get('kind') != 'CONDITIONAL_OPPORTUNITY':
                    continue
                done = {r[0] for r in self.db.execute('SELECT target_seconds FROM followups WHERE observation_id=?', (oid,))}
                game = by_game.get(p['settlement_group'])
                checked = game['evaluated_at'] if game else now
                origin = p.get('rechecked_at') or at
                for target in (5, 15, 30):
                    if target in done or checked < origin + target:
                        continue
                    # Missing/stale evidence is unknown, never proof of a loss
                    # or a price that remained executable.
                    result, detail = (('unknown', {'reason': 'Sampling window missed; no timely evidence'})
                                      if checked - origin > target + 15 else
                                      self.followup(p, game, matches, by_book, limits))
                    detail.update(actual_delay_seconds=round(checked - origin, 3),
                                  quantity=p['quantity'], basis='sampled_quotes_not_fills')
                    self.db.execute('INSERT OR IGNORE INTO followups VALUES (?,?,?,?,?)',
                                    (oid, target, checked, result, json.dumps(detail)))
            if now - self.last_prune >= 900:
                self.db.execute('DELETE FROM observations WHERE created_at<?', (now - 30 * 86400,))
                self.db.execute('DELETE FROM scan_cycles WHERE at<?', (now - 30 * 86400,))
                self.db.execute('DELETE FROM scan_cycles WHERE id <= (SELECT id FROM scan_cycles ORDER BY id DESC LIMIT 1 OFFSET 299999)')
                self.db.execute('DELETE FROM market_samples WHERE at<?', (now - 7 * 86400,))
                self.db.execute('DELETE FROM market_samples WHERE id <= (SELECT id FROM market_samples ORDER BY id DESC LIMIT 1 OFFSET 49999)')
                self.db.execute('DELETE FROM followups WHERE observation_id NOT IN (SELECT id FROM observations)')
                self.last_prune = now

    @staticmethod
    def followup(p, game, matches, books, limits):
        if game is None:
            return 'unknown', {'reason': 'Game not present in this scan'}
        if game['alert_blockers']:
            return 'unknown', {'reason': 'Current data failed qualification', 'blockers': game['alert_blockers']}
        match = matches.get(game['key'])
        if match is None or match.rules_fingerprint != p['rules_fingerprint']:
            return 'unknown', {'reason': 'Rules changed or metadata unavailable'}
        try:
            q = p['quantity']
            total, values = Decimal(0), {}
            for side in ('yes', 'no'):
                venue = p[side + '_venue']
                book = books[(venue, p[side + '_market'], side)]
                prices = caps(book, q)
                if len(prices) <= q:
                    return 'faded', {'reason': 'Insufficient depth at the original quantity'}
                cap = prices[q]
                fee = fee_ceiling(venue, money(game['fee_coefficients'][venue]), cap, q,
                                  grid=price_grid(match.kalshi), side=side)
                total += q * cap + fee
                values[side + '_limit_price'] = str(cap)
            profit = Decimal(q) - total
            qualifies = (profit > 0 and profit >= limits.min_profit and total <= limits.max_cost
                         and profit / total >= limits.min_roi)
            return ('available' if qualifies else 'faded'), {
                **values, 'total_cost': str(total), 'conditional_profit': str(profit),
                'reason': 'Qualifies at original quantity' if qualifies else 'No longer meets price/profit limits'}
        except (KeyError, ValueError, TypeError, ArithmeticError):
            return 'unknown', {'reason': 'Unable to verify fees or depth'}
