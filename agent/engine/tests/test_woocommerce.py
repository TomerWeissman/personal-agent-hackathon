"""WooCommerce Tier 1 pieces that need no browser: Store API totals, page totals, the cart check."""

from everything_checkout.engine.models import Prices
from everything_checkout.stores.woocommerce import api_prices, api_root, cart_holds, cents_in, page_prices


def test_cents_in_with_and_without_cents():
    assert cents_in("$1,234.50") == 123450 and cents_in("$38") == 3800 and cents_in("Free!") is None
    assert cents_in("$5.00 via Flat rate $7.95") == 795  # the last amount


def test_api_prices_from_update_customer():
    cart = {"needs_shipping": True, "shipping_rates": [{"x": 1}], "totals": {
        "total_items": "3000", "total_shipping": "800", "total_tax": "0", "total_price": "3800",
        "currency_code": "USD", "currency_minor_unit": 2}}  # fmt: skip
    assert api_prices(cart) == Prices(3000, 800, 0, 3800, "USD", source="api")
    digital = {"needs_shipping": False, "totals": {"total_items": "500", "total_shipping": None, "total_tax": "0",
                                                   "total_price": "500", "currency_minor_unit": 2}}  # fmt: skip
    assert api_prices(digital).shipping_cents == 0
    assert api_prices(None) == Prices()


def test_page_prices_classic_and_blocks():
    classic = {
        "sub": "$5.00",
        "ship": "Flat rate: $11.70",
        "tax": "$0.40",
        "total": "$17.10",
        "shipRow": True,
    }
    assert page_prices(classic) == Prices(500, 1170, 40, 1710)
    free = {"sub": "$30", "ship": "Free shipping", "tax": "", "total": "$30", "shipRow": True}
    assert page_prices(free) == Prices(3000, 0, None, 3000)


def test_cart_must_hold_exactly_the_item():
    one = {"items": [{"id": 7, "quantity": 1}]}
    assert cart_holds(one, "7", 1) and not cart_holds(one, "8", 1) and not cart_holds(one, "7", 2)
    assert not cart_holds({"items": [{"id": 7, "quantity": 1}, {"id": 9, "quantity": 1}]}, "7", 1)
    assert cart_holds(
        {"items": [{"id": 71, "quantity": 1}]}, "7", 1, variation=True
    )  # the variation's own id
    assert not cart_holds(None, "7", 1)


def test_api_root_forms():
    assert api_root("https://w.example-store.com", False) == "https://w.example-store.com/wp-json/wc/store/v1"
    assert api_root("https://w.example-store.com", True).endswith("/?rest_route=/wc/store/v1")


def test_api_prices_in_whole_dollars():
    cart = {"needs_shipping": True, "shipping_rates": [1], "totals": {"total_items": "30", "total_shipping": "8",
            "total_tax": "0", "total_price": "38", "currency_code": "USD", "currency_minor_unit": 0}}  # fmt: skip
    assert api_prices(cart) == Prices(3000, 800, 0, 3800, "USD", source="api")


def test_paypal_only_store_is_a_dead_end():
    import asyncio

    import pytest

    from everything_checkout.stores.base import CannotBuy
    from everything_checkout.stores.woocommerce import WooCommerce

    class Page:
        frames: list = []

        async def evaluate(self, js, *args):
            return ["ppcp-gateway PayPal What is PayPal?"] if "payment_method" in js else None

        def get_by_role(self, *a, **k):
            raise RuntimeError("none")

    handler = WooCommerce()
    handler.card_wait_s = 0.3

    async def run():
        import everything_checkout.stores.woocommerce as woo

        async def none(*a, **k):
            raise woo.card_mod.CardBoxesNotFound("x")

        saved, woo.card_mod.find_boxes = woo.card_mod.find_boxes, none
        try:
            await handler.card_boxes(Page(), "eephus.example-store.com")
        finally:
            woo.card_mod.find_boxes = saved

    with pytest.raises(CannotBuy, match="PayPal only"):
        asyncio.run(run())
