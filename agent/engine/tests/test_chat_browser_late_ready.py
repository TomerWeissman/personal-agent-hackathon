"""The demo chat when the engine stages the way it does live: in the background, after /api/prestage returned.

Live (QA run, 2026-12-13), the prestage response carries no prices; "prices" then "ready" arrive later on the event
stream. Two bugs showed only then: the widget set ready without re-rendering (the chat's button stayed
"Pay $X + shipping & tax" for good), and the chat's clock, never stopped by a "priced" state, hit its 120 s cap and
recursed in stopClock ("Maximum call stack size exceeded"). Slow (real Chromium, fake engine, no store, no model).
"""

import asyncio
import contextlib

import pytest

from everything_checkout.engine.models import Prices
from everything_checkout.stores.base import Staged
from everything_checkout.widget.app import WidgetConfig, create_widget_app
from tests.test_chat_browser import _chat_sse, _is, _until
from tests.test_widget_browser import EmittingEngine, _port, _serve

pytestmark = pytest.mark.slow


class LateEngine(EmittingEngine):
    """Stages after the request returns, like the real engine: prices first, ready a moment later."""

    def __init__(self, stage: bool = True):
        super().__init__()
        self.stage = stage
        self.tasks = set()

    def request_prestage(self, order):
        if self.staged is not None and self.staged.fingerprint == order.fingerprint():
            return
        task = asyncio.get_running_loop().create_task(self._later(order))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _later(self, order):
        if not self.stage:
            return  # never priced: the chat's clock runs to its cap
        await asyncio.sleep(0.4)
        prices = Prices(1500, 799, 216, 2515)
        self.emit({"type": "phase", "phase": "staging", "run": "r1"})
        self.emit({"type": "prices", "run": "r1", "prices": prices.__dict__, "item_cents": 1500})
        await asyncio.sleep(0.6)
        self.staged = Staged(order=order, page=None, handler=None, tier="tier1", prices=prices,
                             fingerprint=order.fingerprint())  # fmt: skip
        self.emit({"type": "ready", "run": "r1"})


async def _drive(base: str, fast_forward: bool) -> dict:
    from playwright.async_api import async_playwright

    out: dict = {"errors": []}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: out["errors"].append(str(e)))
            await page.route("**/api/chat", lambda route: route.fulfill(body=_chat_sse("A mug"),
                                                                        content_type="text/event-stream"))  # fmt: skip
            out["states"] = []
            page.on("console", lambda m: out["states"].append(m.text) if m.text.startswith("STATE") else None)
            await page.add_init_script(
                "addEventListener('message', e => { if (e.data && e.data.type === 'ec-state') "
                "console.log('STATE ' + e.data.phase + ' ' + performance.now()); })"
            )
            if fast_forward:
                await page.clock.install()
            await page.goto(base + "/demo-chat")
            await page.fill("#q", "a mug")
            await page.click("#send")
            frame = await (await page.wait_for_selector("iframe.wf", timeout=10000)).content_frame()
            if fast_forward:
                for _ in range(60):  # the fake clock holds the page's own timers: step until it is staging
                    if any(x.startswith("STATE staging") for x in out["states"]):
                        break
                    await page.clock.run_for(500)
                out["staging"] = any(x.startswith("STATE staging") for x in out["states"])
                await page.clock.fast_forward("02:10")
                await page.clock.run_for(1000)
                out["clock"] = (await page.text_content("#tm") or "").strip()
            else:
                with contextlib.suppress(TimeoutError):
                    await _until(lambda: _is(frame, "Pay $25.15"), timeout=10)
            out["pay"] = ((await frame.text_content("#pay")) or "").strip()
        finally:
            await browser.close()
    return out


def _run(tmp_path, engine, fast_forward):
    port = _port()
    base = f"http://127.0.0.1:{port}"
    config = WidgetConfig.from_env({"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PORT": str(port),
                                    "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "site", "EC_WIDGET_PUBLIC_URL": base,
                                    "EC_WIDGET_TRUST_FORWARDED": "0"})  # fmt: skip
    server = _serve(create_widget_app(config, engine=engine), port)
    try:
        return asyncio.run(_drive(base, fast_forward))
    finally:
        server.should_exit = True


def test_full_price_shows_when_ready_comes_after_the_prices(tmp_path):
    result = _run(tmp_path, LateEngine(), fast_forward=False)
    assert result["pay"] == "Pay $25.15"
    assert result["errors"] == []


def test_chat_clock_stops_at_its_cap_without_a_page_error(tmp_path):
    result = _run(tmp_path, LateEngine(stage=False), fast_forward=True)
    assert result["staging"] is True
    assert result["errors"] == []  # was "Maximum call stack size exceeded" at 120 s
    assert result["clock"] == ""  # stopped: the clock is cleared, not left counting
