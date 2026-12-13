"""The widget's JavaScript path in real Chromium, against a fake engine (no store). Slow.

A host page on one origin embeds widget.js from another origin. Checks: the iframe mounts, the host gets
`ready`, `price`, `full_price` and `outcome` events through postMessage, a message posted from the host page
itself (not our iframe) is ignored, the card is typed only into the card box, the one request carrying the card
is the card box's own /api/pay (no vault), and nothing else, including what the host receives, has card digits.
"""

import asyncio
import json
import os
import re
import socket
import threading
import time

import pytest
import uvicorn

from everything_checkout.engine.models import Outcome, Prices, Product, Variant
from everything_checkout.stores.base import Staged
from everything_checkout.widget.app import WidgetConfig, create_widget_app
from everything_checkout.widget.host_demo import create_host_app

pytestmark = pytest.mark.slow
SHOP_URL = "https://shop.example-store.com/products/mug"
CARD_RUN = re.compile(r"(?:\d[ -]?){12,19}")


class EmittingEngine:
    """Enough of the engine for the page: events to subscribers, a staged checkout, a dry-run pay."""

    def __init__(self):
        self.product_obj = Product(SHOP_URL, "shopify", "Mug", "shop.example-store.com", 1500,
                                   variants=[Variant("11", "Default", 1500, True, {})])  # fmt: skip
        self.staged = None
        self.queues = set()
        self.pay_calls = []
        self.history = []

    def subscribe(self):
        queue = asyncio.Queue()
        self.queues.add(queue)
        return queue

    def unsubscribe(self, queue):
        self.queues.discard(queue)

    def emit(self, event):
        for queue in self.queues:
            queue.put_nowait(event)

    async def lookup(self, url, unlimited=False):
        self.emit({"type": "product", "product": self.product_obj.to_page(), "lookup_ms": 5})
        return self.product_obj

    def product(self, url):
        return self.product_obj if url == SHOP_URL else None

    def request_prestage(self, order):
        prices = Prices(1500, 799, 216, 2515)
        self.staged = Staged(order=order, page=None, handler=None, tier="tier1", prices=prices,
                             fingerprint=order.fingerprint())  # fmt: skip
        self.emit({"type": "phase", "phase": "staging", "run": "r1"})
        self.emit({"type": "prices", "run": "r1", "prices": prices.__dict__, "item_cents": 1500})
        self.emit({"type": "ready", "run": "r1"})

    async def pay(self, order, source, dry_run=True, shown_total_cents=None, confirmed_total_cents=None):
        card = await source.get_card(order.item_cents, "USD")
        self.pay_calls.append(
            {"dry_run": dry_run, "digits": card.length("number"), "test": source.is_test_card()}
        )
        source.wipe()
        outcome = Outcome("dry_run_ok", "Dry run: stopped right before Place order", shown_total_cents)
        self.emit({"type": "outcome", **outcome.__dict__})
        return outcome

    async def cancel(self):
        pass

    async def close(self):
        pass


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(app, port):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            return server
        time.sleep(0.05)
    raise RuntimeError("server did not start")


async def _drive(widget_url: str, host_url: str, posted: list) -> dict:
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            page.on(
                "request",
                lambda r: (
                    posted.append((r.url, r.post_data or "", r.frame.url)) if r.method == "POST" else None
                ),
            )
            await page.goto(f"{host_url}/?product={SHOP_URL}")
            await page.wait_for_function("() => document.getElementById('log').textContent.includes('price ')",
                                         timeout=15000)  # fmt: skip
            # A forged message from the host page itself (not our iframe) must be ignored by widget.js.
            await page.evaluate(
                """() => window.postMessage({ec: 1, type: 'outcome', data: {status: 'forged'}}, '*')"""
            )
            frame = page.frame_locator("iframe[title=Checkout]")
            checkout = frame.locator("everything-checkout")
            for field, value in (("email", "ana@shop.co"), ("name", "Ana Buyer"), ("line1", "100 N Main St"),
                                 ("city", "Springfield"), ("state", "IL"), ("zip", "62701")):  # fmt: skip
                await checkout.locator(f"#{field}").fill(value)
            card = frame.frame_locator("#cardbox")
            await card.locator("#number").fill(" ".join(["4242"] * 4))
            await card.locator("#expiry").fill("12/30")
            await card.locator("#cvc").fill("123")
            pay = checkout.locator("#pay")
            await pay.wait_for(state="visible")
            await page.wait_for_function("() => document.getElementById('log').textContent.includes('full_price')",
                                         timeout=15000)  # fmt: skip
            for _ in range(50):
                if await pay.is_enabled():
                    break
                await asyncio.sleep(0.1)
            consent = await checkout.locator("#consent").inner_text()
            await pay.click()
            await page.wait_for_function("() => document.getElementById('log').textContent.includes('outcome')",
                                         timeout=15000)  # fmt: skip
            await asyncio.sleep(0.3)
            log = await page.locator("#log").inner_text()
            card_value = await card.locator("#number").input_value()
            return {"log": log, "consent": consent, "card_after": card_value}
        finally:
            await browser.close()


def test_widget_js_path(tmp_path):
    widget_port, host_port = _port(), _port()
    widget_url, host_url = f"http://127.0.0.1:{widget_port}", f"http://127.0.0.1:{host_port}"
    config = WidgetConfig.from_env({"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PORT": str(widget_port)})
    engine = EmittingEngine()
    app = create_widget_app(config, engine=engine)
    app.state.keys.set("hk_demo_local", origins=[host_url])
    servers = [_serve(app, widget_port), _serve(create_host_app(widget_url, "hk_demo_local"), host_port)]
    posted: list = []
    try:
        result = asyncio.run(_drive(widget_url, host_url, posted))
    finally:
        for server in servers:
            server.should_exit = True
    log = result["log"]
    kinds = [line.split(" ", 1)[0] for line in log.splitlines()]
    assert "ready" in kinds and "price" in kinds and "full_price" in kinds and "outcome" in kinds, log
    assert "forged" not in log  # widget.js ignored the host page's own message
    assert '"status":"dry_run_ok"' in log
    assert not CARD_RUN.search(log), log
    assert "Sold by shop.example-store.com" in result["consent"]
    assert engine.pay_calls == [{"dry_run": True, "digits": 16, "test": True}]
    digits = "4242" * 4
    with_card = [(url, frame) for url, body, frame in posted if digits in body.replace(" ", "")]
    assert len(with_card) == 1, with_card  # the only request that ever carried the card
    url, frame = with_card[0]
    assert url.endswith("/api/pay") and "/card?" in frame  # sent by our card box, not the widget page
    assert result["card_after"] == ""  # the card box was cleared after the dry run


async def _drive_demo(base: str, posted: list) -> dict:
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            page.on(
                "request", lambda r: posted.append((r.url, r.post_data or "")) if r.method == "POST" else None
            )
            await page.goto(base + "/")  # opens with the sample link: lookup, then shipping and tax
            await page.wait_for_function("() => document.getElementById('pay').textContent.includes('Pay $25.15')",
                                         timeout=15000)  # fmt: skip
            name = await page.locator("#pname").inner_text()
            beside = await page.evaluate(
                """() => { const w = document.getElementById('w').getBoundingClientRect();
                  const v = document.querySelector('.ecw-watch').getBoundingClientRect();
                  return [v.left >= w.right && Math.abs(v.height - w.height) <= 3, w.right, v.left, w.height, v.height]; }"""
            )  # 1280 px wide: the live view sits to the right of the checkout, same height
            await page.locator("#cn").fill("4111 1111 1111 1111")
            await page.locator("#pay").click()
            refused = await page.locator("#msg").inner_text()
            await page.locator("#cn").fill("4242 4242 4242 4242")
            await page.locator("#pay").click()
            await page.wait_for_function("() => document.getElementById('msg').textContent.includes('Dry run done')",
                                         timeout=15000)  # fmt: skip
            done = await page.locator("#msg").inner_text()
            button = {
                "text": await page.locator("#pay").inner_text(),
                "class": await page.locator("#pay").get_attribute("class"),
                "disabled": await page.locator("#pay").is_disabled(),
                "again": await page.locator("#again").is_visible(),
            }
            await page.locator(
                "#again"
            ).click()  # Run again: shipping and tax first, then Pay with the exact total
            await page.wait_for_function(
                "() => document.getElementById('pay').textContent === 'Pay $25.15'", timeout=10000
            )
            # The fake engine's checkout has no page, so no live view: no broken picture, and it says so.
            await page.wait_for_function(
                "() => (document.querySelector('.ecw-screen p') || {}).textContent === 'Live view unavailable for this run'",
                timeout=8000,
            )
            img_shown = await page.evaluate(
                "() => getComputedStyle(document.querySelector('.ecw-screen img')).display"
            )
            return {
                "name": name,
                "refused": refused,
                "done": done,
                "img": img_shown,
                "button": button,
                "beside": beside,
            }
        finally:
            await browser.close()


def test_demo_widget_page_end_to_end_with_a_fake_engine(tmp_path):
    port = _port()
    base = f"http://127.0.0.1:{port}"
    config = WidgetConfig.from_env({"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PORT": str(port),
                                    "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "demo", "EC_WIDGET_PUBLIC_URL": base,
                                    "EC_DEMO_SAMPLE_URL": SHOP_URL, "EC_WIDGET_TRUST_FORWARDED": "0"})  # fmt: skip
    engine = EmittingEngine()
    server = _serve(create_widget_app(config, engine=engine), port)
    posted: list = []
    try:
        result = asyncio.run(_drive_demo(base, posted))
    finally:
        server.should_exit = True
    assert result["name"] == "Mug"
    assert "test card only" in result["refused"]
    assert "stopped before Place order at $25.15" in result["done"]
    assert result["img"] == "none"  # no broken-image icon before a frame
    assert result["beside"][0] is True, result["beside"]
    assert result["button"] == {
        "text": "Dry run done ✓ $25.15",
        "class": "ok",
        "disabled": True,
        "again": True,
    }
    assert engine.pay_calls == [{"dry_run": True, "digits": 16, "test": True}]
    assert sum("4111" in body for _, body in posted) == 0  # the non-test card never left the page


def test_demo_live_view_streams_frames_of_a_real_page(tmp_path):
    """The server side of the live view with a real Chromium page as the staged checkout: Pay starts the
    screencast and the visitor's /api/watch stream carries JPEG frames, then ends."""
    import httpx

    from tests.test_demo_widget import BUYER as DEMO_BUYER
    from tests.test_demo_widget import URL, OptionEngine

    async def run() -> list:
        from playwright.async_api import async_playwright

        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await (await browser.new_context()).new_page()
                await page.set_content("<h1>checkout</h1>")
                engine = OptionEngine()

                async def slow_pay(
                    order, source, dry_run=True, shown_total_cents=None, confirmed_total_cents=None
                ):
                    await page.set_content("<h1>typing the test card</h1>")
                    await asyncio.sleep(2)
                    source.wipe()
                    return Outcome(
                        "dry_run_ok", "Dry run: stopped right before Place order", shown_total_cents
                    )

                engine.pay = slow_pay
                port = _port()
                base = f"http://127.0.0.1:{port}"
                config = WidgetConfig.from_env({"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PORT": str(port),
                                                "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "demo",
                                                "EC_WIDGET_PUBLIC_URL": base, "EC_WIDGET_TRUST_FORWARDED": "0"})  # fmt: skip
                server = uvicorn.Server(uvicorn.Config(create_widget_app(config, engine=engine), host="127.0.0.1",
                                                       port=port, log_level="warning"))  # fmt: skip
                serving = asyncio.create_task(server.serve())
                while not server.started:
                    await asyncio.sleep(0.05)
                got: list = []
                try:
                    async with httpx.AsyncClient(base_url=base, timeout=30) as client:
                        html = (await client.get("/")).text
                        token = html.split('name="ec-csrf" content="', 1)[1].split('"', 1)[0]
                        headers = {"X-EC-CSRF": token, "Origin": base}
                        order = {
                            "url": URL,
                            "buyer": DEMO_BUYER,
                            "options": {"Format": "MP3 only"},
                            "quantity": 1,
                        }
                        await client.post("/api/lookup", json={"url": URL}, headers=headers)
                        await client.post("/api/prestage", json=order, headers=headers)
                        engine.staged.page = page

                        async def watch():
                            async with client.stream("GET", "/api/watch", params={"s": token}) as answer:
                                async for line in answer.aiter_lines():
                                    got.append(line)
                                    if line.startswith("event: end") or line.startswith("event: unavailable"):
                                        return

                        watching = asyncio.create_task(watch())
                        await asyncio.sleep(0.3)  # the page opens the live view as Pay is pressed
                        card = {"number": "4242 4242 4242 4242", "expiry": "12/30", "cvc": "123"}
                        paid = await client.post("/api/pay", json={**order, "card": card, "consent": True,
                                                                    "shown_total_cents": 2515}, headers=headers)  # fmt: skip
                        assert paid.status_code == 200, paid.text
                        await asyncio.wait_for(watching, 10)
                finally:
                    server.should_exit = True
                    await serving
                return got
            finally:
                await browser.close()

    lines = asyncio.run(run())
    frames = [line for line in lines if line.startswith('data: {"jpeg"')]
    assert "event: frame" in lines and frames, lines[:5]
    assert json.loads(frames[0][6:])["jpeg"].startswith("/9j/")  # a JPEG, base64
    assert lines[-1].startswith("event: end")


class LateEngine(EmittingEngine):
    """Shipping and tax come 1.5 s after the pre-stage starts; the first Pay sees a moved total and asks."""

    def request_prestage(self, order):
        prices = Prices(1500, 799, 216, 2515)

        async def later():
            self.emit({"type": "phase", "phase": "staging", "run": "r1"})
            await asyncio.sleep(1.5)
            self.staged = Staged(order=order, page=None, handler=None, tier="tier1", prices=prices,
                                 fingerprint=order.fingerprint())  # fmt: skip
            self.emit({"type": "prices", "run": "r1", "prices": prices.__dict__, "item_cents": 1500})
            self.emit({"type": "ready", "run": "r1"})  # as the real engine: ready once staged

        asyncio.get_running_loop().create_task(later())

    async def pay(self, order, source, dry_run=True, shown_total_cents=None, confirmed_total_cents=None):
        card = await source.get_card(order.item_cents, "USD")
        self.pay_calls.append({"shown": shown_total_cents, "confirmed": confirmed_total_cents,
                               "digits": card.length("number")})  # fmt: skip
        source.wipe()
        if confirmed_total_cents != 2640:
            return Outcome("asked", "Total is $26.40. Pay?", 2640)
        return Outcome("dry_run_ok", "Dry run: stopped right before Place order", 2640)


async def _drive_early_pay(base: str) -> dict:
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.goto(base + "/")
            await page.wait_for_function(
                "() => document.getElementById('pname').textContent === 'Mug'", timeout=10000
            )
            await page.locator("#pay").click()  # before the full price is in: one click does the whole run
            waiting = await page.locator("#pay").inner_text()
            await page.wait_for_function("() => document.getElementById('pay').textContent.includes('Dry run done')",
                                         timeout=15000)  # fmt: skip
            return {"waiting": waiting, "done": await page.locator("#pay").inner_text()}
        finally:
            await browser.close()


def test_demo_one_click_pay_before_the_full_price(tmp_path):
    port = _port()
    base = f"http://127.0.0.1:{port}"
    config = WidgetConfig.from_env({"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PORT": str(port),
                                    "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "demo", "EC_WIDGET_PUBLIC_URL": base,
                                    "EC_DEMO_SAMPLE_URL": SHOP_URL, "EC_WIDGET_TRUST_FORWARDED": "0"})  # fmt: skip
    engine = LateEngine()
    server = _serve(create_widget_app(config, engine=engine), port)
    try:
        result = asyncio.run(_drive_early_pay(base))
    finally:
        server.should_exit = True
    assert "Getting shipping and tax" in result["waiting"]
    assert result["done"] == "Dry run done ✓ $26.40"
    assert [c["confirmed"] for c in engine.pay_calls] == [None, 2640]  # the moved total, sent by itself
    assert all(c["shown"] == 2515 for c in engine.pay_calls)


class RaceEngine(EmittingEngine):
    """As the real engine does: the price is emitted first, the checkout is staged ~1 s later (card boxes),
    then "ready". A second pre-stage of the same order while one is on its way changes nothing."""

    def __init__(self):
        super().__init__()
        self.prestages = 0
        self._busy = None

    def request_prestage(self, order):
        if self.staged is not None and self.staged.fingerprint == order.fingerprint():
            return
        if self._busy == order.fingerprint():
            return
        self.prestages += 1
        self._busy = order.fingerprint()
        run = f"r{self.prestages}"
        prices = Prices(1500, 799, 216, 2515)

        async def stage():
            self.emit({"type": "phase", "phase": "staging", "run": run})
            await asyncio.sleep(0.4)
            self.emit({"type": "prices", "run": run, "prices": prices.__dict__, "item_cents": 1500})
            await asyncio.sleep(1.0)  # finding the card boxes: not staged yet
            self.staged = Staged(order=order, page=None, handler=None, tier="tier1", prices=prices,
                                 fingerprint=order.fingerprint())  # fmt: skip
            self._busy = None
            self.emit({"type": "ready", "run": run})

        asyncio.get_running_loop().create_task(stage())

    async def pay(self, order, source, dry_run=True, shown_total_cents=None, confirmed_total_cents=None):
        outcome = await super().pay(order, source, dry_run, shown_total_cents, confirmed_total_cents)
        self.staged = None  # a dry run uses the checkout up
        return outcome


async def _drive_pay_at_once(base: str, repaste: bool) -> str:
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.goto(base + "/")
            await page.wait_for_function(
                "() => document.getElementById('pname').textContent === 'Mug'", timeout=10000
            )
            if repaste:  # paste the link again, then Pay at once
                await page.locator("#link").fill("")
                await page.locator("#link").fill(SHOP_URL)
                await page.wait_for_function("() => !document.getElementById('pay').disabled", timeout=10000)
            await page.locator("#pay").click()
            await page.wait_for_function(
                "() => /Dry run done|Stopped/.test(document.getElementById('pay').textContent)", timeout=20000
            )
            return await page.locator("#pay").inner_text()
        finally:
            await browser.close()


@pytest.mark.parametrize("repaste", [False, True])
def test_demo_pay_at_once_after_the_link_never_hits_the_staging_race(tmp_path, repaste):
    port = _port()
    base = f"http://127.0.0.1:{port}"
    config = WidgetConfig.from_env({"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PORT": str(port),
                                    "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "demo", "EC_WIDGET_PUBLIC_URL": base,
                                    "EC_DEMO_SAMPLE_URL": SHOP_URL, "EC_WIDGET_TRUST_FORWARDED": "0"})  # fmt: skip
    engine = RaceEngine()
    server = _serve(create_widget_app(config, engine=engine), port)
    try:
        button = asyncio.run(_drive_pay_at_once(base, repaste))
    finally:
        server.should_exit = True
    assert button == "Dry run done ✓ $25.15", button
    assert len(engine.pay_calls) == 1 and engine.prestages == 1


class NoReadyEngine(LateEngine):
    """A "ready" event that never reaches the page (a dropped event stream): the page asks the server."""

    def emit(self, event):
        if event.get("type") != "ready":
            super().emit(event)


def test_demo_one_click_pay_when_the_ready_event_is_missed(tmp_path):
    port = _port()
    base = f"http://127.0.0.1:{port}"
    config = WidgetConfig.from_env({"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PORT": str(port),
                                    "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "demo", "EC_WIDGET_PUBLIC_URL": base,
                                    "EC_DEMO_SAMPLE_URL": SHOP_URL, "EC_WIDGET_TRUST_FORWARDED": "0"})  # fmt: skip
    engine = NoReadyEngine()
    server = _serve(create_widget_app(config, engine=engine), port)
    try:
        result = asyncio.run(_drive_early_pay(base))
    finally:
        server.should_exit = True
    assert result["done"] == "Dry run done ✓ $26.40"


def test_demo_live_view_keeps_streaming_through_pay(tmp_path):
    """Tomer, 2026-12-11: frames came while the store was staged, none during Pay. The live view opened at
    pre-stage must keep streaming the same page through the card typing until the dry run ends, also after a
    burst of frames (a spinner) followed by a still page."""
    import httpx

    from tests.test_demo_widget import BUYER as DEMO_BUYER
    from tests.test_demo_widget import URL, OptionEngine

    CHECKOUT = """<style>.s{width:40px;height:40px;border:4px solid #ccc;border-top-color:#000;border-radius:50%;
      animation:r .6s linear infinite}@keyframes r{to{transform:rotate(360deg)}}</style>
      <h1>Checkout</h1><div class=s id=spin></div>
      <iframe id=card title="card" srcdoc="<input id=number aria-label='Card number' style='font-size:20px'>"
        style="width:400px;height:60px;border:1px solid #888"></iframe>"""

    async def run() -> dict:
        from playwright.async_api import async_playwright

        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await (await browser.new_context(viewport={"width": 1280, "height": 900})).new_page()
                engine = OptionEngine()
                port = _port()
                base = f"http://127.0.0.1:{port}"
                config = WidgetConfig.from_env({"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PORT": str(port),
                                                "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "demo",
                                                "EC_WIDGET_PUBLIC_URL": base, "EC_WIDGET_TRUST_FORWARDED": "0"})  # fmt: skip
                app = create_widget_app(config, engine=engine)
                paying = {}

                def request_prestage(order):
                    app.state.on_engine_page(page)  # the engine opened the store: the live view starts
                    engine.staged = Staged(order=order, page=page, handler=None, tier="tier1",
                                           prices=Prices(1500, 799, 216, 2515), fingerprint=order.fingerprint())  # fmt: skip

                async def pay(
                    order, source, dry_run=True, shown_total_cents=None, confirmed_total_cents=None
                ):
                    paying["at"] = time.monotonic()
                    await page.evaluate("document.getElementById('spin').remove()")
                    box = page.frame_locator("#card").locator("#number")
                    for chunk in ("4242 ", "4242 ", "4242 ", "4242"):
                        await box.type(chunk, delay=60)  # the engine types the test card, box by box
                        await asyncio.sleep(0.3)
                    paying["card_visible"] = await page.evaluate(
                        "() => { const r = document.getElementById('card').getBoundingClientRect();"
                        " return r.top >= 0 && r.bottom <= innerHeight; }"
                    )
                    await asyncio.sleep(0.5)
                    source.wipe()
                    return Outcome(
                        "dry_run_ok", "Dry run: stopped right before Place order", shown_total_cents
                    )

                engine.request_prestage, engine.pay = request_prestage, pay
                server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
                serving = asyncio.create_task(server.serve())
                while not server.started:
                    await asyncio.sleep(0.05)
                frames: list = []
                try:
                    await page.set_content(CHECKOUT)
                    async with httpx.AsyncClient(base_url=base, timeout=30) as client:
                        html = (await client.get("/")).text
                        token = html.split('name="ec-csrf" content="', 1)[1].split('"', 1)[0]
                        headers = {"X-EC-CSRF": token, "Origin": base}
                        order = {
                            "url": URL,
                            "buyer": DEMO_BUYER,
                            "options": {"Format": "MP3 only"},
                            "quantity": 1,
                        }
                        await client.post("/api/lookup", json={"url": URL}, headers=headers)

                        async def watch():
                            async with client.stream("GET", "/api/watch", params={"s": token}) as answer:
                                async for line in answer.aiter_lines():
                                    if line.startswith("event: frame"):
                                        frames.append(time.monotonic())
                                    if line.startswith(("event: end", "event: unavailable")):
                                        return

                        watching = asyncio.create_task(watch())
                        await client.post("/api/prestage", json=order, headers=headers)
                        await asyncio.sleep(3.0)  # the spinner's burst of frames, then the visitor reads
                        card = {"number": "4242 4242 4242 4242", "expiry": "12/30", "cvc": "123"}
                        paid = await client.post("/api/pay", json={**order, "card": card, "consent": True,
                                                                    "shown_total_cents": 2515}, headers=headers)  # fmt: skip
                        assert paid.status_code == 200, paid.text
                        await asyncio.wait_for(watching, 10)
                finally:
                    server.should_exit = True
                    await serving
                return {"frames": frames, "paying": paying}
            finally:
                await browser.close()

    result = asyncio.run(run())
    during_pay = [t for t in result["frames"] if t >= result["paying"]["at"]]
    assert len(result["frames"]) > len(during_pay) > 0, (len(result["frames"]), len(during_pay))
    assert len(during_pay) >= 3  # the card going in, box by box, is seen
    assert result["paying"]["card_visible"] is True
