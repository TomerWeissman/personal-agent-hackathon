"""BigCommerce (Stencil): a Tier 1 style route through the store's own storefront API, then the generic walk.

The survey (docs/store-timings.md) showed the generic walker reaching Square's card frame on 2 of 2
BigCommerce stores, slowly (20 to 33 s) because of the email, shipping and billing Continue steps. BigCommerce's
own checkout page is a client of the storefront API (/api/storefront/carts, /checkouts/<id>/billing-address,
/consignments), the same calls its checkout script makes from the page with the shopper's cookies. So, from
inside the product page (same cookies, no extra client):

1. the cart: POST /api/storefront/carts with the page's product id (input[name=product_id], as the old
   navigator's add form posts it), or, when the product has required options, the page's own add button
   (generic walk: first available choice, Add to cart) and then GET /api/storefront/carts for its id;
2. billing address with the email, one consignment with the shipping address and the cheapest rate that is not
   a pickup (the old engine's step_choices rule), which already gives subtotal, shipping, tax and grand total;
3. /checkout opens on the payment step with the card frame; the generic walk takes it from there (Continue
   only if a step is still open), reads the page's total and stops at the card boxes.

Anything that fails before the card falls through to the plain generic walk on the same page (recorded in
the run's notes and in recipe_facts), and from there to GenericStuck for the old engine's handling. The API
is used only to build the cart and set the address and rate, as the checkout page itself does; the order is
only ever placed by the engine's one press on the page's own button (never an API order).
"""

import contextlib
from urllib.parse import urljoin

from everything_checkout.engine.identity import ensure_own_product
from everything_checkout.engine.models import Order
from everything_checkout.stores.base import Staged
from everything_checkout.stores.generic import OPTIONS_JS, Generic, GenericStuck
from everything_checkout.stores.lookup import Blocked

STOREFRONT_JS = r"""async ({buyer, quantity, useCart}) => {
  const out = {steps: [], ok: false};
  const call = async (method, path, body) => {
    const t = performance.now();
    const r = await fetch(path, {method, credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'Accept': 'application/json'},
      body: body === undefined ? undefined : JSON.stringify(body)});
    out.steps.push([method + ' ' + path.split('?')[0].replace(/[0-9a-f-]{20,}/g, ':id'), r.status, Math.round(performance.now() - t)]);
    if (r.status === 403 || r.status === 429) { out.blocked = r.status; throw new Error('blocked'); }
    const text = await r.text(); let data = null; try { data = JSON.parse(text); } catch (e) {}
    return {status: r.status, data};
  };
  try {
    let cart;
    if (useCart) {
      const got = await call('GET', '/api/storefront/carts');
      cart = Array.isArray(got.data) ? got.data[0] : null;
    } else {
      const idBox = document.querySelector('form[data-cart-item-add] input[name="product_id"], input[name="product_id"]');
      const productId = idBox ? Number(idBox.value) : NaN;
      if (!productId) { out.why = 'no product id on the page'; return out; }
      const made = await call('POST', '/api/storefront/carts', {lineItems: [{quantity, productId}]});
      cart = made.data;
      if (made.status >= 400) { out.why = 'the store refused the cart (' + made.status + ')'; return out; }
    }
    if (!cart || !cart.id) { out.why = 'no cart'; return out; }
    const items = [...(cart.lineItems.physicalItems || []), ...(cart.lineItems.digitalItems || [])];
    const physical = (cart.lineItems.physicalItems || []).map(i => ({itemId: i.id, quantity: i.quantity}));
    const base = `/api/storefront/checkouts/${cart.id}`;
    const address = {firstName: buyer.first, lastName: buyer.last, address1: buyer.line1, address2: buyer.line2,
      city: buyer.city, stateOrProvinceCode: buyer.state, postalCode: buyer.zip, countryCode: 'US',
      phone: buyer.phone, email: buyer.email, company: '', customFields: []};
    const bill = await call('POST', `${base}/billing-address`, address);
    if (bill.status >= 400) { out.why = 'billing address refused (' + bill.status + ')'; return out; }
    let checkout = bill.data;
    if (physical.length) {
      const include = '?include=consignments.availableShippingOptions';
      let cons = await call('POST', base + '/consignments' + include, [{shippingAddress: address, lineItems: physical}]);
      if (cons.status >= 400) cons = await call('POST', base + '/consignments' + include, [{address, lineItems: physical}]);
      if (cons.status >= 400) { out.why = 'shipping address refused (' + cons.status + ')'; return out; }
      const consignment = (cons.data.consignments || [])[0];
      const pickup = /pick ?up|collect|in[- ]store|local/i;
      const rates = ((consignment && consignment.availableShippingOptions) || [])
        .filter(o => !pickup.test(`${o.description || ''} ${o.type || ''}`));
      if (!rates.length) { out.why = 'no shipping rate to this address'; out.noRates = true; return out; }
      const cheapest = rates.reduce((a, b) => (b.cost < a.cost ? b : a));
      const chose = await call('PUT', `${base}/consignments/${consignment.id}`, {shippingOptionId: cheapest.id});
      if (chose.status >= 400) { out.why = 'shipping rate refused (' + chose.status + ')'; return out; }
      checkout = chose.data;
      out.rate = cheapest.description || '';
    }
    const money = v => (typeof v === 'number' ? Math.round(v * 100) : null);
    out.currency = ((checkout.cart || {}).currency || {}).code || '';
    out.prices = {subtotal_cents: money(checkout.subtotal), shipping_cents: money(checkout.shippingCostTotal),
      tax_cents: money(checkout.taxTotal), total_cents: money(checkout.grandTotal)};
    out.items = items.length;
    out.ok = true;
    return out;
  } catch (e) { out.why = out.why || 'storefront call failed'; return out; }
}"""
OPTIONS_REQUIRED_JS = """() => !!document.querySelector('form[data-cart-item-add] [data-product-option-change] [required],'
  + ' form[data-cart-item-add] .form-field [required]')"""
IS_BIGCOMMERCE_JS = "() => !!(window.BCData || document.querySelector('form[data-cart-item-add]'))"


class BigCommerce(Generic):
    name = "bigcommerce"
    tier = "tier1"

    async def open_checkout(self, browser, order: Order, run, recipe: dict) -> Staged:
        known = dict((recipe or {}).get("generic") or {})
        if (recipe or {}).get("bigcommerce_api") == "failed":
            return await self._walk_only(
                browser, order, run, recipe, "the storefront route failed here before"
            )
        page = await browser.new_page()
        try:
            async with run.stage("product page"):
                await self._goto(page, order.product.url, "product page")
                await ensure_own_product(page, order)  # still the link's own product
            if not await page.evaluate(IS_BIGCOMMERCE_JS):
                raise GenericStuck("not a BigCommerce product page", "product page", page)
            use_cart = False
            if await page.evaluate(OPTIONS_REQUIRED_JS):
                async with run.stage("options and add to cart"):
                    await self._clear_layers(page)
                    with contextlib.suppress(Exception):
                        await page.evaluate(OPTIONS_JS)
                    if not await self._press_add(page):
                        raise GenericStuck('no "Add to cart" on the product page', "add to cart", page)
                    use_cart = True
            async with run.stage("cart, address and rate (storefront API)"):
                values = order.buyer.values()
                result = await page.evaluate(
                    STOREFRONT_JS, {"buyer": values, "quantity": order.quantity, "useCart": use_cart}
                )
            if result.get("blocked"):
                raise Blocked(result["blocked"], "the storefront API")
            self.facts["storefront_steps"] = [f"{m} {s} {ms}ms" for m, s, ms in result.get("steps", [])]
            if not result.get("ok"):
                if result.get("noRates"):
                    raise GenericStuck("the store has no shipping rate to this address", "shipping", page)
                run.note(f"BigCommerce storefront route: {result.get('why', 'failed')}; walking the checkout")
                self.facts["bigcommerce_api"] = "failed"
                await self._to_checkout(page, run, known)
                prices = await self._walk_steps(page, order, run)
                return Staged(order=order, page=page, handler=self, tier="generic", prices=prices)
            if result.get("currency") and result["currency"] != "USD":
                raise GenericStuck(f"the store prices in {result['currency']}", "total", page)
            self.facts["bigcommerce_api"] = "ok"
            if result.get("rate"):
                run.note(f"shipping: {result['rate'][:60]} (cheapest, never pickup)")
            async with run.stage("open checkout"):
                await self._goto(page, urljoin(page.url, "/checkout"), "checkout")
            prices = await self._walk_steps(page, order, run)
            return Staged(order=order, page=page, handler=self, tier=self.tier, prices=prices)
        except GenericStuck:
            raise
        except Blocked:
            with contextlib.suppress(Exception):
                await page.close()
            raise
        except Exception as error:
            raise GenericStuck(f"the walk stopped ({type(error).__name__})", "bigcommerce", page) from None

    async def _walk_only(self, browser, order: Order, run, recipe: dict, why: str) -> Staged:
        run.note(f"BigCommerce: {why}; generic walk")
        staged = await Generic.open_checkout(self, browser, order, run, recipe)
        staged.tier = "generic"
        return staged
