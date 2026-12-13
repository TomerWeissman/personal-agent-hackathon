"""Buyer hand-off (engine/handoff.py) on local fake pages: no store, no real CAPTCHA, the test card only."""

import asyncio
import os

import pytest

from everything_checkout.engine import handoff as ho
from everything_checkout.engine.handoff import Box, Handoff
from tests.test_generic import _serve


def test_region_union_padding_clamp_and_too_big():
    boxes = [Box(10, 10, 100, 50), Box(200, 30, 50, 50)]
    area = ho.region(boxes, (1000, 700))
    assert (area.x, area.y, area.right, area.bottom) == (2, 2, 258, 88)
    assert ho.region([Box(-50, -50, 60, 60)], (1000, 700)).x == 0
    assert ho.region([], (1000, 700)) is None
    assert ho.too_big(Box(0, 0, 900, 600), (1000, 700)) and not ho.too_big(Box(0, 0, 300, 200), (1000, 700))


def test_summary_is_counts_only():
    assert ho.summary({"clicked": 3, "covered": 1}) == "clicked 3, covered 1"
    assert ho.summary({}) == "none"


def test_challenge_frame_words():
    assert ho.CAPTCHA_BOX_FRAME.search("https://www.google.com/recaptcha/api2/anchor?k=x")
    assert ho.CAPTCHA_FRAME.search("https://www.google.com/recaptcha/api2/bframe?k=x")
    assert ho.CAPTCHA_BOX_FRAME.search(
        "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/x/turnstile/y"
    )
    assert not ho.CAPTCHA_BOX_FRAME.search("https://www.google.com/recaptcha/api2/aframe")


ANCHOR = """<html><body style="margin:0"><div id=box role=checkbox aria-checked=false tabindex=0
style="width:300px;height:74px;background:#f9f9f9;border:1px solid #ccc"
onclick="this.setAttribute('aria-checked','true');this.textContent='done'">I'm not a robot</div></body></html>"""
CHECKOUT = """<html><body style="margin:0"><h1>Checkout</h1>
<iframe id=cap src="/recaptcha/api2/anchor?k=test" style="width:304px;height:78px;border:0"></iframe>
<div style="height:60px"></div>
<iframe id=card srcdoc="<input autocomplete=cc-number value=4242424242424242>" style="width:300px;height:40px"></iframe>
<button>Continue</button></body></html>"""
SIGNIN = """<html><body style="margin:0"><h1>Sign in to continue</h1>
<form id=f style="width:320px;padding:10px" onsubmit="return false"><input name=email type=email>
<input name=password type=password></form>
<div style="margin-top:40px"><input name=other></div></body></html>"""


async def _page(pw, pages, path):
    server = _serve(pages)
    browser = await pw.chromium.launch(headless=True)
    page = await browser.new_page(viewport={"width": 1000, "height": 700})
    await page.goto(f"http://127.0.0.1:{server.server_address[1]}{path}")
    return server, browser, page


@pytest.mark.slow
def test_a_tick_box_captcha_solved_by_a_forwarded_click_and_nothing_else_clicked():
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
                kind = await ho.detect(page)
                handoff = Handoff(page, kind)
                seq, jpeg, area = await handoff.picture()
                picture_ok = ho.as_bytes(jpeg)[:3] == b"\xff\xd8\xff"
                card_box = await page.evaluate(
                    "() => document.getElementById('card').getBoundingClientRect().top"
                )
                outside = await handoff.click(seq, 0.5, 1.5)  # off the picture
                stale = await handoff.click(seq + 7, 0.5, 0.5)  # a picture that was never sent
                clicked = await handoff.click(seq, 0.3, 0.5)
                ending = ""
                for _ in range(20):
                    if ending := await handoff.ending():
                        break
                    await asyncio.sleep(0.1)
                masked = (
                    await page.frame_locator("#card")
                    .locator("input")
                    .evaluate("el => getComputedStyle(el).filter")
                )
                await handoff.close(ending)
                unmasked = (
                    await page.frame_locator("#card")
                    .locator("input")
                    .evaluate("el => getComputedStyle(el).filter")
                )
                return (
                    kind,
                    picture_ok,
                    area,
                    card_box,
                    outside,
                    stale,
                    clicked,
                    ending,
                    masked,
                    unmasked,
                    handoff.counts,
                )
            finally:
                await browser.close()
                server.shutdown()

    kind, picture_ok, area, card_top, outside, stale, clicked, ending, masked, unmasked, counts = asyncio.run(
        run()
    )
    assert kind == "captcha" and picture_ok
    assert area.bottom <= card_top  # the picture's region stops above the card frame
    assert (outside, stale, clicked) == ("outside", "outside", "clicked")
    assert ending == "solved"
    assert "opacity(0)" in masked and "opacity(0)" not in unmasked  # masked while it ran, given back after
    assert counts == {"outside": 2, "clicked": 1}


@pytest.mark.slow
def test_a_sign_in_wall_is_detected_but_never_handed_to_the_view():
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))

    async def run():
        async with async_playwright() as pw:
            server, browser, page = await _page(pw, {"/login": SIGNIN}, "/login")
            try:
                return await ho.detect(page)
            finally:
                await browser.close()
                server.shutdown()

    assert asyncio.run(run()) == "signin"
    with pytest.raises(ValueError):
        Handoff(page=None, kind="signin")  # the buyer gets the store's own link instead


def test_only_clicks_are_ever_applied():
    async def run():
        handoff = Handoff(page=None)
        return [await ho.apply(handoff, {"text": "secret"}), await ho.apply(handoff, {"key": "Enter"}),
                await ho.apply(handoff, "junk")]  # fmt: skip

    assert asyncio.run(run()) == ["refused", "refused", "refused"]
