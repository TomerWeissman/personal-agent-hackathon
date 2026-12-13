"""Engine lookup rules (manager, 2026-12-11): one no-browser request, browser-first after a 429/403 (never as a
retry in the same back-off), browser when the catalog lacks the item, one lookup per store per 10 min."""

import asyncio
import time

import pytest

from everything_checkout.config import Config
from everything_checkout.engine import runner as runner_mod
from everything_checkout.engine.models import Product, Variant
from everything_checkout.engine.runner import Engine, Refused
from everything_checkout.stores import lookup as lk

URL = "https://s.example-store.com/products/mug"
OTHER = "https://s.example-store.com/products/cup"


class Browser:
    running = True


def _engine(tmp_path, monkeypatch, no_browser, calls):
    def fake_lookup(url, recipe, client=None):
        calls.append("http")
        return no_browser(url)

    async def fake_browser(browser, url):
        calls.append("browser")
        return Product(
            url, "shopify", "Mug", "s", 1500, variants=[Variant("1", "D", 1500)], lookup="browser .js"
        )

    monkeypatch.setattr(lk, "lookup", fake_lookup)
    monkeypatch.setattr(runner_mod, "browser_product", fake_browser)
    return Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), browser=Browser())


def test_429_stops_and_backs_off_but_never_makes_the_store_browser_first(tmp_path, monkeypatch):
    calls: list = []

    def blocked(url):
        raise lk.Blocked(429, "/products.json")

    engine = _engine(tmp_path, monkeypatch, blocked, calls)
    with pytest.raises(Refused, match="slow down"):
        asyncio.run(engine.lookup(URL))
    assert calls == ["http"]  # no browser retry inside the back-off
    recipe = engine.recipes.get("s.example-store.com")
    # a 429 backs off but never makes the store browser-only (2026-12-13: three stores stuck for good)
    assert recipe.get("lookup_method") != "browser" and engine.recipes.blocked("s.example-store.com")
    with pytest.raises(Refused, match="asked us to slow down"):
        asyncio.run(engine.lookup(OTHER))  # still backing off: nothing sent
    assert calls == ["http"]
    engine.recipes.update("s.example-store.com", blocked_until=int(time.time()) - 1)  # back-off over
    engine.budget.clock = lambda: time.time() + 3600  # and the 10-minute lookup budget too
    with pytest.raises(Refused):
        asyncio.run(engine.lookup(OTHER))  # this fake store still answers 429
    assert calls == ["http", "http"]  # the plain request again, never browser-first because of a 429


def test_catalog_without_the_item_reads_it_in_the_browser(tmp_path, monkeypatch):
    calls: list = []

    def missing(url):
        raise lk.ReadInBrowser("not in the store's product list")

    product = asyncio.run(_engine(tmp_path, monkeypatch, missing, calls).lookup(URL))
    assert calls == ["http", "browser"] and product.variants


def test_one_lookup_per_store_per_ten_minutes_unless_cached(tmp_path, monkeypatch):
    calls: list = []

    def found(url):
        return Product(
            url, "shopify", "Mug", "s", 1500, variants=[Variant("1", "D", 1500)], lookup="products.json"
        )

    engine = _engine(tmp_path, monkeypatch, found, calls)
    asyncio.run(engine.lookup(URL))
    asyncio.run(engine.lookup(URL))  # cached: no request
    with pytest.raises(Refused, match="looked up a few minutes ago"):
        asyncio.run(engine.lookup(OTHER))
    assert calls == ["http"]


def test_a_failed_lookup_says_why_and_logs_the_cause(tmp_path, monkeypatch, caplog):
    """dayerskwahsorg2.mybigcommerce.com (rotation 2026-12-13) only said "the checkout couldn't go on": the
    reason was built from an empty text. Now the kind of failure is named and the real error is logged."""
    import httpx

    from everything_checkout.engine.runner import lookup_failure

    def broken(url):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")

    engine = _engine(tmp_path, monkeypatch, broken, [])
    with caplog.at_level("INFO"), pytest.raises(Refused, match="broken secure connection"):
        asyncio.run(engine.lookup(URL))
    assert "ConnectError" in caplog.text and "CERTIFICATE_VERIFY_FAILED" in caplog.text
    assert lookup_failure(httpx.TooManyRedirects("Exceeded maximum allowed redirects.")) == (
        "the store's page keeps redirecting (a redirect loop)"
    )
    assert lookup_failure(httpx.ReadTimeout("")) == "the store's site didn't answer in time"
    assert lookup_failure(KeyError("price")) == "the store's product page couldn't be read"


def test_instant_site_hosts_route_to_ecwid_even_when_read_in_the_browser(tmp_path, monkeypatch):
    """oliviassoaps.company.site (rotation 2026-12-13): no product data without a browser, so the browser read it
    and saw a "generic" page; the Ecwid rung was skipped. The host decides."""
    calls: list = []

    def no_data(url):
        raise lk.NotFound("the page has no product data to read the price from")

    engine = _engine(tmp_path, monkeypatch, no_data, calls)
    product = asyncio.run(engine.lookup("https://oliviassoaps.company.site/Wood-Wick-Soy-Candles-p567728154"))
    assert calls == ["http", "browser"] and product.platform == "ecwid"
