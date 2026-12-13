"""The landing page's demo chat in real Chromium against a fake engine (no store, no model). Slow.

/api/chat is answered by a Playwright route with one checkout event. Checks: the checkout frame appears in the
chat, Pay goes from the full price to "Done ✓", a failed dry run shows "Try again" with one plain reason, a
second checkout retires the first (inert), and the page reloads normally afterwards (no frozen tab).
"""

import asyncio
import json

import pytest

from everything_checkout.engine.models import Outcome
from everything_checkout.widget.app import WidgetConfig, create_widget_app
from tests.test_widget_browser import SHOP_URL, EmittingEngine, _port, _serve

pytestmark = pytest.mark.slow


class FailingEngine(EmittingEngine):
    async def pay(self, order, source, dry_run=True, shown_total_cents=None, confirmed_total_cents=None):
        source.wipe()
        return Outcome("failed", "Nothing was pressed: Shopify is limiting requests from our server", None)


def _chat_sse(name: str) -> str:
    checkout = {
        "type": "checkout",
        "link": SHOP_URL,
        "look": {},
        "name": name,
        "store": "shop.example-store.com",
    }
    return (f"event: checkout\ndata: {json.dumps(checkout)}\n\n"
            f"event: text\ndata: {json.dumps({'type': 'text', 'delta': name + ' from the store, $15.00.'})}\n\n"
            "event: done\ndata: {}\n\n")  # fmt: skip


async def _until(check, timeout=15.0):
    """Polls from Python (the page's CSP forbids the string evaluation wait_for_function uses)."""
    for _ in range(int(timeout * 10)):
        if await check():
            return
        await asyncio.sleep(0.1)
    raise TimeoutError("condition not met")


async def _pay_text(frame) -> str:
    return ((await frame.text_content("#pay")) or "").strip()


async def _is(frame, text: str) -> bool:
    return await _pay_text(frame) == text


async def _count(page, n: int) -> bool:
    return len(await page.query_selector_all("iframe.wf")) == n


async def _drive(base: str, fail: bool) -> dict:
    from playwright.async_api import async_playwright

    out: dict = {"errors": []}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: out["errors"].append(str(e)))
            names = iter(["A mug", "Another mug"])
            await page.route("**/api/chat", lambda route: route.fulfill(body=_chat_sse(next(names)),
                                                                        content_type="text/event-stream"))  # fmt: skip
            await page.goto(base + "/demo-chat")
            await page.fill("#q", "a mug")
            await page.click("#send")
            first = await (await page.wait_for_selector("iframe.wf", timeout=10000)).content_frame()
            await _until(lambda: _is(first, "Pay $25.15"))
            out["priced"] = (await first.text_content("#pay")).strip()
            await first.click("#pay")
            if fail:
                await _until(lambda: _is(first, "Try again"))
                out["reason"] = (await first.text_content("#msg")).strip()
            else:
                await _until(lambda: _is(first, "Done ✓"))
            out["after"] = (await first.text_content("#pay")).strip()
            await page.fill("#q", "another mug")
            await page.click("#send")
            await _until(lambda: _count(page, 2))
            frames = await page.query_selector_all("iframe.wf")
            out["first_inert"] = await frames[0].evaluate("f => f.inert && f.classList.contains('old')")
            out["second_inert"] = await frames[1].evaluate("f => f.inert")
            await asyncio.wait_for(page.reload(), 15)
            out["reloaded"] = await page.evaluate("document.querySelectorAll('iframe.wf').length") == 0
        finally:
            await browser.close()
    return out


@pytest.mark.parametrize("fail", [False, True])
def test_chat_checkout_end_to_end_with_a_fake_engine(tmp_path, fail):
    port = _port()
    base = f"http://127.0.0.1:{port}"
    config = WidgetConfig.from_env({"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PORT": str(port),
                                    "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "site", "EC_WIDGET_PUBLIC_URL": base,
                                    "EC_WIDGET_TRUST_FORWARDED": "0"})  # fmt: skip
    engine = FailingEngine() if fail else EmittingEngine()
    server = _serve(create_widget_app(config, engine=engine), port)
    try:
        result = asyncio.run(_drive(base, fail))
    finally:
        server.should_exit = True
    assert result["priced"] == "Pay $25.15"
    if fail:
        assert result["after"] == "Try again"
        assert result["reason"] == "This store is busy right now. Pick another option."  # plain words, once
    else:
        assert result["after"] == "Done ✓"
        assert engine.pay_calls == [{"dry_run": True, "digits": 16, "test": True}]
    assert result["first_inert"] is True and result["second_inert"] is False
    assert result["reloaded"] is True and result["errors"] == []
