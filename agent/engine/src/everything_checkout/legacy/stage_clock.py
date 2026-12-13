# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/stage_clock.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Where a checkout's time goes: named stages, each split into page loads, model calls, our own waits, and the
rest (clicks, reading the page, typing).

One clock per walk, current on the walk's own thread (`running(clock)`). The walk marks each stage as it
starts (`enter("add_to_cart")`); a stage only moves forward, in STAGES order, so a step that comes round
again (the loop reads every page for the address form) never takes the walk back. Page loads and waits are
counted by wrapping Playwright's own goto / wait_for_load_state / wait_for_timeout once, for every caller
(the navigator, agent_pay, the dry run), and only while a clock is current on that thread; with none, the
wrappers are a plain call. Timing never changes the walk: every hook swallows its own errors.
"""

import contextlib
import functools
import threading
import time
from collections.abc import Callable, Iterator

# In walk order. A Shopify dry run picks its option from the store's product data before the browser opens,
# so choose_options, start_browser and load_product_page share a rank: each may follow the others, once.
# A Shopify cart link (cart_ready) starts at add_to_cart: the link adds the item and opens the checkout.
# The API adds "queued" (created to claimed) in front.
STAGES = (
    "start_browser",
    "choose_options",
    "load_product_page",
    "add_to_cart",
    "go_to_checkout",
    "shipping_contact",
    "read_total",
    "payment",
    "screenshot",
    "wrap_up",
)
RANK = {name: index for index, name in enumerate(STAGES)}
RANK["start_browser"] = RANK["choose_options"] = RANK["load_product_page"]
# page_load: goto, reload, load-state waits; idle_wait: waits for the network to go quiet (settle()'s 3 s cap,
# which pages with trackers or chat widgets always use up); model: the learner's rules and AI helpers; waits:
# our fixed waits and polls (wait_for_timeout, the dry run's approval poll); other: the rest (clicks, reading
# the page, typing).
PARTS = ("page_load", "idle_wait", "model", "waits", "other")

_current = threading.local()


class StageClock:
    """The stages of one walk. `on_stage(name, started_at)` is told each new stage (the API's live field)."""

    def __init__(
        self,
        on_stage: Callable[[str, float], None] | None = None,
        wall: Callable[[], float] = time.time,
        mono: Callable[[], float] = time.monotonic,
    ):
        self.on_stage, self.wall, self.mono = on_stage, wall, mono
        self.stages: list[dict] = []
        self._open: dict | None = None
        self._lock = threading.Lock()
        self._parts: list[list[float]] = []  # a stack of [part index, child seconds]

    @property
    def current(self) -> str:
        return self._open["name"] if self._open else ""

    def mark(self) -> tuple[float, float]:
        """Now, for a later `enter(name, since=...)`: a stage known only once its step did something."""
        return self.mono(), self.wall()

    def enter(self, name: str, since: tuple[float, float] | None = None) -> bool:
        """Starts stage `name`, ending the one before. False (and nothing changes) for a step back or a stage
        already passed. `since` (from mark()) starts it earlier, never before the open stage started."""
        if name not in RANK:
            return False
        with self._lock:
            if any(s["name"] == name for s in self.stages):
                return False
            if self._open is not None and (
                name == self._open["name"] or RANK[name] < RANK[self._open["name"]]
            ):
                return False
            now_mono, now_wall = since or (self.mono(), self.wall())
            if self._open is not None and now_mono < self._open["_mono"]:
                now_mono, now_wall = self._open["_mono"], self._open["started_at"]
            self._close(now_mono)
            self._open = {"name": name, "started_at": round(now_wall, 3), "_mono": now_mono}
            self._open.update({part: 0.0 for part in PARTS})
        if self.on_stage is not None:
            with contextlib.suppress(Exception):
                self.on_stage(name, round(now_wall, 3))
        return True

    def finish(self) -> list[dict]:
        """Ends the open stage. Returns the stages: [{name, started_at, seconds, and each of PARTS}], seconds
        rounded to 0.1."""
        with self._lock:
            self._close(self.mono())
        return self.stages

    def add(self, part: str, seconds: float) -> None:
        with self._lock:
            if self._open is not None and part in PARTS and seconds > 0:
                self._open[part] += seconds

    @contextlib.contextmanager
    def part(self, part: str) -> Iterator[None]:
        """Counts the time inside as `part`, less any inner part (a page load inside a model call counts once,
        as a page load)."""
        frame = [PARTS.index(part), 0.0]
        self._parts.append(frame)
        started = self.mono()
        try:
            yield
        finally:
            took = self.mono() - started
            with contextlib.suppress(ValueError):
                self._parts.remove(frame)
            if self._parts:
                self._parts[-1][1] += took
            self.add(part, max(0.0, took - frame[1]))

    def _close(self, now_mono: float) -> None:
        if self._open is None:
            return
        stage = self._open
        seconds = max(0.0, now_mono - stage.pop("_mono"))
        counted = sum(stage[part] for part in PARTS if part != "other")
        stage["other"] = max(0.0, seconds - counted)
        stage["seconds"] = round(seconds, 1)
        for part in PARTS:
            stage[part] = round(min(stage[part], seconds), 1)
        self.stages.append(
            {"name": stage["name"], "started_at": stage["started_at"], "seconds": stage["seconds"]}
            | {part: stage[part] for part in PARTS}
        )
        self._open = None


@contextlib.contextmanager
def running(clock: StageClock | None) -> Iterator[StageClock | None]:
    """Makes `clock` current on this thread for the walk inside."""
    before = getattr(_current, "clock", None)
    _current.clock = clock
    if clock is not None:
        _wrap_playwright()
    try:
        yield clock
    finally:
        _current.clock = before


def current() -> StageClock | None:
    return getattr(_current, "clock", None)


def enter(name: str, since: tuple[float, float] | None = None) -> None:
    """Starts a stage on this thread's clock, if there is one."""
    clock = current()
    if clock is not None:
        with contextlib.suppress(Exception):
            clock.enter(name, since)


def mark() -> tuple[float, float] | None:
    clock = current()
    return clock.mark() if clock is not None else None


@contextlib.contextmanager
def part(name: str) -> Iterator[None]:
    """Counts the time inside as `name` on this thread's clock, if there is one."""
    clock = current()
    if clock is None:
        yield
        return
    with clock.part(name):
        yield


# --- Playwright, wrapped once ---

_wrapped = False
_wrap_lock = threading.Lock()
PAGE_LOADS = ("goto", "reload", "go_back", "wait_for_load_state", "wait_for_url", "wait_for_navigation")
WAITS = ("wait_for_timeout",)


def _wrap_playwright() -> None:
    global _wrapped
    with _wrap_lock:
        if _wrapped:
            return
        _wrapped = True
        with contextlib.suppress(Exception):
            from playwright.sync_api import Frame, Page

            for cls in (Page, Frame):
                for name, kind in [(n, "page_load") for n in PAGE_LOADS] + [(n, "waits") for n in WAITS]:
                    original = getattr(cls, name, None)
                    if original is not None and not getattr(original, "_stage_clock", False):
                        setattr(cls, name, _counted(original, kind))


def _counted(original: Callable, kind: str) -> Callable:
    @functools.wraps(original)
    def counted(*args, **kwargs):
        clock = current()
        if clock is None:
            return original(*args, **kwargs)
        state = kwargs.get("state", args[1] if len(args) > 1 else "")
        with clock.part("idle_wait" if state == "networkidle" else kind):
            return original(*args, **kwargs)

    counted._stage_clock = True  # type: ignore[attr-defined]
    return counted
