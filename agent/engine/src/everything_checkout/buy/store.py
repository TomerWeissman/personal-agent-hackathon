"""The page's own SQLite database, ~/ec/buy-data/buy.db (0600; PRD R26). Tables: approved emails, magic links,
sessions, the real-order log and the CLI's change log. Never a card, an address, an email body or a token in
clear (tokens are SHA-256 only)."""

import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS approved_emails (email TEXT PRIMARY KEY, approved_at REAL NOT NULL, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS magic_links (token_hash TEXT PRIMARY KEY, email TEXT NOT NULL, expires REAL NOT NULL,
  created REAL NOT NULL, used REAL);
CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, email TEXT NOT NULL, csrf TEXT NOT NULL,
  expires REAL NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS real_orders (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, email TEXT NOT NULL,
  store TEXT NOT NULL, total_cents INTEGER, outcome TEXT NOT NULL, order_number TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS locks (email TEXT PRIMARY KEY, locked_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cli_log (at REAL NOT NULL, command TEXT NOT NULL);
"""


class Store:
    def __init__(self, path: Path, clock=time.time):
        path = Path(path)
        new = not path.exists()
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        if new:
            path.chmod(0o600)
        self.db.executescript(SCHEMA)
        self.clock = clock
        self._lock = threading.RLock()

    def execute(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self.db.execute(sql, args)

    def one(self, sql: str, args: tuple = ()) -> dict | None:
        with self._lock:
            row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self.db.execute(sql, args).fetchall()]

    @contextmanager
    def transaction(self):
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    # --- approvals (manual, by Tomer, through the CLI; ported idea: checkout_api/site/early_access.py) ---

    def approved(self, email: str) -> bool:
        """There is no gate-off setting here: an email is approved only if it is in the list (R6)."""
        return (
            self.one("SELECT 1 AS ok FROM approved_emails WHERE email = ?", (email.strip().lower(),))
            is not None
        )

    def approve(self, email: str, source: str = "cli") -> None:
        self.execute("INSERT OR REPLACE INTO approved_emails (email, approved_at, source) VALUES (?, ?, ?)",
                     (email.strip().lower(), self.clock(), source))  # fmt: skip

    def revoke(self, email: str) -> None:
        email = email.strip().lower()
        self.execute("DELETE FROM approved_emails WHERE email = ?", (email,))
        self.execute("UPDATE sessions SET expires = 0 WHERE email = ?", (email,))

    def log_cli(self, command: str) -> None:
        self.execute("INSERT INTO cli_log (at, command) VALUES (?, ?)", (self.clock(), command[:200]))

    # --- real orders (R14, R16) ---

    def log_order(self, email: str, store: str, total_cents: int | None, outcome: str, number: str = "",
                  reason: str = "") -> int:  # fmt: skip
        cursor = self.execute(
            "INSERT INTO real_orders (at, email, store, total_cents, outcome, order_number, reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (self.clock(), email, store, total_cents, outcome, number[:40], reason[:300]),
        )
        return int(cursor.lastrowid)

    def update_order(
        self, order_id: int, total_cents: int | None, outcome: str, number: str, reason: str
    ) -> None:
        self.execute(
            "UPDATE real_orders SET total_cents = ?, outcome = ?, order_number = ?, reason = ? WHERE id = ?",
            (total_cents, outcome, number[:40], reason[:300], order_id),
        )

    def orders_since(self, email: str, since: float) -> list[dict]:
        return self.all("SELECT * FROM real_orders WHERE email = ? AND at >= ? ORDER BY at", (email, since))

    def last_order(self, email: str) -> dict | None:
        return self.one("SELECT * FROM real_orders WHERE email = ? ORDER BY id DESC LIMIT 1", (email,))

    def locked(self, email: str) -> bool:
        return self.one("SELECT 1 AS ok FROM locks WHERE email = ?", (email,)) is not None

    def lock(self, email: str) -> None:
        self.execute("INSERT OR REPLACE INTO locks (email, locked_at) VALUES (?, ?)", (email, self.clock()))

    def reset_lock(self, email: str) -> None:
        self.execute("DELETE FROM locks WHERE email = ?", (email.strip().lower(),))
