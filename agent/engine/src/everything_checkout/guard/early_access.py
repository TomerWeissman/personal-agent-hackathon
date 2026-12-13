"""Early-access requests, in one local SQLite file. The only place the demo keeps an email address."""

import hashlib
import re
import sqlite3
import time
from pathlib import Path

EMAIL = re.compile(r"^[^@\s<>\"']{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}$")
SCHEMA = """CREATE TABLE IF NOT EXISTS early_access (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at INTEGER NOT NULL,
  email TEXT NOT NULL,
  company TEXT NOT NULL,
  embed_in TEXT NOT NULL,
  visitor TEXT NOT NULL
)"""


class Invalid(ValueError):
    pass


def clean(text: object, limit: int) -> str:
    value = " ".join(str(text or "").split())
    return "".join(c for c in value if c.isprintable())[:limit]


class EarlyAccess:
    def __init__(self, path: Path, salt: str):
        self.path = Path(path)
        self.salt = salt
        with self._db() as db:
            db.execute(SCHEMA)
        self.path.chmod(0o600)

    def _db(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def add(self, email: str, company: str, embed_in: str, visitor_ip: str) -> None:
        email = clean(email, 254).lower()
        if not EMAIL.match(email):
            raise Invalid("Please enter a valid email.")
        company, embed_in = clean(company, 120), clean(embed_in, 500)
        visitor = hashlib.sha256((self.salt + visitor_ip).encode()).hexdigest()[
            :16
        ]  # abuse checks, not tracking
        with self._db() as db:
            if db.execute("SELECT 1 FROM early_access WHERE email = ? LIMIT 1", (email,)).fetchone():
                return  # already on the waitlist: the same answer, no second row
            db.execute(
                "INSERT INTO early_access (created_at, email, company, embed_in, visitor) VALUES (?, ?, ?, ?, ?)",
                (int(time.time()), email, company, embed_in, visitor),
            )

    def count(self) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) FROM early_access").fetchone()[0]
