"""Card typing into one-iframe-per-field checkouts (Shopify's layout), on a local page. Real Chromium: slow.

Regression: typing the frames concurrently sent keys to whichever frame had focus last (the number and expiry
kept nothing, the code box got the expiry's digits; store.nonesuch.com dry run, 2026-12-11).
"""

import asyncio
import os

import pytest

from everything_checkout.engine.card import clear_card, find_boxes, type_card
from everything_checkout.payment import Card

pytestmark = pytest.mark.slow
FRAME = '<iframe srcdoc="<input {attrs}>"></iframe>'
PAGE = "".join(
    FRAME.format(attrs=a)
    for a in ('autocomplete=cc-number name=number', 'autocomplete=cc-exp name=expiry', 'autocomplete=cc-csc name=verification_value')
)  # fmt: skip
VALUE_JS = "el => el.value"


async def _run() -> tuple[dict, list[str], list[str]]:
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.set_content(PAGE)
            await page.wait_for_function(
                "() => [...document.querySelectorAll('iframe')].every(f => f.contentDocument && f.contentDocument.querySelector('input'))"
            )
            boxes = await find_boxes(page, "example.com")
            card = Card("4242" * 4, "12", "30", "123")
            missed = await type_card(boxes, card, "")
            values = [await boxes[r][1].evaluate(VALUE_JS) for r in ("number", "expiry", "code")]
            await clear_card(boxes)
            cleared = [await boxes[r][1].evaluate(VALUE_JS) for r in ("number", "expiry", "code")]
            card.wipe()
            return missed, values, cleared
        finally:
            await browser.close()


def test_each_frame_gets_its_own_value():
    missed, values, cleared = asyncio.run(_run())
    assert missed == {}
    assert [len(v.replace(" ", "").replace("/", "")) for v in values] == [16, 4, 3]
    assert cleared == ["", "", ""]


CHOICE_PAGE = """<form><div class="payment-methods">
<label><input type="radio" name="payment_method" value="ppcp-gateway" checked> PayPal</label>
<label><input type="radio" name="payment_method" value="wc-stripe-token-12"> Visa ending in 4242</label>
<label><input type="radio" name="payment_method" value="stripe_sepa"> SEPA</label>
<label><input type="radio" name="payment_method" value="stripe"> Credit or debit card</label>
</div></form>"""


async def _choose() -> tuple[str, str]:
    from playwright.async_api import async_playwright

    from everything_checkout.engine.payment_choice import choose_card_method

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.set_content(CHOICE_PAGE)
            chosen = await choose_card_method(page)
            checked = await page.evaluate("() => document.querySelector('input:checked').value")
            return chosen, checked
        finally:
            await browser.close()


def test_card_method_chosen_over_paypal_never_a_saved_card():
    chosen, checked = asyncio.run(_choose())
    assert chosen == "stripe" and checked == "stripe"


SKYVERGE = """<form class="checkout"><div class="payment_box">
<p><label for="wc-authorize-net-cim-credit-card-account-number">Card Number</label>
<input type="tel" id="wc-authorize-net-cim-credit-card-account-number" name="wc-authorize-net-cim-credit-card-account-number" autocomplete="cc-number"></p>
<p><label for="wc-authorize-net-cim-credit-card-expiry">Expiration (MM/YY)</label>
<input type="tel" id="wc-authorize-net-cim-credit-card-expiry" name="wc-authorize-net-cim-credit-card-expiry" autocomplete="cc-exp"></p>
<p><label for="wc-authorize-net-cim-credit-card-csc">Card Security Code</label>
<input type="tel" id="wc-authorize-net-cim-credit-card-csc" autocomplete="off"></p></div>
<p><label>Gift card number <input type="text" name="card_number" autocomplete="off"></label></p></form>"""


async def _skyverge() -> list[str]:
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.set_content(SKYVERGE)
            boxes = await find_boxes(page, "example.com")
            return [await boxes[r][1].get_attribute("id") or "" for r in ("number", "expiry", "code")]
        finally:
            await browser.close()


def test_authorize_net_cim_code_box_with_id_only():
    ids = asyncio.run(_skyverge())
    assert ids == ["wc-authorize-net-cim-credit-card-account-number", "wc-authorize-net-cim-credit-card-expiry",
                   "wc-authorize-net-cim-credit-card-csc"]  # fmt: skip


THREE_PAGE = """<h2>Contact</h2><p>Shipping: Calculated at next step</p>
<button type="button" onclick="location.hash='shipping'; this.textContent='Continue to payment'">Continue to shipping</button>
<button type="submit" onclick="document.body.dataset.paid='1'">Pay now</button>"""


async def _three_page() -> tuple[str, str]:
    from playwright.async_api import async_playwright

    from everything_checkout.stores.shopify import Shopify

    class Run:
        def note(self, _text):
            pass

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.set_content(THREE_PAGE)
            await Shopify()._next_steps(page, Run())
            return await page.evaluate("() => location.hash"), await page.evaluate(
                "() => document.body.dataset.paid || ''"
            )
        finally:
            await browser.close()


def test_three_page_checkout_steps_never_press_pay():
    hash_, paid = asyncio.run(_three_page())
    assert hash_ == "#shipping" and paid == ""


ADDRESS_ELEMENT = """<iframe srcdoc='<input id="shippingAddress-name" autocomplete="name">
<input id="shippingAddress-addressLine1" autocomplete="address-line1">
<input id="shippingAddress-locality" autocomplete="address-level2">
<input id="shippingAddress-postalCode" autocomplete="postal-code">
<input id="shippingAddress-email" type="email" autocomplete="email">'></iframe>
<iframe srcdoc='<input id="billingAddress-addressLine1" autocomplete="address-line1">
<input autocomplete="cc-number" name="cardnumber">'></iframe>"""


async def _address_element() -> list:
    from playwright.async_api import async_playwright

    from everything_checkout.engine.fill import fill_address_elements

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.set_content(ADDRESS_ELEMENT)
            await page.wait_for_function("() => document.querySelectorAll('iframe').length === 2 && "
                                         "[...document.querySelectorAll('iframe')].every(f => f.contentDocument.querySelector('input'))")  # fmt: skip
            values = {"email": "a@b.co", "name": "Test Buyer", "first": "Test", "last": "Buyer", "line1": "100 N Main St",
                      "line2": "", "city": "Springfield", "state": "IL", "state_name": "Illinois", "zip": "62701",
                      "phone": "", "country": "US"}  # fmt: skip
            await fill_address_elements(
                page, values, on_host=lambda frame: True
            )  # srcdoc frames stand in for Stripe
            first, second = page.frames[1], page.frames[2]
            return [
                await first.evaluate("() => [...document.querySelectorAll('input')].map(i => i.value)"),
                await second.evaluate("() => [...document.querySelectorAll('input')].map(i => i.value)"),
            ]
        finally:
            await browser.close()


def test_stripe_address_element_gets_the_address_only():
    shipping, with_card = asyncio.run(_address_element())
    assert shipping == ["Test Buyer", "100 N Main St", "Springfield", "62701", ""]  # never the email (Link)
    assert with_card == ["", ""]  # a frame that also holds a card box is never filled
