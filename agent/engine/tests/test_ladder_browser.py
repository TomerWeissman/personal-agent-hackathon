"""The ladder end to end in real Chromium on a local shop (no store visited). Slow.

A "Shopify" product whose fast path is forced stuck hands over to the old engine's walk (legacy/), which
reaches the pay step; then our runner types the 4242 test card and stops right before Place order. The shop
must never receive an order, and the recipe must remember the method that worked.
"""

import asyncio
import os

import pytest

from everything_checkout.config import Config
from everything_checkout.engine.models import Product, Variant
from everything_checkout.engine.runner import Engine, order_from
from everything_checkout.payment import TypedCardSource
from tests import local_shop

pytestmark = pytest.mark.slow
BUYER = {"email": "t@example.com", "name": "Test Buyer", "phone": "2175550123", "line1": "100 N Main St",
         "city": "Springfield", "state": "IL", "zip": "62701"}  # fmt: skip


async def _run(tmp_path, url, platform="shopify", name="Blue Mug"):
    engine = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), store_gap_s=0)
    variants = [Variant("1", "Default", 1200)] if platform == "shopify" else []
    engine._products[url] = (9e18, Product(url, platform, name, "127.0.0.1", 1200, variants=variants))
    events: list = []
    engine.emit = events.append
    try:
        order = order_from(engine, {"url": url, "buyer": BUYER})
        staged = await engine._prestage(order)
        placed = await staged.page.evaluate("() => document.body.dataset.placed || ''") if staged else "?"
        outcome = await engine.pay(order, TypedCardSource(" ".join(["4242"] * 4), "12/30", "123"), dry_run=True,
                                   shown_total_cents=staged.prices.total_cents if staged else None)  # fmt: skip
        return staged, outcome, events, placed, engine.recipes.get("127.0.0.1")
    finally:
        await engine.close()


def test_forced_fallback_dry_run(tmp_path, monkeypatch):
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    monkeypatch.setenv("EC_FORCE_STUCK", "shopify,generic")  # straight to the old engine's walk
    server = local_shop.serve()
    local_shop.HITS.clear()
    url = f"http://127.0.0.1:{server.server_address[1]}/products/blue-mug"
    try:
        staged, outcome, events, placed, recipe = asyncio.run(_run(tmp_path, url))
    finally:
        server.shutdown()
    notes = [e["text"] for e in events if e["type"] == "note"]
    assert any("got stuck" in n and "handing over to legacy" in n for n in notes), notes
    assert staged is not None and staged.tier == "legacy" and staged.prices.total_cents == 1802
    assert outcome.status == "dry_run_ok" and outcome.total_cents == 1802 and not outcome.pressed, outcome
    assert placed == "" and ("POST", "/checkout") not in local_shop.HITS  # the order was never sent
    assert recipe["method"] == "legacy"
    assert recipe["fallbacks"] == {"shopify: forced stuck for a test (EC_FORCE_STUCK=shopify)": 1,
                                   "generic: forced stuck for a test (EC_FORCE_STUCK=generic)": 1}  # fmt: skip


def test_natural_fallback_to_the_old_card_finder(tmp_path, monkeypatch):
    """Nothing forced: a generic store whose card boxes only the old engine's finder recognises."""
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    monkeypatch.delenv("EC_FORCE_STUCK", raising=False)
    server = local_shop.serve()
    local_shop.HITS.clear()
    url = f"http://127.0.0.1:{server.server_address[1]}/products/blue-cap"
    try:
        staged, outcome, events, placed, recipe = asyncio.run(
            _run(tmp_path, url, platform="generic", name="Blue Cap")
        )
    finally:
        server.shutdown()
    assert staged is not None and staged.tier == "legacy", [
        e for e in events if e["type"] in ("note", "error")
    ]
    assert outcome.status == "dry_run_ok" and outcome.total_cents == 1802 and not outcome.pressed, outcome
    assert placed == "" and recipe["method"] == "legacy"


def test_woocommerce_tier1_dry_run(tmp_path, monkeypatch):
    """The Store API builds the cart and gives the full price early; the store's own checkout takes the card
    (PayPal default switched to the card method); the dry run stops; no order is ever sent anywhere."""
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    monkeypatch.delenv("EC_FORCE_STUCK", raising=False)
    server = local_shop.serve()
    local_shop.HITS.clear()
    local_shop.WOO_CART.clear()
    url = f"http://127.0.0.1:{server.server_address[1]}/product/blue-mug/"

    async def run():
        engine = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), store_gap_s=0)
        engine._products[url] = (
            9e18,
            Product(url, "woocommerce", "Blue Mug", "127.0.0.1", 1200, product_id="5"),
        )
        events: list = []
        engine.emit = events.append
        try:
            order = order_from(engine, {"url": url, "buyer": BUYER})
            staged = await engine._prestage(order)
            assert staged is not None, [e for e in events if e["type"] in ("note", "error")]
            terms_before = await staged.page.evaluate("() => document.getElementById('terms').checked")
            card = TypedCardSource(" ".join(["4242"] * 4), "12/30", "123")
            outcome = await engine.pay(order, card, dry_run=True, shown_total_cents=staged.prices.total_cents)
            return staged, outcome, events, terms_before
        finally:
            await engine.close()

    try:
        staged, outcome, events, terms_before = asyncio.run(run())
    finally:
        server.shutdown()
    early = [e for e in events if e["type"] == "prices" and e.get("early")]
    assert early and early[0]["prices"]["total_cents"] == 1802  # from the Store API, before /checkout/ loaded
    assert (
        staged.tier == "tier1" and staged.prices.total_cents == 1802 and staged.prices.shipping_cents == 500
    )
    assert outcome.status == "dry_run_ok" and not outcome.pressed, outcome
    posts = [path for method, path in local_shop.HITS if method == "POST"]
    assert posts == ["/wp-json/wc/store/v1/cart/add-item", "/wp-json/wc/store/v1/cart/update-customer"]
    assert terms_before is False  # the terms box is ticked only after the card, right before a press


async def _later():
    pass


def test_squarespace_fast_path_dry_run(tmp_path, monkeypatch):
    """A Squarespace-shaped store: div add button, three checkout steps, card then one Continue and a hidden
    Purchase. The dry run stops before Continue: neither the review page nor Purchase is ever reached."""
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    monkeypatch.delenv("EC_FORCE_STUCK", raising=False)
    server = local_shop.serve()
    local_shop.HITS.clear()
    local_shop.SQ["mode"] = True
    url = f"http://127.0.0.1:{server.server_address[1]}/products/pencil"

    async def run():
        engine = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), store_gap_s=0)
        engine._products[url] = (9e18, Product(url, "squarespace", "Pencil", "127.0.0.1", 200))
        events: list = []
        engine.emit = events.append
        try:
            order = order_from(engine, {"url": url, "buyer": BUYER})
            staged = await engine._prestage(order)
            assert staged is not None, [e for e in events if e["type"] in ("note", "error")]
            card = TypedCardSource(" ".join(["4242"] * 4), "12/30", "123")
            drop, engine._drop = engine._drop, _later  # keep the page open to look at it after the dry run
            outcome = await engine.pay(order, card, dry_run=True, shown_total_cents=staged.prices.total_cents)
            engine._drop = drop
            review = await staged.page.evaluate("() => !document.getElementById('s4').hidden")
            rate = await staged.page.evaluate(
                "() => document.querySelector('[name=shipping-rate]:checked').value"
            )
            same = await staged.page.evaluate(
                "() => document.querySelector('[name=useShippingAddress]').checked"
            )
            return staged, outcome, review, same, rate
        finally:
            await engine.close()

    try:
        staged, outcome, review, same, rate = asyncio.run(run())
    finally:
        local_shop.SQ["mode"] = False
        server.shutdown()
    assert staged.tier == "tier1" and staged.prices.total_cents == 717 and staged.prices.shipping_cents == 500
    assert outcome.status == "dry_run_ok" and not outcome.pressed, outcome
    assert review is False and same is True  # Continue (to the review page) never pressed; billing = shipping
    assert rate == "standard"  # the old engine's step_choices: the cheapest rate
    assert ("POST", "/api/commerce/shopping-cart/entries") in local_shop.HITS
