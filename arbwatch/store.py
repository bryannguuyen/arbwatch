import json
import sqlite3
from decimal import Decimal
from pathlib import Path

from .engine import Candidate

# Odds API arb keys carry this prefix so the two feeds never retire each other's alerts.
ODDS_KEY_PREFIX = 'odds:'


class Store:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS signals (
                key TEXT PRIMARY KEY, active INTEGER NOT NULL,
                last_at REAL NOT NULL, last_profit TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS observations (
                id INTEGER PRIMARY KEY, created_at REAL NOT NULL,
                payload TEXT NOT NULL, delivery TEXT NOT NULL DEFAULT 'not_requested'
            );
        """)

    def record(self, candidates: list[Candidate], now: float,
               cooldown: float, improvement: Decimal, *, deactivate_missing=True) -> list[tuple[int, dict]]:
        emitted = []
        active_keys = {c.key for c in candidates}
        with self.db:
            if deactivate_missing:
                self._deactivate_missing(active_keys)
            for c in candidates:
                row = self.db.execute(
                    "SELECT active,last_at,last_profit FROM signals WHERE key=?", (c.key,)
                ).fetchone()
                should_emit = row is None or (
                    now - row[1] >= cooldown
                    and (not row[0] or c.profit >= Decimal(row[2]) + improvement)
                )
                if should_emit:
                    payload = c.payload()
                    cur = self.db.execute("INSERT INTO observations(created_at,payload) VALUES (?,?)",
                                          (now, json.dumps(payload)))
                    self.db.execute("INSERT OR REPLACE INTO signals VALUES (?,1,?,?)",
                                    (c.key, now, str(c.profit)))
                    emitted.append((cur.lastrowid, payload))
                elif row and row[0]:
                    self.db.execute("UPDATE signals SET active=1 WHERE key=?", (c.key,))
                # A reappearance inside cooldown remains inactive until it can emit.
            # Bound history for an unattended research daemon.
            self.db.execute("DELETE FROM observations WHERE created_at < ?", (now - 30 * 86400,))
            self.db.execute("DELETE FROM signals WHERE active=0 AND last_at < ?", (now - 86400,))
        return emitted

    def deactivate_missing(self, active_keys, scope=None):
        """scope: None = every signal; 'odds' = only Odds API arbs; 'direct' = everything else.
        With both feeds running, each one only retires its own alerts."""
        with self.db:
            self._deactivate_missing(active_keys, scope)

    def deactivate_keys(self, keys):
        with self.db:
            self.db.executemany('UPDATE signals SET active=0 WHERE key=?', ((key,) for key in keys))

    def _deactivate_missing(self, active_keys, scope=None):
        for key, in self.db.execute('SELECT key FROM signals WHERE active=1').fetchall():
            is_odds = key.startswith(ODDS_KEY_PREFIX)
            if (scope == 'odds' and not is_odds) or (scope == 'direct' and is_odds):
                continue
            if key not in active_keys:
                self.db.execute('UPDATE signals SET active=0 WHERE key=?', (key,))

    def delivery(self, row_id: int, status: str):
        with self.db:
            self.db.execute("UPDATE observations SET delivery=? WHERE id=?", (status, row_id))

    def close(self):
        self.db.close()
