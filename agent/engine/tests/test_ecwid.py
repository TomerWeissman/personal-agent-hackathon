"""Ecwid fast path (stores/ecwid.py): the store's own storefront API adds the item and prefills the checkout,
then the generic walk; the rung is registered and Ecwid pages are recognised. A fake page answers every call:
no store is visited."""

import asyncio
import contextlib

import pytest

from everything_checkout.engine import runner
from everything_checkout.engine.models import Buyer, Order, Product, Variant
from everything_checkout.stores import ecwid as ecwid_mod
from everything_checkout.stores.base import CannotBuy
from everything_checkout.stores.ecwid import Ecwid, ecwid_address, product_id
from everything_checkout.stores.generic import PAGE_WORDS_JS, GenericStuck
from everything_checkout.stores.lookup import detect_platform

URL = "https://swordfernstudios.company.site/Tree-Frog-Sticker-Mushroom-Sticker-Vinyl-Waterproof-p644464824"
BUYER = Buyer(email="buyer@example.com", name="Test Buyer", phone="2175550123", line1="100 N Main St",
              city="Springfield", state="il", zip="62701")  # fmt: skip


def order(url=URL, options=None):
    product = Product(
        url=url, platform="ecwid", name="Tree Frog Sticker", store="swordfernstudios", price_cents=400
    )
    return Order(product=product, variant=None, quantity=1, buyer=BUYER, options=options or {})


@pytest.mark.parametrize(
    "url,pid",
    [
        (URL, 644464824),
        ("https://shop.example.com/store/Mug-p123456", 123456),
        ("https://shop.example.com/store/#!/Mug/p/77/category=0", None),
        ("https://shop.example.com/store?product=987654", 987654),
        ("https://shop.example.com/products/mug", None),
    ],
)
def test_product_id_from_the_link(url, pid):
    assert product_id(url) == pid


def test_address_for_ecwid():
    address = ecwid_address(order())
    assert address == {"name": "Test Buyer", "street": "100 N Main St", "city": "Springfield", "countryCode": "US",
                       "postalCode": "62701", "stateOrProvinceCode": "IL", "phone": "2175550123"}  # fmt: skip


def test_ecwid_pages_are_recognised_and_the_rung_is_registered():
    assert detect_platform('<script src="https://app.ecwid.com/script.js?123"></script>') == "ecwid"
    assert detect_platform('<html class="ecwid-instantsite">') == "ecwid"
    # Ecwid on a WordPress site is Ecwid, not WooCommerce.
    assert (
        detect_platform('<link href="/wp-json/"><script src="https://app.ecwid.com/script.js?1">') == "ecwid"
    )
    assert runner.METHODS["ecwid"] is Ecwid
    assert runner.methods_for("ecwid", {}) == ["ecwid", "generic", "legacy"]


def test_a_sold_out_item_says_so():
    product = Product(url="https://www.saintbernard.com/products/card", platform="shopify", name="Card",
                      store="saintbernard", price_cents=600,
                      variants=[Variant("1", "Default Title", 600, available=False)])  # fmt: skip

    class Engine:
        def product(self, url):
            return product

    with pytest.raises(runner.Refused, match="sold out"):
        runner.order_from(Engine(), {"url": product.url, "buyer": BUYER.__dict__})


class Run:
    def __init__(self):
        self.notes = []

    @contextlib.asynccontextmanager
    async def stage(self, name):
        yield

    def note(self, text):
        self.notes.append(text)


class Response:
    status = 200


class Page:
    """Answers the handler's evaluates the way an Ecwid store page would."""

    def __init__(
        self,
        api=True,
        add_ok=True,
        words="Tree Frog Sticker  $4.00  Add to Bag",
        sold="",
        moves=True,
        found=None,
    ):
        self.url = ""
        self.found = found or {"options": {}, "typed": [], "groups": 0}
        self.api, self.add_ok, self.words, self.sold, self.moves = api, add_ok, words, sold, moves
        self.calls, self.cart = [], 0

    async def goto(self, url, **kw):
        self.url = url
        return Response()

    async def evaluate(self, script, arg=None):
        self.calls.append((script, arg))
        if script == ecwid_mod.API_READY_JS:
            return self.api
        if script == ecwid_mod.OPTIONS_READ_JS:
            return self.found
        if script == ecwid_mod.FORM_DRAWN_JS:
            return True
        if script == ecwid_mod.SOLD_OUT_JS:
            return self.sold
        if script == ecwid_mod.ADD_JS:
            if self.add_ok:
                self.cart = arg["quantity"]
            return {"ok": self.add_ok, "count": self.cart}
        if script == ecwid_mod.CART_COUNT_JS:
            return self.cart
        if script == ecwid_mod.PREFILL_JS:
            return {"setAddress": "ok", "setCustomerEmail": "ok"}
        if script == ecwid_mod.GOTO_CHECKOUT_JS:
            if self.moves:
                self.url = "https://swordfernstudios.company.site/checkout/address"
            return True
        if script == PAGE_WORDS_JS:
            return {"title": "Tree Frog Sticker", "heads": "", "top": "", "length": 2000}
        if "innerText" in script and "slice(0, 4000)" in script:
            return self.words
        return None

    async def wait_for_timeout(self, ms):
        await asyncio.sleep(0)

    async def wait_for_load_state(self, *a, **kw):
        return None


@pytest.fixture(autouse=True)
def own_product(monkeypatch):
    async def same(page, order):
        return None

    monkeypatch.setattr(ecwid_mod, "ensure_own_product", same)
    monkeypatch.setattr(ecwid_mod, "API_WAIT_MS", 50)
    monkeypatch.setattr(ecwid_mod, "FORM_WAIT_MS", 50)


def run_steps(page, the_order):
    handler, run = Ecwid(), Run()
    handler.order_email = the_order.buyer.email
    handler.order_address = ecwid_address(the_order)

    async def go():
        await handler._to_cart(page, the_order, run, {})
        await handler._to_checkout(page, run, {})

    asyncio.run(go())
    return handler, run


def test_the_store_api_adds_the_item_prefills_and_opens_its_checkout():
    page = Page()
    handler, run = run_steps(page, order(options={"Size": "Small"}))
    add = next(arg for script, arg in page.calls if script == ecwid_mod.ADD_JS)
    assert add == {"id": 644464824, "quantity": 1, "options": {"Size": "Small"}}
    prefill = next(arg for script, arg in page.calls if script == ecwid_mod.PREFILL_JS)
    assert prefill["email"] == "buyer@example.com" and prefill["address"]["postalCode"] == "62701"
    assert page.url.endswith("/checkout/address") and handler.facts["add"] == "ecwid api"
    assert any("prefill" in note for note in run.notes)
    # Never a card or an order button here: nothing in the scripts sent to the page mentions either.
    sent = " ".join(script for script, _ in page.calls)
    assert "placeOrder" not in sent and "card" not in sent.lower()


def test_no_api_means_stuck_before_any_card():
    with pytest.raises(GenericStuck, match="Ecwid app"):
        run_steps(Page(api=False), order())


def test_a_sold_out_or_gone_item_stops_the_ladder():
    with pytest.raises(CannotBuy, match="sold out"):
        run_steps(Page(sold="Sold out"), order())
    with pytest.raises(CannotBuy, match="no longer sells"):
        run_steps(Page(words="Sorry, the requested product is not available"), order())


def test_a_refused_add_falls_back_to_the_page_form(monkeypatch):
    page = Page(add_ok=False)

    async def press_add(self, page_):
        page_.cart = 1
        return True

    async def clear(self, page_):
        return None

    monkeypatch.setattr(Ecwid, "_press_add", press_add)
    monkeypatch.setattr(Ecwid, "_clear_layers", clear)
    handler, run = run_steps(page, order())
    assert handler.facts["add"] == "ecwid form"
    assert any("own Add button" in note for note in run.notes)


def test_checkout_that_never_opens_is_stuck():
    with pytest.raises(GenericStuck, match="checkout didn't open"):
        run_steps(Page(moves=False), order())


def test_instant_site_hosts_are_ecwid_even_with_an_old_recipe():
    from everything_checkout.stores.lookup import guess_platform

    assert guess_platform(URL, {"platform": "generic"}) == "ecwid"
    assert guess_platform("https://mystore.ecwid.com/Mug-p1234", {}) == "ecwid"
    assert guess_platform("https://company.site.evil.com/p", {}) != "ecwid"


def test_required_options_get_the_first_available_choice():
    """creatingwithd.company.site (rotation 2026-12-13): "Please specify your options". The first available
    value of each option group goes to the store's own addProduct; the order's own choices win."""
    page = Page(found={"options": {"Size": "3 inch", "Finish": "Glossy"}, "typed": [], "groups": 2})
    _, run = run_steps(page, order(options={"Finish": "Matte"}))
    add = next(arg for script, arg in page.calls if script == ecwid_mod.ADD_JS)
    assert add["options"] == {"Size": "3 inch", "Finish": "Matte"}
    assert any("first available choice in 2 group(s)" in note for note in run.notes)


def test_options_that_need_typing_stop_with_a_plain_reason():
    page = Page(found={"options": {}, "typed": ["Name to print"], "groups": 1})
    with pytest.raises(CannotBuy, match=r"needs something typed in \(Name to print\)"):
        run_steps(page, order())


def test_the_form_fallback_also_selects_ecwids_own_option_blocks(monkeypatch):
    page = Page(add_ok=False, found={"options": {"Size": "Large"}, "typed": [], "groups": 1})

    async def press_add(self, page_):
        page_.cart = 1
        return True

    async def clear(self, page_):
        return None

    monkeypatch.setattr(Ecwid, "_press_add", press_add)
    monkeypatch.setattr(Ecwid, "_clear_layers", clear)
    run_steps(page, order())
    assert (ecwid_mod.OPTIONS_READ_JS, True) in page.calls  # clicked in the page's own form


def test_a_cart_that_still_wants_an_option_gets_it_chosen_once(monkeypatch):
    """creatingwithd.company.site (2026-12-13): the cart said "Some required product options are not filled:
    Vinyl Waterproof Stickers: Design." The rung goes back, chooses it on the product page and adds again."""
    page = Page(found={"options": {"Design": "Frog"}, "typed": [], "groups": 1})
    page.words = (
        "Shopping cart\nSome required product options are not filled: Vinyl Waterproof Stickers: Design."
    )
    handler, run = Ecwid(), Run()
    handler.order_email, handler.order_address = "buyer@example.com", ecwid_address(order())
    handler.product_url, handler.quantity = URL, 1
    gotos = []

    async def goto(self, page_, url, what):
        gotos.append(url)
        page_.words = "Tree Frog Sticker  $4.00  Add to Bag"  # the second visit to the cart is fine

    monkeypatch.setattr(Ecwid, "_goto", goto)
    asyncio.run(handler._to_checkout(page, run, {}))
    assert gotos == [URL] and any('wants "Design"' in note for note in run.notes)
    adds = [arg for script, arg in page.calls if script == ecwid_mod.ADD_JS]
    assert adds and adds[-1]["options"] == {"Design": "Frog"}


def test_a_switched_off_instant_site_is_a_store_side_stop():
    """oliviassoaps / mlbfarmstore.company.site (2026-12-13): "The website is not available", no Ecwid app."""
    with pytest.raises(CannotBuy, match="website is not available"):
        run_steps(Page(api=False, words="Not available | The website is not available"), order())
