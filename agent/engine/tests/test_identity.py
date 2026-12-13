"""The wrong-item guard (Builder B, 2026-12-11: the old engine carted a home-page product for lindsayletters):
the link stays on its own product on every rung, the checkout's line items match the looked-up product, option
and quantity before any card is typed, and the line items are recorded. No browser, no store."""

import asyncio
import re

import httpx
import pytest

from everything_checkout.engine import identity
from everything_checkout.engine import runner as runner_mod
from everything_checkout.engine.identity import check_line_items, ensure_own_product, leads_elsewhere
from everything_checkout.engine.models import Buyer, Order, Prices, Product, Variant
from everything_checkout.stores import lookup as lk
from everything_checkout.stores.base import CannotBuy, Staged
from tests.test_ladder import BUYER, CALLS, URL, _stage, engine, fake  # noqa: F401  (fixture)

MUG = Product(URL, "shopify", "Speckled Stoneware Mug", "shop.example-store.com", 1500, product_id="42",
              options={"Color": ["Sand", "Slate"]},
              variants=[Variant("1", "Sand", 1500, True, {"Color": "Sand"}),
                        Variant("2", "Slate", 1500, True, {"Color": "Slate"})])  # fmt: skip
SHOPIFY_SUMMARY = (
    "Quantity\n{qty}\n{name}\n{color}\n$15.00\nSubtotal\n$15.00\nShipping\n$5.00\nTotal\nUSD $21.00"
)


def _order(qty=1, color="Slate"):
    buyer = Buyer("a@b.co", "Test Buyer", "2175550123", "100 N Main St", "Springfield", "IL", "62701")
    variant = MUG.variant_for({"Color": color})
    return Order(MUG, variant, qty, buyer, options={"Color": color})


@pytest.mark.parametrize(
    ("landed", "ok"),
    [
        ("https://shop.example-store.com/products/mug", True),
        ("https://shop.example-store.com/products/mug?variant=2", True),
        ("https://shop.example-store.com/en-us/products/mug/", True),
        ("https://shop.example-store.com/collections/mugs/products/mug", True),
        ("https://www.shop.example-store.co/products/mug", True),  # the store's own domain move, same item
        ("https://shop.example-store.com/", False),  # the home page (lindsayletters)
        ("https://shop.example-store.com/collections/mugs", False),
        ("https://shop.example-store.com/products/teapot", False),  # another product
    ],
)
def test_the_link_must_stay_on_its_own_product(landed, ok):
    assert (leads_elsewhere(URL, landed) == "") is ok


def test_a_different_address_for_the_same_product_id_is_the_stores_own_canonical():
    class Page:
        def __init__(self, url, product_id):
            self.url, self.product_id = url, product_id

        async def evaluate(self, _js):
            return self.product_id

    order = _order()
    asyncio.run(ensure_own_product(Page("https://shop.example-store.com/products/mug-renamed", "42"), order))
    with pytest.raises(CannotBuy, match="leads to another page"):
        asyncio.run(ensure_own_product(Page("https://shop.example-store.com/products/teapot", "77"), order))
    with pytest.raises(CannotBuy, match="leads to another page"):
        asyncio.run(ensure_own_product(Page("https://shop.example-store.com/", ""), order))


def test_a_lookup_redirected_to_another_products_data_is_never_used():
    def handle(request):
        if request.url.path == "/products/mug.js":
            return httpx.Response(301, headers={"Location": "/products/teapot.js"})
        return httpx.Response(200, json={"id": 77, "title": "Teapot", "handle": "teapot", "options": [],
                                         "variants": [{"id": 9, "price": 3000, "available": True}]})  # fmt: skip

    client = httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True)
    with pytest.raises(lk.LeadsElsewhere, match="leads to another page"):
        lk.lookup_shopify(client, URL)


def test_line_items_match_the_product_option_and_quantity():
    order = _order(qty=2)
    summary = SHOPIFY_SUMMARY.format(qty=2, name="Speckled Stoneware Mug", color="Slate")
    items, problem = check_line_items(order, summary, summary)
    assert problem == "" and "Speckled Stoneware Mug" in items
    other = SHOPIFY_SUMMARY.format(qty=1, name="Wild Garland Art Print", color="18 x 24")
    items, problem = check_line_items(_order(), other, other)
    assert "different item (Wild Garland Art Print)" in problem and items
    sand = SHOPIFY_SUMMARY.format(qty=1, name="Speckled Stoneware Mug", color="Sand")
    assert "chosen Color (Slate)" in check_line_items(_order(), sand, sand)[1]
    three = SHOPIFY_SUMMARY.format(qty=3, name="Speckled Stoneware Mug", color="Slate")
    assert "quantity 3, not 1" in check_line_items(_order(), three, three)[1]
    woo = "Product\nSpeckled Stoneware Mug - Slate × 1\n$15.00\nSubtotal\n$15.00\nTotal\n$21.00"
    assert check_line_items(_order(), woo, woo)[1] == ""


class TextPage:
    def __init__(self, summary):
        self.summary = summary

    async def evaluate(self, js, *_a):
        if js is identity.SUMMARY_JS:
            return {"summary": self.summary, "page": self.summary}
        return None

    async def close(self):
        pass


def fake_with(name, summary):
    class Fake(fake(name)):
        async def open_checkout(self, browser, order, run, recipe):
            CALLS.append(name)
            return Staged(order=order, page=TextPage(summary), handler=self, tier=name,
                          prices=Prices(1500, 500, 100, 2100))  # fmt: skip

    return Fake


def test_any_rung_that_carts_another_item_stops_before_the_price_and_the_ladder(engine, monkeypatch):  # noqa: F811
    wrong = "Wild Garland Art Print\n$108.39\nSubtotal\n$108.39\nTotal\n$108.39"
    monkeypatch.setattr(runner_mod, "METHODS", {"shopify": fake("shopify", fail=RuntimeError("stuck")),
                                                "legacy": fake_with("legacy", wrong)})  # fmt: skip
    events = []
    assert _stage(engine, events) is None
    errors = [e for e in events if e["type"] == "error"]
    assert errors and "different item (Wild Garland Art Print)" in errors[-1]["message"]
    assert not any(e["type"] == "prices" for e in events)  # the wrong item's price was never shown


def test_line_items_are_recorded_and_checked_again_before_the_card(engine, monkeypatch):  # noqa: F811
    right = "Quantity\n1\nMug\n$15.00\nSubtotal\n$15.00\nShipping\n$5.00\nTotal\n$21.00"
    monkeypatch.setattr(
        runner_mod, "METHODS", {"shopify": fake_with("shopify", right), "legacy": fake("legacy")}
    )
    events = []
    staged = _stage(engine, events)
    assert staged.line_items == ["Mug"]
    assert next(e for e in events if e["type"] == "prices")["line_items"] == ["Mug"]
    staged.page.summary = "Quantity\n1\nTeapot\n$30.00\nSubtotal\n$30.00\nTotal\n$36.00"  # the cart changed

    class Source:
        typed = False

        async def get_card(self, *_a):
            Source.typed = True

        def valid(self):
            return True

        def is_test_card(self):
            return True

        def wipe(self):
            pass

    outcome = asyncio.run(engine.pay(staged.order, Source(), dry_run=True, shown_total_cents=2100))
    assert outcome.status == "stopped" and "different item (Teapot)" in outcome.message
    assert outcome.line_items == ["Teapot"] and Source.typed is False  # never got the card


BARONFIG = Product("https://baronfig.com/products/confidant-hardcover-notebook", "shopify",
                   "Confidant Hardcover Notebook", "baronfig.com", 2800,
                   options={"Size": ["Flagship"], "Paper": ["Dot Grid"], "Color": ["Forest Green"]},
                   variants=[Variant("5", "Flagship / Dot Grid / Forest Green", 2800, True,
                                     {"Size": "Flagship", "Paper": "Dot Grid", "Color": "Forest Green"})])  # fmt: skip
HIDDEN = 'class="visually-hidden" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)"'
BARONFIG_SUMMARY = f"""<!doctype html><body><main>Contact ...</main><aside>
<section><table><caption {HIDDEN}>Shopping cart</caption>
<thead><tr><th {HIDDEN}>Product image</th><th {HIDDEN}>Description</th><th {HIDDEN}>Quantity</th><th {HIDDEN}>Price</th></tr></thead>
<tbody><tr><td><img alt=""><span>1</span></td><td><p>Confidant Hardcover Notebook</p><p>Flagship / Dot Grid / Forest Green</p></td>
<td><span {HIDDEN}>1</span></td><td>$28.00</td></tr></tbody></table></section>
<section><table><thead><tr><th {HIDDEN}>Item</th><th {HIDDEN}>Value</th></tr></thead>
<tbody><tr><td>Subtotal</td><td>$28.00</td></tr><tr><td>Shipping</td><td>$7.95</td></tr>
<tr><td>Total</td><td>USD $39.64</td></tr></tbody></table></section></aside></body>"""  # fmt: skip


def _baronfig_order(product=BARONFIG):
    buyer = Buyer("a@b.co", "Test Buyer", "2175550123", "100 N Main St", "Springfield", "IL", "62701")
    variant = product.variants[0] if product.variants else None
    return Order(product, variant, 1, buyer, options=dict(variant.options) if variant else {})


def test_hidden_item_value_headers_alone_are_never_a_mismatch():
    """baronfig.com, 2026-12-11: the cost table's hidden "Item"/"Value" headers were read as the line items."""
    items, problem = check_line_items(_baronfig_order(), "Item\nValue\nSubtotal\n$28.00\nTotal\n$39.64", "",
                                      ["Item / Value"])  # fmt: skip
    assert problem == "" and items == []


@pytest.mark.slow
def test_shopify_summary_with_hidden_headers_reads_the_real_line_item():
    import os

    from playwright.async_api import async_playwright

    async def read():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.set_content(BARONFIG_SUMMARY)
                right = await identity.read_line_items(page, _baronfig_order())
                other = Product(BARONFIG.url, "shopify", "Wild Garland Art Print", "baronfig.com", 2800)
                wrong = await identity.read_line_items(page, _baronfig_order(other))
                return right, wrong
            finally:
                await browser.close()

    (items, problem), (_, wrong) = asyncio.run(read())
    assert problem == "", (items, problem)
    assert any("Confidant Hardcover Notebook" in item for item in items)
    assert not any(item.strip(" /") in ("Item", "Value", "Item / Value") for item in items)
    assert "different item" in wrong  # a real other item still stops


# Shopify's one-page checkout as puravidabracelets.com and deathwishcoffee.com showed it on 2026-12-11
# (reconstructed: the order summary's line-item list with picture and quantity badge, then a "Cost summary"
# section whose rows are Subtotal, Shipping, Estimated taxes and Total). No buyer data.
PURAVIDA = Product("https://www.puravidabracelets.com/products/neon-moon-bracelet", "shopify",
                   "Neon Moon Bracelet", "puravidabracelets.com", 600)  # fmt: skip
ONE_PAGE = f"""<!doctype html><body><main><h2>Contact</h2><input type="email" autocomplete="shipping email" aria-label="Email"><h2>Delivery</h2></main>
<aside><h2 {HIDDEN}>Order summary</h2>
<section><h3 {HIDDEN}>Shopping cart</h3>
<div role="table" aria-label="Shopping cart"><div role="row"><div role="columnheader" {HIDDEN}>Product image</div>
<div role="columnheader" {HIDDEN}>Description</div><div role="columnheader" {HIDDEN}>Quantity</div>
<div role="columnheader" {HIDDEN}>Price</div></div>
<div role="row"><div role="cell"><div><img alt="Neon Moon Bracelet" src="data:,"><span>1</span></div></div>
<div role="cell"><p>Neon Moon Bracelet</p><p>Black</p></div><div role="cell"><span {HIDDEN}>1</span></div>
<div role="cell"><span>$6.00</span></div></div></div></section>
<section><h3>Cost summary</h3>
<div role="table" aria-label="Cost summary"><div role="row"><div role="columnheader" {HIDDEN}>Item</div>
<div role="columnheader" {HIDDEN}>Value</div></div>
<div role="row"><div role="rowheader">Subtotal</div><div role="cell">$6.00</div></div>
<div role="row"><div role="rowheader">Shipping</div><div role="cell">$4.95</div></div>
<div role="row"><div role="rowheader">Estimated taxes</div><div role="cell">$0.84</div></div>
<div role="row"><div role="rowheader"><strong>Total</strong></div><div role="cell"><strong>USD $11.79</strong></div></div>
</div></section></aside></body>"""  # fmt: skip
# The same with the cost summary first in the DOM and no line items readable: never judged as another item.
TOTALS_ONLY = (
    ONE_PAGE[: ONE_PAGE.index("<section><h3 ")] + ONE_PAGE[ONE_PAGE.index("<section><h3>Cost summary") :]
)


def test_totals_and_headings_alone_are_never_a_mismatch(caplog):
    order = _baronfig_order(PURAVIDA)
    summary = (
        "Cost summary\nItem\nValue\nSubtotal\n$6.00\nShipping\n$4.95\nEstimated taxes\n$0.84\nTotal\n$11.79"
    )
    with caplog.at_level("WARNING"):
        items, problem = check_line_items(order, summary, "", ["Estimated taxes / $0.84", "Cost summary"])
    assert problem == "" and items == []
    assert "not judged" in caplog.text


@pytest.mark.slow
@pytest.mark.parametrize(
    ("html", "product", "expect"),
    [
        (ONE_PAGE, PURAVIDA, "Neon Moon Bracelet / Black"),
        (TOTALS_ONLY, PURAVIDA, None),  # nothing item-like: not judged, no stop
        (BARONFIG_SUMMARY, BARONFIG, "Confidant Hardcover Notebook / Flagship / Dot Grid / Forest Green"),
    ],
)
def test_real_shopify_summaries_read_only_the_line_items(html, product, expect):
    import os

    from playwright.async_api import async_playwright

    async def read():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.set_content(html)
                right = await identity.read_line_items(page, _baronfig_order(product))
                other = Product(product.url, "shopify", "Bold Soul Scoop", product.store, 600)
                wrong = await identity.read_line_items(page, _baronfig_order(other))
                return right, wrong
            finally:
                await browser.close()

    (items, problem), (_, wrong) = asyncio.run(read())
    assert problem == "", (items, problem)
    assert not any(re.search(r"(?i)cost summary|estimated taxes|subtotal|^item|^value", i) for i in items), (
        items
    )
    if expect:
        assert items and items[0].startswith(expect), items
        assert "different item" in wrong  # a real other item still stops
    else:
        assert items == [] and wrong == ""  # unreadable: not judged


def test_default_title_and_single_value_options_are_not_checked():
    shave = Product("https://www.theartofshaving.com/products/shaving-cream", "shopify", "Shaving Cream",
                    "theartofshaving.com", 2500, variants=[Variant("9", "Default Title", 2500, True,
                                                                   {"Title": "Default Title"})])  # fmt: skip
    buyer = Buyer("a@b.co", "Test Buyer", "2175550123", "100 N Main St", "Springfield", "IL", "62701")
    order = Order(
        shave, shave.variants[0], 1, buyer, options={"Title": "Default Title", "Scent": "Sandalwood"}
    )
    summary = "Shaving Cream\n$25.00\nSubtotal\n$25.00\nTotal\n$30.00"
    assert check_line_items(order, summary, summary)[1] == ""
    # a real choice the summary doesn't show still stops
    assert "chosen Color (Slate)" in check_line_items(_order(), SHOPIFY_SUMMARY.format(
        qty=1, name="Speckled Stoneware Mug", color="Sand"), "")[1]  # fmt: skip


def test_a_shortened_checkout_name_is_the_same_product():
    """myhappyrose.com (Squarespace), 2026-12-11: the checkout showed "Clearify Inhaler" for the link's long name."""
    long_name = "Clearify Inhaler — handmade aromatherapy inhaler for clear breathing"
    rose = Product("https://www.myhappyrose.com/shop/p/clearify-inhaler", "squarespace", long_name,
                   "myhappyrose.com", 1200)  # fmt: skip
    summary = "Clearify Inhaler\nQty 1\n$12.00\nSubtotal\n$12.00\nTotal\n$17.95"
    assert check_line_items(_baronfig_order(rose), summary, summary, ["Clearify Inhaler / Qty 1"])[1] == ""
    cut = "Clearify Inhaler — handmade aroma…\n$12.00\nSubtotal\n$12.00\nTotal\n$17.95"  # cut mid-word by the store
    assert check_line_items(_baronfig_order(rose), cut, cut)[1] == ""
    other = "Calm Inhaler\n$12.00\nSubtotal\n$12.00\nTotal\n$17.95"  # a different product still stops
    assert "different item (Calm Inhaler)" in check_line_items(_baronfig_order(rose), other, other)[1]
    one_word = "Clearify\n$12.00\nSubtotal\n$12.00\nTotal\n$17.95"  # one short word is not enough
    assert check_line_items(_baronfig_order(rose), one_word, one_word)[1] != ""


def test_the_links_own_words_name_the_product_when_the_page_title_doesnt():
    """shopgocozy.com (Squarespace), 2026-12-11: the page's product data carried an SEO title; the checkout
    showed the item the link names. Not a wrong item."""
    cozy = Product("https://www.shopgocozy.com/wallpaperandart/p/sweet-cherry-pie-desktop-wallpaper", "squarespace",
                   "Pink + Red Cherry Pattern Computer Wallpaper Background — Go Cozy", "shopgocozy.com", 300)  # fmt: skip
    summary = "Sweet Cherry Pie! Desktop Wallpaper\n$3.00\nSubtotal\n$3.00\nTotal\n$3.00"
    assert (
        check_line_items(_baronfig_order(cozy), summary, summary, ["Sweet Cherry Pie! Desktop Wallpaper"])[1]
        == ""
    )
    other = "Lemon Drop Desktop Wallpaper\n$3.00\nSubtotal\n$3.00\nTotal\n$3.00"
    assert "different item" in check_line_items(_baronfig_order(cozy), other, other)[1]


def test_an_extra_item_in_the_cart_is_never_paid_for():
    rows = ["Neon Moon Bracelet / Black", "Sun Charm Anklet / Gold"]
    summary = (
        "Neon Moon Bracelet\nBlack\n$6.00\nSun Charm Anklet\nGold\n$9.00\nSubtotal\n$15.00\nTotal\n$20.79"
    )
    items, problem = check_line_items(_baronfig_order(PURAVIDA), summary, summary, rows)
    assert problem == "the cart also has another item (Sun Charm Anklet / Gold), so nothing was paid"
    # one row with its variant line is one item, not two
    assert (
        check_line_items(_baronfig_order(PURAVIDA), summary, summary, ["Neon Moon Bracelet / Black"])[1] == ""
    )


@pytest.mark.parametrize(
    ("asked", "landed", "ok"),
    [
        # Lemon Squeezy's own checkout on the same seller host (three sellers, 2026-12-11)
        (
            "https://capturedforyou.lemonsqueezy.com/checkout/buy/93b1d70b-2529-4ed7-bafe-722752a680ae",
            "https://capturedforyou.lemonsqueezy.com/checkout/cart/29751fbc-923f-4551-b231-98f117c35e83",
            True,
        ),
        (
            "https://capturedforyou.lemonsqueezy.com/checkout/buy/93b1d70b",
            "https://other.lemonsqueezy.com/checkout/cart/29751fbc",
            False,
        ),  # another seller
        # Ecwid: the same product under another form of its link (cabinfeveralaska.com, 2026-12-11)
        (
            "https://www.cabinfeveralaska.com/store/Alaska-Fireweed-Wildflower-Seed-Packet-p868772853",
            "https://www.cabinfeveralaska.com/store/alaska-fireweed-wildflower-seed-packet",
            True,
        ),
        (
            "https://shop.example-store.com/store#!/Fireweed-Seed-Packet/p/868772853",
            "https://shop.example-store.com/store/Fireweed-Seed-Packet-p868772853",
            True,
        ),
        (
            "https://www.cabinfeveralaska.com/store/Alaska-Fireweed-Wildflower-Seed-Packet-p868772853",
            "https://www.cabinfeveralaska.com/store/Birch-Syrup-p111222333",
            False,
        ),  # another product
        (
            "https://www.cabinfeveralaska.com/store/Alaska-Fireweed-Wildflower-Seed-Packet-p868772853",
            "https://www.cabinfeveralaska.com/store/birch-syrup",
            False,
        ),
    ],  # fmt: skip
)
def test_hosted_and_ecwid_link_forms(asked, landed, ok):
    assert (leads_elsewhere(asked, landed) == "") is ok


def test_a_redirect_message_never_shows_a_cart_token():
    said = leads_elsewhere("https://s.example-store.com/products/mug",
                           "https://s.example-store.com/cart/c1/29751fbc-923f-4551-b231-98f117c35e83")  # fmt: skip
    assert "29751fbc" not in said and "s.example-store.com" in said


def test_gumroads_tip_row_is_not_an_item():
    """aig.gumroad.com, 2026-12-11: "different item (Add a tip?; No Tip)"."""
    styles = Product("https://aig.gumroad.com/l/styles", "hosted",
                     "The Midjourney Styles Collection - Midjourney SREF codes", "aig.gumroad.com", 900)  # fmt: skip
    summary = "Add a tip?\nNo Tip\n$0\nSubtotal\n$9\nTotal\n$9"
    items, problem = check_line_items(_baronfig_order(styles), summary, summary, ["Add a tip?", "No Tip"])
    assert problem == "" and items == []
    real = "The Midjourney Styles Collection\n$9\nAdd a tip?\nNo Tip\nSubtotal\n$9\nTotal\n$9"
    assert (
        check_line_items(_baronfig_order(styles), real, real, ["The Midjourney Styles Collection", "No Tip"])[
            1
        ]
        == ""
    )


def test_form_labels_and_hints_are_never_items():
    """Lemon Squeezy (3 sellers), 2026-12-11: "different item ((optional)) than the link's "VOX LYNK""."""
    vox = Product("https://capturedforyou.lemonsqueezy.com/checkout/buy/93b1d70b", "hosted", "VOX LYNK",
                  "capturedforyou.lemonsqueezy.com", 1500, price_known=False)  # fmt: skip
    summary = "(optional)\nDiscount code (optional)\nTax ID (optional)\nSubtotal\n$15.00\nTotal\n$15.00"
    items, problem = check_line_items(
        _baronfig_order(vox), summary, summary, ["(optional)", "Discount code (optional)"]
    )
    assert problem == "" and items == []
    real = "VOX LYNK\n$15.00\nDiscount code (optional)\nSubtotal\n$15.00\nTotal\n$15.00"
    assert check_line_items(_baronfig_order(vox), real, real, ["VOX LYNK", "(optional)"])[1] == ""
    other = "Subway Wallpapers\n$15.00\n(optional)\nSubtotal\n$15.00\nTotal\n$15.00"  # still a real different item
    assert "different item (Subway Wallpapers)" in check_line_items(_baronfig_order(vox), other, other)[1]
    assert check_line_items(_baronfig_order(vox), "x\n—\nSubtotal\n$1\nTotal\n$1", "", ["x", "—"])[1] == ""
