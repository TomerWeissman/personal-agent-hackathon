# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/departures.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Who sent the browser off the store's site: one of the worker's own presses, or the page's own script.

pentel.com (2026-11-10, reproduced read-only on the VPS with the worker's job browser): with no press, the
store's own Shopify app (region-restrictions, initBotBlocker in ip-blocker-embed.min.js) script-navigated to
/url?q=https://www.google.com/, and Google's "unusual traffic" CAPTCHA was where the browser landed. That is
the store blocking us (it recognised the datacenter IP), so it's a wall of the store's, with the script named;
the phone, on the person's own network, can still buy there. A press of ours that leads off the store is
different: the page goes back and the walk carries on.

The browser says why each main-frame navigation started (CDP Page.frameRequestedNavigation: anchorClick,
formSubmissionPost, scriptInitiated, metaTagRefresh...), and which script started it (the initiator stack of
Network.requestWillBeSent). A departure counts as ours if any press of ours happened since the walk's step
began (the navigator's, a learned rule's or helper's, a payment-method choice): a storefront can fetch and
then set location.href seconds after the press.
"""

import contextlib
import re
import time
import weakref
from dataclasses import dataclass
from urllib.parse import urlsplit

from playwright.sync_api import Page

# Started by the page, not by a press: a script, or a refresh header or meta tag.
PAGE_REASONS = {"scriptInitiated", "metaTagRefresh", "httpHeaderRefresh"}
_LAST_PRESS: "weakref.WeakKeyDictionary[Page, float]" = weakref.WeakKeyDictionary()


def pressed(page: Page) -> None:
    """Called by the navigator as it presses or opens something, so what follows is known to be ours."""
    with contextlib.suppress(TypeError):
        _LAST_PRESS[page] = time.monotonic()


@dataclass
class Departure:
    url: str
    reason: str
    at: float
    script: str = ""  # host and file of the script that started it, never a query
    function: str = ""


def _script_of(initiator: dict) -> tuple[str, str]:
    """A script file's host and name; for an inline script only its page's host (that page's address can
    hold a token, a Shopify /checkouts/cn/<token>)."""
    stack = (initiator or {}).get("stack") or {}
    while stack:
        for frame in stack.get("callFrames", []):
            parts = urlsplit(frame.get("url") or "")
            if parts.scheme in ("http", "https"):
                name = parts.path.rstrip("/").rsplit("/", 1)[-1]
                where = (
                    f"{parts.hostname}/…/{name[:60]}"
                    if re.search(r"\.m?js$", name)
                    else f"an inline script on {parts.hostname}"
                )
                return where, (frame.get("functionName") or "")[:40]
        stack = stack.get("parent")
    return "", ""


class Departures:
    """Watches the page's main frame for the run. Never raises; without CDP it knows nothing and says so."""

    def __init__(self, page: Page):
        self.page, self.events = page, []
        # Each page the main frame committed to, with when: the press that matters is any since the page
        # the walk left was loaded, not just since the step began (a slow script can move on a step later).
        self.commits: list[tuple[str, float]] = []
        self.main_id = ""
        with contextlib.suppress(Exception):
            session = page.context.new_cdp_session(page)
            self.main_id = session.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
            session.on("Page.frameRequestedNavigation", self._requested)
            session.on("Network.requestWillBeSent", self._sent)
            session.on("Page.frameNavigated", self._committed)
            session.send("Page.enable")
            session.send("Network.enable")

    def _requested(self, event: dict) -> None:
        if event.get("frameId") == self.main_id:
            self.events.append(Departure(event.get("url", ""), event.get("reason", ""), time.monotonic()))

    def _committed(self, event: dict) -> None:
        frame = event.get("frame") or {}
        if frame.get("id") == self.main_id and not frame.get("parentId"):
            self.commits.append((frame.get("url", ""), time.monotonic()))

    def loaded_at(self, url: str, fallback: float) -> float:
        """When the main frame last committed to `url` (the store page the walk was on), else `fallback`. Both
        sides without the #fragment: CDP's frame URL has none, while page.url keeps it, so after a press on
        <a href="#"> the page was never found and a slow departure from that press was blamed on the store."""
        page = url.split("#", 1)[0]
        return next(
            (at for committed, at in reversed(self.commits) if committed.split("#", 1)[0] == page), fallback
        )

    def _sent(self, event: dict) -> None:
        if (
            event.get("type") != "Document"
            or event.get("frameId") != self.main_id
            or event.get("redirectResponse")
        ):
            return
        script, function = _script_of(event.get("initiator") or {})
        for departure in reversed(self.events[-5:]):
            if departure.url == event["request"]["url"] and not departure.script:
                departure.script, departure.function = script, function
                return

    def by_the_page(self, since: float) -> Departure | None:
        """The latest navigation since `since` (when the store page the walk left was loaded), if the page
        started it by itself and no press of ours happened since then. One of ours by address (a goto)
        reports no navigation event."""
        recent = [event for event in self.events if event.at >= since]
        if not recent:
            return None
        last = recent[-1]
        pressed_at = _LAST_PRESS.get(self.page)
        ours = pressed_at is not None and pressed_at >= since
        return last if last.reason in PAGE_REASONS and not ours else None
