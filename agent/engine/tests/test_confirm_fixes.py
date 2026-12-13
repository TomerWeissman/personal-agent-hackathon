"""Fixes from Builder B's confirmation run (2026-12-11): cca-bookstore's CAD cookie, lindsayletters' home-page
redirect, and the Squarespace step diagnostics and pickup switch. No browser, no store."""

import asyncio
import contextlib
import re

import httpx
import pytest

from everything_checkout.engine.identity import leads_elsewhere
from everything_checkout.engine.models import Buyer, Order, Prices, Product, Variant
from everything_checkout.stores import lookup as lk
from everything_checkout.stores import shopify as shopify_mod
from everything_checkout.stores.squarespace import Squarespace

BUYER = Buyer("a@b.co", "Test Buyer", "2175550123", "100 N Main St", "Springfield", "IL", "62701")


class Run:
    def __init__(self):
        self.notes = []

    @contextlib.asynccontextmanager
    async def stage(self, _name):
        yield

    def note(self, text):
        self.notes.append(text)


def test_usd_retry_forgets_the_stores_cookies_before_the_product_page(monkeypatch):
    calls = []

    class Context:
        async def clear_cookies(self, domain=None):
            calls.append(("clear", domain))

    class Page:
        context = Context()
        url = "https://cca-bookstore.com/products/black-architect"

        async def goto(self, url, **_k):
            calls.append(("goto", url))

        async def evaluate(self, _js):
            return "USD"

        async def wait_for_url(self, *_a, **_k):
            pass

        async def wait_for_selector(self, *_a, **_k):
            pass

        main_frame = None

    async def nothing(*_a, **_k):
        return None

    async def usd(_page, **_k):
        return Prices(1500, 799, 0, 2299, currency="USD")

    monkeypatch.setattr(shopify_mod, "fill_once", nothing)
    handler = shopify_mod.Shopify()
    monkeypatch.setattr(handler, "_walls", nothing)
    monkeypatch.setattr(handler, "wait_prices", usd)
    product = Product("https://cca-bookstore.com/products/black-architect", "shopify", "Book", "cca-bookstore.com",
                      1500, variants=[Variant("7", "Default", 1500, True, {})])  # fmt: skip
    order = Order(product, product.variants[0], 1, BUYER)
    got = asyncio.run(
        handler._in_us_dollars(Page(), order, Run(), Prices(2000, 1000, 0, 3000, currency="CAD"))
    )
    assert got.currency == "USD"
    assert calls[0][0] == "clear"  # cookies first, then the product page, asking for the US market
    assert calls[1] == ("goto", product.url + "?country=US&currency=USD")
    domain = calls[0][1]
    assert domain.search(".cca-bookstore.com") and domain.search("cca-bookstore.com")
    assert not domain.search("othercca-bookstore.com") and not domain.search("shopify.com")


def test_a_link_that_ends_on_the_home_page_is_read_in_the_browser_then_named_plainly():
    def handle(request):
        if request.url.path == "/products/wild-garland":
            return httpx.Response(302, headers={"Location": "https://lindsayletters.co/"})
        return httpx.Response(200, text="<html><script src='https://cdn.shopify.com/x.js'></script></html>")

    client = httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True)
    with pytest.raises(lk.ReadInBrowser, match="leads to another page"):
        lk.lookup_json_ld(client, "https://lindsayletters.com/products/wild-garland")
    assert "(lindsayletters.co/)" in leads_elsewhere(
        "https://lindsayletters.com/products/wild-garland", "https://lindsayletters.co/"
    )
    assert leads_elsewhere("https://s.com/products/x", "https://s.com/products/x?variant=1") == ""

    class Page:
        url = "https://lindsayletters.co/"

        async def goto(self, *_a, **_k):
            return None

        async def evaluate(self, _js):
            raise AssertionError("never reads the home page as the product")

        async def close(self):
            pass

        async def wait_for_selector(self, *_a, **_k):
            raise TimeoutError

        frames = []

    class Browser:
        async def new_page(self, **_k):
            return Page()

    import everything_checkout.stores.base as base

    async def no_walls(_page):
        return None

    old = base.check_walls
    base.check_walls = no_walls
    try:
        with pytest.raises(lk.NotFound, match="leads to another page"):
            asyncio.run(
                shopify_mod.browser_product(Browser(), "https://lindsayletters.com/products/wild-garland")
            )
    finally:
        base.check_walls = old


def test_a_held_squarespace_step_names_errors_inside_frames_but_never_reads_card_frames():
    read = []

    class Frame:
        def __init__(self, url, found):
            self.url, self.found = url, found

        async def evaluate(self, _js):
            read.append(self.url)
            return self.found

    class Page:
        frames = [
            Frame("https://www.relicblade.com/checkout", {"errors": [], "empty": [], "unchosen": []}),
            Frame("https://js.stripe.com/v3/elements-inner-address-1.html",
                  {"errors": ["Your ZIP is invalid."], "empty": ["Phone"], "unchosen": []}),
            Frame("https://js.stripe.com/v3/elements-inner-card-1.html", {"errors": ["x"], "empty": []}),
        ]  # fmt: skip

        async def evaluate(self, _js, *_a):
            return self.frames[0].found

    held = asyncio.run(Squarespace()._held(Page()))
    assert held["frames"] == ["Your ZIP is invalid.", "empty Phone"]
    assert not any(re.search("card", url) for url in read)


def test_pickup_switch_clicks_the_marked_shipping_choice():
    clicked = []

    class Target:
        async def click(self, **_k):
            clicked.append(True)

        async def evaluate(self, _js):
            pass

    class Locator:
        first = Target()

    class Page:
        async def evaluate(self, js, mark):
            assert "pick ?-?up" in js and mark
            return "Shipping"

        def locator(self, selector):
            assert selector == "[data-ec-ship-instead]"
            return Locator()

        async def wait_for_timeout(self, _ms):
            pass

    assert asyncio.run(Squarespace()._ship_instead_of_pickup(Page())) and clicked == [True]


@pytest.mark.slow
def test_ship_instead_js_in_chromium():
    """The pickup switch's own JS on a small page: marks Shipping when Pickup is on; nothing when shipping is
    already on or only pickup exists."""
    import os

    from playwright.async_api import async_playwright

    from everything_checkout.stores.squarespace import SHIP_INSTEAD_JS, SHIP_MARK

    pages = {
        "pickup on": "<label><input type=radio name=f checked> Pickup at North St.</label>"
        "<label><input type=radio name=f> Shipping</label>",
        "shipping on": "<label><input type=radio name=f> Pickup</label><label><input type=radio name=f checked> Shipping</label>",
        "pickup only": "<label><input type=radio name=f checked> Local pickup</label>",
    }

    async def run():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                out = {}
                for name, html in pages.items():
                    await page.set_content(html)
                    out[name] = await page.evaluate(SHIP_INSTEAD_JS, SHIP_MARK)
                return out
            finally:
                await browser.close()

    assert asyncio.run(run()) == {"pickup on": "Shipping", "shipping on": "", "pickup only": ""}


def test_stuck_at_a_checkout_step_skips_the_generic_walk(tmp_path, monkeypatch):
    """relicblade.com: Squarespace stuck after the cart; the generic walk then spent 91 s for nothing."""
    from everything_checkout.config import Config
    from everything_checkout.engine import runner as runner_mod
    from everything_checkout.engine.runner import Engine
    from everything_checkout.stores.base import StuckAtCheckout
    from tests.test_ladder import CALLS, URL, Browser, _stage, fake

    CALLS.clear()
    engine = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), browser=Browser(), store_gap_s=0)
    engine._products[URL] = (9e18, Product(URL, "squarespace", "Gear Cards", "shop.example-store.com", 1500))
    monkeypatch.setattr(runner_mod, "METHODS", {
        "squarespace": fake("squarespace", fail=StuckAtCheckout("checkout step 2: Continue didn't move on")),
        "generic": fake("generic"), "legacy": fake("legacy")})  # fmt: skip
    monkeypatch.setattr(runner_mod, "FAST_PATH", {"squarespace": ["squarespace"]})
    staged = _stage(engine)
    assert staged is not None and staged.tier == "legacy"
    assert "generic" not in CALLS and CALLS.index("squarespace") < CALLS.index("legacy")


def test_address_element_is_filled_again_after_it_redraws(monkeypatch):
    """relicblade.com: one pass over Stripe's Address Element left "Please try again"; fill, let it settle,
    fill again, tick billing same as shipping, and fill once more while it still says so."""
    from everything_checkout.stores import squarespace as sq

    A, P = "Address", "Please try again"
    fills, texts = [], [A, A, P, P, P, A, A, A]  # settle, settle (redrawn), check: try again, settle, check

    async def fill(page, values):
        fills.append(dict(values))
        return 3

    class Frame:
        async def evaluate(self, _js):
            return texts.pop(0) if len(texts) > 1 else texts[0]

    async def frames(page):
        return [Frame()]

    ticked = []

    async def same(self, page):
        ticked.append(True)

    monkeypatch.setattr(sq, "fill_address_elements", fill)
    monkeypatch.setattr(sq, "stripe_address_frames", frames)
    monkeypatch.setattr(sq.Squarespace, "_same_as_shipping", same)
    order = Order(Product("https://www.relicblade.com/shop/p/gear-cards", "squarespace", "Gear Cards",
                          "relicblade.com", 1500), None, 1, BUYER)  # fmt: skip
    asyncio.run(sq.Squarespace()._address_element(object(), order))
    assert len(fills) == 3 and ticked == [
        True
    ]  # fill, fill again after it settled, once more for "try again"
    assert all("email" in f and f["email"] == "a@b.co" for f in fills)


def test_woo_reads_the_total_from_text_or_the_store_api_when_its_table_is_unreadable():
    """chocolatenecessities.com, 2026-12-11: the checkout's totals table couldn't be read (12 s at pre-stage,
    8 s at Pay: "no total could be read"). Fall back to the page's text total, then the session's Store API
    cart total."""
    from everything_checkout.stores import woocommerce as woo

    class Page:
        def __init__(self, text):
            self.text = text

        async def evaluate(self, js, *_a):
            if js is woo.TOTALS_JS:
                return {"sub": "", "tax": "", "ship": "", "total": "", "shipRow": True}
            if js is woo.BUSY_JS:
                return False
            return self.text

    handler = woo.WooCommerce()
    got = asyncio.run(handler.read_prices(Page("Your order\nJet Fighter × 1\nShipping $8.07\nTotal $15.07")))
    assert got.total_cents == 1507
    handler._root = "https://chocolatenecessities.com/wp-json/wc/store/v1"

    async def call(page, url, method="GET", body=None, nonce=""):
        assert url.endswith("/cart")
        return {"status": 200, "data": {"totals": {"total_items": "700", "total_shipping": "807", "total_tax": "0",
                                                   "total_price": "1507", "currency_code": "USD",
                                                   "currency_minor_unit": 2}}}  # fmt: skip

    handler._call = call
    got = asyncio.run(handler.read_prices(Page("Your order")))  # no text total either
    assert got.total_cents == 1507 and got.shipping_cents == 807
