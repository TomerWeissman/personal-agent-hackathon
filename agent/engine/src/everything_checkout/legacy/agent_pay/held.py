# Forked verbatim (imports rewritten) from products/agent_card/prototype/src/agent_pay/held.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Dry runs only (the Checkout API): reading the total and the test-card fill share one Playwright connection
to the job's browser, instead of a new Playwright and a new CDP connection each, and the total's picture is
the viewport (the fill takes the full, covered picture the dry run keeps). Turned on by `holding()` on the
walk's thread; without it, `browser()` opens and closes its own connection exactly as before, so real orders
and the phone's picture are unchanged.

Inside `holding()`, every Playwright use on that thread must go through `browser()`: the sync API can't start
a second Playwright on a thread that has one running."""

import contextlib
import threading
from collections.abc import Iterator

from playwright.sync_api import Browser, sync_playwright

_slot = threading.local()


@contextlib.contextmanager
def holding() -> Iterator[None]:
    if getattr(_slot, "held", None) is not None:
        yield
        return
    _slot.held = {}
    try:
        yield
    finally:
        held, _slot.held = _slot.held, None
        if held.get("playwright") is not None:
            with contextlib.suppress(Exception):
                held["playwright"].stop()


def active() -> bool:
    return getattr(_slot, "held", None) is not None


@contextlib.contextmanager
def browser(cdp_url: str) -> Iterator[Browser]:
    """The job's browser over CDP: the held connection inside holding(), else one of its own."""
    held = getattr(_slot, "held", None)
    if held is None:
        with sync_playwright() as playwright:
            yield playwright.chromium.connect_over_cdp(cdp_url)
        return
    if held.get("playwright") is None:
        held["playwright"] = sync_playwright().start()
    connected = held.get(cdp_url)
    if connected is None or not connected.is_connected():
        connected = held[cdp_url] = held["playwright"].chromium.connect_over_cdp(cdp_url)
    yield connected
