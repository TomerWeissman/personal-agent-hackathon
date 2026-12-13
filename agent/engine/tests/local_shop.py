"""A tiny local shop (product, cart, checkout with in-page card boxes) for testing walks offline, no store visited."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PRODUCT = """<!doctype html><html><head><title>Blue Mug | Tiny Shop</title>
<script type="application/ld+json">{"@type":"Product","name":"Blue Mug","offers":{"price":"12.00","priceCurrency":"USD"}}</script>
</head><body class="product"><h1>Blue Mug</h1><p class="price">$12.00</p>
<form method="post" action="/cart/add"><input type="hidden" name="id" value="1"><input name="quantity" value="1" type="number">
<button type="submit" name="add">Add to cart</button></form></body></html>"""
CART = """<!doctype html><html><head><title>Your cart | Tiny Shop</title></head><body><h1>Your cart</h1>
<p>Blue Mug x 1 $12.00</p><p>Subtotal $12.00</p><a href="/checkout" class="button">Checkout</a></body></html>"""
CHECKOUT = """<!doctype html><html><head><title>Checkout | Tiny Shop</title></head><body><h1>Checkout</h1>
<form id="checkout" onsubmit="event.preventDefault(); document.body.dataset.placed='1'">
<label>Email <input name="email" type="email" autocomplete="email"></label>
<label>First name <input name="first_name" autocomplete="given-name"></label>
<label>Last name <input name="last_name" autocomplete="family-name"></label>
<label>Address <input name="address1" autocomplete="address-line1"></label>
<label>City <input name="city" autocomplete="address-level2"></label>
<label>State <input name="state" autocomplete="address-level1"></label>
<label>ZIP <input name="zip" autocomplete="postal-code"></label>
<label>Phone <input name="phone" type="tel" autocomplete="tel"></label>
<h2>Payment</h2>
<label>Card number <input name="cardnumber" autocomplete="cc-number" inputmode="numeric"></label>
<label>Expiry <input name="exp-date" autocomplete="cc-exp" placeholder="MM / YY"></label>
<label>CVC <input name="cvc" autocomplete="cc-csc"></label>
<table><tr><td>Blue Mug × 1</td><td>$12.00</td></tr><tr><td>Subtotal</td><td>$12.00</td></tr><tr><td>Shipping</td><td>$5.00</td></tr>
<tr><td>Tax</td><td>$1.02</td></tr><tr><td>Total</td><td>$18.02</td></tr></table>
<button type="submit" id="place">Place order</button></form></body></html>"""
# A second checkout as many small stores build it: a card box known only by its label, a
# security code known only by its label, and month/year dropdowns. Our finder misses these; the old one does not.
PRODUCT2 = PRODUCT.replace("Blue Mug", "Blue Cap").replace("/cart/add", "/cart/add2")
CART2 = CART.replace("Blue Mug", "Blue Cap").replace('href="/checkout"', 'href="/checkout2"')
CARD_PART = CHECKOUT[CHECKOUT.index("<h2>Payment</h2>") : CHECKOUT.index("<table>")]
MONTHS = "".join(f'<option value="{m}">{m:02d} - Month</option>' for m in range(1, 13))
YEARS = "".join(f'<option value="{y}">{y}</option>' for y in range(2026, 2036))
CHECKOUT2 = CHECKOUT.replace(
    CARD_PART,
    '<h2>Payment</h2><label for="f1">Card number</label> <input id="f1" type="text" inputmode="numeric">'
    f'<label for="f2">Expiration month</label> <select id="f2"><option value="">MM</option>{MONTHS}</select>'
    f'<label for="f3">Expiration year</label> <select id="f3"><option value="">YYYY</option>{YEARS}</select>'
    '<label for="f4">Security code</label> <input id="f4" type="text" inputmode="numeric">',
).replace("Blue Mug × 1", "Blue Cap × 1")
# A WooCommerce-like store: a Store API cart that needs its nonce, and a classic /checkout/ with PayPal chosen by
# default, card boxes shown only once "Credit card" is chosen, a totals table and a terms box.
WOO_CART: list = []
WOO_TOTALS = {"total_items": "1200", "total_shipping": "500", "total_tax": "102", "total_price": "1802",
              "currency_code": "USD", "currency_minor_unit": 2}  # fmt: skip
WOO_CHECKOUT = """<!doctype html><html><head><title>Checkout | Tiny Woo</title></head><body class="woocommerce-checkout">
<form class="checkout woocommerce-checkout" onsubmit="event.preventDefault(); document.body.dataset.placed='1'">
<label for="billing_email">Email address</label><input id="billing_email" name="billing_email" type="email" autocomplete="email">
<label for="billing_first_name">First name</label><input id="billing_first_name" name="billing_first_name" autocomplete="given-name">
<label for="billing_last_name">Last name</label><input id="billing_last_name" name="billing_last_name" autocomplete="family-name">
<label for="billing_address_1">Street address</label><input id="billing_address_1" name="billing_address_1" autocomplete="address-line1">
<label for="billing_city">Town / City</label><input id="billing_city" name="billing_city" autocomplete="address-level2">
<label for="billing_state">State</label><input id="billing_state" name="billing_state" autocomplete="address-level1">
<label for="billing_postcode">ZIP Code</label><input id="billing_postcode" name="billing_postcode" autocomplete="postal-code">
<label for="billing_phone">Phone</label><input id="billing_phone" name="billing_phone" type="tel" autocomplete="tel">
<table class="shop_table"><tr class="cart_item"><td>Blue Mug × 1</td><td>$12.00</td></tr><tr class="cart-subtotal"><th>Subtotal</th><td>$12.00</td></tr>
<tr class="shipping woocommerce-shipping-totals"><th>Shipping</th><td>Flat rate: $5.00</td></tr>
<tr class="tax-rate"><th>Tax</th><td>$1.02</td></tr>
<tr class="order-total"><th>Total</th><td><strong>$18.02</strong></td></tr></table>
<ul class="payment_methods">
<li><input type="radio" id="pm1" name="payment_method" value="ppcp-gateway" checked><label for="pm1">PayPal</label></li>
<li><input type="radio" id="pm2" name="payment_method" value="authorize_net_cim_credit_card"><label for="pm2">Credit Card</label>
<div id="cardbox" style="display:none">
<label for="cc1">Card Number</label><input type="tel" id="cc1" name="wc-authorize-net-cim-credit-card-account-number" autocomplete="cc-number">
<label for="cc2">Expiration (MM/YY)</label><input type="tel" id="cc2" name="wc-authorize-net-cim-credit-card-expiry" autocomplete="cc-exp">
<label for="cc3">Card Security Code</label><input type="tel" id="wc-authorize-net-cim-credit-card-csc" autocomplete="off">
</div></li></ul>
<script>for (const r of document.querySelectorAll('input[name=payment_method]')) r.addEventListener('change', () => {
  document.getElementById('cardbox').style.display = document.getElementById('pm2').checked ? 'block' : 'none'; });</script>
<p><input type="checkbox" id="terms" name="terms"><label for="terms">I have read and agree to the terms</label></p>
<button type="submit" id="place_order">Place order</button></form></body></html>
"""
# A Squarespace-shaped store (SQ_MODE): an add button drawn as a div with role=button that calls the cart
# API, a cart with Checkout, and a three-step checkout whose payment step shows one Continue and a hidden
# Purchase (old navigator.py SQUARESPACE_PAY_STEP_JS).
SQ = {"mode": False}
SQ_PRODUCT = """<!doctype html><html><head><title>Elementary Pencil</title>
<script>window.Static = {SQUARESPACE_CONTEXT: {}};</script></head><body><h1>Pencil</h1><p>$2.00</p>
<div class="sqs-add-to-cart-button" role="button" tabindex="0"
 onclick="fetch('/api/commerce/shopping-cart/entries', {method: 'POST', body: '{}'})">Add To Cart</div></body></html>"""
SQ_CART = (
    '<!doctype html><html><body><h1>Cart</h1><a href="/checkout?cartToken=t1">Checkout</a></body></html>'
)
SQ_CHECKOUT = """<!doctype html><html><head><title>Checkout</title><script>window.Static = {SQUARESPACE_CONTEXT: {}};</script></head>
<body><main id="col">
<section id="s1"><h2>Contact</h2><label for="em">Email</label><input id="em" name="email" type="email" autocomplete="email">
<button type="button" onclick="document.getElementById('s1').hidden=true; document.getElementById('s2').hidden=false">Continue</button></section>
<section id="s2" hidden><h2>Shipping</h2>
<label for="fn">First name</label><input id="fn" name="fname" autocomplete="given-name">
<label for="ln">Last name</label><input id="ln" name="lname" autocomplete="family-name">
<label for="a1">Address</label><input id="a1" name="address1" autocomplete="address-line1">
<label for="ci">City</label><input id="ci" name="city" autocomplete="address-level2">
<label for="st">State</label><input id="st" name="state" autocomplete="address-level1">
<label for="zp">ZIP</label><input id="zp" name="zip" autocomplete="postal-code">
<fieldset><legend>Shipping method</legend>
<label><input type="radio" name="shipping-rate" value="express"> Express $15.00</label>
<label><input type="radio" name="shipping-rate" value="standard"> Standard $5.00</label></fieldset>
<p id="err" role="alert" hidden>Enter the required information.</p>
<button type="button" onclick="if (!document.querySelector('[name=shipping-rate]:checked')) { document.getElementById('err').hidden=false; return; }
 document.getElementById('s2').hidden=true; document.getElementById('s3').hidden=false">Continue</button></section>
<section id="s3" hidden><h2>Payment</h2>
<label for="cn">Card number</label><input id="cn" autocomplete="cc-number">
<label for="ce">Expiry</label><input id="ce" autocomplete="cc-exp" placeholder="MM / YY">
<label for="cv">CVC</label><input id="cv" name="cvc" autocomplete="cc-csc">
<label><input type="checkbox" name="useShippingAddress"> Billing address same as shipping</label>
<button type="button" id="go" onclick="document.getElementById('s4').hidden=false; this.hidden=true">Continue</button></section>
<section id="s4" hidden><h2>Review &amp; Purchase</h2>
<button type="submit" onclick="document.body.dataset.placed='1'">Purchase</button></section>
<aside><p>Pencil</p><p>Qty 1</p><p>$2.00</p><p>Subtotal</p><p>$2.00</p><p>Shipping</p><p>$5.00</p><p>Taxes</p><p>$0.17</p><p>Total</p><p>$7.17</p></aside>
</main></body></html>
"""
HITS = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, data, status=200, headers=()):
        body = json.dumps(data).encode()
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def _woo_cart(self):
        return {
            "items": list(WOO_CART),
            "needs_shipping": True,
            "shipping_rates": [{"r": 1}],
            "totals": WOO_TOTALS,
        }

    def _send(self, body, status=200, headers=()):
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        HITS.append(("GET", self.path))
        if SQ["mode"] and self.path.split("?")[0] in ("/products/pencil", "/cart", "/checkout"):
            return self._send({"/products/pencil": SQ_PRODUCT, "/cart": SQ_CART, "/checkout": SQ_CHECKOUT}[
                self.path.split("?")[0]])  # fmt: skip
        if self.path == "/wp-json/wc/store/v1/cart":
            return self._json(self._woo_cart(), headers=[("Nonce", "n0nce")])
        if self.path == "/checkout/":
            return self._send(WOO_CHECKOUT)
        pages = {"/products/blue-mug": PRODUCT, "/cart": CART, "/checkout": CHECKOUT,
                 "/products/blue-cap": PRODUCT2, "/cart2": CART2, "/checkout2": CHECKOUT2}  # fmt: skip
        page = pages.get(self.path.split("?")[0])
        self._send(page or "<h1>Not found</h1>", 200 if page else 404)

    def do_POST(self):
        HITS.append(("POST", self.path))
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/api/commerce/shopping-cart/entries":
            return self._json({"shoppingCart": {"cartToken": "t1"}})
        if self.path.startswith("/wp-json/wc/store/v1/cart/"):
            if self.headers.get("Nonce") != "n0nce":
                return self._json({"code": "woocommerce_rest_missing_nonce"}, 401)
            if self.path.endswith("/add-item"):
                body = json.loads(raw or b"{}")
                WOO_CART[:] = [{"id": body["id"], "quantity": body["quantity"]}]
                return self._json(self._woo_cart(), 201, [("Nonce", "n0nce")])
            if self.path.endswith("/update-customer"):
                return self._json(self._woo_cart())
        if self.path in ("/cart/add", "/cart/add2"):
            return self._send("", 303, [("Location", "/cart" if self.path == "/cart/add" else "/cart2")])
        self._send("no", 404)


def serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
