"""Sign-in by email magic link and sessions, ported from the Checkout API (release/dec10-speed,
products/checkout_api/src/checkout_api/site/accounts.py: `clean_email`, `digest`, `magic_link`, `redeem`,
`_session`, `session`, `sign_out`), with the PRD's changes:

- A link is made only for an approved email (R2), but the per-email limit counts every request (approved or
  not), so its 429 doesn't tell which emails are approved. The caller shows the same page either way.
- Sessions last 12 hours (R5; the Checkout API's were 30 days) and are made by ONE function (`start_session`)
  for both the email link and Google (the old oauth.py made its own 30-day sessions).
- No accounts table, API keys, plans, instant accounts or login links: a session belongs to an approved email,
  and approval is checked again on every request (R6).
"""

import hashlib
import hmac
import secrets
from dataclasses import dataclass

from everything_checkout.buy.store import Store

MAGIC_LINK_S = 15 * 60
SESSION_S = 12 * 3600
LINKS_PER_EMAIL_PER_HOUR = 5


class SignInError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Session:
    email: str
    csrf: str


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clean_email(email: str) -> str:
    email = (email or "").strip().lower()
    local, at, domain = email.rpartition("@")
    if not at or not local or "." not in domain or len(email) > 200 or any(c.isspace() for c in email):
        raise SignInError(400, "Enter a valid email address.")
    return email


class Accounts:
    def __init__(self, store: Store):
        self.store = store
        self._requests: dict[str, list[float]] = {}

    def request_link(self, email: str) -> str | None:
        """A new magic link token for an approved email, None for any other (nothing is made). Raises 429 past
        LINKS_PER_EMAIL_PER_HOUR requests for this email, approved or not."""
        email = clean_email(email)
        now = self.store.clock()
        recent = [t for t in self._requests.get(email, []) if t > now - 3600]
        if len(recent) >= LINKS_PER_EMAIL_PER_HOUR:
            raise SignInError(429, "Too many sign-in requests for this email. Try again in an hour.")
        self._requests[email] = [*recent, now]
        if not self.store.approved(email):
            return None
        token = secrets.token_urlsafe(32)
        self.store.execute(
            "INSERT INTO magic_links (token_hash, email, expires, created) VALUES (?, ?, ?, ?)",
            (digest(token), email, now + MAGIC_LINK_S, now),
        )
        return token

    def link_email(self, token: str) -> str | None:
        """The email a still-valid link is for (the confirm page shows it); nothing is used up."""
        row = self.store.one("SELECT * FROM magic_links WHERE token_hash = ?", (digest(token or "-"),))
        if row is None or row["used"] or row["expires"] < self.store.clock():
            return None
        return row["email"]

    def redeem(self, token: str) -> str:
        """A magic link to a session token. Single use: marked used inside the transaction, before anything."""
        with self.store.transaction():
            row = self.store.one("SELECT * FROM magic_links WHERE token_hash = ?", (digest(token or "-"),))
            if row is None or row["used"] or row["expires"] < self.store.clock():
                raise SignInError(400, "This sign-in link is used or expired. Ask for a new one.")
            self.store.execute(
                "UPDATE magic_links SET used = ? WHERE token_hash = ?",
                (self.store.clock(), row["token_hash"]),
            )
        return self.start_session(row["email"])

    def start_session(self, email: str) -> str:
        """The one place a session is made (email link and Google alike). Only for an approved email."""
        email = clean_email(email)
        if not self.store.approved(email):
            raise SignInError(403, "This email can't sign in here.")
        token = secrets.token_urlsafe(32)
        now = self.store.clock()
        self.store.execute(
            "INSERT INTO sessions (token_hash, email, csrf, expires, created) VALUES (?, ?, ?, ?, ?)",
            (digest(token), email, secrets.token_urlsafe(24), now + SESSION_S, now),
        )
        return token

    def session(self, token: str | None) -> Session | None:
        """A live session of a STILL approved email (R6), else None."""
        if not token:
            return None
        row = self.store.one("SELECT * FROM sessions WHERE token_hash = ?", (digest(token),))
        if row is None or row["expires"] < self.store.clock() or not self.store.approved(row["email"]):
            return None
        return Session(row["email"], row["csrf"])

    def sign_out(self, token: str | None) -> None:
        if token:
            self.store.execute("UPDATE sessions SET expires = 0 WHERE token_hash = ?", (digest(token),))


def same(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(str(a), str(b))
