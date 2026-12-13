"""A Notte cloud browser that looks like the engine's WarmBrowser (engine/browser.py) to the store handlers.

The engine only uses: .running, .start(), .new_page(block), .forget_session(), .close(), .context, .touched.
Instead of launching a local Chromium, start() opens a Notte session and attaches Playwright with
chromium.connect_over_cdp(session.cdp_url()). The cdp_url / debug_url never leave this module; only
`viewer_url` (the Notte live viewer page) is handed out, for the mission-control iframe.

Note: Notte's viewer_url carries an "interact" token (anyone holding it can click in the browser), so the page
that shows it must keep its click blocker over the iframe.

The first tab of the session is kept for the whole run (the viewer follows it): a handler's page.close() on it
only blanks it, so the live view never loses its tab.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging

log = logging.getLogger(__name__)


class NotteBrowser:
    def __init__(self, idle_timeout_minutes: int = 5, max_duration_minutes: int = 15):
        self.idle_timeout_minutes = idle_timeout_minutes
        self.max_duration_minutes = max_duration_minutes
        self.session = None
        self.session_id: str | None = None
        self.viewer_url: str | None = None
        self.context = None
        self.touched: set[str] = set()
        self.page_listener = None
        self.signer = None
        self._pw = None
        self._browser = None
        self._home = None
        self._home_busy = False
        self._lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return self.context is not None

    def _start_session_sync(self):
        from notte_sdk import NotteClient

        client = NotteClient()
        try:
            s = client.Session(
                idle_timeout_minutes=self.idle_timeout_minutes, max_duration_minutes=self.max_duration_minutes
            )
        except TypeError:
            s = client.Session()
        s.start()
        return s

    async def start(self) -> None:
        async with self._lock:
            if self.context is not None:
                return
            from playwright.async_api import async_playwright

            self.session = await asyncio.to_thread(self._start_session_sync)
            self.session_id = self.session.session_id
            resp = getattr(self.session, "response", None)
            self.viewer_url = getattr(resp, "viewer_url", None)
            cdp = await asyncio.to_thread(self.session.cdp_url)
            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.connect_over_cdp(cdp)
            self.context = self._browser.contexts[0] if self._browser.contexts else await self._browser.new_context()
            self.context.set_default_timeout(20000)
            self.context.on("request", lambda request: self._touch(request.url))
            self._home = self.context.pages[0] if self.context.pages else await self.context.new_page()
            self._guard_home_close(self._home)

    def _touch(self, url: str) -> None:
        from everything_checkout.engine.browser import origin_of

        origin = origin_of(url)
        if origin:
            self.touched.add(origin)

    def _guard_home_close(self, page) -> None:
        """page.close() on the viewer's tab only blanks it and frees it for the next checkout."""
        real_close = page.close

        async def soft_close(*_a, **_k):
            self._home_busy = False
            with contextlib.suppress(Exception):
                await page.goto("about:blank", timeout=5000)

        page.close = soft_close
        page._nf_real_close = real_close

    async def new_page(self, block: bool = True):
        # block is ignored: images stay on so the live view looks like the real store (the engine's local browser
        # blocks images/fonts for speed; that is not worth an ugly demo).
        await self.start()
        if self._home is not None and not self._home_busy and not self._home.is_closed():
            self._home_busy = True
            page = self._home
        else:
            page = await self.context.new_page()
        if self.page_listener is not None:
            with contextlib.suppress(Exception):
                self.page_listener(page)
        return page

    async def preconnect(self, origin: str) -> None:
        return None

    def cdp_url(self) -> str:  # the legacy walk would need it; nf runs the engine with legacy=False
        raise RuntimeError("no local DevTools endpoint on a Notte browser")

    async def forget_session(self) -> None:
        if self.context is None:
            return
        for page in list(self.context.pages):
            if page is self._home:
                continue
            with contextlib.suppress(Exception):
                await page.close()
        if self._home is not None:
            self._home_busy = False
            with contextlib.suppress(Exception):
                await self._home.goto("about:blank", timeout=5000)
        with contextlib.suppress(Exception):
            await self.context.clear_cookies()
        touched, self.touched = self.touched, set()
        if touched and self._home is not None:
            with contextlib.suppress(Exception):
                session = await self.context.new_cdp_session(self._home)
                for origin in touched:
                    with contextlib.suppress(Exception):
                        await session.send("Storage.clearDataForOrigin", {"origin": origin, "storageTypes": "all"})
                await session.detach()

    async def close(self) -> None:
        """Always stops the Notte session (call it in finally)."""
        async with self._lock:
            with contextlib.suppress(Exception):
                if self._browser is not None:
                    await self._browser.close()
            with contextlib.suppress(Exception):
                if self._pw is not None:
                    await self._pw.stop()
            self.context, self._browser, self._pw, self._home = None, None, None, None
            if self.session is not None:
                s, self.session = self.session, None
                try:
                    await asyncio.to_thread(s.stop)
                except Exception as error:  # never let a stop failure hide the result
                    log.warning("notte stop failed: %s", type(error).__name__)
