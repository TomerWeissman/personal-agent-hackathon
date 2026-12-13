# Forked verbatim (imports rewritten) from products/agent_card/prototype/src/agent_pay/store.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Holder for the one pending purchase request (PRD-0017 R2, R5).

The request and card stay in memory. Only the limits in agent_pay.state go to disk.
"""

import contextlib
import math
import re
import secrets
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from everything_checkout.legacy.agent_pay.state import RequestError, StateFile

APPROVED = "approved"
DECLINED = "declined"
TIMED_OUT = "timed out"
CANCELLED = "cancelled"
PAID = "paid"
PAYMENT_FAILED = "payment failed"
PAYMENT_UNCLEAR = "unclear"

IN_PROGRESS = "payment started and its result was never recorded"
UNCLEAR = "the result of the payment was unclear"
# A payment still running holds its host for at most this long. After that, it died partway through.
IN_PROGRESS_LIMIT_S = 600.0
MAX_DESCRIPTION = 80
MAX_REMEMBERED_CLOSED = 20
# Plain ASCII hosts only: look-alike (IDN), invisible and bidi characters are refused outright.
HOST_PATTERN = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")


@dataclass
class Card:
    name: str
    number: str
    expiry: str
    security_code: str
    email: str = ""
    postal_code: str = ""


@dataclass
class Purchase:
    token: str
    store_url: str
    store_host: str
    amount_usd: float
    description: str
    screenshot: bytes = field(default=b"", repr=False)
    limit_usd: float = 0.0
    # What a block is against, which is the store even when its checkout runs on a processor's own site.
    block_key: str = ""
    decision: str | None = None
    card: Card | None = field(default=None, repr=False)
    done: threading.Event = field(default_factory=threading.Event, repr=False)


def clean_description(text: str) -> str:
    """One short visible line: control and invisible characters dropped, whitespace collapsed."""
    kept = []
    for char in text:
        category = unicodedata.category(char)
        if category in ("Cc", "Zl", "Zp"):
            kept.append(" ")
        elif category != "Cf":
            kept.append(char)
    return " ".join("".join(kept).split())


def store_host(store_url: str) -> str:
    """The host the browser will really visit, or RequestError if the URL is unusual in any way."""
    if any(char.isspace() or not char.isprintable() or char == "\\" for char in store_url):
        raise RequestError("store_url must not contain spaces, backslashes or hidden characters")
    parts = urlsplit(store_url)
    if parts.scheme != "https":
        raise RequestError("store_url must be an https URL")
    if "@" in parts.netloc or "%" in parts.netloc:
        raise RequestError("store_url must not contain a username, password or encoded host")
    host = (parts.hostname or "").rstrip(".")
    if len(host) > 253 or not HOST_PATTERN.match(host):
        raise RequestError("store_url host must be a plain ASCII domain like shop.example.com")
    return host


def check_amount(amount_usd: float, max_usd: float) -> float:
    if not math.isfinite(amount_usd) or not 0.01 <= amount_usd <= max_usd:
        raise RequestError(f"amount_usd must be between 0.01 and {max_usd:.2f}")
    if abs(amount_usd * 100 - round(amount_usd * 100)) > 1e-6:
        raise RequestError("amount_usd must have at most two decimal places")
    return round(amount_usd, 2)


def check_description(description: str) -> str:
    cleaned = clean_description(description)
    if len(cleaned) < 3:
        raise RequestError("description must have at least 3 visible characters")
    if len(cleaned) > MAX_DESCRIPTION:
        raise RequestError(f"description must be at most {MAX_DESCRIPTION} characters")
    return cleaned


def _same_token(expected: str, given: str) -> bool:
    return secrets.compare_digest(expected.encode(), given.encode())


class Approvals:
    """Holds at most one pending purchase; every method is thread-safe.

    After the buyer declines or doesn't answer there is a cooldown, and requests per hour are capped,
    so a looping or misled agent can't flood his phone. Those limits and blocked hosts live in the
    state file, so a reconnect can't reset them.
    """

    def __init__(
        self,
        max_usd: float = 100.0,
        cooldown_s: float = 30.0,
        max_per_hour: int = 60,
        clock: Callable[[], float] = time.time,
        max_over_usd: float = 0.0,
        state_path: Path | None = None,
    ):
        self.max_usd, self.cooldown_s, self.max_per_hour = max_usd, cooldown_s, max_per_hour
        self.max_over_usd = max_over_usd
        self._state = StateFile(state_path)
        self._clock = clock
        self._lock = threading.Lock()
        self._pending: Purchase | None = None
        self._closed: dict[str, str] = {}
        # The open checkout session and the words of the last one to end, both only for the MCP tools to read.
        self.checkout = None
        self._told: set[tuple[str, str]] = set()
        self.last_checkout_result = ""

    def open(
        self,
        store_url: str,
        amount_usd: float,
        description: str,
        screenshot: bytes = b"",
        block_as: str = "",
    ) -> Purchase:
        host = store_host(store_url)
        block_key = block_as or host
        amount = check_amount(amount_usd, self.max_usd)
        cleaned = check_description(description)
        limit = round(min(amount + self.max_over_usd, self.max_usd), 2)
        with self._lock:
            if self._pending is not None:
                raise RequestError("another purchase is already waiting for approval")
            with self._state.update() as state:
                self._check_limits(state, block_key)
                state["opened_at"].append(self._clock())
            self._pending = Purchase(
                secrets.token_urlsafe(24), store_url, host, amount, cleaned, screenshot, limit, block_key
            )
            return self._pending

    def check_store(self, store_url: str) -> None:
        """The same refusals as open, for a step that happens before it."""
        host = store_host(store_url)
        with self._lock, self._state.update() as state:
            self._check_limits(state, host)

    def _check_limits(self, state: dict, host: str) -> None:
        now = self._clock()
        if host in state["blocked_hosts"]:
            raise RequestError(
                f"an earlier payment at {host} had an unclear result and may have charged the card. "
                "Requests for this host are blocked until the buyer checks Wallet and answers in the Agent "
                "Pay app on their iPhone. Ask them to, then try again. Do not work around this"
            )
        if any(
            block["reason"] == IN_PROGRESS and now - block["since"] < IN_PROGRESS_LIMIT_S
            for block in state["blocked_hosts"].values()
        ):
            raise RequestError(
                "another payment is still running. Only one runs at a time, so finish it first"
            )
        last_refusal = state["last_refusal"]
        if last_refusal is not None and now - last_refusal < self.cooldown_s:
            raise RequestError(
                "The buyer did not go ahead with the last request; do not retry unless they ask"
            )
        state["opened_at"] = [t for t in state["opened_at"] if now - t < 3600]
        if len(state["opened_at"]) >= self.max_per_hour:
            raise RequestError(f"limit of {self.max_per_hour} requests per hour reached")

    def new_notes(self, store_url: str, notes: list[str]) -> list[str]:
        """The notes not yet said for this store. Once is enough: the agent may leave it so on purpose."""
        host = urlsplit(store_url).hostname or ""
        with self._lock:
            fresh = [note for note in notes if (host, note) not in self._told]
            self._told.update((host, note) for note in fresh)
            return fresh

    def take_back_opening(self) -> None:
        """A request the relay wouldn't open used up nothing, so it doesn't count against the hourly limit."""
        with self._lock, contextlib.suppress(RequestError), self._state.update() as state:
            if state["opened_at"]:
                state["opened_at"].pop()

    def note_relay_request(self, request_id: str | None, pid: int = 0) -> None:
        """So a later run can close it if this one is killed, rather than the account waiting 15 minutes."""
        with self._lock, contextlib.suppress(RequestError), self._state.update() as state:
            state["open_relay_request"] = {"id": request_id, "pid": pid} if request_id else None

    def noted_relay_request(self) -> dict | None:
        with self._lock, contextlib.suppress(RequestError), self._state.update() as state:
            return state["open_relay_request"]
        return None

    def block_host(self, host: str, reason: str) -> None:
        """Refuse this host until the buyer clears it. `reason` is a fixed label, never page text."""
        with self._lock, self._state.update() as state:
            state["blocked_hosts"][host] = {"reason": reason, "since": self._clock()}

    def blocked_hosts(self) -> dict[str, dict]:
        with self._lock, self._state.update() as state:
            return dict(state["blocked_hosts"])

    def unblock_host(self, host: str) -> None:
        with self._lock, self._state.update() as state:
            state["blocked_hosts"].pop(host, None)

    def close_reason(self, token: str) -> str | None:
        """Why this request is no longer open, for the approval page."""
        with self._lock:
            return self._closed.get(token)

    def record_payment(self, purchase: Purchase, outcome: str) -> None:
        with self._lock:
            self._remember_closed(purchase.token, outcome)

    def _remember_closed(self, token: str, reason: str) -> None:
        self._closed[token] = reason
        while len(self._closed) > MAX_REMEMBERED_CLOSED:
            del self._closed[next(iter(self._closed))]

    def pending_token(self) -> str | None:
        """The token of the undecided request, for the fixed address that needs no push."""
        with self._lock:
            purchase = self._pending
            return purchase.token if purchase and purchase.decision is None else None

    def find(self, token: str) -> Purchase | None:
        """The pending purchase for this token, if it is still undecided."""
        with self._lock:
            purchase = self._pending
            if purchase and purchase.decision is None and _same_token(purchase.token, token):
                return purchase
            return None

    def decide(self, token: str, decision: str, card: Card | None = None) -> bool:
        """Record the buyer's answer once; later answers for the same token are refused."""
        with self._lock:
            purchase = self._pending
            if not purchase or purchase.decision is not None or not _same_token(purchase.token, token):
                return False
            self._settle(purchase, decision, card)
            return True

    def cancel_pending(self) -> None:
        """The agent's call was cancelled: close the open request so the page no longer accepts it."""
        with self._lock:
            if self._pending and self._pending.decision is None:
                self._settle(self._pending, CANCELLED, None)

    def _settle(self, purchase: Purchase, decision: str, card: Card | None) -> None:
        purchase.decision = decision
        self._remember_closed(purchase.token, decision)
        purchase.card = card if decision == APPROVED else None
        purchase.done.set()

    def wait(self, purchase: Purchase, timeout_s: float) -> tuple[str, Card | None]:
        """Block until decided or timed out, then free the slot and hand over the card once."""
        purchase.done.wait(timeout_s)
        with self._lock:
            if purchase.decision is None:
                self._settle(purchase, TIMED_OUT, None)
            if self._pending is purchase:
                self._pending = None
            if purchase.decision in (DECLINED, TIMED_OUT):
                # Nothing was paid here, so a state file that can't be written must not change the answer.
                with contextlib.suppress(RequestError), self._state.update() as state:
                    state["last_refusal"] = self._clock()
            card, purchase.card = purchase.card, None
            purchase.screenshot = b""
            return purchase.decision, card
