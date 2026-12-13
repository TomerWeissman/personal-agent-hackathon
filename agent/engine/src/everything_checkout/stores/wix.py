"""Wix Stores: the fast path for Wix (a rung before the generic walk and the old engine's walk).

The survey (docs/store-timings.md) saw Wix fail 3 of 3 the same way: Add to Cart pressed, the cart stayed
empty. The old engine had already learned why and what to do; ported from release/dec10-speed
checkout_worker/navigator.py, named per piece:

- Is it Wix: WIX_PAGE_JS (generator meta or static.parastorage.com scripts).
- Pressed too early: Wix draws "Add to Cart" in its server render and wires it up only once its scripts have
  loaded, so an early press sends nothing (`_pressed_too_early`, EARLY_PRESS_WAIT_MS; communitygarden.org,
  evolvelab.io, fieldstoneoutdoors.com, 2026-12-09). Here the press waits for the condition first (the page's
  load event and the button enabled), and one more press is allowed only when the first sent no cart call, the
  page stayed put and the cart shows nothing, so the item can't go in twice.
- An option not chosen: Wix writes "Select Size" in [data-hook="errormessagewrapper-message"] or a
  [data-hook="fieldset-error"], or marks [data-hook="dropdown-base"][data-dropdown-base-error="true"]
  (OPTION_NEEDED_JS, weirdohbirds.com, tachclothing.com, mellbtheauthor.online, 2026-11-30). Here the first
  available choice of each Wix dropdown and option box is taken before the press, as the old dry run took the
  first in-stock option.
- The cart: Wix's cart page is /cart-page and its bare /checkout (no checkout id) always says "We couldn't
  load the checkout" (`_go_to_cart`), so the way to the checkout is the side cart's or the cart page's own
  Checkout button.
- Store-side dead ends, raised as CannotBuy so the ladder stops instead of walking again: "We couldn't load
  the checkout ... technical issue on our end" (STORE_ERROR), "not currently available in your region"
  (NO_SHIPPING), a Bookings service page (WIX_BOOKING).
- Card boxes with nothing on them but words beside them (prototype browser.py `_boxes_by_nearby_words`,
  NEARBY_WORDS_JS, LABELS, OTHER_CARD), only in frames card.may_hold_card allows (the store's site or
  wixapps.net, prototype card_frames.py).

Everything after the cart is the generic walk (stores/generic.py): one evaluate per step, condition waits,
never an order button pressed during the walk, GenericStuck before any card when it can't go on.
"""

import asyncio
import contextlib
import logging
import re
from urllib.parse import urljoin, urlsplit

from everything_checkout.engine import card as card_mod
from everything_checkout.engine.identity import ensure_own_product
from everything_checkout.engine.models import Order
from everything_checkout.stores.base import CannotBuy, Staged
from everything_checkout.stores.generic import (
    ADD_TO_CART,
    CHECKOUT,
    CONTROLS_JS,
    PICK,
    VIEW_CART,
    Generic,
    GenericStuck,
    _order_args,
    log_add_candidates,
)
from everything_checkout.stores.lookup import Blocked
from everything_checkout.stores.options import choose_first_options

WIX_PAGE_JS = """() => !!document.querySelector('meta[name="generator"][content^="Wix" i]')
  || [...document.scripts].some(s => /static\\.parastorage\\.com/.test(s.src || ''))"""
WIX_BOOKING = re.compile(r"/service-page/|/book-online\b|/booking-calendar/", re.IGNORECASE)
STORE_ERROR = re.compile(
    r"couldn.t load the checkout|technical issue on our end|internal server error|^\W*something went wrong\W*$",
    re.IGNORECASE | re.MULTILINE,
)
NO_SHIPPING = re.compile(
    r"not available for delivery|shipping not available|can(?:no|')t be shipped to the selected address"
    r"|not (?:currently )?available in your region",
    re.IGNORECASE,
)
SOLD_OUT = re.compile(r"^\W*(?:out of stock|sold out|notify when available)\W*$", re.IGNORECASE)
EARLY_PRESS_WAIT_MS = 8000
ADD_SHOWS_S = 6.0  # how long the product page may take to show its own Add to Cart (hammerstep, 2026-12-13)
log = logging.getLogger(__name__)
CART_PATH = "/cart-page"
MIN_ORDER = re.compile(r"only (?:deliver|ship|accept|take)s? orders? (?:over|above|of at least) \$\s?(\d[\d,]*(?:\.\d\d)?)|"
                       r"minimum order (?:amount |value )?(?:is |of )?\$\s?(\d[\d,]*(?:\.\d\d)?)", re.I)  # fmt: skip
CART_COUNT_JS = r"""() => {
  const badge = document.querySelector('[data-hook="cart-icon-button"] [data-hook="items-count"],'
    + ' [data-hook="cart-widget-items-count"], [data-hook="LineItemDataHooks.QuantityBadge"]');
  const n = badge ? parseInt(badge.textContent.replace(/\D/g, '') || '0', 10) : 0;
  const lines = document.querySelectorAll('[data-hook="cart-widget-item"], [data-hook="CartItemDataHook.root"],'
    + ' [data-hook="product-line-item"]').length;
  return Math.max(n, lines);
}"""
# Wix's option pickers are drawn, not native: a dropdown button that opens a list of options, and boxes in a
# fieldset (colour swatches, text boxes). The first one that can be bought in each, as the old dry run did.
CHOOSE_BOXES_JS = r"""() => { let chosen = 0;
  const groups = document.querySelectorAll('[data-hook="product-options"] fieldset, [data-hook="color-picker"],'
    + ' [data-hook="product-options-swatch"]');
  for (const group of groups) {
    const items = [...group.querySelectorAll('input[type=radio], [role=radio], [data-hook*="item" i] button')];
    if (!items.length || items.some(i => i.checked || i.getAttribute('aria-checked') === 'true')) continue;
    const ok = items.find(i => !i.disabled && i.getAttribute('aria-disabled') !== 'true'
      && !/out of stock|unavailable/i.test(i.getAttribute('aria-label') || ''));
    if (ok) { (ok.labels && ok.labels[0] ? ok.labels[0] : ok).click(); chosen++; }
  }
  return chosen; }"""
OPTION_NEEDED_JS = r"""() => {
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const found = [];
  const wixErrors = '[data-hook="errormessagewrapper-message"], [data-hook="fieldset-error"]';
  for (const el of document.querySelectorAll(wixErrors)) {
    const text = el.textContent.replace(/\s+/g, ' ').trim();
    if (shown(el) && text.length < 60 && /^(?:select|choose|please)\b/i.test(text)) found.push(text);
  }
  for (const el of document.querySelectorAll('[data-hook="dropdown-base"][data-dropdown-base-error="true"]'))
    if (shown(el)) found.push(`Select ${el.getAttribute('aria-label') || 'an option'}`);
  return [...new Set(found)].slice(0, 5);
}"""
PAGE_TEXT_JS = "() => document.body ? document.body.innerText.slice(0, 6000) : ''"

# --- card boxes by the words beside them (prototype agent_pay/browser.py) ---
LABELS = {
    "number": r"card\s*(?:number|num\b|no\b|#)|^\W*(?:credit |debit )?card\W*$",
    "expiry": r"^(?!.*(?:month|year)).*(?:expir|\bexp\b|valid (?:thru|through|until)|mm\s*\/\s*yy)",
    "code": r"security (?:code|number)|\bcvc\b|\bcvv2?\b|\bcsc\b|verification (?:code|value)",
}
OTHER_CARD = r"gift|reward|loyalty|member|coupon|voucher|promo|certificate|store credit"
NEARBY_MARK = "data-ec-card-role"
NEARBY_JS = r"""({labels, other, mark}) => {
  const OTHER = new RegExp(other, 'i');
  document.querySelectorAll(`[${mark}]`).forEach(el => el.removeAttribute(mark));
  const boxes = [...document.querySelectorAll(
    'input:not([type]), input[type=text], input[type=tel], input[type=number], input[type=password]')];
  const live = el => { const b = el.getBoundingClientRect(); return b.width > 2 && b.height > 2
    && getComputedStyle(el).visibility !== 'hidden'; };
  const nearby = el => { let at = el;
    for (let up = 0; up < 3 && at; up++, at = at.parentElement) {
      let before = at.previousSibling;
      while (before && !before.textContent.trim()) before = before.previousSibling;
      if (before) { const words = (before.innerText || before.textContent).trim();
        return words.length <= 40 ? words : ''; } }
    return ''; };
  const found = {};
  for (const [role, src] of Object.entries(labels)) {
    const LABEL = new RegExp(src, 'i');
    const box = boxes.find(el => live(el) && !el.hasAttribute(mark) && LABEL.test(nearby(el)) && !OTHER.test(nearby(el)));
    if (box) { box.setAttribute(mark, role); found[role] = true; }
  }
  return found;
}"""


# Wix renders with React: once its scripts hydrate the page, the add button (or a parent a few levels up)
# carries React props with a click handler. Before that the button is server-drawn and a press sends nothing
# (navigator `_pressed_too_early`). A plain onclick counts too.
WIRED_JS = r"""({pick, mark}) => {
  const el = document.querySelector(`[${pick}="${mark}"]`);
  if (!el || el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
  const handler = p => p && ['onClick', 'onMouseDown', 'onPointerDown', 'onPointerUp', 'onMouseUp']
    .some(k => typeof p[k] === 'function');
  for (let n = el, i = 0; n && i < 5; n = n.parentElement, i++) {
    if (typeof n.onclick === 'function') return true;
    for (const key of Object.keys(n))
      if ((key.startsWith('__reactProps') || key.startsWith('__reactEventHandlers')) && handler(n[key])) return true;
  }
  return false;
}"""
CONTROL_NAMES_JS = r"""() => [...document.querySelectorAll('button, a[href], [role=button]')]
  .map(el => (el.getAttribute('aria-label') || el.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 40))
  .filter(Boolean).slice(0, 60)"""
CART_LINK_JS = r"""() => { const a = [...document.querySelectorAll('a[href]')].map(a => a.getAttribute('href'))
  .find(h => /\/cart(?:-page)?(?:[?#]|$)/i.test(h || '')); return a || ''; }"""


def site_base(url: str) -> str:
    """The site's own path prefix: a free Wix site lives under /<site name>/ (luckybunnyllc.wixsite.com/luckybunny/
    product-page/..., rotation 2026-12-13), so its cart page is /luckybunny/cart-page, not /cart-page."""
    path = urlsplit(url).path
    if "/product-page/" in path:
        return path.split("/product-page/")[0].rstrip("/")
    if (urlsplit(url).hostname or "").endswith(".wixsite.com"):
        first = [part for part in path.split("/") if part][:1]
        return "/" + first[0] if first else ""
    return ""


def cart_page_url(product_url: str, link: str = "") -> str:
    """The store's own cart link when the page has one, else the site's /cart-page under its prefix."""
    if link:
        return urljoin(product_url, link)
    parts = urlsplit(product_url)
    return f"{parts.scheme}://{parts.netloc}{site_base(product_url)}{CART_PATH}"


async def _safe_cart_link(page) -> str:
    with contextlib.suppress(Exception):
        return await page.evaluate(CART_LINK_JS)
    return ""


def is_store_error(text: str) -> str:
    found = STORE_ERROR.search(text)
    return found.group(0) if found else ""


def no_shipping(text: str) -> str:
    found = NO_SHIPPING.search(text)
    return found.group(0) if found else ""


# houseofsuppliez.com (2026-12-11): POST /_api/cart-v2/v2/carts/current/add-line-items on the store's host.
ADD_CALL = re.compile(
    r"add[-_]?to[-_]?cart|addtocart|add[-_]?(?:line[-_]?)?items?\b|/cart/add|lineitems", re.IGNORECASE
)
# Wix's own analytics posts name the shopper's clicks ("addToCart") whether or not the cart took anything:
# hydrascapestickers.com's first press was taken for the add that way (2026-12-11). Never an add call.
ANALYTICS_HOSTS = ("frog.wix.com", "panorama.wixapps.net", "engage.wixapps.net")


def _post_path(request) -> str:
    with contextlib.suppress(Exception):
        parts = urlsplit(request.url)
        return f"{parts.hostname}{parts.path}"[:90]
    return ""


def _post_recorder(posts: list[str]):
    def record(request) -> None:
        if request.method == "POST":
            posts.append(_post_path(request))

    return record


def _is_add_call(request) -> bool:
    """Wix's own add call: a POST whose address or operation names adding to the cart (the GraphQL
    storefront's addToCart, or the eCom cart's add-to-cart). Page-load cart reads don't count."""
    if request.method != "POST":
        return False
    host = urlsplit(request.url).hostname or ""
    if any(host == h or host.endswith("." + h) for h in ANALYTICS_HOSTS):
        return False
    body = ""
    with contextlib.suppress(Exception):
        body = (request.post_data or "")[:2000]
    return bool(ADD_CALL.search(request.url) or ADD_CALL.search(body))


class Wix(Generic):
    name = "wix"
    tier = "tier1"

    async def open_checkout(self, browser, order: Order, run, recipe: dict) -> Staged:
        page = await browser.new_page()
        try:
            async with run.stage("product page"):
                await self._goto(page, order.product.url, "product page")
                await ensure_own_product(page, order)  # still the link's own product
                if WIX_BOOKING.search(urlsplit(page.url).path):
                    raise CannotBuy("the link is a Wix booking page for an appointment, not an item for sale")
                if not await page.evaluate(WIX_PAGE_JS):
                    raise GenericStuck("not a Wix page", "product page", page)
            async with run.stage("options and add to cart (after Wix's scripts load)"):
                await self._clear_layers(page)
                await self._add_when_wired(page, run)
            async with run.stage("to checkout"):
                await self._to_wix_checkout(page)
            await self._store_side_stops(page)
            prices = await self._walk_steps(page, order, run)
            return Staged(order=order, page=page, handler=self, tier=self.tier, prices=prices)
        except (GenericStuck, CannotBuy):
            raise
        except Blocked:
            with contextlib.suppress(Exception):
                await page.close()
            raise
        except Exception as error:  # a Playwright error's text can quote typed values: kind only
            raise GenericStuck(f"the walk stopped ({type(error).__name__})", "wix", page) from None

    async def _add_when_wired(self, page, run) -> None:
        """navigator `_pressed_too_early`: the press waits for Wix's scripts (load event, button enabled);
        a second press only if the first sent no cart call, the page stayed and the cart is still empty."""
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("load", timeout=EARLY_PRESS_WAIT_MS)
        chosen = await self._choose_options(page)
        if chosen:
            run.note(f"chose the first available choice in {chosen} Wix product option(s)")
        for attempt in (1, 2):
            controls = await self._controls(page, [("add", ADD_TO_CART)])
            add = controls["found"].get("add")
            loop = asyncio.get_running_loop()
            until = loop.time() + ADD_SHOWS_S
            while not add and loop.time() < until:  # a late-drawn or fading-in button (condition, capped)
                await page.wait_for_timeout(250)
                add = (await self._controls(page, [("add", ADD_TO_CART)]))["found"].get("add")
            if not add:
                text = await page.evaluate(PAGE_TEXT_JS)
                if any(SOLD_OUT.search(line) for line in text.splitlines()):
                    raise CannotBuy("the item is out of stock at the store")
                await log_add_candidates(page)
                raise GenericStuck('no "Add to Cart" on the Wix product page', "add to cart", page)
            wired_ms = await self._wait_until_wired(page, add["mark"])
            self.facts[f"wired_before_press_{attempt}"] = wired_ms
            before = page.url
            posts: list[str] = []
            listener = _post_recorder(posts)
            page.on("request", listener)
            sent = asyncio.ensure_future(
                page.wait_for_event("requestfinished", _is_add_call, timeout=EARLY_PRESS_WAIT_MS)
            )
            await self._press(page, add["mark"])
            done, _ = await asyncio.wait({sent}, timeout=EARLY_PRESS_WAIT_MS / 1000)
            with contextlib.suppress(Exception):
                page.remove_listener("request", listener)
            # Diagnosis for the next port: which POSTs the press sent (paths only, no bodies or values).
            self.facts[f"posts_after_press_{attempt}"] = sorted(
                {p for p in posts if p and "frog.wix" not in p}
            )[:12]
            if done and not sent.exception():
                self.facts["add"] = f"press {attempt}"
                return
            sent.cancel()
            if needed := await page.evaluate(OPTION_NEEDED_JS):
                raise GenericStuck(
                    f"the item needs a choice the walk couldn't make ({needed[0]})", "options", page
                )
            if page.url != before or await page.evaluate(CART_COUNT_JS) > 0:
                self.facts["add"] = f"press {attempt}"
                return
            if wired_ms is None:  # no ready signal on this page: the old engine's wait, network quiet
                with contextlib.suppress(Exception):
                    await page.wait_for_load_state("networkidle", timeout=EARLY_PRESS_WAIT_MS)
        raise GenericStuck("Add to Cart sent nothing twice (cart still empty)", "add to cart", page)

    async def _wait_until_wired(self, page, mark: str) -> int | None:
        """The condition the old engine's fixed wait stood for: Wix has wired the add button (its React props
        carry a click handler, or the element has one) and it isn't turned off. Polled, capped. Returns the ms
        waited, or None when the page never showed the signal (then the press goes ahead as before)."""
        loop = asyncio.get_running_loop()
        start = loop.time()
        while loop.time() - start < EARLY_PRESS_WAIT_MS / 1000:
            with contextlib.suppress(Exception):
                if await page.evaluate(WIRED_JS, {"pick": PICK, "mark": mark}):
                    return int((loop.time() - start) * 1000)
            await asyncio.sleep(0.1)
        return None

    async def _choose_options(self, page) -> int:
        chosen = await choose_first_options(page)  # plain dropdowns and radio groups (shared step)
        with contextlib.suppress(Exception):
            chosen += await page.evaluate(CHOOSE_BOXES_JS)
        openers = page.locator(
            '[data-hook="product-options"] [data-hook="dropdown-base"], '
            '[data-hook="product-options-dropdown"] [data-hook="dropdown-base"]'
        )
        with contextlib.suppress(Exception):
            for index in range(min(await openers.count(), 4)):
                opener = openers.nth(index)
                if (await opener.get_attribute("data-selected-value") or "").strip():
                    continue
                await opener.click(timeout=3000)
                option = page.locator('[data-hook="dropdown-option"]:not([aria-disabled="true"])').first
                await option.wait_for(state="visible", timeout=3000)
                await option.click(timeout=3000)
                chosen += 1
        return chosen

    async def _to_wix_checkout(self, page) -> None:
        """The side cart's Checkout or View Cart (Wix draws its side cart in a frame of its own), else the
        store's own cart link or /cart-page and its Checkout; never the bare /checkout (`_go_to_cart`)."""
        self.facts["frames"] = sorted({urlsplit(f.url).hostname or "" for f in page.frames})[:10]
        loop = asyncio.get_running_loop()
        end = loop.time() + 6
        while "/checkout" not in urlsplit(page.url).path and loop.time() < end:
            if await self._press_in_any_frame(page, [("checkout", CHECKOUT), ("cart", VIEW_CART)]):
                with contextlib.suppress(Exception):
                    await page.wait_for_url(lambda u: "/checkout" in u or "/cart" in u, timeout=8000)
                if "/cart" in urlsplit(page.url).path:
                    break
                continue
            await page.wait_for_timeout(250)  # poll: the side cart slides in after the add call
        if "/checkout" not in urlsplit(page.url).path:
            if "/cart" not in urlsplit(page.url).path:
                link = await _safe_cart_link(page)
                self.facts["cart_link"] = link
                await self._goto(page, cart_page_url(page.url, link), "cart page")
            end = loop.time() + 10
            while loop.time() < end and "/checkout" not in urlsplit(page.url).path:
                if await self._press_in_any_frame(page, [("checkout", CHECKOUT)]):
                    with contextlib.suppress(Exception):
                        await page.wait_for_url(lambda u: "/checkout" in u, timeout=10000)
                    break
                await page.wait_for_timeout(250)  # poll: Wix draws its cart page after load
        if "/checkout" not in urlsplit(page.url).path:
            with contextlib.suppress(
                Exception
            ):  # diagnosis: the cart page's words and controls (no buyer data yet)
                self.facts["cart_page"] = urlsplit(page.url).path
                self.facts["cart_text"] = " ".join((await page.evaluate(PAGE_TEXT_JS)).split())[:400]
                self.facts["cart_controls"] = await page.evaluate(CONTROL_NAMES_JS)
            if least := MIN_ORDER.search(self.facts.get("cart_text") or ""):
                # luckybunnyllc.wixsite.com (2026-12-13): "We only deliver orders over $50.00" and no checkout button
                raise CannotBuy(
                    f"the store only takes orders over ${least.group(1) or least.group(2)}, more than this item"
                )
            facts = {k: self.facts.get(k) for k in ("cart_link", "cart_page", "cart_text", "cart_controls")}
            log.info(
                "wix stuck at the cart: %s", facts
            )  # store facts only (paths, button names), no buyer data
            raise GenericStuck(
                f"the Wix cart page ({self.facts.get('cart_page') or 'side cart'}) had no way to its checkout "
                "(cart empty?)",
                "to checkout",
                page,
            )
        self.facts["checkout"] = (
            "cart page" if "/cart" in (self.facts.get("cart_link") or "") else "side cart"
        )
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("load", timeout=15000)

    async def _press_in_any_frame(self, page, kinds) -> bool:
        """The step words in the main page or in a Wix frame on the store's site or wixapps.net."""
        site = card_mod._site(urlsplit(page.url).hostname or "")
        for frame in page.frames:
            host = urlsplit(frame.url).hostname or ""
            if frame is not page.main_frame and not (
                card_mod._site(host) == site or host.endswith("wixapps.net") or host.endswith("wix.com")
            ):
                continue
            with contextlib.suppress(Exception):
                args = {"kinds": [[k, p.pattern] for k, p in kinds], "pick": PICK, **_order_args()}
                found = (await frame.evaluate(CONTROLS_JS, args))["found"]
                pick = next((found[k] for k, _ in kinds if k in found), None)
                if pick:
                    await frame.locator(f'[{PICK}="{pick["mark"]}"]').first.click(timeout=8000)
                    self.facts["checkout_from"] = "main page" if frame is page.main_frame else host
                    return True
        return False

    async def _store_side_stops(self, page) -> None:
        text = ""
        with contextlib.suppress(Exception):
            text = await page.evaluate(PAGE_TEXT_JS)
        if words := is_store_error(text):
            raise CannotBuy(f'the store\'s checkout showed its own error ("{words}") and went no further')
        if words := no_shipping(text):
            raise CannotBuy(f'the store doesn\'t ship to the US address (its checkout says "{words}")')

    async def _boxes_now(self, page, host: str) -> dict:
        with contextlib.suppress(card_mod.CardBoxesNotFound, Exception):
            return await self._nearby_boxes(page, host, await super()._boxes_now(page, host))
        return {}

    async def card_boxes(self, page, store_host: str) -> dict:
        """The usual finder first; then Wix's boxes named only by the words beside them."""
        if found := await self._boxes_now(page, store_host):  # either finder, without the long waits
            return found
        with contextlib.suppress(card_mod.CardBoxesNotFound):
            return await super().card_boxes(page, store_host)
        return await self._nearby_boxes(page, store_host, {})

    async def _nearby_boxes(self, page, store_host: str, found: dict) -> dict:
        if {"number", "expiry", "code"} <= found.keys():
            return found
        found = {}
        for frame in page.frames:
            if not card_mod.may_hold_card(frame, store_host):
                continue
            with contextlib.suppress(Exception):
                roles = await frame.evaluate(
                    NEARBY_JS, {"labels": LABELS, "other": OTHER_CARD, "mark": NEARBY_MARK}
                )
                for role in roles:
                    if role not in found:
                        found[role] = [frame, frame.locator(f'[{NEARBY_MARK}="{role}"]').first]
        if not {"number", "expiry", "code"} <= found.keys():
            raise card_mod.CardBoxesNotFound("the card fields didn't show on the Wix payment step")
        return found
