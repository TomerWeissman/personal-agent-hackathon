"""The public demo's live watch view: engine/screencast.py (server) and web/static/watch.js (panel).
Unit tests use a fake CDP session; the slow ones use real Chromium on a local page (no store)."""

import asyncio
import base64
import os
from pathlib import Path

import pytest

from everything_checkout.engine import screencast as sc
from everything_checkout.engine.screencast import Watch, WatchHub, WatchPolicy, WatchRefused, is_jpeg, sse

DEMO = WatchPolicy(public_demo=True, dry_run_only=True, allow_real=False)
WATCH_JS = Path(__file__).resolve().parents[1] / "src" / "everything_checkout" / "web" / "static" / "watch.js"


@pytest.mark.parametrize(
    "policy",
    [
        WatchPolicy(public_demo=False, dry_run_only=True, allow_real=False),  # the local page, a widget host
        WatchPolicy(public_demo=True, dry_run_only=False, allow_real=False),
        WatchPolicy(public_demo=True, dry_run_only=True, allow_real=True),  # the real-purchase page
    ],
)
def test_refuses_anywhere_but_the_dry_run_public_demo(policy):
    with pytest.raises(WatchRefused):
        WatchHub(policy)


def test_frames_are_throttled_to_fps_and_the_queue_keeps_only_the_newest():
    now = [0.0]
    watch = Watch("r1", "v1", fps=5, clock=lambda: now[0])
    kept = []
    for i in range(20):  # 20 frames over 1 s: 5 pass the 5 fps gate
        now[0] = i * 0.05
        kept.append(watch.offer(f"f{i}"))
    assert sum(kept) == 5
    assert watch.queue.qsize() == sc.QUEUE  # never more than QUEUE frames held for the visitor
    assert watch.frames_dropped == 15 + (5 - sc.QUEUE)


def test_end_drops_unsent_frames_and_ends_the_stream():
    async def run():
        watch = Watch("r1", "v1", fps=1000)
        watch.offer("a")
        watch.end()
        return [frame async for frame in watch.frames()], watch.offer("b")

    frames, late = asyncio.run(run())
    assert frames == [] and late is False


class FakeSession:
    def __init__(self):
        self.sent, self.handlers, self.detached = [], {}, False

    async def send(self, method, params=None):
        self.sent.append((method, params))

    def on(self, name, handler):
        self.handlers[name] = handler

    async def detach(self):
        self.detached = True


class FakeContext:
    def __init__(self):
        self.sessions = []

    async def new_cdp_session(self, page):
        self.sessions.append(FakeSession())
        return self.sessions[-1]


class FakePage:
    def __init__(self):
        self.url = "https://shop.example/checkouts/cn/x"
        self.context = FakeContext()
        self.listeners = {}

    def on(self, name, handler):
        self.listeners[name] = handler

    def remove_listener(self, name, handler):
        self.listeners.pop(name, None)


def test_one_visitor_one_watch_global_cap_ack_and_stop():
    async def run():
        hub = WatchHub(DEMO, max_global=2)
        page = FakePage()
        watch = await hub.start(page, "run1", "visitor1", fps=1000)
        with pytest.raises(WatchRefused):
            await hub.start(FakePage(), "run2", "visitor1")
        await hub.start(FakePage(), "run3", "visitor2")
        with pytest.raises(WatchRefused):
            await hub.start(FakePage(), "run4", "visitor3")
        session = page.context.sessions[0]
        start = session.sent[0]
        assert start[0] == "Page.startScreencast"
        assert start[1]["format"] == "jpeg" and start[1]["quality"] == 50 and start[1]["maxWidth"] == 640
        assert start[1]["everyNthFrame"] == sc.EVERY_NTH_FRAME == 1
        session.handlers["Page.screencastFrame"]({"sessionId": 7, "data": "QUJD"})
        await asyncio.sleep(0.3)
        # Nobody has read the frame yet: no ack, so Chrome encodes nothing more meanwhile.
        assert ("Page.screencastFrameAck", {"sessionId": 7}) not in session.sent
        assert hub.get("run1", "visitor2") is None and hub.get("run1", "visitor1") is watch
        await hub.stop("run1")
        assert ("Page.stopScreencast", None) in session.sent and session.detached
        assert "framenavigated" not in page.listeners
        frames = [f async for f in watch.frames()]
        events = [e async for e in sse(None)]
        await hub.stop_all()
        return frames, events, hub.active()

    frames, events, active = asyncio.run(run())
    assert frames == []  # stopped before anyone read it: the frame was dropped, not kept
    assert events == ["event: end\ndata: {}\n\n"] and active == 0


def test_a_watch_stops_by_itself_after_max_seconds():
    async def run():
        hub = WatchHub(DEMO, max_seconds=0.05)
        watch = await hub.start(FakePage(), "run1", "v")
        await asyncio.sleep(0.15)
        return watch.ended, hub.active()

    assert asyncio.run(run()) == (True, 0)


# --- real Chromium (slow) ---

STORE = """<html><body style="margin:0;font:20px sans-serif"><h1>Checkout</h1><div id=t>0</div>
<script>let n = 0; setInterval(() => { document.getElementById('t').textContent = ++n;
document.body.style.background = n % 2 ? '#fff' : '#eef'; }, 50);</script></body></html>"""


def _jpeg_width(data: bytes) -> int:
    i = 2
    while i < len(data):
        marker, length = data[i + 1], int.from_bytes(data[i + 2 : i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(data[i + 7 : i + 9], "big")
        i += 2 + length
    return 0


@pytest.mark.slow
def test_real_screencast_streams_small_jpegs_at_about_5_fps_and_stops():
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))

    async def run():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                await page.set_content(STORE)
                hub = WatchHub(DEMO)
                watch = await hub.start(page, "run1", "v1")
                got = []

                async def read():
                    async for frame in watch.frames():
                        got.append(frame)

                reader = asyncio.ensure_future(read())
                await asyncio.sleep(2.0)
                await hub.stop("run1")
                await asyncio.wait_for(reader, 3)
                count_at_stop = len(got)
                await asyncio.sleep(0.5)
                return got, count_at_stop
            finally:
                await browser.close()

    got, count_at_stop = asyncio.run(run())
    assert 3 <= len(got) <= 13, len(got)  # about 5 a second for 2 s
    assert len(got) == count_at_stop  # nothing after stop
    assert all(is_jpeg(frame) for frame in got)
    assert 0 < _jpeg_width(base64.b64decode(got[-1])) <= 640


PANEL_PAGE = """<html><head><style>:root{--line:#e6e4df}</style></head><body><div id=slot></div>
<div id=payrow><button>Pay</button></div></body></html>"""
FAKE_SOURCE = """class FakeSource { constructor(url){ this.url = url; this.l = {}; window.lastSource = this; }
  addEventListener(n, f){ this.l[n] = f; } close(){ this.closed = true; }
  emit(n, d){ this.l[n] && this.l[n]({data: JSON.stringify(d)}); } }"""


@pytest.mark.slow
def test_panel_slides_open_on_pay_shows_frames_and_closes_on_a_new_link():
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    tiny_jpeg = base64.b64encode(bytes.fromhex("ffd8ffe000104a46494600")).decode()

    async def run():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.set_content(PANEL_PAGE)
                await page.add_script_tag(content=WATCH_JS.read_text())
                await page.add_script_tag(content=FAKE_SOURCE)
                state = {}
                await page.evaluate(
                    "() => { window.w = EverythingWatch.mountWatch(document.getElementById('slot'),"
                    " {EventSource: FakeSource}); }"
                )
                state["closed_height"] = await page.evaluate(
                    "() => document.querySelector('.ecw-watch').getBoundingClientRect().height"
                )
                state["transition"] = await page.evaluate(
                    "() => getComputedStyle(document.querySelector('.ecw-watch')).transitionProperty"
                )
                await page.evaluate("() => w.open('/api/watch?run=r1')")
                await page.evaluate(
                    f"() => lastSource.emit('frame', {{jpeg: '{tiny_jpeg}', host: '<b>shop.example</b>'}})"
                )
                await page.wait_for_timeout(600)
                state["open_height"] = await page.evaluate(
                    "() => document.querySelector('.ecw-watch').getBoundingClientRect().height"
                )
                state["src"] = await page.evaluate("() => document.querySelector('.ecw-watch img').src")
                state["host"] = await page.evaluate(
                    "() => document.querySelector('.ecw-bar span').textContent"
                )
                state["no_markup"] = await page.evaluate("() => !document.querySelector('.ecw-bar span b')")
                state["url"] = await page.evaluate("() => lastSource.url")
                await page.evaluate("() => lastSource.emit('end', {})")
                state["after_end"] = await page.evaluate(
                    "() => document.querySelector('.ecw-screen p').textContent"
                )
                await page.evaluate("() => w.close()")
                state["closed"] = await page.evaluate("() => !w.isOpen() && lastSource.closed === true")
                state["above_pay"] = await page.evaluate(
                    "() => document.getElementById('slot').compareDocumentPosition(document.getElementById('payrow'))"
                    " & Node.DOCUMENT_POSITION_FOLLOWING"
                )
                return state
            finally:
                await browser.close()

    state = asyncio.run(run())
    assert state["closed_height"] <= 2 and "max-height" in state["transition"]
    assert state["open_height"] > 100
    assert state["src"].startswith("data:image/jpeg;base64,")
    assert state["host"] == "<b>shop.example</b>" and state["no_markup"]  # set as text, never markup
    assert state["url"] == "/api/watch?run=r1"
    assert state["after_end"] == "Run finished" and state["closed"] and state["above_pay"]


@pytest.mark.slow
def test_panel_says_unavailable_and_never_shows_an_empty_picture():
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))

    async def run():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.set_content(PANEL_PAGE)
                await page.add_script_tag(content=WATCH_JS.read_text())
                await page.add_script_tag(content=FAKE_SOURCE)
                await page.evaluate(
                    "() => { window.w = EverythingWatch.mountWatch(document.getElementById('slot'),"
                    " {EventSource: FakeSource}); w.open('/api/watch?s=x'); }"
                )
                img_display = await page.evaluate(
                    "() => getComputedStyle(document.querySelector('.ecw-watch img')).display"
                )
                await page.evaluate("() => lastSource.emit('unavailable', {})")
                caption = await page.evaluate("() => document.querySelector('.ecw-screen p').textContent")
                closed = await page.evaluate("() => lastSource.closed === true")
                return img_display, caption, closed
            finally:
                await browser.close()

    img_display, caption, closed = asyncio.run(run())
    assert img_display == "none"
    assert caption == "Live view unavailable for this run" and closed


def test_a_bigger_window_takes_its_own_sizes():
    async def run():
        hub = WatchHub(DEMO)
        page = FakePage()
        await hub.start(page, "r", "v", quality=75, max_width=1280, max_height=960)
        await hub.stop_all()
        return page.context.sessions[0].sent[0][1]

    params = asyncio.run(run())
    assert (params["quality"], params["maxWidth"], params["maxHeight"]) == (75, 1280, 960)
    assert params["everyNthFrame"] == 1


def test_acks_wait_for_the_visitor_and_are_at_least_200_ms_apart():
    async def run():
        hub = WatchHub(DEMO)
        page = FakePage()
        watch = await hub.start(page, "r", "v", fps=1000)
        session = page.context.sessions[0]
        got, ack_times = [], []
        real_send = session.send

        async def send(method, params=None):
            if method == "Page.screencastFrameAck":
                ack_times.append(asyncio.get_running_loop().time())
            await real_send(method, params)

        session.send = send

        async def read():
            async for frame in watch.frames():
                got.append(frame)

        reader = asyncio.ensure_future(read())
        for n in range(6):  # Chrome would send the next frame only after the ack: emulate that
            before = len(ack_times)
            session.handlers["Page.screencastFrame"]({"sessionId": n, "data": "QUJD"})
            for _ in range(50):
                if len(ack_times) > before:
                    break
                await asyncio.sleep(0.02)
        await hub.stop("r")
        await asyncio.wait_for(reader, 2)
        return got, ack_times

    got, ack_times = asyncio.run(run())
    assert len(got) == 6 and len(ack_times) == 6
    gaps = [b - a for a, b in zip(ack_times, ack_times[1:], strict=False)]
    assert min(gaps) >= sc.ACK_GAP_S - 0.01
