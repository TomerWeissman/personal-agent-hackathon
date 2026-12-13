"""WooCommerce, Tier 1: the cart and the full price through the store's own Store API from inside a page on its
origin, then the store's own checkout page for the card and the order. The Store API is used for the cart and
prices only; an order is never placed through it (no /checkout POST): that needs a legal review (Tomer,
2026-12-11). The order goes through the store's own checkout page, pressed once by our runner.

Ported from the old engine (release/dec10-speed), named per piece:
- Store API cart from inside the page with the nonce header, root from the REST link or ?rest_route=, the cart
  must hold exactly the item, address with update-customer: checkout_worker/polite.py (STORE_API_JS,
  store_api_root, address, cart_holds, cart_total, woo_cart).
- Card payment method when PayPal is the default; Stripe's folded Card row; Stripe Link's save box:
  payment_choice.py and stripe_link.py (engine/payment_choice.py).
- Busy layer while Woo recomputes totals (.blockUI): forms.py BUSY_JS (engine/fill.py wait_not_busy).
- Terms box: forms.py TICK_TERMS_JS idea (#terms, the store's own words); sign-up boxes unticked by fill.py.
- Guest gate ("Continue as guest", nalgene.com in the survey), checkout path from the cart's own "Proceed to
  checkout" when /checkout/ isn't it (playbooks/woocommerce.md: /check-out/, /checkout-2/).
- Outcome: /checkout/order-received/<id>/ (playbook), the store's error notices.
Survey (docs/store-timings.md): the update-customer answer already holds item, shipping, tax and total, so the
page shows the full price before /checkout/ loads; when the API refuses the item (a protection plugin), the
ladder hands over to the generic walk, which adds it through the page.
"""

import asyncio
import contextlib
import re
from urllib.parse import urlsplit

from everything_checkout.engine import card as card_mod
from everything_checkout.engine.fill import fill_once, wait_not_busy
from everything_checkout.engine.models import Order, Prices
from everything_checkout.engine.payment_choice import (
    choose_card_method,
    open_stripe_card_row,
    untick_link_save,
)
from everything_checkout.stores.base import CannotBuy, Handler, Staged, StopBeforePayment, check_walls
from everything_checkout.stores.lookup import Blocked

# One Store API call from the page: same origin, the browser's cookies (its cart session), a 10 s cap
# (polite.py STORE_API_JS).
STORE_API_JS = """async ({url, method, body, nonce}) => {
  const stop = new AbortController(); setTimeout(() => stop.abort(), 10000);
  const headers = {'Accept': 'application/json'};
  if (body) headers['Content-Type'] = 'application/json';
  if (nonce) { headers['Nonce'] = nonce; headers['X-WC-Store-API-Nonce'] = nonce; }
  try {
    const answer = await fetch(url, {method, headers, credentials: 'same-origin', signal: stop.signal,
      body: body ? JSON.stringify(body) : undefined});
    let data = null;
    try { data = await answer.json(); } catch (e) {}
    return {status: answer.status, nonce: answer.headers.get('Nonce') || answer.headers.get('X-WC-Store-API-Nonce')
      || '', data};
  } catch (e) { return {status: 0, nonce: '', data: null}; }
}"""
CHECKOUT_FORM = "form.checkout, form.woocommerce-checkout, .wc-block-checkout"
GUEST = re.compile(r"^\s*(?:continue|check ?out|proceed) as (?:a )?guest\s*$|^\s*guest checkout\s*$", re.I)
PROCEED = re.compile(r"proceed to checkout|^\s*checkout\s*$", re.I)
ORDER_BUTTON = "#place_order, .wc-block-components-checkout-place-order-button"
RECEIVED = re.compile(r"/order-received/(\d+)")
ERRORS_JS = """() => [...document.querySelectorAll('.woocommerce-error li, .woocommerce-error, .woocommerce-NoticeGroup
  .woocommerce-error, .wc-block-components-notice-banner.is-error')].map(e => e.innerText.trim()).filter(Boolean).slice(0, 3)"""
# The page's own totals: classic checkout table, else the Blocks checkout's totals items.
TOTALS_JS = r"""() => {
  const text = sel => { const e = document.querySelector(sel); return e ? e.innerText : ''; };
  const out = {sub: text('.cart-subtotal td, .cart-subtotal .amount'), tax: '', ship: '', total: '',
    shipRow: !!document.querySelector('.woocommerce-shipping-totals, tr.shipping')};
  out.total = text('.order-total td strong, .order-total td, .order-total .amount');
  const taxes = [...document.querySelectorAll('tr.tax-total td, tr.tax-rate td')].map(e => e.innerText);
  out.tax = taxes.join(' + ');
  const row = document.querySelector('.woocommerce-shipping-totals td, tr.shipping td');
  if (row) {
    const chosen = row.querySelector('input.shipping_method:checked, input[type=hidden].shipping_method');
    const label = chosen && chosen.parentElement ? chosen.parentElement.innerText : row.innerText;
    out.ship = label;
  }
  if (!out.total) {
    for (const item of document.querySelectorAll('.wc-block-components-totals-item')) {
      const label = (item.querySelector('.wc-block-components-totals-item__label') || {}).innerText || '';
      const value = (item.querySelector('.wc-block-components-totals-item__value') || {}).innerText || '';
      if (/subtotal/i.test(label)) out.sub = value;
      else if (/shipping|delivery/i.test(label)) { out.ship = value || label; out.shipRow = true; }
      else if (/tax/i.test(label)) out.tax = value;
    }
    const footer = document.querySelector('.wc-block-components-totals-footer-item .wc-block-components-totals-item__value');
    if (footer) out.total = footer.innerText;
  }
  return out;
}"""
# Woo recomputing its order review: only a VISIBLE overlay counts (a hidden one some themes leave in the page
# would block every read).
BUSY_JS = r"""() => [...document.querySelectorAll('.blockUI.blockOverlay, form.checkout.processing')].some(e => {
  const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
  return r.width > 0 && r.height > 0 && cs.display !== 'none' && cs.visibility !== 'hidden'; })"""
TERMS_JS = """() => { const box = document.querySelector('#terms, input[name="terms"], .wc-block-checkout__terms input[type=checkbox]');
  if (box && !box.checked) { box.click(); return true; } return false; }"""
PAY_METHODS_JS = """() => [...document.querySelectorAll('input[name="payment_method"]')].map(r =>
  `${r.value} ${(r.labels && r.labels[0] && r.labels[0].innerText) || ''}`.trim())"""
PAYPAL_ONLY = re.compile(r"paypal|ppcp|ppec|venmo", re.I)
MONEY_ANY = re.compile(r"\$\s?([\d,]+(?:\.\d{1,2})?)")


def cents_in(text: str) -> int | None:
    """The last dollar amount in a text, with or without cents ("$38", eephusleague.com in the survey)."""
    found = MONEY_ANY.findall(text or "")
    return int(round(float(found[-1].replace(",", "")) * 100)) if found else None


def page_prices(raw: dict) -> Prices:
    ship = raw.get("ship") or ""
    shipping = 0 if re.search(r"\bfree\b", ship, re.I) and cents_in(ship) is None else cents_in(ship)
    taxes = [cents_in(part) for part in (raw.get("tax") or "").split(" + ") if part.strip()]
    tax = sum(t for t in taxes if t is not None) if any(t is not None for t in taxes) else None
    return Prices(cents_in(raw.get("sub") or ""), shipping, tax, cents_in(raw.get("total") or ""))


def api_root(origin: str, rest_route: bool) -> str:
    """polite.py store_api_root: /wp-json/wc/store/v1, or the ?rest_route= form for sites without pretty links."""
    return f"{origin}/?rest_route=/wc/store/v1" if rest_route else f"{origin}/wp-json/wc/store/v1"


def address(buyer) -> dict:  # polite.py address
    return {"first_name": buyer.first_name, "last_name": buyer.last_name, "address_1": buyer.line1,
            "address_2": buyer.line2, "city": buyer.city, "state": buyer.state, "postcode": buyer.zip,
            "country": buyer.country or "US", "phone": buyer.phone}  # fmt: skip


def cart_holds(cart: object, item_id: str, quantity: int, variation: bool = False) -> bool:
    """polite.py cart_holds: exactly one line, this item at this quantity, nothing else. A variable product's
    line carries the variation's own id, so with chosen options only the single line and quantity are checked."""
    if not isinstance(cart, dict) or not isinstance(cart.get("items"), list) or len(cart["items"]) != 1:
        return False
    item = cart["items"][0]
    with contextlib.suppress(TypeError, ValueError):
        if int(item.get("quantity") or 0) != quantity:
            return False
        return variation or str(item.get("id")) == item_id
    return False


def api_prices(cart: object) -> Prices:
    """polite.py cart_total, all parts: the Store API's minor units, made cents."""
    totals = cart.get("totals") if isinstance(cart, dict) else None
    if not isinstance(totals, dict):
        return Prices()
    raw_unit = totals.get("currency_minor_unit")
    unit = 2 if raw_unit is None else int(raw_unit)  # 0 is real: eephusleague.com prices in whole dollars

    def value(key: str) -> int | None:
        with contextlib.suppress(TypeError, ValueError):
            raw = totals.get(key)
            return None if raw is None else int(raw) * 100 // (10**unit)
        return None

    shipping = value("total_shipping")
    rates = cart.get("shipping_rates") if isinstance(cart, dict) else None
    if shipping is None and not rates:
        shipping = 0 if not (cart.get("needs_shipping") if isinstance(cart, dict) else True) else None
    return Prices(value("total_items"), shipping, value("total_tax"), value("total_price"),
                  str(totals.get("currency_code") or "USD"), source="api")  # fmt: skip


class WooCommerce(Handler):
    name = "woocommerce"
    tier = "tier1"
    card_wait_s = 15.0

    async def _call(
        self, page, url: str, method: str = "GET", body: dict | None = None, nonce: str = ""
    ) -> dict:
        try:
            answer = await page.evaluate(
                STORE_API_JS, {"url": url, "method": method, "body": body, "nonce": nonce}
            )
        except Exception:
            return {"status": 0, "nonce": "", "data": None}
        if isinstance(answer, dict) and answer.get("status") in (403, 429):
            raise Blocked(answer["status"], "its Store API")
        return answer if isinstance(answer, dict) else {"status": 0, "nonce": "", "data": None}

    async def open_checkout(self, browser, order: Order, run, recipe: dict) -> Staged:
        product = order.product
        if not product.product_id.isdigit():
            raise StopBeforePayment("no Store API product id for this item")
        origin = product.origin
        page = await browser.new_page()
        async with run.stage("cart and full price (store API)"):
            root, nonce = await self._open_cart(page, origin, recipe)
            self._root = root
            body: dict = {"id": int(product.product_id), "quantity": order.quantity}
            if order.options:
                body["variation"] = [{"attribute": k, "value": v} for k, v in order.options.items()]
            added = await self._call(page, root + "/cart/add-item", "POST", body, nonce)
            if added["status"] not in (200, 201) or not cart_holds(
                added.get("data"), product.product_id, order.quantity, bool(order.options)
            ):
                raise StopBeforePayment(f"the store's cart API didn't take the item ({added['status']})")
            nonce = added["nonce"] or nonce
            where = address(order.buyer)
            customer = {"shipping_address": where, "billing_address": {**where, "email": order.buyer.email}}
            updated = await self._call(page, root + "/cart/update-customer", "POST", customer, nonce)
            early = api_prices(updated["data"] if updated["status"] == 200 else added.get("data"))
            if early.complete() and run.on_prices:
                run.on_prices(early)  # shown before the checkout page loads
        async with run.stage("open checkout"):
            await self._to_checkout(page, origin, recipe)
        async with run.stage("check details, fill the rest"):
            report = await fill_once(page.main_frame, order.buyer.values())
            if report["lost"]:
                raise StopBeforePayment(f"the checkout didn't keep: {', '.join(report['lost'])}")
            await wait_not_busy(page)
            await choose_card_method(page)
        async with run.stage("shipping and tax"):
            prices = await self.wait_prices(page, cap_ms=12000, partial_after_ms=3000)
            if not prices.complete():
                prices = early if early.complete() else prices
            if not prices.complete():
                raise StopBeforePayment("the checkout never showed a total")
            if prices.currency and prices.currency != "USD":
                raise StopBeforePayment(f"the store prices this in {prices.currency}, not US dollars")
        return Staged(order=order, page=page, handler=self, tier=self.tier, prices=prices)

    async def _open_cart(self, page, origin: str, recipe: dict) -> tuple[str, str]:
        """The Store API cart as a page on the store's origin: the in-page calls share its cookies, and its
        answer carries the nonce (no product page load)."""
        for rest_route in [True, False] if recipe.get("woo_rest_route") else [False, True]:
            root = api_root(origin, rest_route)
            response = await page.goto(root + "/cart", wait_until="commit", timeout=20000)
            status = response.status if response is not None else 0
            if status in (403, 429):
                raise Blocked(status, "its Store API")
            if status == 200:
                headers = await response.all_headers()
                # The cart may have redirected (www and bare domain): call the API from the page's own origin,
                # or the in-page calls are cross-origin and fail (economycandy.com, 2026-12-11: status 0).
                landed = urlsplit(page.url)
                if f"{landed.scheme}://{landed.netloc}" != origin:
                    root = api_root(f"{landed.scheme}://{landed.netloc}", rest_route)
                return root, headers.get("nonce") or headers.get("x-wc-store-api-nonce") or ""
        raise StopBeforePayment("the store's cart API isn't open")

    async def _to_checkout(self, page, origin: str, recipe: dict) -> None:
        for url in [recipe.get("woo_checkout"), f"{origin}/checkout/"]:
            if not url:
                continue
            response = await page.goto(url, wait_until="domcontentloaded", timeout=25000)
            if response is not None and response.status in (403, 429):
                raise Blocked(response.status, "its checkout page")
            await check_walls(page)
            await self._guest_gate(page)
            with contextlib.suppress(Exception):
                await page.wait_for_selector(CHECKOUT_FORM, timeout=8000)
                return
        # playbooks/woocommerce.md: the checkout path varies; the cart's own button knows it.
        await page.goto(f"{origin}/cart/", wait_until="domcontentloaded", timeout=25000)
        link = page.get_by_role("link", name=PROCEED).first
        if not await link.count():
            raise StopBeforePayment("couldn't find the store's checkout page")
        await link.click(timeout=5000)
        await self._guest_gate(page)
        await page.wait_for_selector(CHECKOUT_FORM, timeout=10000)

    async def _guest_gate(self, page) -> None:
        for role in ("button", "link"):
            with contextlib.suppress(Exception):
                gate = page.get_by_role(role, name=GUEST).first
                if await gate.count() and await gate.is_visible():
                    await gate.click(timeout=5000)
                    with contextlib.suppress(Exception):
                        await page.wait_for_selector(CHECKOUT_FORM, timeout=8000)
                    return

    def final(self, prices: Prices) -> bool:
        return prices.complete() and (prices.shipping_cents is not None or not self._ship_row)

    _ship_row = True

    _root = ""
    _api_read = (0.0, None)

    async def read_prices(self, page) -> Prices:
        """The checkout page's own totals; while Woo is visibly recomputing, nothing yet. A checkout whose totals
        this can't read (chocolatenecessities.com, 2026-12-11: unreadable for 12 s at pre-stage and 8 s at Pay,
        "no total could be read") falls back to the page's text total, then to the same session's cart total
        from the Store API (read at most every 2 s)."""
        raw = await page.evaluate(TOTALS_JS)
        if await page.evaluate(BUSY_JS):
            return Prices()  # Woo is recomputing (forms.py BUSY_JS)
        self._ship_row = bool(raw.get("shipRow"))
        prices = page_prices(raw)
        if prices.complete():
            return prices
        text_total = await self._text_total(page)
        if text_total is not None:
            return Prices(prices.subtotal_cents, prices.shipping_cents, prices.tax_cents, text_total)
        return await self._api_total(page)

    async def _text_total(self, page) -> int | None:
        from everything_checkout.legacy.agent_pay.totals import TotalUnknown, named_total

        with contextlib.suppress(Exception):
            text = await page.evaluate("() => document.body ? document.body.innerText : ''")
            lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
            with contextlib.suppress(TotalUnknown):
                total = named_total(lines, "")
                return None if total is None else int(round(total * 100))
        return None

    async def _api_total(self, page) -> Prices:
        if not self._root:
            return Prices()
        loop = asyncio.get_running_loop()
        at, last = self._api_read
        if last is not None and loop.time() - at < 2:
            return last
        answer = await self._call(page, self._root + "/cart")
        prices = api_prices(answer.get("data")) if answer.get("status") == 200 else Prices()
        self._api_read = (loop.time(), prices)
        return prices

    async def card_boxes(self, page, store_host: str) -> dict:
        loop = asyncio.get_running_loop()
        end, nudge = loop.time() + self.card_wait_s, loop.time() + 2
        while loop.time() < end:
            with contextlib.suppress(card_mod.CardBoxesNotFound):
                return await card_mod.find_boxes(page, store_host)
            if loop.time() > nudge:
                nudge = loop.time() + 4
                await choose_card_method(page)
                await open_stripe_card_row(page)
            await asyncio.sleep(0.2)
        methods: list = []
        with contextlib.suppress(Exception):
            methods = await page.evaluate(PAY_METHODS_JS)
        if methods and all(PAYPAL_ONLY.search(m) for m in methods):
            # navigator.py PAYPAL_ONLY / PAYPAL_ONLY_HERE (sewingpatternheaven.com, eephusleague.com): no card way.
            raise CannotBuy("this store takes PayPal only at checkout (no card option), so nothing was typed")
        raise card_mod.CardBoxesNotFound("the card fields didn't show on the checkout")

    async def preflight(self, page) -> str:
        """After the card, before the press: the store's terms box ticked, Stripe Link's save box off."""
        with contextlib.suppress(Exception):
            await page.evaluate(TERMS_JS)
        await untick_link_save(page)
        return ""

    async def pay_button_ready(self, page) -> bool:
        with contextlib.suppress(Exception):
            button = page.locator(ORDER_BUTTON).first
            return await button.is_visible() and await button.is_enabled()
        return False

    async def press_order(self, page) -> None:
        await page.locator(ORDER_BUTTON).first.click(timeout=5000, no_wait_after=True)

    async def outcome(self, page, cap_ms: int = 90000) -> tuple[str, str]:
        loop = asyncio.get_running_loop()
        end = loop.time() + cap_ms / 1000
        while loop.time() < end:
            if found := RECEIVED.search(urlsplit(page.url).path):
                return "placed", found.group(1)
            with contextlib.suppress(Exception):
                if errors := await page.evaluate(ERRORS_JS):
                    return "unclear", "the store showed: " + errors[0][:160]
            await asyncio.sleep(0.25)
        return "unclear", "no order-received page appeared after Place order"
