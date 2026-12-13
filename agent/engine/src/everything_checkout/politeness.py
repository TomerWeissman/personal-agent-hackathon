"""A politeness budget shared by every process on this machine (the engine, the pages, the test drivers and the
reliability gate): this IP also serves the live Checkout API, and tonight 4 Shopify stores answered 429.

Rules (manager, 2026-12-11 04:50 UTC):
- Lookups: at most one lookup request per store per LOOKUP_GAP_S (10 min), unless a cached result is used.
- Test drivers: at most one NEW store visit per STORE_GAP_S (30 s) machine-wide. A "new store visit" is the
  first request to a store that hasn't been visited in the last LOOKUP_GAP_S. Pages for people don't pace
  (EC_VISIT_PACING=1 turns pacing on; test drivers and the gate set it).
- Checkouts: at most one NEW store checkout opened per STORE_GAP_S machine-wide (a store whose checkout wasn't
  opened in the last LOOKUP_GAP_S). EC_VISIT_PACING=checkout paces only this (the demo page, manager
  2026-12-11: a 30 s wait on the price after a paste is bad; the one lookup request is already limited and
  cached). EC_VISIT_PACING=1 paces both.

State lives in one small JSON file under an exclusive lock (fcntl), so separate processes share it:
EC_POLITENESS_FILE, default ~/ec/politeness/visits.json. Only store domains and times are kept.

API (the engine uses it; tools call it directly):
    budget = VisitBudget()
    budget.lookup_allowed(domain) -> (bool, seconds_left)
    budget.record_lookup(domain)
    await budget.pace_new_store(domain)      # waits for the machine-wide slot when pacing is on
    await budget.pace_checkout(domain)       # same, for opening a store's checkout
    budget.record_visit(domain)
"""

import asyncio
import contextlib
import fcntl
import json
import math
import os
import time
from collections.abc import Iterator
from pathlib import Path

LOOKUP_GAP_S = 600
STORE_GAP_S = 30


def _prune(state: dict, now: float) -> None:
    """Old 429 notes, ended rests and the public new-store counts out of the hour drop (the file stays small)."""
    for platform, hits in list(state.get("rate_limited", {}).items()):
        kept = {d: t for d, t in hits.items() if t > now - PLATFORM_WINDOW_S}
        if kept:
            state["rate_limited"][platform] = kept
        else:
            state["rate_limited"].pop(platform)
    for platform, until in list(state.get("platform_rest", {}).items()):
        if until <= now:
            state["platform_rest"].pop(platform)
    for platform, seen in list(state.get("public_new", {}).items()):
        kept = {d: t for d, t in seen.items() if t > now - PUBLIC_WINDOW_S}
        if kept:
            state["public_new"][platform] = kept
        else:
            state["public_new"].pop(platform)


class VisitBudget:
    def __init__(
        self,
        path: Path | None = None,
        pacing: bool | None = None,
        clock=time.time,
        pace_checkouts: bool | None = None,
    ):
        default = Path.home() / "ec" / "politeness" / "visits.json"
        self.path = Path(path or os.environ.get("EC_POLITENESS_FILE") or default)
        mode = os.environ.get("EC_VISIT_PACING", "0")
        self.pacing = mode == "1" if pacing is None else pacing  # lookups (new stores)
        self.pace_checkouts = (
            (mode in ("1", "checkout") or self.pacing) if pace_checkouts is None else pace_checkouts
        )
        self.clock = clock
        # Seconds between two different new stores' checkouts, machine-wide (test drivers: 30; the public demo
        # sets EC_CHECKOUT_GAP_S=10; Tomer's local owner demo turns pacing off).
        self.checkout_gap_s = float(os.environ.get("EC_CHECKOUT_GAP_S") or STORE_GAP_S)

    @contextlib.contextmanager
    def _state(self) -> Iterator[dict]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(".lock"), "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                try:
                    state = json.loads(self.path.read_text())
                except (OSError, ValueError):
                    state = {}
                state.setdefault("lookups", {})
                state.setdefault("visits", {})
                state.setdefault("checkouts", {})
                yield state
                cutoff = self.clock() - 24 * 3600
                for key in ("lookups", "visits", "checkouts"):
                    state[key] = {d: t for d, t in state[key].items() if t > cutoff}
                state["lookup_times"] = {
                    d: [t for t in ts if t > cutoff] for d, ts in state.get("lookup_times", {}).items() if ts
                }
                _prune(state, self.clock())
                # Written whole and swapped in (review round 2, A9): a crash mid-write never leaves half a file.
                tmp = self.path.with_name(self.path.name + ".tmp")
                tmp.write_text(json.dumps(state, sort_keys=True))
                os.replace(tmp, self.path)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def lookup_allowed(self, domain: str, limit: int = 1) -> tuple[bool, int]:
        """At most `limit` lookups per store per LOOKUP_GAP_S (test drivers: 1; the public demo: 3). Returns
        (allowed, seconds until the next slot)."""
        with self._state() as state:
            times = self._lookup_times(state, domain)
        if len(times) < limit:
            return True, 0
        left = min(times) + LOOKUP_GAP_S - self.clock()
        return left <= 0, max(0, int(left))

    def _lookup_times(self, state: dict, domain: str) -> list[float]:
        cutoff = self.clock() - LOOKUP_GAP_S
        times = [t for t in state.setdefault("lookup_times", {}).get(domain, []) if t > cutoff]
        last = state["lookups"].get(domain, 0)  # written by older code too: counted once
        if last > cutoff and not any(abs(t - last) < 1e-6 for t in times):
            times.append(last)
        return times

    def recently_seen(self, domain: str, seconds: float = LOOKUP_GAP_S) -> bool:
        """Any process looked up or opened this store lately (the regression run shares this file)."""
        with self._state() as state:
            cutoff = self.clock() - seconds
            return any(state[key].get(domain, 0) > cutoff for key in ("lookups", "visits", "checkouts"))

    def record_lookup(self, domain: str) -> None:
        with self._state() as state:
            now = self.clock()  # one reading for both keys, so the same lookup is never counted twice
            times = self._lookup_times(state, domain)
            state["lookup_times"][domain] = [*times, now][-10:]
            state["lookups"][domain] = now
            state["visits"][domain] = self.clock()
            state["last_new_store"] = max(state.get("last_new_store", 0), self.clock())

    def record_visit(self, domain: str) -> None:
        with self._state() as state:
            state["visits"][domain] = self.clock()

    def _new_store_wait(self, domain: str) -> float:
        with self._state() as state:
            recent = state["visits"].get(domain, 0) > self.clock() - LOOKUP_GAP_S
            if recent or not self.pacing:
                return 0.0
            wait = state.get("last_new_store", 0) + STORE_GAP_S - self.clock()
            if wait <= 0:
                state["last_new_store"] = self.clock()  # the slot is taken now
            return max(0.0, wait)

    async def pace_new_store(self, domain: str) -> float:
        """With pacing on, waits until no other new store was visited in the last STORE_GAP_S (machine-wide).
        Returns the seconds waited."""
        waited = 0.0
        while (wait := self._new_store_wait(domain)) > 0:
            await asyncio.sleep(min(wait, 5))
            waited += min(wait, 5)
        return waited

    def _checkout_wait(self, domain: str) -> float:
        with self._state() as state:
            now = self.clock()
            if not self.pace_checkouts or state["checkouts"].get(domain, 0) > now - LOOKUP_GAP_S:
                state["checkouts"][domain] = now
                return 0.0
            wait = state.get("last_new_checkout", 0) + self.checkout_gap_s - now
            if wait <= 0:
                state["last_new_checkout"] = now  # the slot is taken now
                state["checkouts"][domain] = now
            return max(0.0, wait)

    async def pace_checkout(self, domain: str, on_wait=None) -> float:
        """With checkout pacing on, waits until no other store's checkout was first opened in the last STORE_GAP_S
        (machine-wide). The same store again (an option or address change) never waits. Returns seconds waited."""
        waited = 0.0
        while (wait := self._checkout_wait(domain)) > 0:
            if on_wait is not None:
                with contextlib.suppress(Exception):
                    on_wait(math.ceil(wait))  # shown to the visitor: why the price isn't in yet
            await asyncio.sleep(min(wait, 5))
            waited += min(wait, 5)
        return waited


# IP-level limiting (2026-12-11/12: Shopify answered 429 to cca-bookstore after a 6-hour rest, after darla and
# sightglasscoffee): two DIFFERENT stores of one platform answering 429 within PLATFORM_WINDOW_S puts the whole
# platform at rest for PLATFORM_REST_S, machine-wide (this IP also serves the live checkout).
PLATFORM_WINDOW_S = 600
PLATFORM_REST_S = 1800


def _platform_state(state: dict) -> tuple[dict, dict]:
    return state.setdefault("rate_limited", {}), state.setdefault("platform_rest", {})


def record_rate_limit(budget: "VisitBudget", platform: str, domain: str) -> bool:
    """Notes a 429 from `domain`; True when it puts `platform` at rest machine-wide (a second store within the
    window)."""
    if not platform:
        return False
    with budget._state() as state:
        seen, rest = _platform_state(state)
        now = budget.clock()
        hits = {d: t for d, t in seen.get(platform, {}).items() if t > now - PLATFORM_WINDOW_S}
        hits[domain] = now
        seen[platform] = hits
        if len(hits) >= 2:
            rest[platform] = now + PLATFORM_REST_S
            return True
    return False


def platform_rest_left(budget: "VisitBudget", platform: str) -> int:
    """Seconds the platform still rests machine-wide (0: none)."""
    if not platform:
        return 0
    with budget._state() as state:
        _, rest = _platform_state(state)
        return max(0, int(rest.get(platform, 0) - budget.clock()))


# The public landing page (everything.dativon.com, 2026-12-13): public traffic may open at most `cap` NEW stores
# of a platform per PUBLIC_WINDOW_S, machine-wide. A store already opened in the window costs nothing again.
PUBLIC_WINDOW_S = 3600


def public_new_store(budget: "VisitBudget", platform: str, domain: str, cap: int) -> bool:
    """True (and the store is counted) when `domain` is not new in the window or the cap still has room."""
    with budget._state() as state:
        now = budget.clock()
        seen = {
            d: t
            for d, t in state.setdefault("public_new", {}).get(platform, {}).items()
            if t > now - PUBLIC_WINDOW_S
        }
        state["public_new"][platform] = seen
        if domain in seen:
            return True
        if len(seen) >= cap:
            return False
        seen[domain] = now
        return True
