"""The real-order rules of the page, kept outside the engine (PRD R13 to R18, R20).

- `refusal_before_body`: what the middleware checks before a real Pay's body is read (kill switch, lock).
- `Prices`: the totals the SERVER sent (the staged full price after the last pre-stage, the exact total of the
  last "Total is $X. Pay?"), so a shown or confirmed total from the browser is checked against them (R15).
- `budget_refusal`: the per-account limits per rolling 24 hours (R16).
- `MachineLock`: one real purchase at a time on this machine (R17), an flock on ~/ec/buy-data/real-order.lock.
"""

import asyncio
import contextlib
import fcntl
import time
from dataclasses import dataclass, field

from everything_checkout.buy.store import Store
from everything_checkout.safety import HARD_CAP_CENTS

ORDER_CAP_CENTS = (
    HARD_CAP_CENTS  # the engine's own cap, one constant (review round 2, B11); not configurable (R15)
)
DAY_S = 24 * 3600
MAX_ORDERS_PER_DAY = 3
MAX_CENTS_PER_DAY = HARD_CAP_CENTS
LOCK_AFTER_BAD = 3
SPENT = ("placed", "unclear")  # count toward the day's purchases and dollars
BAD = ("failed", "unclear")  # count toward the lock (not "stopped" or "asked")


def refusal_before_body(settings, store: Store, email: str) -> str:
    if not settings.real_switch_on():
        return "real orders are off on this page (EC_BUY_REAL and `bin/buy on`)"
    if store.locked(email):
        return "real orders are locked for this account after failed or unclear orders (bin/buy reset-lock)"
    return ""


def budget_refusal(store: Store, email: str, total_cents: int, now: float | None = None) -> str:
    now = time.time() if now is None else now
    if total_cents > ORDER_CAP_CENTS:
        return f"the total is over the ${ORDER_CAP_CENTS // 100} cap per order"
    orders = store.orders_since(email, now - DAY_S)
    spent = [o for o in orders if o["outcome"] in SPENT]
    if len(spent) >= MAX_ORDERS_PER_DAY:
        return f"the day's limit of {MAX_ORDERS_PER_DAY} real purchases is reached"
    dollars = sum(o["total_cents"] or 0 for o in spent)
    if dollars + total_cents > MAX_CENTS_PER_DAY:
        return f"this would pass the day's ${MAX_CENTS_PER_DAY // 100} total (${dollars / 100:.2f} spent)"
    return ""


def day_room(store: Store, email: str, now: float | None = None) -> int:
    """Dollars (in cents) still allowed today for this account."""
    now = time.time() if now is None else now
    spent = [o for o in store.orders_since(email, now - DAY_S) if o["outcome"] in SPENT]
    return max(0, MAX_CENTS_PER_DAY - sum(o["total_cents"] or 0 for o in spent))


def lock_if_due(store: Store, email: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    bad = [o for o in store.orders_since(email, now - DAY_S) if o["outcome"] in BAD]
    if len(bad) >= LOCK_AFTER_BAD:
        store.lock(email)
        return True
    return False


@dataclass
class Prices:
    """What the server told the page, per order fingerprint."""

    requested: str = ""  # fingerprint of the last pre-stage asked for
    staged: dict = field(
        default_factory=dict
    )  # fingerprint -> {"total": cents, "currency": str, "items": [...]}
    asked: dict = field(default_factory=dict)  # fingerprint -> exact total of the last "Pay?" (used once)

    def on_event(self, event: dict) -> None:
        # The staged full price (the pre-stage's own event names its method); not the re-read during Pay.
        # Filed under the order the engine says it staged (review round 2, A8), never just the last one asked
        # for: a slow older staging can no longer land under a newer order's fingerprint.
        key = event.get("fingerprint") or ""
        if event.get("type") == "prices" and "method" in event and key:
            prices = event.get("prices") or {}
            self.staged[key] = {
                "total": prices.get("total_cents"),
                "currency": prices.get("currency") or "USD",
                "items": list(event.get("line_items") or [])[:10],
            }

    def check(self, fingerprint: str, shown: int | None, confirmed: int | None) -> str:
        staged = self.staged.get(fingerprint)
        if staged is None or staged["total"] is None:
            return "wait for the full price before a real Pay"
        if staged["currency"] != "USD":
            return "real orders are in US dollars only"
        if shown != staged["total"]:
            return "the total shown doesn't match the full price this page sent"
        if confirmed is not None and self.asked.get(fingerprint) != confirmed:
            return "that confirmed total isn't the one this page asked about"
        return ""

    async def wait_full(self, fingerprint: str, cap_s: float) -> str:
        """Pay pressed before the full price: wait (polling, capped) for this order's staged full price.
        "" when it is in and in US dollars, else why not."""
        loop = asyncio.get_running_loop()
        end = loop.time() + cap_s
        while loop.time() < end:
            staged = self.staged.get(fingerprint)
            if staged is not None and staged["total"] is not None:
                return "" if staged["currency"] == "USD" else "real orders are in US dollars only"
            await asyncio.sleep(0.2)
        return "the store's full price didn't arrive in time; nothing was paid"

    def use_confirmation(self, fingerprint: str) -> None:
        self.asked.pop(fingerprint, None)


class MachineLock:
    def __init__(self, path):
        self.path, self.handle = path, None

    def acquire(self) -> bool:
        handle = open(self.path, "a")  # noqa: SIM115 - held until release()
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self.handle = handle
        return True

    def release(self) -> None:
        if self.handle is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(self.handle, fcntl.LOCK_UN)
            self.handle.close()
            self.handle = None
