"""The real-purchase page's early press (Builder B, Tomer 2026-12-11): Engine.pay(pay_up_to_cents=N) pays whatever
the checkout shows at Pay when it is above zero and at most min(N, $250); above that it stops with nothing
pressed. Without it, the price rule is unchanged. No browser, no store, no card typed (fakes)."""

import asyncio

import pytest

from everything_checkout.config import Config
from everything_checkout.engine import runner as runner_mod
from everything_checkout.engine.models import Prices, Product, Variant
from everything_checkout.engine.runner import Engine, order_from
from everything_checkout.safety import ASK, PAY, STOP, price_decision
from everything_checkout.stores.base import Staged
from tests.test_ladder import BUYER, URL


@pytest.mark.parametrize(
    ("total", "up_to", "want"),
    [
        (2900, 5000, PAY),  # the checkout's total, within what the visitor allowed
        (5000, 5000, PAY),
        (5001, 5000, STOP),  # above it: nothing pressed
        (24000, 30000, PAY),
        (26000, 30000, STOP),  # never above the $250 hard cap
        (0, 5000, STOP),
    ],
)
def test_pay_up_to_rule(total, up_to, want):
    assert price_decision(1500, total, pay_up_to_cents=up_to) == want


def test_without_it_the_rule_is_unchanged():
    assert price_decision(1500, 2900) == ASK  # more than item + slack: ask, as before
    assert price_decision(1500, 1600) == PAY


class Card:
    def wipe(self):
        pass

    def secrets(self):
        return []


class Source:
    typed = 0

    def valid(self):
        return True

    def is_test_card(self):
        return True

    async def get_card(self, *_a):
        Source.typed += 1
        return Card()

    def wipe(self):
        pass


class Handler:
    def __init__(self, total):
        self.total, self.pressed = total, 0

    async def card_boxes(self, page, host):
        return {"number": []}

    async def before_card(self, page):
        return True

    async def needs_dismiss(self, page):
        return False

    async def wait_prices(self, page, cap_ms=8000, partial_after_ms=4000):
        return Prices(1500, 500, 100, self.total)

    async def preflight(self, page):
        return ""

    async def pay_button_ready(self, page):
        return True

    async def press_order(self, page):
        self.pressed += 1


class Page:
    async def evaluate(self, *_a):
        return {}

    async def close(self):
        pass


def _run(tmp_path, monkeypatch, total, **kwargs):
    async def nothing(*_a, **_k):
        return {}

    monkeypatch.setattr(runner_mod, "type_card", nothing)
    monkeypatch.setattr(runner_mod, "clear_card", nothing)
    engine = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), store_gap_s=0)
    engine.browser = type("B", (), {"forget_session": lambda self: asyncio.sleep(0)})()
    engine._products[URL] = (9e18, Product(URL, "shopify", "Mug", "shop.example-store.com", 1500,
                                           variants=[Variant("1", "D", 1500)]))  # fmt: skip
    order = order_from(engine, {"url": URL, "buyer": BUYER})
    handler = Handler(total)
    engine.staged = Staged(order=order, page=Page(), handler=handler, tier="tier1",
                           prices=Prices(1500, 500, 100, 2100), fingerprint=order.fingerprint())  # fmt: skip

    async def go():
        return await engine.pay(order, Source(), dry_run=True, **kwargs)

    return asyncio.run(go()), handler


def test_early_press_goes_on_with_the_checkouts_total(tmp_path, monkeypatch):
    outcome, handler = _run(tmp_path, monkeypatch, 2900, pay_up_to_cents=5000)
    assert outcome.status == "dry_run_ok" and outcome.total_cents == 2900  # no "Total is $29.00. Pay?"


def test_early_press_above_the_allowed_amount_stops_with_nothing_pressed(tmp_path, monkeypatch):
    outcome, handler = _run(tmp_path, monkeypatch, 5200, pay_up_to_cents=5000)
    assert outcome.status == "stopped" and "over the $50.00 you allowed" in outcome.message
    assert handler.pressed == 0


def test_without_pay_up_to_the_same_total_still_asks(tmp_path, monkeypatch):
    outcome, handler = _run(tmp_path, monkeypatch, 2900)
    assert outcome.status == "asked" and handler.pressed == 0


def test_the_merged_rule_order_for_unpriced_items():
    """cap, then pay_up_to, then a matching confirmed or shown total, then the unpriced rule."""
    assert price_decision(0, 300, price_known=False) == ASK  # never by slack
    assert (
        price_decision(0, 2900, price_known=False, pay_up_to_cents=5000) == PAY
    )  # the real page's early press
    assert price_decision(0, 26000, price_known=False, pay_up_to_cents=30000) == STOP  # the cap first
    assert price_decision(0, 2900, shown_total_cents=2900, price_known=False) == PAY
    assert price_decision(0, 2900, confirmed_total_cents=2900, price_known=False) == PAY


class ApiHandler(Handler):
    """The checkout page's own total unreadable at Pay: only the store's cart API total (Woo's fallback)."""

    async def wait_prices(self, page, cap_ms=8000, partial_after_ms=4000):
        return Prices(1500, 500, 100, self.total, source="api")

    async def outcome(self, page, cap_ms=90000):
        return "placed", "1001"


def test_a_cart_api_total_never_verifies_a_real_order(tmp_path, monkeypatch):
    """Hard rule (2026-12-11): a real order is verified at Pay only by the checkout page's own total."""

    async def nothing(*_a, **_k):
        return {}

    monkeypatch.setattr(runner_mod, "type_card", nothing)
    monkeypatch.setattr(runner_mod, "clear_card", nothing)
    monkeypatch.setenv("EC_ALLOW_REAL", "1")

    def run(dry_run):
        engine = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path), "EC_ALLOW_REAL": "1"}), store_gap_s=0)
        engine.browser = type("B", (), {"forget_session": lambda self: asyncio.sleep(0)})()
        engine._products[URL] = (9e18, Product(URL, "shopify", "Mug", "shop.example-store.com", 1500,
                                               variants=[Variant("1", "D", 1500)]))  # fmt: skip
        order = order_from(engine, {"url": URL, "buyer": BUYER})
        handler = ApiHandler(2100)
        engine.staged = Staged(order=order, page=Page(), handler=handler, tier="tier1",
                               prices=Prices(1500, 500, 100, 2100), fingerprint=order.fingerprint())  # fmt: skip

        class RealSource(Source):
            def is_test_card(self):
                return dry_run  # the test card in a dry run; a real one otherwise

        outcome = asyncio.run(engine.pay(order, RealSource(), dry_run=dry_run, shown_total_cents=2100))
        return outcome, handler

    real, handler = run(dry_run=False)
    assert real.status == "stopped" and "no total could be read" in real.message and handler.pressed == 0
    dry, _ = run(dry_run=True)
    assert dry.status == "dry_run_ok" and dry.total_cents == 2100  # a dry run may use it
