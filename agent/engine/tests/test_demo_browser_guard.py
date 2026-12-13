"""The demo's Chromium, behind the guard proxy, can't reach a server on this machine. Real Chromium: slow.

A local server on 127.0.0.1 answers "inside". Navigating to it, or fetching it from a page script, must fail:
Playwright's Chromium proxy removes the implicit loopback bypass, and the proxy refuses loopback targets.
"""

import asyncio
import os

import pytest

from everything_checkout.engine.browser import WarmBrowser
from everything_checkout.guard.proxy import GuardProxy

pytestmark = pytest.mark.slow


async def _serve(reader, writer):
    await reader.readuntil(b"\r\n\r\n")
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\nAccess-Control-Allow-Origin: *\r\n\r\ninside")
    await writer.drain()
    writer.close()


async def _run(tmp_path) -> tuple[str, str, list[str]]:
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    server = await asyncio.start_server(_serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    proxy = GuardProxy()
    await proxy.start()
    browser = WarmBrowser(tmp_path / "profile", headless=True, proxy=proxy.url)
    try:
        page = await browser.new_page(block=False)
        navigation = "reached"
        try:
            await page.goto(f"http://127.0.0.1:{port}/", timeout=8000)
            navigation = await page.evaluate("() => document.body.innerText")
        except Exception as error:
            navigation = "failed: " + type(error).__name__
        page = await browser.new_page(block=False)  # a fresh page, not Chrome's error page
        fetched = await page.evaluate(
            """async (url) => { try { const r = await fetch(url); return 'got ' + await r.text(); }
               catch (e) { return 'blocked'; } }""",
            f"http://localhost:{port}/",
        )
        return navigation, fetched, proxy.refused
    finally:
        await browser.close()
        await proxy.close()
        server.close()


def test_browser_cannot_reach_loopback(tmp_path):
    navigation, fetched, refused = asyncio.run(_run(tmp_path))
    assert "inside" not in navigation, navigation
    assert fetched == "blocked", fetched
    assert refused  # the proxy saw and refused the attempts
