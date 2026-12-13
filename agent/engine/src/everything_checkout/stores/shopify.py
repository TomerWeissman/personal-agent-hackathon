"""Shopify, Tier 1: one page load. The cart permalink with checkout prefill lands on the one-page checkout
(/checkouts/cn/<token>/...) with contact and shipping address already in, shipping and tax computed.

Learned (old engine + live store.nonesuch.com, 2026-12-10):
- /cart/<variant>:<qty> carts exactly that variant; a variant Shopify won't sell that way lands on the home
  page with an empty cart (store.compassrecords.com): stop, never another variant.
- Items that need a selling plan (subscriptions) can't go through the permalink: stop.
- Prefill params checkout[email], checkout[shipping_address][...] fill email, names, address, city, zone,
  ZIP and phone (+1 217-555-0123). Only what is missing is filled, in one pass.
- marketing_opt_in is off by default; the "Text me"/"Save my information" boxes are unticked if on.
- Card fields: one iframe per field, iframe name card-fields-<field>-<id> on checkout.pci.shopifyinc.com
  (number, expiry, verification_value, name). Typed one after another: focus is page-wide.
- Order button #checkout-pay-button "Pay now\n$<total>"; the cost summary reads Subtotal, Shipping,
  Estimated taxes, Total USD $X.
- Success: /checkouts/cn/<token>/thank-you (or /thank_you, /orders/), "Thank you", "Confirmation #...".
"""

import asyncio
import contextlib
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

from everything_checkout.engine import card as card_boxes_mod
from everything_checkout.engine.fill import fill_once
from everything_checkout.engine.identity import ensure_own_product
from everything_checkout.engine.models import Order, Prices
from everything_checkout.engine.payment_choice import choose_card_method
from everything_checkout.safety import scrub
from everything_checkout.stores.base import (
    MONEY,
    CannotBuy,
    Handler,
    Staged,
    StopBeforePayment,
    check_walls,
    money,
)
from everything_checkout.stores.lookup import Blocked

ON_CHECKOUT = re.compile(r"/checkouts?/")
THANK_YOU = re.compile(r"/thank[-_]you|/orders/|/thank_you", re.I)
SUMMARY_JS = "() => document.body ? document.body.innerText : ''"
NOT_YET = re.compile(
    r"Calculat|Enter (?:your |a )?shipping address|calculated at next step|view available shipping methods",
    re.I,
)
TAX_LABEL = re.compile(r"Estimated taxes|\nTaxes?\s*\n", re.I)
SHIPS_JS = "() => !!document.querySelector('input[name=address1], [autocomplete~=address-line1]')"
FIELD_FRAMES = ("number", "expiry", "verification_value")
CREATES_ACCOUNT = re.compile(r"agree to create a shop account", re.I)
# Forked from checkout_worker/shop_optin.py UNTICK_SHOP_SAVE_JS: only a control that can't send the form
# (a checkbox input, or a role=checkbox/switch that is not a submit button).
UNTICK_SHOP_SAVE_JS = r"""() => {
  const SAVE = /save my information for a faster checkout/i;
  let unticked = 0;
  for (const box of document.querySelectorAll('input[type=checkbox], [role=checkbox], [role=switch]')) {
    const ticked = box.tagName === 'INPUT' ? box.checked : box.getAttribute('aria-checked') === 'true';
    const label = (box.labels && box.labels[0] && box.labels[0].innerText) || box.getAttribute('aria-label')
      || (box.closest('label') || {}).innerText || '';
    const safe = box.tagName === 'INPUT' ? box.type === 'checkbox'
      : box.tagName !== 'BUTTON' || (box.getAttribute('type') || '').toLowerCase() === 'button';
    if (ticked && safe && SAVE.test(label)) { box.click(); unticked++; }
  }
  return unticked;
}"""
# Diagnosis only: what toggles the page has (tag, role, state, label words), no values.
TOGGLES_JS = r"""() => [...document.querySelectorAll('input[type=checkbox], [role=checkbox], [role=switch]')]
  .map(b => [b.tagName.toLowerCase(), b.getAttribute('role') || b.type || '',
    b.tagName === 'INPUT' ? String(b.checked) : String(b.getAttribute('aria-checked')),
    ((b.labels && b.labels[0] && b.labels[0].innerText) || b.getAttribute('aria-label')
      || (b.closest('label') || {}).innerText || '').replace(/\s+/g, ' ').slice(0, 50)].join(' '))
  .slice(0, 8)"""
SAVE_INFO = re.compile(r"save my information for a faster checkout", re.I)
SHOP_OPT_IN = re.compile(r"agree to create a shop account|save my information for a faster checkout", re.I)
NOT_NOW = re.compile(r"^\s*not now\s*$", re.I)
PAY_WORDS = re.compile(r"\bpay\b|place order|complete order|buy now|submit", re.I)
# A "Not now" that can only dismiss: <button type="button"> or a link outside any form, within four parents
# of the opt-in's own words (forked from shop_optin.py SAFE_NOT_NOW_JS).
SAFE_NOT_NOW_JS = r"""el => {
  const button = el.tagName === 'BUTTON';
  if (button && (el.getAttribute('type') || '').toLowerCase() !== 'button') return false;
  if (!button && (el.tagName !== 'A' || el.closest('form'))) return false;
  const words = /agree to create a shop account|save my information for a faster checkout/i;
  let node = el.parentElement;
  for (let up = 0; node && up < 4; up++, node = node.parentElement) {
    if (words.test(node.innerText || '')) return true;
  }
  return false;
}"""
ERROR_JS = """() => [...document.querySelectorAll('[role=alert], [id*="error" i], .notice--error')]
  .map(e => e.innerText.trim()).filter(Boolean).slice(0, 3)"""


# Ported from the old engine (legacy/navigator.py and walls.py, named per constant). Dead ends end the purchase
# with the store's own words; no other method can get past them.
NO_SHIPPING = re.compile(  # navigator.py NO_SHIPPING (hanjigifts.com, B's gate 2026-12-11)
    r"not available for delivery|shipping not available|can(?:no|')t be shipped to the selected address"
    r"|not (?:currently )?available in your region|doesn.t ship to|does not ship to|no shipping (?:rates|options) "
    r"(?:are )?available|isn.t available for (?:your|this) (?:address|location)",
    re.IGNORECASE,
)
STORE_ERROR = re.compile(  # navigator.py STORE_ERROR (nepacrafts.com)
    r"there was a problem with our checkout|couldn.t load the checkout|technical issue on our end",
    re.IGNORECASE,
)
CHECKOUT_LOCALE = re.compile(  # navigator.py SHOPIFY_CHECKOUT_LOCALE
    r"^(/checkouts/(?:cn|c)/[^/]+/)([a-z]{2})(-[a-z]{2})?/?$", re.IGNORECASE
)
CART_DETAILS_FIRST = re.compile(  # navigator.py CART_DETAILS_FIRST (milkbarstore.com): the old walk goes back
    r"(?:not selected|haven.t selected|select) an? (?:arrival|delivery) date.{0,40}back to (?:the|your) cart"
    r"|must go back to (?:the|your) cart",
    re.IGNORECASE,
)
NEXT_STEP = re.compile(r"^\s*continue to (?:shipping|payment)(?: method)?\s*$", re.IGNORECASE)
CART_HOME = (  # navigator.py SHOPIFY_CART_HOME
    "the store's cart link for this item went to its home page with nothing in the cart (the store won't "
    "sell this item that way), so nothing was added"
)
NOT_USD = "the store prices this in {code}, not US dollars, for a US buyer; only USD works for now"
NO_SHIP_HERE = (
    'This store doesn\'t ship to the {country} (its checkout says "{words}"). Nothing was added to pay.'
)


def said(pattern: re.Pattern, text: str) -> str:
    found = pattern.search(text or "")
    return " ".join(found.group(0).split())[:80] if found else ""


# The checkout recalculates through its own GraphQL calls (Proposal): a total read while one is in flight, or
# less than RECALC_QUIET_S after the last, may still lack its tax (puravidabracelets.com: $11.47 shown, $12.99
# A total that holds still with no shipping line while the address form is there is not the full price: the
# rate is still loading (ugmonk.com, 2026-12-11: $13.23 shown after 4 s, $23.42 with $9.24 shipping at pay).
SHIPPING_GRACE_MS = 8000
# at Pay). The old engine read the total once the page had settled (navigator.py settle, prototype totals.py).
RECALC = re.compile(r"graphql|proposal", re.I)
RECALC_QUIET_S = 1.0  # only for a summary with no tax information at all
# navigator.py SHOPIFY_CURRENCY_JS / _refuse_shopify_currency: the storefront's own currency for this visitor.
CURRENCY_JS = """() => (window.Shopify && window.Shopify.currency && typeof window.Shopify.currency.active === 'string')
  ? window.Shopify.currency.active : ''"""
# navigator.py SHOPIFY_PRODUCT_JS, as a lookup: the store's own <handle>.js fetched from inside its page (the
# browser's session), else the page's ShopifyAnalytics meta (lindsayletters.com: no product data without one).
PRODUCT_JS = r"""async () => {
  if (!(window.Shopify && window.Shopify.shop)) return null;
  const path = location.pathname.replace(/\/$/, '');
  if (/\/products\//.test(path)) {
    try { const r = await fetch(path + '.js', {credentials: 'same-origin'});
      if (r.ok) return {js: await r.json(), currency: (Shopify.currency || {}).active || ''}; } catch (e) {}
  }
  const meta = window.ShopifyAnalytics && window.ShopifyAnalytics.meta && window.ShopifyAnalytics.meta.product;
  return meta ? {meta, currency: (Shopify.currency || {}).active || ''} : null;
}"""


COUNTRY_NAMES = {"US": "United States", "CA": "Canada", "GB": "United Kingdom"}


async def forget_store_cookies(page, origin: str) -> None:
    """Clears this store's cookies (its domain and subdomains) in the run's browser context, nothing else."""
    host = (urlsplit(origin).hostname or "").lower()
    base = host[4:] if host.startswith("www.") else host
    if not base:
        return
    with contextlib.suppress(Exception):
        await page.context.clear_cookies(domain=re.compile(r"(^|\.)" + re.escape(base) + "$"))


def us_market_url(url: str) -> str:
    """The link with Shopify's localization parameters for the US market (country and currency)."""
    parts = urlsplit(url)
    query = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in ("country", "currency")
    ]
    query += [("country", "US"), ("currency", "USD")]
    return parts._replace(query=urlencode(query)).geturl()


# Shopify's own localization form (the theme's country picker posts it): the US market for this visitor.
LOCALIZE_US_JS = r"""async () => {
  const body = new URLSearchParams({form_type: 'localization', utf8: '✓', _method: 'put',
    country_code: 'US', return_to: location.pathname});
  const r = await fetch('/localization', {method: 'POST', body, credentials: 'same-origin', redirect: 'manual'});
  return r.status;
}"""


def prefill_url(origin: str, variant_id: str, quantity: int, buyer) -> str:
    params = {
        "checkout[email]": buyer.email,
        "checkout[shipping_address][first_name]": buyer.first_name,
        "checkout[shipping_address][last_name]": buyer.last_name,
        "checkout[shipping_address][address1]": buyer.line1,
        "checkout[shipping_address][address2]": buyer.line2,
        "checkout[shipping_address][city]": buyer.city,
        "checkout[shipping_address][province]": buyer.state,
        "checkout[shipping_address][zip]": buyer.zip,
        # The country by name: "US" was sometimes left empty (puravidabracelets.com, store.nonesuch.com).
        "checkout[shipping_address][country]": COUNTRY_NAMES.get(buyer.country.upper(), buyer.country),
        "checkout[shipping_address][phone]": buyer.phone,
    }
    params = {key: value for key, value in params.items() if value}
    return f"{origin}/cart/{int(variant_id)}:{int(quantity)}?{urlencode(params)}"


def parse_summary(text: str) -> Prices:
    """Shopify's cost summary, from the page's text."""
    prices = Prices()
    if found := re.search(r"Subtotal[^\n$]{0,30}\n?\s*" + MONEY, text):  # also "Subtotal · 1 item"
        prices.subtotal_cents = money(found.group(1))
    if found := re.search(r"\nShipping\s*\n\s*(FREE|Free|" + MONEY[:-1] + r"))", text):
        prices.shipping_cents = 0 if found.group(1).lower() == "free" else money(found.group(1))
    total = re.search(r"\nTotal\s*\n?\s*(?:[A-Z]{3}\s*\n?\s*)?" + MONEY, text)
    if total:
        prices.total_cents = money(total.group(1))
    # A tax amount sits between its label and the Total line, never after it (tentree.com and
    # electricbargainstores.com, 2026-12-11: with no tax amount shown, the Total was read as the tax).
    before_total = text[: total.start()] if total else text
    if (
        found := re.search(
            r"(?:Estimated taxes|\nTaxes?)[^\n$]*\n?(?:[^\n$]*\n){0,2}\s*" + MONEY, before_total
        )
    ) or (found := re.search(r"Including\s*" + MONEY + r"\s*in taxes", text, re.I)):
        prices.tax_cents = money(found.group(1))
    if found := re.search(r"\nTotal\s*\n?\s*([A-Z]{3})\s", text):
        prices.currency = found.group(1)
    return prices


class Shopify(Handler):
    name = "shopify"
    tier = "tier1"
    _tax_label = False
    _inflight = 0
    _last_recalc = 0.0

    def _watch(self, page) -> None:
        """Counts the checkout's own recalculation calls (same site, GraphQL or Proposal)."""
        host = ""

        def same_site(request) -> bool:
            nonlocal host
            host = host or (urlsplit(page.url).hostname or "")
            return (urlsplit(request.url).hostname or "") == host and bool(RECALC.search(request.url))

        def started(request) -> None:
            if same_site(request):
                self._inflight += 1
                self._last_recalc = time.monotonic()

        def ended(request) -> None:
            if same_site(request):
                self._inflight = max(0, self._inflight - 1)
                self._last_recalc = time.monotonic()

        page.on("request", started)
        page.on("requestfinished", ended)
        page.on("requestfailed", ended)

    def _settled(self, prices: Prices) -> bool:
        """Event-driven: once the checkout's last recalculation response is in (nothing in flight), a summary that
        shows its tax (an amount, or "Including $X in taxes") is final at once. Only a summary with no tax
        information at all waits a short quiet window (tax may still be on its way: puravidabracelets.com)."""
        if self._inflight:
            return False
        return prices.tax_cents is not None or time.monotonic() - self._last_recalc >= RECALC_QUIET_S

    async def open_checkout(self, browser, order: Order, run, recipe: dict) -> Staged:
        product = order.product
        variant = order.variant or (product.variants[0] if product.variants else None)
        if variant is None or not variant.available:
            raise StopBeforePayment("that option is sold out")
        start = await self._checkout_url(order, variant, run)
        page = await browser.new_page()
        self._watch(page)
        async with run.stage(self.open_stage):
            response = await page.goto(start, wait_until="commit")
            if response is not None and response.status in (403, 429):
                await page.close()
                raise Blocked(response.status, "the cart link")
            with contextlib.suppress(Exception):
                await page.wait_for_url(ON_CHECKOUT, timeout=15000)
            await self._walls(page)
            path = urlsplit(page.url).path
            if path in ("", "/"):
                raise CannotBuy(CART_HOME)
            if not ON_CHECKOUT.search(path):
                # Say where it landed (semanticspaper.com, 2026-12-11: a sold-out item, a cart app or a market
                # rule all look the same otherwise); the store's own words come from _dead_ends when it has any.
                words = ""
                with contextlib.suppress(Exception):
                    words = " ".join((await page.evaluate(SUMMARY_JS) or "").split())[:80]
                raise StopBeforePayment(
                    f"the store's cart link didn't open a checkout (landed on {path[:60]}"
                    + (f': "{words}"' if words else "")
                    + "; nothing was added)"
                )
            await self._in_english(page, run)
            await page.wait_for_selector("input[name=email], input[name=address1]", timeout=15000)
        async with run.stage("check prefill, fill the rest"):
            report = await fill_once(page.main_frame, order.buyer.values())
            if report["missed"]:
                run.note(f"prefill missed {', '.join(report['missed'])}; filled in one pass")
            if report["lost"]:
                raise StopBeforePayment(f"the checkout didn't keep: {', '.join(report['lost'])}")
            if not await self.untick_shop_save(page, may_press=True):
                run.note(
                    "Shop account opt-in stayed on; Pay will stop before Place order. "
                    + scrub(await self._where_account_words(page), order.buyer.values().values())
                )
        async with run.stage("shipping and tax"):
            await self._next_steps(page, run)
            prices = await self.wait_prices(page)
            if not prices.complete():
                await self._dead_ends(page, order)
                raise StopBeforePayment("the checkout never showed a total")
            if prices.shipping_cents is None:
                await self._dead_ends(page, order)
                raise StopBeforePayment("the shipping rate never loaded, so the full price isn't known")
        if prices.currency and prices.currency != "USD":
            prices = await self._in_us_dollars(page, order, run, prices)
        return Staged(order=order, page=page, handler=self, tier=self.tier, prices=prices)

    open_stage = "open checkout (cart link + prefill)"

    async def _checkout_url(self, order: Order, variant, run) -> str:
        """Where the checkout opens: the cart permalink with the buyer prefilled (stores/ucp.py: a UCP checkout's
        continue_url instead)."""
        return prefill_url(order.product.origin, variant.id, order.quantity, order.buyer)

    async def _in_us_dollars(self, page, order: Order, run, prices: Prices) -> Prices:
        """The cart link alone left the checkout in the store's own currency (cca-bookstore.com: CAD). As the old
        engine did (product page first, navigator.py _refuse_shopify_currency, then the cart link from the
        page's own origin): the store's cookies are forgotten, the product page is opened asking Shopify for the
        US market (?country=US&currency=USD, Shopify's own localization parameters), and if it still isn't US
        dollars, Shopify's /localization form is posted for the US once. Only then the cart link again, from
        the origin the product page landed on (a market domain, as the old engine used page.url)."""
        async with run.stage("currency for a US buyer"):
            await forget_store_cookies(page, order.product.origin)
            await page.goto(us_market_url(order.product.url), wait_until="domcontentloaded", timeout=25000)
            await self._walls(page)
            await ensure_own_product(page, order)  # still the link's own product
            code = await self._currency(page)
            run.note(f"currency: product page with the US market asked: {code or 'not shown'}")
            if code and code != "USD":
                status = None
                with contextlib.suppress(Exception):
                    status = await page.evaluate(LOCALIZE_US_JS)
                    await page.reload(wait_until="domcontentloaded", timeout=25000)
                code = await self._currency(page)
                run.note(f"currency: after the /localization form ({status}): {code or 'not shown'}")
                if code and code != "USD":
                    raise CannotBuy(NOT_USD.format(code=code))
            landed = urlsplit(page.url)
            origin = f"{landed.scheme}://{landed.netloc}" if landed.netloc else order.product.origin
            variant = order.variant or order.product.variants[0]
            await page.goto(
                prefill_url(origin, variant.id, order.quantity, order.buyer),
                wait_until="commit",
            )
            await page.wait_for_url(ON_CHECKOUT, timeout=15000)
            await page.wait_for_selector("input[name=email], input[name=address1]", timeout=15000)
            await fill_once(page.main_frame, order.buyer.values())
            again = await self.wait_prices(page)
            run.note(
                f"currency: checkout from {landed.netloc or 'the link'}: {again.currency or 'not shown'}"
            )
        if not again.complete() or (again.currency and again.currency != "USD"):
            raise CannotBuy(NOT_USD.format(code=again.currency or prices.currency))
        run.note(f"the checkout opened in {prices.currency}; reopened in USD via the US market")
        return again

    async def _currency(self, page) -> str:
        with contextlib.suppress(Exception):
            return str(await page.evaluate(CURRENCY_JS) or "")
        return ""

    async def _walls(self, page) -> None:
        await check_walls(page)

    async def _in_english(self, page, run) -> None:
        """navigator.py _shopify_checkout_in_english: our summary reader needs the English labels."""
        parts = urlsplit(page.url)
        found = CHECKOUT_LOCALE.match(parts.path)
        if not found or found[2].lower() == "en":
            return
        run.note(f"reopened the checkout in English (it was {found[2].lower()})")
        with contextlib.suppress(Exception):
            await page.goto(
                parts._replace(path=f"{found[1]}en{found[3] or '-us'}").geturl(), wait_until="commit"
            )

    async def _next_steps(self, page, run) -> None:
        """A three-page Shopify checkout (information, shipping, payment) shows "Calculated at next step"
        until its Continue buttons are pressed (navigator.py CONTINUE / _next_control). Only these step
        buttons, by their whole name; the order button ("Pay now", "Complete order") never matches."""
        for _ in range(2):
            with contextlib.suppress(Exception):
                button = page.get_by_role("button", name=NEXT_STEP).first
                if not await button.count() or not await button.is_visible():
                    return
                before = page.url
                run.note("three-page checkout: " + " ".join((await button.inner_text()).split()))
                await button.click(timeout=5000)
                with contextlib.suppress(Exception):
                    await page.wait_for_function("u => location.href !== u", arg=before, timeout=10000)
                continue
            return

    async def _dead_ends(self, page, order) -> None:
        """No total: say why when the page does (navigator.py NO_SHIPPING, STORE_ERROR)."""
        text = ""
        with contextlib.suppress(Exception):
            text = await page.evaluate(SUMMARY_JS)
        if words := said(NO_SHIPPING, text):
            country = {"US": "United States"}.get(order.buyer.country.upper(), order.buyer.country)
            raise CannotBuy(NO_SHIP_HERE.format(country=country, words=words))
        if said(CART_DETAILS_FIRST, text):
            # Not a dead end: the cart asks for a delivery date first. The old walk's _back_to_the_cart_if_asked
            # handles it, so the ladder hands over at once instead of waiting.
            raise StopBeforePayment("the checkout sends the buyer back to the cart for delivery details")
        if words := said(STORE_ERROR, text):
            raise CannotBuy(f'the store\'s checkout showed its own error ("{words}"), so nothing was added')

    def final(self, prices: Prices) -> bool:
        """Shopify: the total is final only once the shipping line has a value (sightglasscoffee.com,
        2026-12-11: the total was read as $2.00 before the $5.00 shipping rate loaded), and a tax line that is
        shown has its amount (puravidabracelets.com: $11.78 read before tax settled, $12.99 at pay)."""
        tax_pending = self._tax_label and prices.tax_cents is None
        return (
            prices.complete()
            and prices.shipping_cents is not None
            and not tax_pending
            and self._settled(prices)
        )

    async def wait_prices(self, page, cap_ms: int = 10000, partial_after_ms: int = 4000) -> Prices:
        prices = await super().wait_prices(page, cap_ms, partial_after_ms)
        if prices.complete() and prices.shipping_cents is None:
            prices = await super().wait_prices(page, SHIPPING_GRACE_MS, partial_after_ms=SHIPPING_GRACE_MS)
        return prices

    async def read_prices(self, page) -> Prices:
        text = await page.evaluate(SUMMARY_JS)
        if NOT_YET.search(text):
            return Prices()
        prices = parse_summary(text)
        self._tax_label = bool(TAX_LABEL.search(text))
        if prices.complete() and prices.shipping_cents is None and not await page.evaluate(SHIPS_JS):
            prices.shipping_cents = 0  # no shipping address form: nothing ships (digital goods)
        return prices

    async def card_boxes(self, page, store_host: str) -> dict:
        try:
            await page.wait_for_selector('iframe[name^="card-fields-number"]', state="attached", timeout=4000)
        except Exception:
            # No card frames yet: another payment method (PayPal, Shop Pay) may be chosen. Pick the card one
            # (engine/payment_choice.py, forked from the old engine) and wait again. Never presses Pay.
            await choose_card_method(page)
        for field in FIELD_FRAMES:
            await page.wait_for_selector(
                f'iframe[name^="card-fields-{field}"]', state="attached", timeout=12000
            )
        found: dict = {}
        loop = asyncio.get_running_loop()
        end = loop.time() + 10
        while loop.time() < end:
            with contextlib.suppress(card_boxes_mod.CardBoxesNotFound):
                found = await card_boxes_mod.find_boxes(page, store_host)
                break
            await asyncio.sleep(0.1)
        if not found:
            raise card_boxes_mod.CardBoxesNotFound("the card fields didn't load")
        return found

    async def _frame_text(self, frame) -> str:
        with contextlib.suppress(Exception):
            return str(await frame.evaluate(SUMMARY_JS) or "")
        return ""

    async def creates_account(self, page) -> bool:
        for frame in page.frames:
            if CREATES_ACCOUNT.search(await self._frame_text(frame)):
                return True
        return False

    async def _press_not_now(self, frame) -> bool:
        for role in ("button", "link"):
            with contextlib.suppress(Exception):
                match = frame.get_by_role(role, name=NOT_NOW)
                for index in range(await match.count()):
                    control = match.nth(index)
                    words = f"{await control.get_attribute('aria-label') or ''} {await control.inner_text()}"
                    if not await control.is_visible() or PAY_WORDS.search(words):
                        continue
                    if await control.evaluate(SAFE_NOT_NOW_JS):
                        await control.click(timeout=5000)
                        return True
        return False

    async def untick_shop_save(self, page, may_press: bool = True) -> bool:
        """Turns Shop's opt-in off in every frame that shows it: its save box, then (only with `may_press`,
        so never once the card is in) a safe "Not now". True when no frame says paying creates an account
        (forked from checkout_worker/shop_optin.py turn_off_shop_save)."""
        acted = False
        for frame in page.frames:
            if not SHOP_OPT_IN.search(await self._frame_text(frame)):
                continue
            acted = True
            with contextlib.suppress(Exception):
                await frame.evaluate(UNTICK_SHOP_SAVE_JS)
            with contextlib.suppress(Exception):
                box = frame.get_by_role("checkbox", name=SAVE_INFO)
                if await box.count() == 1 and await box.is_checked(timeout=2000):
                    await box.uncheck(timeout=3000)
            if may_press and CREATES_ACCOUNT.search(await self._frame_text(frame)):
                await self._press_not_now(frame)
        if not acted:
            return True  # no frame shows the opt-in: nothing to wait for
        await page.wait_for_timeout(750)
        return not await self.creates_account(page)

    async def _where_account_words(self, page) -> str:
        """Diagnosis: which frame shows the words, and the words around them (no buyer values)."""
        found = []
        for frame in page.frames:
            text = await self._frame_text(frame)
            if hit := CREATES_ACCOUNT.search(text):
                around = text[max(0, hit.start() - 120) : hit.end() + 60].replace("\n", " / ")
                found.append(f"{urlsplit(frame.url).hostname}: ...{around}...")
        return " || ".join(found)[:600]

    async def before_card(self, page) -> bool:
        return await self.untick_shop_save(page, may_press=True)

    async def needs_dismiss(self, page) -> bool:
        return await self.creates_account(page)

    async def preflight(self, page) -> str:
        """Before the press: Shopify's "Save my information" would create a Shop account for the person."""
        if await self.untick_shop_save(page, may_press=False):
            return ""
        toggles: list[str] = []
        for frame in page.frames:
            with contextlib.suppress(Exception):
                host = urlsplit(frame.url).hostname or frame.url[:20]
                toggles += [f"{host}: {t}" for t in await frame.evaluate(TOGGLES_JS)]
        where = await self._where_account_words(page)
        return (
            "paying would create a Shop account for the person and its box stayed on (toggles: "
            + (" | ".join(toggles) or "none")
            + "; words: "
            + (where or "none")
            + ")"
        )

    async def pay_button_ready(self, page) -> bool:
        with contextlib.suppress(Exception):
            button = page.locator("#checkout-pay-button")
            return await button.is_visible(timeout=3000) and await button.is_enabled(timeout=3000)
        return False

    async def press_order(self, page) -> None:
        await page.locator("#checkout-pay-button").click(timeout=5000, no_wait_after=True)

    async def outcome(self, page, cap_ms: int = 90000) -> tuple[str, str]:
        loop = asyncio.get_running_loop()
        end = loop.time() + cap_ms / 1000
        while loop.time() < end:
            if THANK_YOU.search(urlsplit(page.url).path):
                number = ""
                with contextlib.suppress(Exception):
                    text = await page.evaluate("() => document.body.innerText.slice(0, 3000)")
                    if found := re.search(r"(?:Order|Confirmation)\s*#?\s*([A-Z0-9]{4,20})", text):
                        number = found.group(1)
                return "placed", number
            with contextlib.suppress(Exception):
                errors = await page.evaluate(ERROR_JS)
                if errors and any(re.search(r"card|declin|payment|invalid", e, re.I) for e in errors):
                    return "unclear", "the store showed: " + errors[0][:160]
            await asyncio.sleep(0.2)
        return "unclear", "no confirmation page appeared after Pay now"


async def browser_product(browser, url: str):
    """A Shopify product read in the warm browser when the no-browser lookups found nothing (lindsayletters.com):
    the store's own <handle>.js from inside its page, else ShopifyAnalytics.meta (navigator.py SHOPIFY_PRODUCT_JS)."""
    from everything_checkout.stores.base import check_walls
    from everything_checkout.stores.lookup import LeadsElsewhere, NotFound, _shopify_product

    title = ""

    page = await browser.new_page()
    try:
        response = await page.goto(url, wait_until="domcontentloaded", timeout=25000)
        if response is not None and response.status in (403, 429):
            raise Blocked(response.status, "its product page")
        await check_walls(page)
        from everything_checkout.engine.identity import leads_elsewhere

        if why := leads_elsewhere(url, getattr(page, "url", url)):
            raise LeadsElsewhere(why)
        found = await page.evaluate(PRODUCT_JS)
        content = "" if found else await page.content()
        with contextlib.suppress(Exception):
            title = await page.title()
    finally:
        with contextlib.suppress(Exception):
            await page.close()
    if not found:
        # Not a Shopify page: its own product data from the rendered page (JSON-LD, else price meta tags).
        from everything_checkout.stores.lookup import (
            detect_platform,
            parse_json_ld,
            product_from_json_ld,
            product_from_meta,
        )

        html = content
        platform = detect_platform(html)
        item = parse_json_ld(html)
        product = (
            product_from_json_ld(url, item, platform) if item else product_from_meta(url, html, platform)
        )
        if product is None:
            missing = NotFound("the page has no product data to read the price from")
            missing.title = title  # the unpriced product's name (engine/runner.py _browser_or_unpriced)
            raise missing
        product.lookup = "browser page"
        return product
    if found.get("js"):
        product = _shopify_product(url, found["js"], True, "browser .js")
    else:
        meta = found["meta"]
        data = {"id": meta.get("id"), "title": (meta.get("variants") or [{}])[0].get("name", "").split(" - ")[0],
                "options": [], "variants": [{"id": v.get("id"), "title": v.get("public_title") or "",
                                             "price": v.get("price"), "available": True}
                                            for v in meta.get("variants") or []]}  # fmt: skip
        product = _shopify_product(url, data, True, "browser meta")
    if found.get("currency"):
        product.currency = found["currency"]
    return product
