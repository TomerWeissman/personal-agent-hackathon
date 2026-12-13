"""Tomer, 2026-12-11: a 403 on a plain (no-browser) request gets ONE try in the real browser before the store
backs off; a 429 backs off at once; never two browser tries per store in a back-off window; the messages say
"blocks automated checkouts" for a 403 and "asked us to slow down" only for a 429. No browser, no store."""

import asyncio

import pytest

from everything_checkout.config import Config
from everything_checkout.engine import runner as runner_mod
from everything_checkout.engine.models import Product, Variant
from everything_checkout.engine.runner import Engine, Refused
from everything_checkout.politeness import VisitBudget
from everything_checkout.stores import lookup as lk

STORE = "www.crateandbarrel.com"
URL = f"https://{STORE}/products/ceramic-mug/s12345"


def _engine(tmp_path, plain_status, browser):
    engine = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), store_gap_s=0)
    engine.budget = VisitBudget(tmp_path / "visits.json", pacing=False)
    engine.lookup_limit = 99
    calls = {"plain": 0, "browser": 0}

    def plain(url, recipe):
        calls["plain"] += 1
        raise lk.Blocked(plain_status, "/products/x", plain=True)

    async def in_browser(url):
        calls["browser"] += 1
        return browser(url)

    engine._lookup_sync = plain
    engine._browser_lookup = in_browser
    return engine, calls


def _mug(url):
    return Product(url, "generic", "Ceramic Mug", STORE, 1495, variants=[Variant("1", "D", 1495)])


def _refused(url):
    raise lk.Blocked(403, "its product page")


def test_a_403_gets_one_browser_try_and_the_store_goes_browser_first(tmp_path):
    engine, calls = _engine(tmp_path, 403, _mug)
    product = asyncio.run(engine.lookup(URL))
    assert product.name == "Ceramic Mug" and calls == {"plain": 1, "browser": 1}
    recipe = engine.recipes.get(STORE)
    assert recipe["lookup_method"] == "browser" and not engine.recipes.blocked(STORE)


def test_a_403_then_a_browser_refusal_backs_off_and_says_so_plainly(tmp_path):
    engine, calls = _engine(tmp_path, 403, _refused)
    with pytest.raises(
        Refused,
        match=r"^www\.crateandbarrel\.com blocks automated checkouts from our server; try again in 15 min$",
    ):
        asyncio.run(engine.lookup(URL))
    assert calls == {"plain": 1, "browser": 1} and engine.recipes.blocked(STORE)


def test_a_429_backs_off_at_once_with_no_browser_try(tmp_path):
    engine, calls = _engine(tmp_path, 429, _mug)
    with pytest.raises(Refused, match="asked us to slow down"):
        asyncio.run(engine.lookup(URL))
    assert calls == {"plain": 1, "browser": 0} and engine.recipes.blocked(STORE)


def test_never_a_second_browser_try_in_the_window(tmp_path):
    engine, calls = _engine(tmp_path, 403, _mug)
    import time

    engine.recipes.update(STORE, browser_try_at=int(time.time()) - 60)  # tried a minute ago
    with pytest.raises(Refused, match="blocks automated checkouts"):
        asyncio.run(engine.lookup(URL))
    assert calls == {"plain": 1, "browser": 0}


def test_a_plain_403_inside_a_rung_hands_over_to_the_browser_rung_once(tmp_path, monkeypatch):
    from tests.test_ladder import BUYER, CALLS, Browser, fake

    CALLS.clear()
    engine = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), browser=Browser(), store_gap_s=0)
    url = "https://shop.example-store.com/products/mug"
    engine._products[url] = (9e18, Product(url, "magento", "Mug", "shop.example-store.com", 1500))
    monkeypatch.setattr(runner_mod, "METHODS", {
        "magento": fake("magento", fail=lk.Blocked(403, "its REST API", plain=True)),
        "legacy": fake("legacy")})  # fmt: skip
    monkeypatch.setattr(runner_mod, "FAST_PATH", {"magento": ["magento"]})
    order = runner_mod.order_from(engine, {"url": url, "buyer": BUYER})
    staged = asyncio.run(engine._prestage(order))
    assert staged is not None and staged.tier == "legacy"
    CALLS.clear()
    engine2 = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path / "b")}), browser=Browser(), store_gap_s=0)
    engine2._products[url] = engine._products[url]
    monkeypatch.setattr(runner_mod, "METHODS", {
        "magento": fake("magento", fail=lk.Blocked(403, "its page: a block page")), "legacy": fake("legacy")})  # fmt: skip
    assert (
        asyncio.run(engine2._prestage(runner_mod.order_from(engine2, {"url": url, "buyer": BUYER}))) is None
    )
    assert "legacy" not in CALLS  # a browser's 403: no other method


def test_a_second_shopify_429_rests_every_shopify_store(tmp_path):
    """Two different Shopify stores answering 429 within 10 minutes: IP-level limiting; every Shopify store is
    left alone for 30 min, machine-wide, before any request."""
    calls = {"plain": 0}

    def engine_for(name):
        engine = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path / name)}), store_gap_s=0)
        engine.budget = VisitBudget(tmp_path / "visits.json", pacing=False)  # one machine-wide file
        engine.lookup_limit = 99

        def plain(url, recipe):
            calls["plain"] += 1
            raise lk.Blocked(429, "/products/x.js", plain=True)

        engine._lookup_sync = plain
        return engine

    for store in ("darla.example-store.com", "sightglass.example-store.com"):
        with pytest.raises(Refused, match="asked us to slow down"):
            asyncio.run(engine_for(store).lookup(f"https://{store}/products/a"))
    assert calls["plain"] == 2
    with pytest.raises(Refused, match=r"Shopify is limiting requests from our server; try again in 30 min"):
        asyncio.run(engine_for("third").lookup("https://third.example-store.com/products/b"))
    assert calls["plain"] == 2  # nothing was asked of the third store
