"""The shared option and delivery choices in a real Chromium against local fixtures shaped like the pages the
2026-12-13 re-checks met (no network: every request is answered here or aborted). Slow: a browser."""

import asyncio

import pytest

from everything_checkout.stores import ecwid, generic, options

pytestmark = pytest.mark.slow

# notespiremusic.com's variant block (Squarespace 7.1), as its page serves it.
SQUARESPACE = """<html><body><div class="product-variants sqs-site-style-form"><div class="form-wrapper">
<fieldset class="variant-option form-item select" data-variant-option-name="Size">
<div class="variant-option-title title">Size:</div>
<div class="variant-select-wrapper variant-dropdown" data-selected-value="Select Size">
<select class="variant-select" name="variant-option-Size-select">
<option class="unselected-option-value" value="">Select Size</option>
<option value='2" x 2"'>2" x 2"</option><option value='5" x 5"'>5" x 5"</option></select></div></fieldset>
</div></div><div class="sqs-add-to-cart-button" role="button">Add To Cart</div></body></html>"""
# creatingwithd.company.site's product form (Ecwid): one dropdown in .details-product-options, no titled block.
ECWID_PRODUCT = """<html><body><div class="product-details">
<div class="product-details__product-options details-product-options"><div><div>Design</div>
<select class="form-control__select"><option value="">Please choose</option><option value="frog">Frog</option>
</select></div></div><button class="form-control__button">Add to Bag</button></div></body></html>"""
# swordfernstudios.company.site's /checkout/delivery (Ecwid): two delivery radios, no price in their labels.
ECWID_DELIVERY = """<html><body><h1>Checkout</h1><div class="ec-radiogroup">
<label><input type="radio"> USPS Priority Mail Estimated arrival on: Dec 18</label>
<label><input type="radio"> USPS Priority Mail Express Estimated arrival on: Dec 16</label>
</div><button>Continue</button></body></html>"""
# creatingwithd.company.site's form as logged at 11:03: a hidden input named Design beside a dropdown whose
# placeholder is a real value, and whose first real choice costs extra.
ECWID_NAMED = """<html><body><div class="product-details__product-options details-product-options"><div>
<input type="hidden" name="Design" value=""><select class="form-control__select">
<option value="Please choose">Please choose</option><option value="Any 4 for $8">Any 4 for $8 (+$5.50)</option>
<option value="1. Brown Owl">1. Brown Owl</option></select></div></div>
<button class="form-control__button">Add to Bag</button></body></html>"""
PAGES = {
    "https://www.notespiremusic.com/store-2/p/square-vinyl-stickers": SQUARESPACE,
    "https://creatingwithd.company.site/products/x-p397542272": ECWID_PRODUCT,
    "https://swordfernstudios.company.site/checkout/delivery": ECWID_DELIVERY,
    "https://creatingwithd.company.site/products/named-p397542272": ECWID_NAMED,
}


async def _checks() -> dict:
    from playwright.async_api import async_playwright

    out = {}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()

            async def serve(route):
                body = PAGES.get(route.request.url)
                await (route.fulfill(body=body, content_type="text/html") if body else route.abort())

            await page.route("**/*", serve)
            url = list(PAGES)
            await page.goto(url[0])
            out["squarespace"] = (await page.evaluate(options.FIRST_CHOICE_JS),
                                  await page.evaluate("document.querySelector('select.variant-select').value"))  # fmt: skip
            await page.goto(url[1])
            out["ecwid_form"] = (await page.evaluate(ecwid.FORM_OPTIONS_JS), await page.evaluate(ecwid.FORM_DRAWN_JS),
                                 await page.evaluate(options.FIRST_CHOICE_JS),
                                 await page.evaluate("document.querySelector('select').value"))  # fmt: skip
            await page.goto(url[2])
            out["delivery"] = await page.evaluate(generic.CHOICE_JS)
            await page.goto(url[3])
            out["ecwid_named"] = await page.evaluate(ecwid.OPTIONS_READ_JS, False)
        finally:
            await browser.close()
    return out


def test_options_and_delivery_choices_on_the_pages_the_rechecks_met():
    got = asyncio.run(_checks())
    assert got["squarespace"] == (1, '2" x 2"')  # the first size, as the store lists it
    assert got["ecwid_form"] == (
        1,
        True,
        1,
        "frog",
    )  # an untitled Ecwid dropdown: the form path, first choice
    assert got["delivery"].startswith("USPS Priority Mail Estimated")  # nameless radios, no price: the first
    # the option's name from the hidden input, the first real choice that costs nothing extra
    assert got["ecwid_named"]["options"] == {"Design": "1. Brown Owl"}


async def _stalled_walk() -> tuple[str, float]:
    import time

    from playwright.async_api import async_playwright

    from everything_checkout.engine.models import Buyer, Order, Product
    from everything_checkout.stores.generic import Generic, GenericStuck

    class Run:
        def stage(self, name):
            import contextlib

            return contextlib.nullcontext()

        def note(self, text):
            pass

    buyer = Buyer(email="buyer@example.com", name="Test Buyer", phone="2175550123", line1="100 N Main St",
                  line2="", city="Springfield", state="IL", zip="62701", country="US")  # fmt: skip
    order = Order(Product("https://shop.company.site/p", "ecwid", "Sticker", "shop", 300), None, 1, buyer)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()

            async def serve(route):
                await route.fulfill(body=ECWID_DELIVERY, content_type="text/html")

            await page.route("**/*", serve)
            await page.goto("https://swordfernstudios.company.site/checkout/delivery")
            started = time.monotonic()
            try:
                await Generic()._walk_steps(page, order, Run())
            except GenericStuck as stuck:
                return str(stuck), time.monotonic() - started
        finally:
            await browser.close()
    return "", 0.0


def test_a_continue_that_changes_nothing_stops_the_walk_early():
    """swordfernstudios.company.site (11:43-11:48, 2026-12-13): each rung pressed Continue 8 times on an unchanged
    delivery page, about 2 minutes a rung, and the gate's 300 s ran out before the last rung."""
    why, seconds = asyncio.run(_stalled_walk())
    assert "pressed twice" in why and seconds < 60


# emperorsoasis.company.site's delivery step (12:46, 2026-12-13): every option turned off by the store.
NO_DELIVERY = """<html><body><h1>Checkout</h1><div class="ec-radiogroup">
<label><input type="radio" disabled> USPS Priority Mail Available for orders over $50.00</label>
<label><input type="radio" disabled> USPS Priority Mail Express Available for orders over $50.00</label>
</div><button>Continue</button></body></html>"""
# A product page whose Add to Cart sits under a fixed bar until it is scrolled to the middle.
COVERED_ADD = """<html><body style="margin:0"><div style="position:fixed;top:0;left:0;right:0;height:120px;
background:#fff;z-index:9">This website was built on Wix</div><div style="height:60px"></div>
<button style="display:block;margin:20px">Add to Cart</button><div style="height:3000px"></div></body></html>"""


async def _store_side_and_covered() -> dict:
    import contextlib

    from playwright.async_api import async_playwright

    from everything_checkout.engine.models import Buyer, Order, Product
    from everything_checkout.stores.base import CannotBuy
    from everything_checkout.stores.generic import ADD_TO_CART, Generic

    class Run:
        def stage(self, name):
            return contextlib.nullcontext()

        def note(self, text):
            pass

    buyer = Buyer(email="buyer@example.com", name="Test Buyer", phone="2175550123", line1="100 N Main St",
                  line2="", city="Springfield", state="IL", zip="62701", country="US")  # fmt: skip
    order = Order(
        Product("https://emperorsoasis.company.site/p", "ecwid", "Soap", "shop", 800), None, 1, buyer
    )
    out = {}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            pages = {"https://emperorsoasis.company.site/products/checkout/delivery": NO_DELIVERY,
                     "https://hammerstep.wixsite.com/p/product-page/sticker": COVERED_ADD}  # fmt: skip

            async def serve(route):
                body = pages.get(route.request.url)
                await (route.fulfill(body=body, content_type="text/html") if body else route.abort())

            await page.route("**/*", serve)
            await page.goto(list(pages)[0])
            try:
                await Generic()._walk_steps(page, order, Run())
            except CannotBuy as stop:
                out["delivery"] = str(stop)
            await page.goto(list(pages)[1])
            controls = await Generic()._controls(page, [("add", ADD_TO_CART)])
            out["add"] = controls["found"].get("add", {}).get("name")
        finally:
            await browser.close()
    return out


def test_no_delivery_option_is_store_side_and_a_covered_add_button_is_found():
    got = asyncio.run(_store_side_and_covered())
    assert (
        "no delivery for this order" in got["delivery"]
        and "Available for orders over $50.00" in got["delivery"]
    )
    assert got["add"] == "Add to Cart"
