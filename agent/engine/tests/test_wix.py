"""Wix (stores/wix.py) on a local stand-in: an Add to Cart wired up only after load (the press too early sends
nothing), the side cart's Checkout, card boxes named only by the words beside them, and Wix's own checkout
error as a dead end. Real Chromium: slow."""

import asyncio
import os

import pytest

from everything_checkout.engine.models import Order, Product
from everything_checkout.stores.base import CannotBuy
from everything_checkout.stores.wix import Wix, is_store_error, no_shipping
from tests.test_generic import BUYER, FakeRun, OneBrowser, _serve

PRODUCT = """<html><head><meta name="generator" content="Wix.com Website Builder"></head><body>
<h1>Grand Canyon Miniscape</h1><span>$6.00</span>
<button id=add>Add to Cart</button>
<div id=side style="display:none" role=dialog><a href="/checkout?appSectionParams=x">Checkout</a></div>
<script>window.addEventListener('load', () => setTimeout(() => {
  document.getElementById('add').onclick = () => fetch("/_api/wix-ecommerce-storefront-web/api/addToCart", {method: 'POST'})
    .then(() => { document.getElementById('side').style.display = 'block'; });
}, 900));</script></body></html>"""
BOX = "<div><span>{label}</span><div><input type=text></div></div>"
CARD_FRAME = "".join(BOX.format(label=w) for w in ("Card number", "Expiration date", "Security code"))
CHECKOUT = f"""<html><body><h2>Checkout</h2>
<div id=s1><label>Email <input name=email autocomplete=email></label>
<input name=firstName autocomplete=given-name><input name=lastName autocomplete=family-name>
<input name=address1 autocomplete=address-line1><input name=city autocomplete=address-level2>
<input name=zip autocomplete=postal-code>
<button onclick="if(document.querySelector('[name=address1]').value){{s1.style.display='none';s2.style.display='block'}}">Continue</button></div>
<div id=s2 style="display:none"><iframe srcdoc='{CARD_FRAME}'></iframe>
<button onclick="window.pressed=true">Place Order &amp; Pay</button></div>
<aside>Subtotal<br>$6.00<br>Delivery<br>$4.00<br>Tax<br>$0.60<br>Total<br>$10.60</aside></body></html>"""
BROKEN = """<html><body><h2>We couldn't load the checkout</h2><p>There was a technical issue on our end.</p>
<button>Refresh Page</button></body></html>"""


# Wired the way React hydration wires it: a click handler in the element's __reactProps, no onclick, set 900 ms
# after load. Before that a press does nothing.
REACT_PRODUCT = PRODUCT.replace(
    "document.getElementById('add').onclick = () =>",
    "const add = document.getElementById('add'); add.__reactProps$x1 = {onClick: () => 0};"
    " add.addEventListener('click', () =>",
).replace("'block'; });\n}, 900));", "'block'; }));\n}, 900));")
# Wired with addEventListener only: no signal the walk can read, so it falls back to the old engine's way
# (press, nothing sent, wait for the network to go quiet, press once more).
HIDDEN_PRODUCT = PRODUCT.replace(
    "document.getElementById('add').onclick = () =>",
    "document.getElementById('add').addEventListener('click', () =>",
).replace("'block'; });\n}, 900));", "'block'; }));\n}, 900));")


async def _run(checkout: str, product_page: str = PRODUCT):
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    calls: list = []
    server = _serve(
        {
            "/product-page/x": product_page,
            "/checkout": checkout,
            "/_api/wix-ecommerce-storefront-web/api/addToCart": "{}",
        }
    )
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    product = Product(
        url=origin + "/product-page/x", platform="wix", name="x", store="local", price_cents=600
    )
    order = Order(product=product, variant=None, quantity=1, buyer=BUYER)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        handler, run = Wix(), FakeRun()
        try:
            staged = await handler.open_checkout(OneBrowser(browser), order, run, {})
            boxes = await handler.card_boxes(staged.page, "127.0.0.1")
            pressed = await staged.page.evaluate("() => !!window.pressed")
            return {
                "prices": staged.prices,
                "boxes": sorted(boxes),
                "pressed": pressed,
                "facts": handler.recipe_facts(),
            }
        except CannotBuy as stop:
            return {"cannot": str(stop)}
        finally:
            await browser.close()
            server.shutdown()
    return calls


def test_store_side_words():
    assert is_store_error("We couldn't load the checkout\nThere was a technical issue on our end")
    assert no_shipping("Sorry, our items are not currently available in your region.")
    assert not is_store_error("Something went wrong with my last order, the FAQ says")


@pytest.mark.slow
def test_wix_waits_for_its_scripts_then_reaches_the_card_boxes():
    state = asyncio.run(_run(CHECKOUT))
    assert "cannot" not in state, state
    assert state["prices"].total_cents == 1060 and state["prices"].shipping_cents == 400
    assert state["boxes"] == ["code", "expiry", "number"] and state["pressed"] is False
    assert state["facts"]["checkout"] == "side cart"
    assert state["facts"]["add"] == "press 1" and state["facts"]["wired_before_press_1"] >= 500


@pytest.mark.slow
def test_wix_waits_for_reacts_click_handler_and_presses_once():
    state = asyncio.run(_run(CHECKOUT, REACT_PRODUCT))
    assert "cannot" not in state, state
    assert state["facts"]["add"] == "press 1" and state["facts"].get("wired_before_press_1") is not None


@pytest.mark.slow
def test_wix_without_a_ready_signal_still_gets_the_second_press():
    state = asyncio.run(_run(CHECKOUT, HIDDEN_PRODUCT))
    assert "cannot" not in state, state
    assert state["facts"].get("wired_before_press_1") is None and state["facts"]["add"] in (
        "press 1",
        "press 2",
    )


@pytest.mark.slow
def test_wix_checkout_error_is_a_dead_end_not_a_hand_over():
    state = asyncio.run(_run(BROKEN))
    assert "technical issue" in state.get("cannot", "") or "load the checkout" in state.get("cannot", ""), (
        state
    )


def test_free_wix_sites_keep_their_path_prefix_for_the_cart():
    """luckybunnyllc.wixsite.com (rotation 2026-12-13): the site lives under /luckybunny/, so its cart page is
    /luckybunny/cart-page; /cart-page on the bare host is another page entirely."""
    from everything_checkout.stores import wix

    url = "https://luckybunnyllc.wixsite.com/luckybunny/product-page/sticker-sheet"
    assert wix.site_base(url) == "/luckybunny"
    assert wix.cart_page_url(url) == "https://luckybunnyllc.wixsite.com/luckybunny/cart-page"
    assert wix.cart_page_url("https://www.houseofsuppliez.com/product-page/acrylic-powder-20") == (
        "https://www.houseofsuppliez.com/cart-page"
    )
    assert wix.cart_page_url(url, "/luckybunny/cart-page?x=1").endswith("/luckybunny/cart-page?x=1")


def test_a_minimum_order_is_a_plain_store_side_stop():
    """luckybunnyllc.wixsite.com (2026-12-13): "We only deliver orders over $50.00" and no checkout button."""
    from everything_checkout.stores import wix

    text = (
        "Order summary Subtotal $6.00 Warning We only deliver orders over $50.00. Want to add another $44.00"
    )
    found = wix.MIN_ORDER.search(text)
    assert found and (found.group(1) or found.group(2)) == "50.00"
    assert wix.MIN_ORDER.search("Minimum order amount is $25")
