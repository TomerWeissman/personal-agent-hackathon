"""Ecwid (Lightspeed E-Series) and its Instant Site (*.company.site): a fast path before the generic walk.

Why (rotation 2026-12-13 00:35 UTC, swordfernstudios.company.site): the generic walk timed out on the product
page and the old engine's walk filled the address, then found Continue "can't be pressed". An Ecwid store is
one script-drawn app: its buttons and steps are drawn late, its pages change by script (hash or path), so a
walk that reads controls and presses them races the app. Ecwid gives every store page a public storefront
API (Ecwid.OnAPILoaded, Ecwid.Cart.addProduct / setCustomerEmail / setAddress / gotoCheckout, documented for
store developers), so this rung asks the store's own app, inside the page:

1. the product page loads (the store's own scripts, as a visitor's browser would);
2. once Ecwid's API is up, the cart is emptied and the item is added by its product id (the "-p<digits>" in
   the link), with the order's chosen options; if the store wants options we don't have, the product page's own
   form takes the first available choice and its own Add button is pressed (the generic walk's add);
3. the buyer's email and shipping address are handed to the cart (setCustomerEmail / setAddress), so the
   checkout opens prefilled; then Ecwid.Cart.gotoCheckout() opens the store's own checkout;
4. from there the generic walk goes step by step (delivery choice, Continue) to the payment step, where the card
   boxes are Ecwid's own card form (creditcardform.ecwid.com) or the processor's frames (engine/card.py).

Never a card here, never an order button: GenericStuck before any card when it can't go on, so the ladder
hands over to the generic walk and the old engine's walk. Old-engine lore kept: "Please specify your options"
(navigator.py), the sold-out badge, "the requested product is not available" (CannotBuy)."""

import asyncio
import contextlib
import logging
import re

from everything_checkout.engine.identity import ensure_own_product
from everything_checkout.engine.models import Order
from everything_checkout.stores.base import CannotBuy
from everything_checkout.stores.generic import OPTIONS_JS, Generic, GenericStuck
from everything_checkout.stores.options import choose_first_options

log = logging.getLogger(__name__)
PRODUCT_ID = re.compile(r"-p(\d{4,})(?:[/?#]|$)|[?&]product=(\d+)|/product/(\d{4,})", re.IGNORECASE)
API_WAIT_MS = 15000
CART_WAIT_MS = 10000
GONE = re.compile(r"requested product is not available|product (?:was )?not found", re.IGNORECASE)
SOLD_OUT_JS = r"""() => {
  const shown = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const badge = [...document.querySelectorAll('.details-product-purchase__sold-out, .product-details__sold-out')]
    .find(shown);
  return badge ? badge.innerText.replace(/\s+/g, ' ').trim().slice(0, 60) : '';
}"""
API_READY_JS = (
    """() => !!(window.Ecwid && window.Ecwid.Cart && typeof window.Ecwid.Cart.addProduct === 'function')"""
)
# One call into the store's own storefront API, answered by its callbacks (no polling inside the page).
ADD_JS = r"""async ({id, quantity, options}) => {
  const call = (fn, ...args) => new Promise(done => {
    try { fn(...args, (...r) => done(r)); } catch (e) { done(null); }
    setTimeout(() => done(null), 8000);
  });
  const cart = window.Ecwid.Cart;
  if (typeof cart.clear === 'function') await call(cart.clear.bind(cart));
  const result = await new Promise(done => {
    try {
      cart.addProduct({ id, quantity, options: options || {}, callback: (ok, product, now) =>
        done({ ok: !!ok, count: now ? (now.productsQuantity || 0) : 0 }) });
    } catch (e) { done({ ok: false, count: 0 }); }
    setTimeout(() => done({ ok: false, count: 0, slow: true }), 8000);
  });
  return result;
}"""
CART_COUNT_JS = r"""async () => new Promise(done => {
  try { window.Ecwid.Cart.get(cart => done(cart ? (cart.productsQuantity || 0) : 0)); } catch (e) { done(-1); }
  setTimeout(() => done(-1), 5000);
})"""
# The buyer's details for the checkout, through Ecwid's own setters where the store's API has them.
PREFILL_JS = r"""async ({email, address}) => {
  const cart = window.Ecwid.Cart, done = {};
  const set = (name, ...args) => new Promise(ok => {
    if (typeof cart[name] !== 'function') { done[name] = 'missing'; return ok(); }
    try { cart[name](...args, () => { done[name] = 'ok'; ok(); }, () => { done[name] = 'refused'; ok(); }); }
    catch (e) { done[name] = 'error'; ok(); }
    setTimeout(() => { done[name] = done[name] || 'slow'; ok(); }, 5000);
  });
  await set('setCustomerEmail', email);
  await set('setAddress', address);
  return done;
}"""
# The product's option groups as Ecwid draws them (.details-product-option blocks: a title, then a select, radio or
# size buttons, checkboxes, or a text/date/file box). The first available value of each choice group is picked,
# as the chat gate does for variants (rotation 2026-12-13: creatingwithd.company.site stopped on "Please specify
# your options"). `click` also selects them in the page's own form. Groups that want typing are named, not filled.
OPTIONS_READ_JS = r"""(click) => {
  const shown = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const bad = t => /sold out|out of stock|unavailable|choose|select|please/i.test(t || '');
  const out = {options: {}, typed: [], groups: 0};
  for (const block of document.querySelectorAll('.details-product-option, .product-details-module.details-product-option')) {
    if (!shown(block)) continue;
    const title = (block.querySelector('.details-product-option__title, .product-details-module__title') || {}).innerText || '';
    const name = title.replace(/\*/g, '').replace(/\s+/g, ' ').trim();
    if (!name) continue;
    out.groups++;
    const select = block.querySelector('select');
    if (select) {
      const opt = [...select.options].find(o => o.value && !o.disabled && !bad(o.text));
      if (opt) { out.options[name] = opt.text.replace(/\s+/g, ' ').trim();
        if (click) { Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(select, opt.value);
          select.dispatchEvent(new Event('change', {bubbles: true})); } }
      continue;
    }
    const radios = [...block.querySelectorAll('input[type=radio]')];
    if (radios.length) {
      if (radios.some(r => r.checked)) { const r = radios.find(r => r.checked); out.options[name] = r.value; continue; }
      const r = radios.find(r => !r.disabled && !bad(r.value) && !bad((r.closest('label') || {}).innerText));
      if (r) { out.options[name] = r.value; if (click) (r.closest('label') || r).click(); }
      continue;
    }
    if (block.querySelector('input[type=checkbox]')) continue;  // optional add-ons: left as the store has them
    if (/\*/.test(title) && block.querySelector('input[type=text], textarea, input[type=date], input[type=file]'))
      out.typed.push(name);
  }
  // A dropdown whose name lives in a hidden input beside it (creatingwithd.company.site, 2026-12-13: select +
  // input[name=Design], placeholder "Please choose" as a real value): name from the input, value from the select,
  // never the placeholder and, when another choice exists, never one that costs extra ("(+$5.50)").
  for (const area of document.querySelectorAll('[class*="product-options" i]')) {
    const names = [...area.querySelectorAll('input[name]:not([type=radio]):not([type=checkbox])')]
      .map(i => i.name).filter(n => n && !(n in out.options));
    const selects = [...area.querySelectorAll('select')];
    selects.forEach((select, i) => {
      const name = names[i]; if (!name) return;
      const real = [...select.options].filter(o => o.value && !o.disabled && !bad(o.text) && !bad(o.value));
      const plain = real.filter(o => !/\(\s*\+\s*\$/.test(o.text));
      const pick = (plain[0] || real[0]); if (!pick) return;
      out.options[name] = pick.value; out.groups++;
      if (click) { Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(select, pick.value);
        select.dispatchEvent(new Event('change', {bubbles: true})); }
    });
  }
  return out;
}"""
# Diagnosis only: the product form's option-like elements (class names, kinds, a few words each).
OPTIONS_DOM_JS = r"""() => [...document.querySelectorAll('[class*="option" i], select, input[type=radio], [role=radiogroup]')]
  .slice(0, 20).map(el => `${el.tagName.toLowerCase()}.${String(el.className || '').slice(0, 60)}`
    + ` "${(el.innerText || el.value || '').replace(/\s+/g, ' ').trim().slice(0, 40)}"`)"""
OPTIONS_WANTED = re.compile(
    r"please specify your options|please choose|select (?:an|the) option", re.IGNORECASE
)
FORM_WAIT_MS = 8000
UNPUBLISHED = re.compile(r"the website is not available|^\s*not available\s*\|", re.I)
# Option controls in Ecwid's product form (a dropdown or radios inside .details-product-options and the like).
FORM_OPTIONS_JS = r"""() => document.querySelectorAll('[class*="product-options" i] select, [class*="product-options" i] '
  + 'input[type=radio], .details-product-option select, .details-product-option input[type=radio]').length"""
# Diagnosis only: the product form's option controls and their values, and the cart line's options as Ecwid sees
# them (creatingwithd.company.site, 2026-12-13: the dropdown was chosen but the cart still wanted "Design").
FORM_STATE_JS = r"""async () => {
  const controls = [...document.querySelectorAll('[class*="product-options" i] select, [class*="product-options" i] input')]
    .map(el => `${el.tagName.toLowerCase()}[${el.name || ''}]=${el.type === 'radio' ? el.checked : el.value}`
      + (el.tagName === 'SELECT' ? ` of ${[...el.options].map(o => o.value + ':' + o.text.trim()).join('|')}` : ''));
  const cart = await new Promise(done => { try { window.Ecwid.Cart.get(c => done(c)); } catch (e) { done(null); }
    setTimeout(() => done(null), 3000); });
  const lines = cart && cart.items ? cart.items.map(i => ({options: i.options || i.selectedOptions || null,
    quantity: i.quantity})) : null;
  return {lines, controls: controls.map(c => c.slice(0, 160))};
}"""
CLEAR_CART_JS = r"""() => new Promise(done => {
  try { window.Ecwid.Cart.clear(() => done(true)); } catch (e) { done(false); }
  setTimeout(() => done(false), 5000);
})"""
FORM_DRAWN_JS = r"""() => !![...document.querySelectorAll('button, [role=button]')].find(b =>
  /add to (?:bag|cart|basket)|buy now|pre-?order/i.test(b.innerText || '') && (b.offsetWidth || b.offsetHeight))"""
# The cart's own words when an option is still missing: "Some required product options are not filled: <item>:
# <option>." (creatingwithd.company.site, 2026-12-13).
MISSING_OPTION = re.compile(r"required product options are not filled:\s*[^:]+:\s*([^.]+)\.", re.I)
GOTO_CHECKOUT_JS = r"""() => new Promise(done => {
  try { window.Ecwid.Cart.gotoCheckout(() => done(true)); } catch (e) { done(false); }
  setTimeout(() => done(true), 3000);
})"""


def product_id(url: str) -> int | None:
    found = PRODUCT_ID.search(url)
    if not found:
        return None
    return int(next(g for g in found.groups() if g))


def ecwid_address(order: Order) -> dict:
    buyer = order.buyer
    return {
        "name": buyer.name, "street": " ".join(p for p in (buyer.line1, buyer.line2) if p), "city": buyer.city,
        "countryCode": (buyer.country or "US").upper(), "postalCode": buyer.zip,
        "stateOrProvinceCode": buyer.state.upper(), "phone": buyer.phone,
    }  # fmt: skip


class Ecwid(Generic):
    tier = "ecwid"

    async def _to_cart(self, page, order: Order, run, known: dict) -> None:
        async with run.stage("product page"):
            await self._goto(page, order.product.url, "product page")
            if not await self._api_ready(page):
                said = (
                    await _safe(
                        page,
                        "() => (document.title + ' | ' + (document.body ? document.body.innerText : '')).slice(0, 4000)",
                    )
                    or ""
                )
                if UNPUBLISHED.search(said):
                    # oliviassoaps.company.site (2026-12-13): the Instant Site answers "The website is not available"
                    raise CannotBuy("the store's website is not available (its Instant Site is switched off)")
                raise GenericStuck("the store's Ecwid app didn't load", "product page", page)
            words = ""
            with contextlib.suppress(Exception):
                words = await page.evaluate(
                    "() => (document.body && document.body.innerText || '').slice(0, 4000)"
                )
            if GONE.search(words):
                raise CannotBuy("the store no longer sells this item (its page says it isn't available)")
            if sold := await _safe(page, SOLD_OUT_JS):
                raise CannotBuy(f'the item is sold out (the store shows "{sold}")')
            await ensure_own_product(page, order)
            await self._form_drawn(page)  # options are read only once the product form is on the page
        async with run.stage("add to cart"):
            pid = product_id(order.product.url) or _int(order.product.product_id)
            found = await _safe(page, OPTIONS_READ_JS, False) or {}
            if not found.get(
                "groups"
            ):  # diagnosis: what the product form looks like here (no buyer data yet)
                seen = await _safe(page, OPTIONS_DOM_JS)
                log.info("ecwid options: none read; the page shows %s", str(seen)[:800])
            if found.get("typed"):
                names = ", ".join(found["typed"][:3])
                raise CannotBuy(
                    f"the item needs something typed in ({names}), which a dry run doesn't fill in"
                )
            options = {**(found.get("options") or {}), **dict(order.options)}  # the order's own choices win
            if found.get("options"):
                run.note(f"Ecwid options: the first available choice in {len(found['options'])} group(s)")
            added = None
            form_options = await _safe(page, FORM_OPTIONS_JS) or 0
            if form_options and not found.get("options"):
                # creatingwithd.company.site (2026-12-13): a dropdown in the product form with no option block or
                # title to name it, so the API can't be told the choice: the page's own form chooses and adds.
                run.note(f"Ecwid form shows {form_options} option control(s): choosing in the form")
            elif pid:
                added = await _safe(page, ADD_JS, {"id": pid, "quantity": order.quantity, "options": options})
                log.info(
                    "ecwid api add: options %s -> %s", list(options)[:5], added
                )  # names only, never values typed
            if not (added and added.get("ok") and added.get("count", 0) >= 1):
                # The store wants choices we don't have (or no id): its own form, first available choice.
                run.note("Ecwid's cart call didn't take the item; using the product page's own Add button")
                await self._clear_layers(page)
                with contextlib.suppress(Exception):
                    clicked = await page.evaluate(OPTIONS_READ_JS, True)  # Ecwid's own option blocks
                    chosen = await page.evaluate(OPTIONS_JS)  # any plain form choices left
                    count = len((clicked or {}).get("options") or {}) + (chosen or 0)
                    if count:
                        run.note(f"chose the first available choice in {count} product option(s)")
                if not await self._press_add(page) and not await self._cart_has_item(page):
                    raise GenericStuck("the item didn't go into the cart", "add to cart", page)
            with contextlib.suppress(
                Exception
            ):  # diagnosis: what the form and Ecwid's own cart hold (no buyer data)
                log.info("ecwid after add: %s", str(await page.evaluate(FORM_STATE_JS))[:600])
            if not await self._cart_has_item(page):
                words = ""
                with contextlib.suppress(Exception):
                    words = await page.evaluate(
                        "() => (document.body && document.body.innerText || '').slice(0, 4000)"
                    )
                if OPTIONS_WANTED.search(words):
                    raise GenericStuck(
                        "the store still wants an option chosen that the page didn't offer",
                        "add to cart",
                        page,
                    )
                raise GenericStuck("the cart stayed empty after the add", "add to cart", page)
            self.facts["add"] = "ecwid api" if added and added.get("ok") else "ecwid form"

    async def _to_checkout(self, page, run, known: dict) -> None:
        await self._go_checkout(page, run)
        missing = MISSING_OPTION.search(
            await _safe(page, "() => (document.body && document.body.innerText || '').slice(0, 4000)") or ""
        )
        if missing:  # once: back to the product, its form drawn, the first available choice, the item again
            run.note(f'the cart still wants "{missing.group(1).strip()}": choosing it on the product page')
            await self._goto(page, self.product_url, "product page")
            if await self._api_ready(page):
                await self._form_drawn(page)
                await _safe(page, CLEAR_CART_JS)  # the line without its option goes; a fresh one comes
                found = await _safe(page, OPTIONS_READ_JS, True) or {}
                await choose_first_options(page)
                pid = product_id(self.product_url)
                if pid and found.get("options"):
                    await _safe(
                        page, ADD_JS, {"id": pid, "quantity": self.quantity, "options": found["options"]}
                    )
                else:  # the page's own form: its choice is made above, its own Add button adds
                    await self._clear_layers(page)
                    await self._press_add(page)
            await self._go_checkout(page, run)
            words = (
                await _safe(page, "() => (document.body && document.body.innerText || '').slice(0, 4000)")
                or ""
            )
            if again := MISSING_OPTION.search(words):
                raise GenericStuck(f'the store wants the option "{again.group(1).strip()}" chosen and its page '
                                   "didn't offer a choice we could make", "to checkout", page)  # fmt: skip

    async def _go_checkout(self, page, run) -> None:
        async with run.stage("to checkout"):
            filled = await _safe(page, PREFILL_JS, {"email": self.order_email, "address": self.order_address})
            if filled:
                run.note("Ecwid prefill: " + ", ".join(f"{k} {v}" for k, v in sorted(filled.items())))
            before = page.url
            await _safe(page, GOTO_CHECKOUT_JS)
            loop = asyncio.get_running_loop()
            end = loop.time() + CART_WAIT_MS / 1000
            while loop.time() < end and "checkout" not in page.url.lower():
                await page.wait_for_timeout(200)  # condition: the store's app has moved to its checkout
            if "checkout" not in page.url.lower() and page.url == before:
                raise GenericStuck("Ecwid's checkout didn't open", "to checkout", page)
            with contextlib.suppress(Exception):
                await page.wait_for_load_state("domcontentloaded", timeout=10000)

    async def open_checkout(self, browser, order: Order, run, recipe: dict):
        self.product_url, self.quantity = order.product.url, order.quantity
        self.order_email = order.buyer.email
        self.order_address = ecwid_address(order)
        return await super().open_checkout(browser, order, run, recipe)

    async def _form_drawn(self, page) -> bool:
        """creatingwithd.company.site (2026-12-13): Ecwid's API was up before its product form was drawn, so no
        option was read and the cart later said "Some required product options are not filled: ...: Design"."""
        loop = asyncio.get_running_loop()
        end = loop.time() + FORM_WAIT_MS / 1000
        while loop.time() < end:
            if await _safe(page, FORM_DRAWN_JS):
                return True
            await page.wait_for_timeout(250)  # condition: the store's app has drawn its product form
        return False

    async def _api_ready(self, page) -> bool:
        loop = asyncio.get_running_loop()
        end = loop.time() + API_WAIT_MS / 1000
        while loop.time() < end:
            if await _safe(page, API_READY_JS):
                return True
            await page.wait_for_timeout(250)  # condition: the store's own scripts have loaded
        return False

    async def _cart_has_item(self, page) -> bool:
        loop = asyncio.get_running_loop()
        end = loop.time() + 4
        while loop.time() < end:
            count = await _safe(page, CART_COUNT_JS)
            if isinstance(count, int) and count >= 1:
                return True
            await page.wait_for_timeout(250)
        return False


def _int(value) -> int | None:
    with contextlib.suppress(TypeError, ValueError):
        return int(value)
    return None


async def _safe(page, script: str, arg=None):
    with contextlib.suppress(Exception):
        return await page.evaluate(script, arg) if arg is not None else await page.evaluate(script)
    return None
