"""The method ladder: fastest method first, hand over when stuck (only before a card), remember what worked."""

import asyncio

import pytest

from everything_checkout.config import Config
from everything_checkout.engine import runner as runner_mod
from everything_checkout.engine.models import Prices, Product, Variant
from everything_checkout.engine.runner import Engine, methods_for, order_from
from everything_checkout.stores.base import Staged, StopBeforePayment
from everything_checkout.stores.lookup import Blocked

URL = "https://shop.example-store.com/products/mug"
BUYER = {"email": "a@b.co", "name": "Test Buyer", "phone": "2175550123", "line1": "100 N Main St",
         "city": "Springfield", "state": "IL", "zip": "62701"}  # fmt: skip
CALLS: list[str] = []


class Browser:
    running = True

    async def start(self):
        pass

    async def forget_session(self):
        CALLS.append("forget")

    async def close(self):
        pass


def fake(name, fail=None):
    class Fake:
        tier = name

        async def open_checkout(self, browser, order, run, recipe):
            CALLS.append(name)
            if fail:
                raise fail
            return Staged(
                order=order, page=None, handler=self, tier=name, prices=Prices(1500, 500, 100, 2100)
            )

        async def card_boxes(self, page, host):
            return {"number": [None, None]}

        async def before_card(self, page):
            return True

    return Fake


@pytest.fixture
def engine(tmp_path, monkeypatch):
    CALLS.clear()
    monkeypatch.delenv("EC_FORCE_STUCK", raising=False)
    built = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), browser=Browser(), store_gap_s=0)
    product = Product(
        URL, "shopify", "Mug", "shop.example-store.com", 1500, variants=[Variant("1", "D", 1500)]
    )
    built._products[URL] = (9e18, product)
    return built


def _stage(engine, events=None):
    order = order_from(engine, {"url": URL, "buyer": BUYER})
    if events is not None:
        engine.subscribe()
        engine.emit = lambda event: events.append(event)
    return asyncio.run(engine._prestage(order))


def test_ladder_order_and_recipe_start(monkeypatch):
    monkeypatch.setattr(runner_mod, "METHODS", {"shopify": object, "legacy": object})
    assert methods_for("shopify", {}) == ["shopify", "legacy"]
    assert methods_for("woocommerce", {}) == ["legacy"]
    assert methods_for("shopify", {"method": "legacy"}) == ["legacy", "shopify"]
    monkeypatch.setattr(runner_mod, "METHODS", {"shopify": object, "generic": object, "legacy": object})
    assert methods_for("bigcommerce", {}) == ["generic", "legacy"]  # no BigCommerce handler registered
    monkeypatch.setattr(runner_mod, "METHODS", {"bigcommerce": object, "generic": object, "legacy": object})
    assert methods_for("bigcommerce", {}) == ["bigcommerce", "generic", "legacy"]


def test_hands_over_when_stuck_and_remembers(engine, monkeypatch):
    monkeypatch.setattr(runner_mod, "METHODS", {
        "shopify": fake("shopify", StopBeforePayment("the card fields didn't load")), "legacy": fake("legacy")})  # fmt: skip
    events: list = []
    staged = _stage(engine, events)
    assert staged is not None and staged.tier == "legacy"
    assert CALLS[1:] == ["shopify", "forget", "legacy"]  # [0]: the previous session dropped; then the stuck
    # rung's pages and cart go before the next rung starts
    notes = [e["text"] for e in events if e["type"] == "note"]
    assert any("shopify got stuck (the card fields didn't load); handing over to legacy" in n for n in notes)
    recipe = engine.recipes.get("shop.example-store.com")
    assert recipe["method"] == "legacy"
    assert recipe["fallbacks"] == {"shopify: the card fields didn't load": 1}
    assert engine.recipes.get("_all_stores")["fallbacks"] == {"shopify: the card fields didn't load": 1}
    assert methods_for("shopify", recipe)[0] == "legacy"  # next time it starts there


def test_blocked_store_stops_the_ladder(engine, monkeypatch):
    monkeypatch.setattr(runner_mod, "METHODS", {"shopify": fake("shopify", Blocked(429, "the cart link")),
                                                "legacy": fake("legacy")})  # fmt: skip
    assert _stage(engine) is None
    assert "legacy" not in CALLS
    assert engine.recipes.blocked("shop.example-store.com")


def test_forced_stuck_for_tests(engine, monkeypatch):
    monkeypatch.setenv("EC_FORCE_STUCK", "shopify")
    monkeypatch.setattr(runner_mod, "METHODS", {"shopify": fake("shopify"), "legacy": fake("legacy")})
    staged = _stage(engine)
    assert staged.tier == "legacy" and CALLS[1:] == ["forget", "legacy"]


def test_last_rung_failure_is_reported(engine, monkeypatch):
    monkeypatch.setattr(runner_mod, "METHODS", {"shopify": fake("shopify", StopBeforePayment("sold out")),
                                                "legacy": fake("legacy", RuntimeError("walk lost"))})  # fmt: skip
    events: list = []
    assert _stage(engine, events) is None
    errors = [e["message"] for e in events if e["type"] == "error"]
    assert errors == ["walk lost"]


def test_fallback_total_waits_for_shipping_when_the_page_has_a_shipping_line():
    from everything_checkout.engine.legacy_walk import LegacyHandler

    class Page:
        def __init__(self, texts):
            self.texts = texts

        async def evaluate(self, _js):
            return self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]

        def get_by_role(self, *a, **k):
            raise RuntimeError("no button")

    early = "Order summary\nSubtotal\n$12.00\nShipping\nCalculating...\nTotal\n$12.00\n"
    done = "Order summary\nSubtotal\n$12.00\nShipping\n$5.00\nTotal\n$17.00\n"
    handler = LegacyHandler()
    prices = asyncio.run(handler.wait_prices(Page([early] * 6 + [done]), cap_ms=6000, partial_after_ms=4000))
    assert prices.total_cents == 1700 and prices.shipping_cents == 500


def test_a_dead_end_stops_the_ladder(engine, monkeypatch):
    from everything_checkout.stores.base import CannotBuy

    monkeypatch.setattr(runner_mod, "METHODS", {
        "shopify": fake("shopify", CannotBuy("This store doesn't ship to the United States")),
        "legacy": fake("legacy")})  # fmt: skip
    events: list = []
    assert _stage(engine, events) is None
    assert "legacy" not in CALLS  # no other method tried
    assert [e["message"] for e in events if e["type"] == "error"] == [
        "This store doesn't ship to the United States"
    ]
    assert "fallbacks" not in engine.recipes.get("shop.example-store.com")


def test_shared_wall_check():
    from everything_checkout.stores.base import check_walls

    class Page:
        def __init__(self, title, text, captcha=False):
            self._title, self._text, self._captcha = title, text, captcha

        async def title(self):
            return self._title

        async def evaluate(self, js):
            return self._captcha if "captcha" in js else self._text

    with pytest.raises(Blocked):
        asyncio.run(check_walls(Page("Just a moment...", "")))
    with pytest.raises(Blocked):
        asyncio.run(check_walls(Page("Shop", "Sorry, you have been blocked")))
    with pytest.raises(Blocked, match="CAPTCHA"):
        asyncio.run(check_walls(Page("Checkout", "Billing details", captcha=True)))
    asyncio.run(
        check_walls(Page("Checkout", "Billing details " * 400 + " access denied"))
    )  # long page: not a wall


def test_old_walls_become_dead_ends():
    from everything_checkout.engine.legacy_walk import LegacyStuck, wall_or_stuck
    from everything_checkout.legacy.walls import Wall
    from everything_checkout.stores.base import CannotBuy

    captcha = "CAPTCHA before payment: sent to your phone."
    assert isinstance(wall_or_stuck(Wall(captcha), captcha), Blocked)
    signin = "the checkout needs an account sign-in, which the worker can't do"
    dead = wall_or_stuck(Wall(signin), signin)
    assert isinstance(dead, CannotBuy) and "phone" not in str(dead) and "account sign-in" in str(dead)
    assert isinstance(wall_or_stuck(RuntimeError("lost"), "lost"), LegacyStuck)


def test_wix_is_registered_ahead_of_generic_and_legacy():
    assert methods_for("wix", {})[:1] == ["wix"] and methods_for("wix", {})[-1] == "legacy"


def test_a_later_rung_that_stops_earlier_doesnt_hide_the_furthest_stop(engine, monkeypatch):
    """notespiremusic.com (2026-12-13): the Squarespace rung reached checkout step 3; legacy started over and
    stopped on the options; the report said "options" and hid the real stop."""
    far = StopBeforePayment("checkout step 3: Continue didn't move on (in frames: ['Please try again.'])")
    early = StopBeforePayment("the item has options to choose and nothing was added")
    monkeypatch.setattr(
        runner_mod, "METHODS", {"shopify": fake("shopify", far), "legacy": fake("legacy", early)}
    )
    events: list = []
    assert _stage(engine, events) is None
    assert [e["message"] for e in events if e["type"] == "error"] == [str(far)]
