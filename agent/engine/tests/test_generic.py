"""The generic walk (stores/generic.py): totals, walls and control words without a browser, and a slow walk
through a local three-step store that must reach the card boxes, read the total, never press the order button,
and raise GenericStuck (no card typed) where it can't go on."""

import asyncio
import contextlib
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from everything_checkout.engine.models import Buyer, Order, Product
from everything_checkout.stores import generic
from everything_checkout.stores.generic import Generic, GenericStuck, parse_totals, wall_in


def test_totals_from_labelled_lines_on_the_line_or_the_next():
    text = "Order summary\nSubtotal\n$12.00\nShipping $7.99\nTax\n$1.04\nTotal\nUSD $21.03\nPlace order"
    prices = parse_totals(text)
    assert (prices.subtotal_cents, prices.shipping_cents, prices.tax_cents, prices.total_cents) == (
        1200, 799, 104, 2103,
    )  # fmt: skip
    assert prices.currency == "USD"


def test_subtotal_is_never_the_total_and_free_shipping_is_zero():
    prices = parse_totals("Subtotal $5.00\nShipping Free\nTotal $5.00")
    assert prices.subtotal_cents == 500 and prices.shipping_cents == 0 and prices.total_cents == 500


def test_another_currency_is_marked():
    assert parse_totals("Subtotal £5.00\nTotal £10.00 GBP").currency == "other"


def test_walls_only_at_the_top_of_a_short_page():
    assert wall_in({"title": "Just a moment...", "top": "", "length": 100})
    assert wall_in({"title": "", "top": "Sorry, you have been blocked", "length": 600})
    assert not wall_in({"title": "Shop", "top": "Welcome", "length": 9000, "heads": ""})
    long_faq = {"title": "FAQ", "top": "x" * 400 + " access denied", "length": 600}
    assert not wall_in(long_faq)


def test_order_words_are_never_a_step_or_an_add():
    for name in ("Place order", "Pay now", "Complete purchase", "Pay $21.03"):
        assert generic.ORDER.search(name)
        assert not generic.CONTINUE.search(name) and not generic.CHECKOUT.search(name)
    assert generic.CONTINUE.search("Continue to payment →")
    assert generic.ADD_TO_CART.search("Add to cart") and generic.GUEST.search("Checkout as guest")
    assert generic.NOT_A_STEP.search("Pay in 4 interest-free payments")
    assert not generic.CHECKOUT.search("Check out the latest prints")


# --- a local store, real Chromium (slow) ---

PRODUCT = """<html><body><h1>Felt Cherry</h1>
<div role=dialog style="position:fixed;top:0;left:0;right:0;background:#eee"><button onclick="this.parentNode.remove()">Reject all</button></div>
<div class=related><button>Add to cart</button></div>
<form class=product><select name=size><option value="">Choose a size</option><option value=s>Small</option></select>
<button type=button id=add onclick="if(!document.querySelector('select').value){return}
fetch('/cart/add',{method:'POST'}).then(()=>{document.getElementById('co').style.display='inline'})">Add to cart</button></form>
<a id=co href="/checkout" style="display:none">Check out</a></body></html>"""
CHECKOUT = """<html><body><h2>Checkout</h2>
<div id=s1><label>Email <input name=email autocomplete=email></label>
<button onclick="if(document.querySelector('[name=email]').value){s1.style.display='none';s2.style.display='block'}">Continue</button></div>
<div id=s2 style="display:none"><input name=firstName autocomplete=given-name><input name=lastName autocomplete=family-name>
<input name=address1 autocomplete=address-line1><input name=city autocomplete=address-level2>
<input name=zip autocomplete=postal-code>
<label><input type=radio name=shippingMethod value=a> Ground $7.99</label><label><input type=radio name=shippingMethod value=b> Express $25.00</label>
<button onclick="if(document.querySelector('[name=address1]').value && document.querySelector('[name=shippingMethod]:checked')){s2.style.display='none';s3.style.display='block'}">Continue to payment</button></div>
<div id=s3 style="display:none"><iframe srcdoc="<input autocomplete=cc-number name=number><input autocomplete=cc-exp name=exp><input autocomplete=cc-csc name=cvc>"></iframe>
<label><input type=checkbox id=terms> I agree to the terms</label><label><input type=checkbox name=news checked> Email me offers</label>
<button id=place onclick="window.pressed=true">Place order</button></div>
<aside>Subtotal<br>$9.95<br>Shipping<br>$7.99<br>Tax<br>$0.80<br>Total<br>$18.74</aside></body></html>"""
LOGIN = """<html><body><h2>Sign in</h2><input name=email><input type=password name=pw><button>Sign in</button></body></html>"""


def _serve(pages: dict) -> ThreadingHTTPServer:
    class Store(BaseHTTPRequestHandler):
        def _send(self) -> None:
            body = pages.get(self.path.split("?")[0], "<html><body>not found</body></html>").encode()
            self.send_response(200 if self.path.split("?")[0] in pages else 404)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _send

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Store)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class FakeRun:
    def __init__(self):
        self.notes, self.stages = [], []

    @contextlib.asynccontextmanager
    async def stage(self, name):
        self.stages.append(name)
        yield

    def note(self, text):
        self.notes.append(text)


class OneBrowser:
    def __init__(self, browser):
        self.browser = browser

    async def new_page(self):
        return await self.browser.new_page()


BUYER = Buyer(email="ec-test@example.com", name="Test Buyer", phone="2175550123", line1="100 N Main St",
              city="Springfield", state="IL", zip="62701")  # fmt: skip


async def _walk(pages: dict, start: str):
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    server = _serve(pages)
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    product = Product(
        url=origin + start, platform="generic", name="Felt Cherry", store="local", price_cents=995
    )
    order = Order(product=product, variant=None, quantity=1, buyer=BUYER)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        handler, run = Generic(), FakeRun()
        try:
            staged = await handler.open_checkout(OneBrowser(browser), order, run, {})
            page = staged.page
            boxes = await handler.card_boxes(page, "127.0.0.1")
            state = {
                "prices": staged.prices,
                "boxes": sorted(boxes),
                "pressed": await page.evaluate("() => !!window.pressed"),
                "card_empty": await boxes["number"][1].evaluate("el => el.value === ''"),
                "terms": await page.evaluate("() => document.getElementById('terms').checked"),
                "news": await page.evaluate("() => document.querySelector('[name=news]').checked"),
                "ready": await handler.pay_button_ready(page),
                "facts": handler.recipe_facts(),
                "notes": run.notes,
            }
            return state
        except GenericStuck as stuck:
            return {"stuck": stuck.reason, "step": stuck.step, "page_left": stuck.page is not None}
        finally:
            await browser.close()
            server.shutdown()


@pytest.mark.slow
def test_walks_a_three_step_store_to_the_card_boxes_and_never_presses_the_order():
    state = asyncio.run(_walk({"/product": PRODUCT, "/checkout": CHECKOUT, "/cart/add": "ok"}, "/product"))
    assert "stuck" not in state, state
    assert state["prices"].total_cents == 1874 and state["prices"].shipping_cents == 799
    assert state["boxes"] == ["code", "expiry", "number"]
    assert state["pressed"] is False and state["card_empty"] is True
    assert state["terms"] is True and state["news"] is False
    assert state["ready"] is True
    assert state["facts"]["checkout_path"] == "/checkout" and state["facts"]["steps"] == 3


@pytest.mark.slow
def test_a_sign_in_only_checkout_is_stuck_before_any_card():
    product = PRODUCT.replace('href="/checkout"', 'href="/login"')
    state = asyncio.run(_walk({"/product": product, "/login": LOGIN, "/cart/add": "ok"}, "/product"))
    assert state.get("stuck") and state["page_left"], state


LATE = (
    "<html><body><div id=app>Loading checkout...</div><script>setTimeout(() => {"
    "document.getElementById('app').innerHTML = atob('"
    + __import__("base64").b64encode(CHECKOUT.split("<body>", 1)[1].split("</body>")[0].encode()).decode()
    + "')}, 1500)</script></body></html>"
)


@pytest.mark.slow
def test_a_checkout_drawn_late_by_its_script_is_read_again():
    state = asyncio.run(_walk({"/product": PRODUCT, "/checkout": LATE, "/cart/add": "ok"}, "/product"))
    assert "stuck" not in state, state
    assert state["prices"].total_cents == 1874 and state["pressed"] is False
