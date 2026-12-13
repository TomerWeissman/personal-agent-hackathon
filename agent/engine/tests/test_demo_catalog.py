"""The demo chat's catalog refresh (widget/demo_catalog.py): one request per store, at most once a day, polite
gaps, a 403/429 skips the store, only USD items within $250 and nothing on the never list. No store visited."""

from everything_checkout.widget import demo_catalog

SHOPIFY = {"products": [
    {"title": "Wool Scarf", "handle": "wool-scarf", "product_type": "Scarves", "tags": "winter, wool",
     "variants": [{"id": 1, "price": "30.00", "available": False}, {"id": 2, "price": "32.00", "available": True}]},
    {"title": "Monthly Coffee Subscription", "handle": "sub", "variants": [{"id": 3, "price": "20", "available": True}]},
    {"title": "Huge Rug", "handle": "rug", "variants": [{"id": 4, "price": "900.00", "available": True}]},
]}  # fmt: skip
WOO = [
    {"name": "Lavender Soap", "permalink": "https://soap.example.com/product/lavender/", "is_in_stock": True,
     "prices": {"price": "800", "currency_code": "USD", "currency_minor_unit": 2}, "tags": [], "categories": [{"name": "Soap"}]},
    {"name": "Euro Soap", "permalink": "https://soap.example.com/product/euro/", "is_in_stock": True,
     "prices": {"price": "800", "currency_code": "EUR", "currency_minor_unit": 2}},
]  # fmt: skip


class Budget:
    def __init__(self):
        self.recorded = []

    def lookup_allowed(self, host, limit):
        return True, 0

    def record_lookup(self, host):
        self.recorded.append(host)


def test_refresh_is_polite_and_filters(tmp_path):
    path, budget, sleeps, asked = tmp_path / "c.json", Budget(), [], []

    def fetch(url):
        asked.append(url)
        if "blocked" in url:
            raise PermissionError(429)
        return SHOPIFY if "products.json" in url else WOO

    stores = [("https://knits.example.com", "shopify"), ("https://soap.example.com", "woocommerce"),
              ("https://blocked.example.com", "shopify")]  # fmt: skip
    catalog = demo_catalog.refresh(path, stores, budget, fetch, sleeps.append, now=lambda: 1_000_000)
    titles = {p["title"]: p for p in catalog["products"]}
    assert set(titles) == {"Wool Scarf", "Lavender Soap"}
    scarf = titles["Wool Scarf"]
    assert scarf["price_cents"] == 3200 and scarf["variant"] == "2" and scarf["in_stock"]
    assert scarf["url"] == "https://knits.example.com/products/wool-scarf"
    assert titles["Lavender Soap"]["price_cents"] == 800
    assert sleeps == [60, 60] and len(asked) == 3 and budget.recorded == ["knits.example.com", "soap.example.com",
                                                                          "blocked.example.com"]  # fmt: skip
    assert catalog["stores"]["blocked.example.com"]["ok"] is False
    # Within a day: nothing is fetched again.
    again = demo_catalog.refresh(path, stores, budget, fetch, sleeps.append, now=lambda: 1_000_000 + 3600)
    assert len(asked) == 3 and len(again["products"]) == 2


def test_search_wants_the_item_itself_not_patterns_or_lookalikes():
    catalog = {"products": [
        {"title": "USA Mug Rug &#8211; PDF Crochet Pattern", "url": "u1", "price_cents": 599, "in_stock": True,
         "tags": [], "type": "", "store": "a"},
        {"title": "Podcasting is a Mug&#8217;s Game", "url": "u2", "price_cents": 1500, "in_stock": True,
         "tags": [], "type": "", "store": "b"},
        {"title": "Sightglass Diner Mug", "url": "u3", "price_cents": 2400, "in_stock": True, "tags": [],
         "type": "", "store": "c"},
        {"title": "Black Cats Fine Art Print", "url": "u4", "price_cents": 2000, "in_stock": True, "tags": [],
         "type": "", "store": "d"},
    ]}  # fmt: skip
    assert [r["url"] for r in demo_catalog.search("ceramic mug", catalog)] == ["u3", "u2"]
    assert demo_catalog.search("black scarf", catalog) == []
    assert (
        demo_catalog.result_row({**catalog["products"][1], "url": "u2"})["name"]
        == "Podcasting is a Mug’s Game"
    )


def test_daily_refresh_is_safe_to_schedule(tmp_path):
    """Drops stores no longer listed and the rows of a store that failed today, one row per title, no downloads
    or donations; a new file starts from the seed; a second run at the same time does nothing."""
    import fcntl
    import json

    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps({"stores": {"gone.example.com": {"at": 0, "ok": True}}, "products": [
        {"title": "Old Mug", "url": "https://gone.example.com/products/mug", "price_cents": 900, "in_stock": True,
         "store": "gone.example.com"},
        {"title": "Old Soap", "url": "https://soap.example.com/product/old/", "price_cents": 700, "in_stock": True,
         "store": "soap.example.com"}]}))  # fmt: skip
    shop = {"products": [
        {"title": "Wool Scarf", "handle": "a", "variants": [{"id": 1, "price": "32.00", "available": True}]},
        {"title": "Wool Scarf", "handle": "b", "variants": [{"id": 2, "price": "28.00", "available": True}]},
        {"title": "Scarf Knitting Pattern PDF", "handle": "c", "variants": [{"id": 3, "price": "5", "available": True}]},
        {"title": "Round Up for Charity", "handle": "d", "variants": [{"id": 4, "price": "1", "available": True}]},
    ]}  # fmt: skip

    def fetch(url):
        if "soap" in url:
            raise PermissionError(403)
        return shop

    stores = [("https://knits.example.com", "shopify"), ("https://soap.example.com", "woocommerce")]
    out = tmp_path / "data" / "catalog.json"
    catalog = demo_catalog.refresh(
        out, stores, Budget(), fetch, lambda s: None, now=lambda: 1_000_000, seed=seed
    )
    assert [(p["title"], p["price_cents"]) for p in catalog["products"]] == [("Wool Scarf", 2800)]
    assert set(catalog["stores"]) == {"knits.example.com", "soap.example.com"}  # gone.example.com dropped
    assert json.loads(out.read_text()) == catalog
    with open(out.with_suffix(".lock"), "a") as held:  # another run holds the lock: this one does nothing
        fcntl.flock(held, fcntl.LOCK_EX)
        asked = []
        demo_catalog.refresh(out, stores, Budget(), asked.append, lambda s: None, now=lambda: 9_000_000)
        assert asked == []


def test_rows_carry_the_stores_own_image():
    shop = {"products": [{"title": "Mug", "handle": "mug", "images": [{"src": "//cdn.shop.example/m.jpg"}],
                          "variants": [{"id": 1, "price": "16.00", "available": True}]}]}  # fmt: skip
    woo = [{"name": "Soap", "permalink": "https://soap.example.com/product/s/", "is_in_stock": True,
            "prices": {"price": "800", "currency_code": "USD", "currency_minor_unit": 2},
            "images": [{"src": "https://soap.example.com/s.jpg"}]}]  # fmt: skip
    assert (
        demo_catalog.shopify_items("https://shop.example", shop)[0]["image"]
        == "https://cdn.shop.example/m.jpg"
    )
    assert (
        demo_catalog.woo_items("https://soap.example.com", woo)[0]["image"]
        == "https://soap.example.com/s.jpg"
    )
    assert demo_catalog.image_of([{"src": "javascript:alert(1)"}]) == "" and demo_catalog.image_of(None) == ""
