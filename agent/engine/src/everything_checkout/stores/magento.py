"""Magento (Adobe Commerce), a ladder rung: the exact full price from the store's guest-cart REST API, then the
store's own checkout, walked by the old engine (legacy/navigator.py, which already handles Magento's steps,
AvaTax's address modal in address_check.py included), for the card and the single press.

The REST API is used for a cart and prices only, never an order (Tomer, 2026-12-11: same rule as the Woo
Store API). The calls, all on the store's own /rest/V1/guest-carts:
  POST guest-carts                                  a new guest cart (its masked id)
  POST guest-carts/{id}/items                       the item by SKU
  POST guest-carts/{id}/estimate-shipping-methods   the rates for the buyer's address (cheapest taken)
  POST guest-carts/{id}/shipping-information        address and rate set: the answer holds the totals
Never payment-information or order. This REST cart isn't the browser's session cart, so the order goes
through the store's own pages (the old walk adds the item there) and the price shown early is re-checked on
the checkout page before Pay, as everywhere.
"""

import asyncio
import contextlib
import logging

import httpx

from everything_checkout.engine.legacy_walk import LegacyHandler
from everything_checkout.engine.models import Order, Prices
from everything_checkout.stores.base import Staged
from everything_checkout.stores.lookup import HEADERS, Blocked

log = logging.getLogger(__name__)


def address(buyer) -> dict:
    return {
        "firstname": buyer.first_name, "lastname": buyer.last_name or buyer.first_name,
        "street": [line for line in (buyer.line1, buyer.line2) if line], "city": buyer.city,
        "region_code": buyer.state, "postcode": buyer.zip, "country_id": buyer.country or "US",
        "telephone": buyer.phone or "0000000000", "email": buyer.email,
    }  # fmt: skip


def totals_prices(answer: dict) -> Prices:
    totals = (answer or {}).get("totals") or {}

    def cents(key: str) -> int | None:
        with contextlib.suppress(TypeError, ValueError):
            value = totals.get(key)
            return None if value is None else int(round(float(value) * 100))
        return None

    return Prices(cents("subtotal"), cents("shipping_amount"), cents("tax_amount"), cents("grand_total"),
                  str(totals.get("quote_currency_code") or "USD"))  # fmt: skip


def rest_full_price(client: httpx.Client, origin: str, order: Order) -> Prices:
    """The four calls above. Raises Blocked on 403/429; returns Prices() when the store won't quote."""
    base = f"{origin}/rest/V1/guest-carts"

    def post(url: str, body: dict | None = None):
        answer = client.post(url, json=body or {})
        if answer.status_code in (403, 429):
            raise Blocked(answer.status_code, "its REST API", plain=True)
        return answer

    made = post(base)
    if made.status_code != 200:
        return Prices()
    cart = made.json()
    sku = order.product.product_id
    if not sku or post(f"{base}/{cart}/items", {"cartItem": {"sku": sku, "qty": order.quantity,
                                                             "quote_id": cart}}).status_code != 200:  # fmt: skip
        return Prices()
    where = address(order.buyer)
    rates = post(f"{base}/{cart}/estimate-shipping-methods", {"address": where})
    if rates.status_code != 200 or not rates.json():
        return Prices()
    cheapest = min(
        (r for r in rates.json() if r.get("available", True)), key=lambda r: float(r.get("amount") or 0)
    )
    info = {"addressInformation": {"shipping_address": where, "billing_address": where,
                                   "shipping_carrier_code": cheapest.get("carrier_code"),
                                   "shipping_method_code": cheapest.get("method_code")}}  # fmt: skip
    answer = post(f"{base}/{cart}/shipping-information", info)
    return totals_prices(answer.json()) if answer.status_code == 200 else Prices()


class Magento(LegacyHandler):
    name = "magento"
    tier = "tier1-price"

    async def open_checkout(self, browser, order: Order, run, recipe: dict) -> Staged:
        async with run.stage("full price (store REST API)"):
            early = Prices()
            with contextlib.suppress(httpx.HTTPError, ValueError):
                early = await asyncio.to_thread(self._quote, order)
            if early.complete() and run.on_prices:
                run.on_prices(early)  # shown at once; the checkout page's own total is checked before Pay
        return await super().open_checkout(browser, order, run, recipe)

    def _quote(self, order: Order) -> Prices:
        with httpx.Client(headers=HEADERS, timeout=12, follow_redirects=False) as client:
            return rest_full_price(client, order.product.origin, order)
