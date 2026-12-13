"""Engine.lookup(browser=False), the demo chat's product gate: store APIs and the page only; whatever would
need the browser is refused, and the browser is never started. No browser, no store."""

import asyncio

import pytest

from everything_checkout.config import Config
from everything_checkout.engine.models import Product, Variant
from everything_checkout.engine.runner import Engine, Refused
from everything_checkout.politeness import VisitBudget
from everything_checkout.stores import lookup as lk

STORE = "shop.example.com"
URL = f"https://{STORE}/products/mug"


def _engine(tmp_path, plain):
    engine = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), store_gap_s=0)
    engine.budget = VisitBudget(tmp_path / "visits.json", pacing=False)
    engine.lookup_limit = 99
    calls = {"browser": 0}

    async def in_browser(url):
        calls["browser"] += 1
        return Product(url, "shopify", "Mug", STORE, 1500)

    engine._lookup_sync = plain
    engine._browser_lookup = in_browser
    return engine, calls


@pytest.mark.parametrize(
    "error,match",
    [
        (lk.ReadInBrowser("no variant ids"), "without a browser"),
        (lk.NotFound("no product data"), "no price without a browser"),
        (lk.Blocked(403, "/products/mug", plain=True), "refused the lookup"),
    ],
)
def test_no_browser_refuses_instead_of_opening_one(tmp_path, error, match):
    def plain(url, recipe):
        raise error

    engine, calls = _engine(tmp_path, plain)
    with pytest.raises(Refused, match=match):
        asyncio.run(engine.lookup(URL, browser=False))
    assert calls["browser"] == 0


def test_no_browser_lookup_fills_the_cache_for_the_widget(tmp_path):
    seen = []

    def plain(url, recipe):
        seen.append(url)
        return Product(url, "shopify", "Mug", STORE, 1500, variants=[Variant("1", "D", 1500)])

    engine, calls = _engine(tmp_path, plain)
    first = asyncio.run(engine.lookup(URL, browser=False))
    again = asyncio.run(engine.lookup(URL))  # the widget's own lookup afterwards
    assert first.price_cents == again.price_cents == 1500 and seen == [URL] and calls["browser"] == 0
