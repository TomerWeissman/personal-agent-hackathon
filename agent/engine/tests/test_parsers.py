"""Shopify cost summary, Shopify/Woo/JSON-LD lookups (no network: httpx MockTransport)."""

import httpx
import pytest

from everything_checkout.engine.models import Buyer
from everything_checkout.stores import lookup as lk
from everything_checkout.stores.shopify import parse_summary, prefill_url

SUMMARY = "Order summary\nPaper Sky\n$13.00\nSubtotal\n$13.00\nShipping\n$7.99\nEstimated taxes\n$2.16\nTotal\nUSD\n$23.15\n"


def test_shopify_summary():
    prices = parse_summary(SUMMARY)
    assert (prices.subtotal_cents, prices.shipping_cents, prices.tax_cents, prices.total_cents) == (
        1300,
        799,
        216,
        2315,
    )
    assert prices.currency == "USD"


def test_shopify_summary_free_shipping_and_thousands():
    prices = parse_summary(
        "Subtotal\n$1,200.00\nShipping\nFREE\nEstimated taxes\n$99.00\nTotal\nUSD $1,299.00\n"
    )
    assert prices.shipping_cents == 0 and prices.total_cents == 129900


def test_shopify_summary_without_total():
    assert parse_summary("Subtotal\n$13.00\nShipping\nEnter shipping address\n").total_cents is None


def test_prefill_url():
    buyer = Buyer("a@b.co", "Test Buyer", "2175550123", "100 N Main St", "Springfield", "IL", "62701")
    url = prefill_url("https://store.example.com", "123", 1, buyer)
    assert url.startswith("https://store.example.com/cart/123:1?")
    assert "checkout%5Bshipping_address%5D%5Bprovince%5D=IL" in url and "address2" not in url


def _client(routes: dict) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        for key, (status, body) in routes.items():
            if key in str(request.url):
                return httpx.Response(status, **body)
        return httpx.Response(404, text="no")

    return httpx.Client(transport=httpx.MockTransport(handle))


SHOPIFY_PRODUCT = {
    "id": 9, "title": "Paper Sky CD", "handle": "paper-sky", "options": [{"name": "Format"}],
    "variants": [{"id": 1, "title": "CD", "price": "13.00", "option1": "CD", "available": True},
                 {"id": 2, "title": "Vinyl", "price": "25.00", "option1": "Vinyl", "available": False}],
}  # fmt: skip


def test_lookup_shopify_handle_js():
    cents = {**SHOPIFY_PRODUCT, "options": ["Format"],
             "variants": [{**v, "price": 1300 if v["id"] == 1 else 2500} for v in SHOPIFY_PRODUCT["variants"]]}  # fmt: skip
    client = _client({"/products/paper-sky.js": (200, {"json": cents})})
    product = lk.lookup("https://s.example.com/products/paper-sky", {}, client)
    assert product.platform == "shopify" and product.price_cents == 1300 and product.lookup == "products.js"
    assert product.options == {"Format": ["CD", "Vinyl"]}
    assert product.variant_for({"Format": "Vinyl"}) is None  # sold out


def test_shopify_js_prices_in_cents():
    """The <handle>.js shape (now read only from inside the store's page, in the browser lookup)."""
    data = {**SHOPIFY_PRODUCT, "options": ["Format"],
            "variants": [{**v, "price": 1300 if v["id"] == 1 else 2500} for v in SHOPIFY_PRODUCT["variants"]]}  # fmt: skip
    product = lk._shopify_product(
        "https://s.example.com/products/paper-sky?variant=1", data, True, "browser .js"
    )
    assert product.price_cents == 1300 and product.lookup == "browser .js"


def test_shopify_lookup_is_one_direct_request_for_the_handle():
    seen = []

    def handle(request):
        seen.append(request.url.path)
        return httpx.Response(200, json={**SHOPIFY_PRODUCT, "options": ["Format"],
                                         "variants": [{**v, "price": 1095} for v in SHOPIFY_PRODUCT["variants"]]})  # fmt: skip

    client = httpx.Client(transport=httpx.MockTransport(handle))
    product = lk.lookup("https://www.big-catalog.example-store.com/products/paper-sky", {}, client)
    assert (
        seen == ["/products/paper-sky.js"] and product.lookup == "products.js" and product.price_cents == 1095
    )
    assert product.variants[0].id == "1"  # the cart link's variant id comes from the same answer


def test_shopify_lookup_404_reads_the_page_once_and_429_stops():
    seen = []

    def not_shopify(request):
        seen.append(request.url.path)
        if request.url.path.endswith(".js"):
            return httpx.Response(404)
        return httpx.Response(200, text='<script type="application/ld+json">{"@type": "Product", "name": "Lid",'
                                        ' "offers": {"price": "5.74"}}</script>')  # fmt: skip

    product = lk.lookup(
        "https://gm.example-store.com/products/hopper-lid/",
        {},
        httpx.Client(transport=httpx.MockTransport(not_shopify)),
    )
    assert seen == ["/products/hopper-lid.js", "/products/hopper-lid/"] and product.price_cents == 574

    def slow_down(request):
        return httpx.Response(429)

    with pytest.raises(lk.Blocked):
        lk.lookup(
            "https://s.example-store.com/products/x",
            {},
            httpx.Client(transport=httpx.MockTransport(slow_down)),
        )


def test_shopify_lookup_without_a_handle_uses_the_catalog():
    seen = []

    def handle(request):
        seen.append(request.url.path)
        return httpx.Response(200, json={"products": []})

    with pytest.raises(lk.ReadInBrowser):
        lk.lookup_shopify(
            httpx.Client(transport=httpx.MockTransport(handle)), "https://s.example-store.com/collections/new"
        )
    assert seen == ["/products.json"]


def test_lookup_blocked_raises():
    client = _client({"/products": (429, {"text": "slow down"})})
    with pytest.raises(lk.Blocked):
        lk.lookup("https://s.example.com/products/paper-sky", {}, client)


def test_lookup_woo_store_api():
    item = {"id": 5, "name": "Mug &amp; Saucer", "slug": "mug",
            "prices": {"price": "1999", "currency_code": "USD", "currency_minor_unit": 2}, "attributes": []}  # fmt: skip
    client = _client({"/wp-json/wc/store/v1/products": (200, {"json": [item]})})
    product = lk.lookup("https://w.example.com/product/mug/", {}, client)
    assert (
        product.platform == "woocommerce" and product.price_cents == 1999 and product.name == "Mug & Saucer"
    )


def test_json_ld_graph():
    html = """<html><script type="application/ld+json">{"@graph": [{"@type": "WebPage"},
      {"@type": ["Product"], "name": "Lamp", "offers": [{"price": "49.50", "priceCurrency": "USD"}]}]}</script></html>"""
    client = _client({"/lamp": (200, {"text": html})})
    product = lk.lookup("https://g.example.com/lamp", {}, client)
    assert product.price_cents == 4950 and product.name == "Lamp" and product.lookup == "json-ld"


def test_shopify_total_is_final_only_with_shipping():
    import asyncio

    from everything_checkout.engine.models import Prices
    from everything_checkout.stores.shopify import NOT_YET, Shopify

    shopify = Shopify()
    early = parse_summary(
        "Subtotal\n$2.00\nTotal\nUSD\n$2.00\n"
    )  # sightglass, before the shipping rate loaded
    assert early.total_cents == 200 and not shopify.final(early)
    assert shopify.final(parse_summary(SUMMARY))
    assert NOT_YET.search("Shipping method\nEnter your shipping address to view available shipping methods.")

    class Page:
        def __init__(self, texts, ships=True):
            self.texts, self.ships = texts, ships

        async def evaluate(self, js):
            if "address1" in js:
                return self.ships
            return self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]

    late = Page(
        ["Subtotal\n$2.00\nTotal\nUSD\n$2.00\n"] * 5
        + ["Subtotal\n$2.00\nShipping\n$5.00\nTotal\nUSD\n$7.00\n"]
    )
    assert asyncio.run(shopify.wait_prices(late, cap_ms=5000)).total_cents == 700
    # The address form is there but no shipping line ever comes: the total is never taken as final early
    # (ugmonk.com: $13.23 held still for 4 s, $23.42 with shipping at pay); the grace wait runs out instead.
    import time

    from everything_checkout.stores import shopify as shopify_mod

    stuck = Page(["Subtotal\n$2.00\nTotal\nUSD\n$2.00\n"])
    shopify_mod.SHIPPING_GRACE_MS, saved = 600, shopify_mod.SHIPPING_GRACE_MS
    try:
        started = time.perf_counter()
        got = asyncio.run(shopify.wait_prices(stuck, cap_ms=3000, partial_after_ms=500))
    finally:
        shopify_mod.SHIPPING_GRACE_MS = saved
    assert got == Prices(200, None, None, 200) and time.perf_counter() - started >= 1.0
    late_rate = Page(["Subtotal\n$2.00\nTotal\nUSD\n$2.00\n"] * 9
                     + ["Subtotal\n$2.00\nShipping\n$5.00\nTotal\nUSD\n$7.00\n"])  # fmt: skip
    assert asyncio.run(shopify.wait_prices(late_rate, cap_ms=3000, partial_after_ms=500)).total_cents == 700


def test_shopify_tax_is_never_the_total():
    no_tax_amount = (
        "Subtotal\n$12.00\nShipping\n$7.50\nEstimated taxes\nTotal\nUSD\n$19.50\n"  # tentree shape
    )
    prices = parse_summary(no_tax_amount)
    assert prices.total_cents == 1950 and prices.tax_cents is None
    included = "Subtotal\n$66.18\nShipping\n$15.98\nTotal\nUSD $82.16\nIncluding $5.11 in taxes\n"
    prices = parse_summary(included)
    assert prices.total_cents == 8216 and prices.tax_cents == 511
    assert parse_summary(SUMMARY).tax_cents == 216  # the ordinary layout still reads


def test_card_method_chooser_skips_wallets():
    from everything_checkout.engine.payment_choice import CHOOSE_CARD_METHOD_JS

    assert "paypal" in CHOOSE_CARD_METHOD_JS and "shop pay" in CHOOSE_CARD_METHOD_JS
    assert "ending in" in CHOOSE_CARD_METHOD_JS  # saved cards are never chosen


def test_shopify_digital_checkout_needs_no_shipping_wait():
    import asyncio
    import time

    from everything_checkout.stores.shopify import Shopify

    class Page:
        async def evaluate(self, js):
            return (
                False if "address1" in js else "Subtotal\n$1.00\nEstimated taxes\n$0.11\nTotal\nUSD\n$1.11\n"
            )

    started = time.perf_counter()
    prices = asyncio.run(Shopify().wait_prices(Page(), cap_ms=8000))
    assert prices.total_cents == 111 and prices.shipping_cents == 0 and time.perf_counter() - started < 2


def test_prefill_sends_the_country_by_name():
    buyer = Buyer("a@b.co", "Test Buyer", "2175550123", "100 N Main St", "Springfield", "IL", "62701")
    assert "checkout%5Bshipping_address%5D%5Bcountry%5D=United+States" in prefill_url(
        "https://s.com", "1", 1, buyer
    )


def test_woo_permalink_without_product_prefix():
    item = {"id": 7, "name": "Knife", "slug": "kindlin-knife", "prices": {"price": "500", "currency_minor_unit": 2},
            "attributes": []}  # fmt: skip
    seen = []

    def handle(request):
        seen.append(request.url.params.get("slug"))
        return httpx.Response(200, json=[item])

    client = httpx.Client(transport=httpx.MockTransport(handle))
    product = lk.lookup_woo(client, "https://w.example-store.com/store/kindlin/kindlin-knife")
    assert seen == ["kindlin-knife"] and product.price_cents == 500 and product.platform == "woocommerce"


def test_shopify_page_without_variant_ids_is_read_in_the_browser():
    html = ('<html><link rel="canonical" href="https://s.example-store.com/products/paper-sky">'
            '<script src="https://cdn.shopify.com/s/x.js"></script></html>')  # fmt: skip
    seen = []

    def handle(request):
        seen.append(request.url.path)
        return httpx.Response(200, text=html)

    client = httpx.Client(transport=httpx.MockTransport(handle))
    with pytest.raises(lk.ReadInBrowser):
        lk.lookup("https://s.example-store.com/collections/new/items/paper-sky", {}, client)
    assert seen == ["/collections/new/items/paper-sky"]  # one request, no chained catalog call


def test_shopify_variants_from_json_ld_offers():
    html = """<script src="https://cdn.shopify.com/x.js"></script><script type="application/ld+json">
      {"@type": "Product", "name": "Pine Tar", "offers": [
        {"price": "7.00", "priceCurrency": "USD", "url": "https://h.example-store.com/products/pine-tar?variant=111",
         "availability": "https://schema.org/InStock"},
        {"price": "9.00", "url": "https://h.example-store.com/products/pine-tar?variant=222",
         "availability": "https://schema.org/OutOfStock"}]}</script>"""
    client = _client({"/products/pine-tar": (200, {"text": html})})
    product = lk.lookup_json_ld(client, "https://h.example-store.com/products/pine-tar", "shopify")
    assert [(v.id, v.price_cents, v.available) for v in product.variants] == [
        ("111", 700, True),
        ("222", 900, False),
    ]


def test_bigcommerce_without_json_ld_reads_bcdata():
    html = """<html><head><meta property="og:title" content="Echeveria Lola"><script src="https://cdn11.bigcommerce.com/x.js"></script>
      <script>var BCData = {"product_attributes":{"price":{"without_tax":{"formatted":"$6.99","value":6.99,"currency":"USD"}}}};</script>
      <input type="hidden" name="product_id" value="1234"></head></html>"""
    client = _client({"/echeveria-lola/": (200, {"text": html})})
    product = lk.lookup("https://bc.example-store.com/echeveria-lola/", {}, client)
    assert (product.platform, product.price_cents, product.name, product.product_id) == (
        "bigcommerce",
        699,
        "Echeveria Lola",
        "1234",
    )


def test_meta_price_fallback():
    html = '<meta property="og:title" content="Lamp"><meta property="product:price:amount" content="49.50">'
    client = _client({"/lamp": (200, {"text": html})})
    assert lk.lookup("https://g.example-store.com/lamp", {}, client).price_cents == 4950


def test_shopify_total_not_final_while_a_shown_tax_line_has_no_amount():
    from everything_checkout.stores.shopify import Shopify

    shopify = Shopify()
    shopify._tax_label = True
    assert not shopify.final(
        parse_summary("Subtotal\n$5.40\nShipping\n$5.00\nEstimated taxes\nTotal\nUSD\n$10.40\n")
    )
    assert shopify.final(parse_summary(SUMMARY))


def test_squarespace_and_wix_are_not_woo():
    page = '<script src="https://static1.squarespace.com/x.js"></script><div class="wc-block">'
    assert lk.detect_platform(page) == "squarespace"
    assert (
        lk.detect_platform('<script src="https://assets.squarespace.com/universal/x.js"></script> /wp-json/')
        == "squarespace"
    )
    assert lk.detect_platform('<link href="https://static.wixstatic.com/x.css">') == "wix"
    assert lk.detect_platform('<link rel="https://api.w.org/" href="/wp-json/">') == "woocommerce"


def test_shopify_dead_ends_and_locale():
    import asyncio

    from everything_checkout.engine.models import Buyer, Order, Product
    from everything_checkout.stores.base import CannotBuy
    from everything_checkout.stores.shopify import CHECKOUT_LOCALE, NO_SHIPPING, Shopify, said

    assert (
        said(NO_SHIPPING, "Shipping method\nThis store doesn't ship to United States.") == "doesn't ship to"
    )
    assert said(NO_SHIPPING, "Shipping not available\nYour order cannot be shipped to the selected address.")
    found = CHECKOUT_LOCALE.match("/checkouts/cn/Z2NwLXVz/fr-ca")
    assert found and found[2] == "fr" and found[3] == "-ca"

    class Page:
        async def evaluate(self, _js):
            return "Delivery\nShipping not available\nTotal\n"

    order = Order(Product("https://s.example-store.com/products/x", "shopify", "X", "s", 100), None, 1,
                  Buyer("a@b.co", "A B", "", "1 Main", "Springfield", "IL", "62701"))  # fmt: skip
    with pytest.raises(CannotBuy, match="doesn't ship to the United States"):
        asyncio.run(Shopify()._dead_ends(Page(), order))


def test_shopify_cart_details_first_hands_over():
    import asyncio

    from everything_checkout.engine.models import Buyer, Order, Product
    from everything_checkout.stores.base import CannotBuy, StopBeforePayment
    from everything_checkout.stores.shopify import Shopify

    class Page:
        async def evaluate(self, _js):
            return "You have not selected an arrival date. You must go back to the cart."

    order = Order(Product("https://s.example-store.com/products/x", "shopify", "X", "s", 100), None, 1,
                  Buyer("a@b.co", "A B", "", "1 Main", "Springfield", "IL", "62701"))  # fmt: skip
    with pytest.raises(StopBeforePayment, match="back to the cart") as caught:
        asyncio.run(Shopify()._dead_ends(Page(), order))
    assert not isinstance(caught.value, CannotBuy)  # handed over, not a dead end


def test_products_link_on_a_woo_store_is_looked_up_as_woo():
    item = {"id": 42, "name": "Hopper Lid", "slug": "hopper-lid-dc-trek", "attributes": [],
            "prices": {"price": "574", "currency_code": "USD", "currency_minor_unit": 2}}  # fmt: skip

    def handle(request):
        path = request.url.path
        if path == "/products/hopper-lid-dc-trek/":
            return httpx.Response(
                200, text='<link rel="https://api.w.org/" href="/wp-json/"><body class="woocommerce">'
            )
        if path == "/wp-json/wc/store/v1/products":
            return httpx.Response(200, json=[item])
        return httpx.Response(404, text="no")

    client = httpx.Client(transport=httpx.MockTransport(handle))
    product = lk.lookup("https://www.gm-example-store.com/products/hopper-lid-dc-trek/", {}, client)
    assert (product.platform, product.product_id, product.price_cents, product.lookup) == (
        "woocommerce",
        "42",
        574,
        "store-api",
    )


def test_shop_link_on_squarespace_is_not_forced_to_woo():
    html = (
        '<script src="https://assets.squarespace.com/universal/x.js"></script><script type="application/ld+json">'
        '{"@type": "Product", "name": "Pencil", "offers": {"price": "2.00", "priceCurrency": "USD"}}</script>'
    )

    def handle(request):
        if request.url.path == "/shop/elementary-pencil":
            return httpx.Response(200, text=html)
        return httpx.Response(404, text="no")

    client = httpx.Client(transport=httpx.MockTransport(handle))
    product = lk.lookup("https://www.sq-example-store.com/shop/elementary-pencil", {}, client)
    assert product.platform == "squarespace" and product.price_cents == 200


def test_shopify_total_waits_for_the_checkout_to_stop_recalculating():
    """puravidabracelets.com shape: no tax line while the checkout still recalculates; then tax, settled."""
    import asyncio
    import time

    from everything_checkout.stores import shopify as shopify_mod
    from everything_checkout.stores.shopify import Shopify

    early = "Subtotal\n$5.40\nShipping\n$5.00\nTotal\nUSD\n$10.40\n"
    settled = "Subtotal\n$5.40\nShipping\n$5.00\nEstimated taxes\n$1.59\nTotal\nUSD\n$11.99\n"
    handler = Shopify()

    class Page:
        calls = 0

        async def evaluate(self, js):
            if "address1" in js:
                return True
            Page.calls += 1
            if Page.calls <= 8:  # the checkout's Proposal calls keep going for the first reads
                handler._last_recalc = time.monotonic()
                return early
            return settled

    shopify_mod.RECALC_QUIET_S, saved = 0.5, shopify_mod.RECALC_QUIET_S
    try:
        prices = asyncio.run(handler.wait_prices(Page(), cap_ms=8000))
    finally:
        shopify_mod.RECALC_QUIET_S = saved
    assert prices.total_cents == 1199 and prices.tax_cents == 159


def test_shopify_product_from_the_browser_when_lookups_find_nothing():
    import asyncio

    from everything_checkout.stores.shopify import browser_product

    class Page:
        async def goto(self, *a, **k):
            return None

        async def title(self):
            return "Wild Garland Art Print"

        async def evaluate(self, js):
            if "ShopifyAnalytics" in js:
                return {"meta": {"id": 77, "variants": [{"id": 701, "price": 2800, "name": "Wild Garland - 8x10",
                                                          "public_title": "8x10"}]}, "currency": "USD"}  # fmt: skip
            return "" if "innerText" in js else False

        async def close(self):
            pass

    class Browser:
        async def new_page(self):
            return Page()

    product = asyncio.run(browser_product(Browser(), "https://l.example-store.com/products/wild-garland"))
    assert product.platform == "shopify" and product.variants[0].id == "701" and product.price_cents == 2800
    assert product.lookup == "browser meta"


def test_shopify_subtotal_with_item_count():
    prices = parse_summary(
        "Subtotal · 1 item\n$5.40\nShipping\n$5.00\nEstimated taxes\n$1.21\nTotal\nUSD\n$12.99\n"
    )
    assert (prices.subtotal_cents, prices.shipping_cents, prices.tax_cents, prices.total_cents) == (
        540,
        500,
        121,
        1299,
    )


def _summary_page(text):
    class Page:
        async def evaluate(self, js):
            return True if "address1" in js else text

    return Page()


def test_shopify_settle_is_event_driven():
    import asyncio
    import time

    from everything_checkout.stores.shopify import Shopify

    with_tax = "Subtotal\n$5.40\nShipping\n$5.00\nEstimated taxes\n$1.59\nTotal\nUSD\n$11.99\n"
    no_tax = "Subtotal\n$10.00\nShipping\n$0.00\nTotal\nUSD\n$10.00\n"

    handler = Shopify()
    handler._last_recalc = time.monotonic()  # a recalculation answer just arrived
    started = time.perf_counter()
    prices = asyncio.run(handler.wait_prices(_summary_page(with_tax), cap_ms=5000))
    assert prices.total_cents == 1199 and time.perf_counter() - started < 0.8  # tax shown: no quiet wait

    busy = Shopify()
    busy._inflight = 1  # still recalculating: not final, however complete it looks
    parsed = parse_summary(with_tax)
    assert not busy.final(parsed)

    quiet = Shopify()
    quiet._last_recalc = time.monotonic()
    started = time.perf_counter()
    prices = asyncio.run(quiet.wait_prices(_summary_page(no_tax), cap_ms=5000))
    took = time.perf_counter() - started
    assert prices.total_cents == 1000 and 0.9 <= took < 2.0  # no tax information: the short window only


def test_an_optional_phone_is_not_a_prefill_miss():
    from everything_checkout.engine.fill import missed_roles

    done = [{"role": "phone", "required": False}, {"role": "country", "required": True}]
    assert missed_roles(done) == ["country"]
    assert missed_roles([{"role": "phone", "required": True}]) == ["phone"]
    assert missed_roles([{"role": "phone", "required": False}]) == []
