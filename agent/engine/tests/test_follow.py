"""The live view follows the engine (engine/follow.py): skipped without a watch; with one, the card boxes are on
screen while the card is typed, and the total is scrolled to when read. Local pages only; the 4242 test card."""

import asyncio
import os

import pytest

from everything_checkout.engine import follow
from everything_checkout.engine.card import clear_card, find_boxes, type_card
from everything_checkout.payment import Card


class Recorder:
    """A stand-in for a Locator / page that records every call; its page is `page`."""

    def __init__(self, page):
        self.page, self.calls = page, []

    async def evaluate(self, *args, **kwargs):
        self.calls.append(args)
        return True


def test_nothing_runs_without_a_watch():
    async def run():
        page = Recorder(None)
        page.page = page
        box = Recorder(page)
        results = [await follow.scroll_into_view(box), await follow.show_total(page),
                   await follow.show_pay_button(page)]  # fmt: skip
        return results, box.calls, page.calls

    results, box_calls, page_calls = asyncio.run(run())
    assert results == [False, False, False] and box_calls == [] and page_calls == []


def test_with_a_watch_it_scrolls_and_stops_when_unwatched():
    async def run():
        page = Recorder(None)
        page.page = page
        box = Recorder(page)
        follow.watch(page)
        try:
            first = await follow.scroll_into_view(box)
        finally:
            follow.unwatch(page)
        second = await follow.scroll_into_view(box)
        return first, second, len(box.calls)

    assert asyncio.run(run()) == (True, False, 1)


SPACER = '<div style="height:2200px">Order details</div>'
LONG_CHECKOUT = f"""<html><body style="margin:0"><h1>Checkout</h1>{SPACER}
<div>Subtotal $10.00</div><div>Shipping $5.00</div><div id=total>Total $15.00</div>{SPACER}
<iframe id=cf style="height:140px;width:420px" srcdoc="<input autocomplete=cc-number oninput=parent.seen()>
<input autocomplete=cc-exp oninput=parent.seen()><input autocomplete=cc-csc oninput=parent.seen()>"></iframe>
{SPACER}<button>Pay now</button>
<script>window.inView = []; window.seen = () => {{ const r = document.getElementById('cf').getBoundingClientRect();
window.inView.push(r.top >= 0 && r.bottom <= innerHeight); }};</script></body></html>"""


@pytest.mark.slow
def test_card_boxes_are_on_screen_while_typed_and_the_total_when_read():
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))

    async def run():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page(viewport={"width": 1000, "height": 700})
                await page.set_content(LONG_CHECKOUT)
                await page.wait_for_function(
                    "() => document.getElementById('cf').contentDocument.querySelector('input')"
                )
                follow.watch(page)
                try:
                    shown_total = await follow.show_total(page)
                    total_rect = await page.evaluate(
                        "() => { const r = document.getElementById('total').getBoundingClientRect();"
                        " return r.top >= 0 && r.bottom <= innerHeight; }"
                    )
                    boxes = await find_boxes(page, "example.com")
                    card = Card("4242" * 4, "12", "30", "123")
                    missed = await type_card(boxes, card, "")
                    in_view = await page.evaluate("() => window.inView")
                    await clear_card(boxes)
                    card.wipe()
                    shown_pay = await follow.show_pay_button(page)
                    pay_rect = await page.evaluate(
                        "() => { const b = [...document.querySelectorAll('button')].pop().getBoundingClientRect();"
                        " return b.top >= 0 && b.bottom <= innerHeight + 1; }"  # the page ends right under it (subpixel)
                    )
                finally:
                    follow.unwatch(page)
                return shown_total, total_rect, missed, in_view, shown_pay, pay_rect
            finally:
                await browser.close()

    shown_total, total_rect, missed, in_view, shown_pay, pay_rect = asyncio.run(run())
    assert shown_total and total_rect
    assert missed == {}
    assert in_view and all(in_view)  # every keystroke landed while the card frame was on screen
    assert shown_pay and pay_rect
