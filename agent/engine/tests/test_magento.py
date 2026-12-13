"""Magento's guest-cart REST quote: the four calls, cheapest rate, totals; never an order call."""

import json

import httpx
import pytest

from everything_checkout.engine.models import Buyer, Order, Prices, Product
from everything_checkout.stores import lookup as lk
from everything_checkout.stores.magento import rest_full_price

ORIGIN = "https://m.example-store.com"
ORDER = Order(Product(f"{ORIGIN}/candle.html", "magento", "Candle", "m", 1500, product_id="CND-1"), None, 1,
              Buyer("a@b.co", "Ana Buyer", "2175550123", "100 N Main St", "Springfield", "IL", "62701"))  # fmt: skip


def _client(calls: list, status: int = 200) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append(path)
        if status != 200:
            return httpx.Response(status)
        if path.endswith("/guest-carts"):
            return httpx.Response(200, json="maskedABC")
        if path.endswith("/items"):
            assert json.loads(request.content)["cartItem"]["sku"] == "CND-1"
            return httpx.Response(200, json={"item_id": 1})
        if path.endswith("/estimate-shipping-methods"):
            return httpx.Response(200, json=[{"carrier_code": "ups", "method_code": "GND", "amount": 12.5},
                                             {"carrier_code": "flat", "method_code": "flat", "amount": 5}])  # fmt: skip
        if path.endswith("/shipping-information"):
            body = json.loads(request.content)["addressInformation"]
            assert body["shipping_method_code"] == "flat"  # the cheapest rate
            return httpx.Response(200, json={"totals": {"subtotal": 15, "shipping_amount": 5, "tax_amount": 1.65,
                                                        "grand_total": 21.65, "quote_currency_code": "USD"}})  # fmt: skip
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handle))


def test_rest_full_price_and_never_an_order():
    calls: list = []
    prices = rest_full_price(_client(calls), ORIGIN, ORDER)
    assert prices == Prices(1500, 500, 165, 2165, "USD")
    assert not any("payment-information" in c or "order" in c for c in calls)
    assert len(calls) == 4


def test_rest_blocked_stops():
    with pytest.raises(lk.Blocked):
        rest_full_price(_client([], status=429), ORIGIN, ORDER)


def test_magento_detected():
    assert (
        lk.detect_platform(
            '<script type="text/x-magento-init">{"*": {"Magento_Ui/js/core/app": {}}}</script>'
        )
        == "magento"
    )
