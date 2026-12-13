"""BigCommerce route (stores/bigcommerce.py) on a local stand-in for a Stencil store and its storefront API:
cart, billing address, the cheapest non-pickup rate, then /checkout at the card boxes. Real Chromium: slow."""

import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from everything_checkout.engine.models import Order, Product
from everything_checkout.stores.bigcommerce import BigCommerce
from tests.test_generic import BUYER, FakeRun, OneBrowser

pytestmark = pytest.mark.slow
PRODUCT = """<html><body><script>window.BCData={}</script><h1>Plug</h1>
<form data-cart-item-add><input type=hidden name=product_id value=77><button>Add to Cart</button></form></body></html>"""
CHECKOUT = """<html><body><h2>Payment</h2>
<iframe srcdoc="<input autocomplete=cc-number><input autocomplete=cc-exp><input autocomplete=cc-csc>"></iframe>
<button onclick="window.pressed=true">Place Order</button>
<aside>Subtotal $6.99<br>Shipping $6.99<br>Tax $1.46<br>Grand total $15.44</aside></body></html>"""
CHECKOUT_JSON = {"id": "c1", "subtotal": 6.99, "shippingCostTotal": 6.99, "taxTotal": 1.46, "grandTotal": 15.44,
                 "cart": {"currency": {"code": "USD"}}}  # fmt: skip


def _serve(calls: list) -> ThreadingHTTPServer:
    class Store(BaseHTTPRequestHandler):
        def _reply(self, status: int, body, kind="application/json") -> None:
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(data)

        def _route(self) -> None:
            path = self.path.split("?")[0]
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"null") if length else None
            calls.append((self.command, path, body))
            if path == "/product":
                return self._reply(200, PRODUCT, "text/html")
            if path == "/checkout":
                return self._reply(200, CHECKOUT, "text/html")
            if path == "/api/storefront/carts" and self.command == "POST":
                return self._reply(
                    200, {"id": "c1", "lineItems": {"physicalItems": [{"id": "i1", "quantity": 1}]}}
                )
            if path.endswith("/billing-address"):
                return self._reply(200, CHECKOUT_JSON)
            if path.endswith("/consignments"):
                rates = [{"id": "pick", "description": "Local pickup", "cost": 0},
                         {"id": "usps", "description": "USPS Ground", "cost": 6.99},
                         {"id": "ups", "description": "UPS 2 day", "cost": 19.0}]  # fmt: skip
                return self._reply(200, {"consignments": [{"id": "k1", "availableShippingOptions": rates}]})
            if path.endswith("/consignments/k1"):
                return self._reply(200, CHECKOUT_JSON)
            return self._reply(404, "not found", "text/html")

        do_GET = do_POST = do_PUT = _route

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Store)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


async def _run():
    from playwright.async_api import async_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    calls: list = []
    server = _serve(calls)
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    product = Product(
        url=origin + "/product", platform="bigcommerce", name="Plug", store="local", price_cents=699
    )
    order = Order(product=product, variant=None, quantity=1, buyer=BUYER)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            handler = BigCommerce()
            staged = await handler.open_checkout(OneBrowser(browser), order, FakeRun(), {})
            boxes = await handler.card_boxes(staged.page, "127.0.0.1")
            pressed = await staged.page.evaluate("() => !!window.pressed")
            return staged, sorted(boxes), pressed, calls, handler.recipe_facts()
        finally:
            await browser.close()
            server.shutdown()


def test_storefront_route_reaches_the_card_boxes_with_the_cheapest_shipped_rate():
    staged, boxes, pressed, calls, facts = asyncio.run(_run())
    assert staged.tier == "tier1" and staged.prices.total_cents == 1544
    assert boxes == ["code", "expiry", "number"] and pressed is False
    assert ("POST", "/api/storefront/carts", {"lineItems": [{"quantity": 1, "productId": 77}]}) in calls
    chosen = next(body for method, path, body in calls if method == "PUT")
    assert chosen == {"shippingOptionId": "usps"}
    billing = next(body for _, path, body in calls if path.endswith("/billing-address"))
    assert billing["email"] == BUYER.email and billing["countryCode"] == "US"
    assert facts["bigcommerce_api"] == "ok"
