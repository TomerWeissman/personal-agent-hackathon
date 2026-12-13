"""The agent demo in /demo-chat in real Chromium against a fake engine (no store, no model). Slow.

/api/agents and /api/chat are answered by Playwright routes (the contract agreed with Builder B). Checks: the
agent bar with Trip planner first and selected, its greeting and placeholder, a chip that brings three product
cards, Buy that opens the chat-variant checkout which reaches "Done ✓", the agent's closing line after it, and
a switch to another agent that starts a fresh thread.
"""

import asyncio
import json

import pytest

from everything_checkout.widget.app import WidgetConfig, create_widget_app
from tests.test_chat_browser import _until
from tests.test_widget_browser import SHOP_URL, EmittingEngine, _port, _serve

pytestmark = pytest.mark.slow
AGENTS = {"agents": [
    {"id": "trip", "name": "Trip planner", "emoji": "🧭", "greeting": "I plan trips.", "chips": ["Iceland in March"],
     "placeholder": "Where are you headed?", "closing": "Have a great trip.", "default": True},
    {"id": "cook", "name": "Cooking assistant", "emoji": "🍳", "greeting": "I help you cook.", "chips": ["Pasta night"],
     "placeholder": "What are you cooking?", "closing": "Enjoy the meal."},
    {"id": "gift", "name": "Gift finder", "emoji": "🎁", "greeting": "I find gifts.", "chips": ["For my dad"],
     "placeholder": "Who is it for?", "closing": "They'll love it."},
]}  # fmt: skip
ITEMS = [{"title": f"Mug {i}", "store": "shop.example-store.com", "price_cents": 1500, "url": SHOP_URL, "image": "",
          "checked": True, "checkout_link": ""} for i in range(3)]  # fmt: skip
REPLY = (f"event: text\ndata: {json.dumps({'type': 'text', 'delta': 'Your packing list is missing these:'})}\n\n"
         f"event: products\ndata: {json.dumps({'type': 'products', 'items': ITEMS})}\n\n"
         "event: done\ndata: {}\n\n")  # fmt: skip


async def _drive(base: str) -> dict:
    from playwright.async_api import async_playwright

    out: dict = {"errors": [], "bodies": []}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: out["errors"].append(str(e)))
            await page.route(
                "**/api/agents", lambda r: r.fulfill(body=json.dumps(AGENTS), content_type="application/json")
            )

            async def chat(route):
                out["bodies"].append(json.loads(route.request.post_data or "{}"))
                await route.fulfill(body=REPLY, content_type="text/event-stream")

            await page.route("**/api/chat", chat)
            await page.goto(base + "/demo-chat")
            await _until(lambda: _has(page, "#abar .ag.on"))
            out["tabs"] = [t.strip() for t in await page.locator("#abar .ag").all_inner_texts()]
            out["selected"] = (await page.locator("#abar .ag.on").inner_text()).strip()
            out["placeholder"] = await page.get_attribute("#q", "placeholder")
            out["greeting"] = await page.locator("#t .a p").first.inner_text()
            await page.click("#t .chip")
            await _until(lambda: _count(page, "#t .prods .p", 3))
            await page.locator("#t .prods .buy").first.click()
            out["buys_disabled"] = await page.locator("#t .prods .buy:disabled").count()
            out["selected_cards"] = await page.locator("#t .prods .p.selected").count()
            frame = await (await page.wait_for_selector("iframe.wf", timeout=10000)).content_frame()
            await _until(lambda: _pay(frame, "Pay $25.15"))
            await frame.click("#pay")
            await _until(lambda: _pay(frame, "Done ✓"))
            await _until(lambda: _text_in(page, "Have a great trip."))
            await page.click("#abar .ag[data-id=cook]")
            await _until(lambda: _text_in(page, "I help you cook."))
            out["after_switch_frames"] = await page.locator("iframe.wf").count()
            out["after_switch_placeholder"] = await page.get_attribute("#q", "placeholder")
        finally:
            await browser.close()
    return out


async def _has(page, selector):
    return await page.locator(selector).count() > 0


async def _count(page, selector, n):
    return await page.locator(selector).count() == n


async def _pay(frame, text):
    return ((await frame.text_content("#pay")) or "").strip() == text


async def _text_in(page, text):
    return text in (await page.locator("#t").inner_text())


def test_agent_demo_end_to_end_with_a_fake_engine(tmp_path):
    port = _port()
    base = f"http://127.0.0.1:{port}"
    config = WidgetConfig.from_env({"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PORT": str(port),
                                    "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "site", "EC_WIDGET_PUBLIC_URL": base,
                                    "EC_WIDGET_TRUST_FORWARDED": "0"})  # fmt: skip
    engine = EmittingEngine()
    server = _serve(create_widget_app(config, engine=engine), port)
    try:
        result = asyncio.run(_drive(base))
    finally:
        server.should_exit = True
    assert result["tabs"] == ["🧭\nTrip planner", "🍳\nCooking assistant", "🎁\nGift finder"] or [
        t.split()[-1] for t in result["tabs"]
    ] == ["planner", "assistant", "finder"]
    assert "Trip planner" in result["selected"] and result["placeholder"] == "Where are you headed?"
    assert result["greeting"] == "I plan trips."
    assert (
        result["bodies"][0]["agent"] == "trip"
        and result["bodies"][0]["messages"][-1]["content"] == "Iceland in March"
    )
    assert engine.pay_calls == [{"dry_run": True, "digits": 16, "test": True}]
    assert (
        result["after_switch_frames"] == 0 and result["after_switch_placeholder"] == "What are you cooking?"
    )
    assert result["buys_disabled"] == 3 and result["selected_cards"] == 1  # one choice per reply
    assert result["errors"] == []
