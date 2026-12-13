"""The demo's hand-off desk (widget/handoff_desk.py): the kill switch, the live view paused, a visitor's own
stream and clicks only (id, sequence, rate limit), and end to end on a local fake challenge page."""

import asyncio
import json
import os

import pytest

from everything_checkout.widget.handoff_desk import CLICKS_PER_MINUTE, HandoffDesk, handoff_enabled
from tests.test_handoff import ANCHOR, CHECKOUT, _page


def test_kill_switch():
    assert handoff_enabled({"EC_HANDOFF": "1"}) and not handoff_enabled({})


class Hub:
    def __init__(self):
        self.stopped = []

    async def stop(self, token):
        self.stopped.append(token)


class SlowHandoff:
    """Never sends a picture; ends when told."""

    def __init__(self, page):
        self.page, self.result, self.counts = page, "", {}

    async def ending(self):
        return self.result

    async def picture(self):
        return None

    async def close(self, result):
        self.result = self.result or result


def test_clicks_need_the_visitors_own_open_hand_off_its_id_and_the_limit():
    async def run():
        hub = Hub()
        desk = HandoffDesk(hub, factory=SlowHandoff)
        task = asyncio.ensure_future(desk.on_handoff(page=None, token="me"))
        await asyncio.sleep(0.05)
        current = desk.current("me")
        answers = [
            desk.click("someone-else", {"id": current.id, "seq": 1, "fx": 0.5, "fy": 0.5})[0],
            desk.click("me", {"id": "old", "seq": 1, "fx": 0.5, "fy": 0.5})[0],
            desk.click("me", {"id": current.id, "seq": "x", "fx": 0.5})[0],
            desk.click("me", {"id": current.id, "seq": 1, "fx": 0.5, "fy": 0.5})[0],
        ]
        second = await desk.on_handoff(page=None, token="me")  # one per visitor
        for _ in range(CLICKS_PER_MINUTE + 5):
            while not current.inputs.empty():
                current.inputs.get_nowait()
            last = desk.click("me", {"id": current.id, "seq": 1, "fx": 0.5, "fy": 0.5})[0]
        task.cancel()
        return hub.stopped, answers, second, last

    stopped, answers, second, last = asyncio.run(run())
    assert stopped == ["me"]  # the full-page live view stops while the check is shown
    assert answers == [404, 409, 400, 202]
    assert second == "no hand-off" and last == 429


def test_a_stream_with_no_hand_off_ends_with_none(monkeypatch):
    from everything_checkout.widget import handoff_desk

    monkeypatch.setattr(handoff_desk, "STREAM_WAIT_S", 0.1)

    async def run():
        return [chunk async for chunk in HandoffDesk().stream("me")]

    assert asyncio.run(run()) == ['event: end\ndata: {"result": "none"}\n\n']


@pytest.mark.slow
def test_end_to_end_a_visitor_solves_the_check_through_the_stream_and_a_click():
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))

    async def run():
        async with async_playwright() as pw:
            server, browser, page = await _page(
                pw, {"/checkout": CHECKOUT, "/recaptcha/api2/anchor": ANCHOR}, "/checkout"
            )
            try:
                await page.wait_for_function(
                    "() => document.getElementById('cap').contentDocument?.getElementById('box')"
                )
                desk = HandoffDesk(Hub())
                engine_side = asyncio.ensure_future(desk.on_handoff(page, "visitor"))
                events = []

                async def watch():
                    async for chunk in desk.stream("visitor"):
                        events.append(chunk)
                        if chunk.startswith("event: picture") and len(events) == 1:
                            picture = json.loads(chunk.split("data: ", 1)[1])
                            # the visitor clicks the tick box: left third, middle of the picture
                            assert desk.click("visitor", {"id": picture["id"], "seq": picture["seq"],
                                                          "fx": 0.3, "fy": 0.5})[0] == 202  # fmt: skip

                await asyncio.wait_for(watch(), 20)
                return await engine_side, events[-1]
            finally:
                await browser.close()
                server.shutdown()

    result, last = asyncio.run(run())
    assert result == "solved" and last == 'event: end\ndata: {"result": "solved"}\n\n'
