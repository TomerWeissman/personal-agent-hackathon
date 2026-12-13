"""Squarespace, a fast platform handler (the method ladder's fast path for Squarespace stores).

Ported from the old engine (release/dec10-speed, checkout_worker/navigator.py), named per piece:
- The payment step's shape: Static.SQUARESPACE_CONTEXT, exactly one visible "Continue" under the card frame,
  and one "Purchase" already in the page but hidden in the collapsed review section (SQUARESPACE_PAY_STEP_JS,
  `_squarespace_buttons`, PRD-0026). Any other shape is not a pay step we press anything on.
- "Billing address same as shipping" ticked (SAME_AS_SHIPPING, SAME_AS_SHIPPING_BOX, `tick_same_as_shipping`).
- Continue scrolled to the bottom of the checkout column so the card frame stays in view
  (`_continue_at_the_bottom`).
- The item's own add button: Squarespace draws it as a div with role=button (.sqs-add-to-cart-button), which
  the generic walk didn't see as a button (elementarycoffee.co, 2026-12-11); a disabled, wordless one is sold
  out (navigator.py, the item's own add button turned off).
- Totals from the page's text (prototype agent_pay/totals.py, used as is).
After the card: Continue opens the review page, then Purchase is pressed once (real orders only; a dry run
stops before either). Never an API order.
"""

import asyncio
import collections
import contextlib
import logging
import re
from urllib.parse import urlsplit

from everything_checkout.engine import card as card_mod
from everything_checkout.engine.fill import fill_address_elements, fill_once, stripe_address_frames
from everything_checkout.engine.identity import ensure_own_product
from everything_checkout.engine.models import Order, Prices
from everything_checkout.engine.payment_choice import untick_link_save
from everything_checkout.stores.base import (
    CannotBuy,
    Handler,
    Staged,
    StopBeforePayment,
    StuckAtCheckout,
    check_walls,
)
from everything_checkout.stores.lookup import Blocked
from everything_checkout.stores.options import choose_first_options, still_wants_options

log = logging.getLogger(__name__)


def human_check_refused(page, held: dict, network: list) -> bool:
    """The store's hCaptcha refused the automated browser: hCaptcha frames on the page, and "try again" in the
    frames or a 4xx from the store's own checkout API."""
    captcha = any(
        "hcaptcha.com" in (urlsplit(getattr(f, "url", "") or "").hostname or "") for f in page.frames
    )
    if not captcha:
        return False
    said = any(TRY_AGAIN.search(text or "") for text in held.get("frames") or [])
    refused = any(re.match(r"4\d\d \S*commerce-checkout", line) for line in network)
    return said or refused


def watch_network(page, into) -> None:
    """Failed requests and error answers while the checkout is walked, as "status host/path" (no query, no body:
    never a typed value). For diagnosis: Stripe's Address Element says "Please try again" with no reason on the
    page (notespiremusic.com, relicblade.com, 2026-12-13)."""

    def where(url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.hostname or ''}{parts.path}"[:120]

    def failed(request) -> None:
        with contextlib.suppress(Exception):
            into.append(f"failed {where(request.url)} ({(request.failure or '')[:40]})")

    def answered(response) -> None:
        with contextlib.suppress(Exception):
            if response.status >= 400:
                into.append(f"{response.status} {where(response.url)}")

    with contextlib.suppress(Exception):
        page.on("requestfailed", failed)
        page.on("response", answered)


PAY_STEP_JS = r"""() => {
  const ctx = (window.Static && window.Static.SQUARESPACE_CONTEXT) || window.SQUARESPACE_CONTEXT;
  const shown = el => { const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const words = el => (el.textContent || el.value || '').replace(/\s+/g, ' ').trim();
  const buttons = [...document.querySelectorAll('button, input[type=submit]')];
  const go = buttons.filter(b => shown(b) && /^continue$/i.test(words(b)));
  const steps = buttons.filter(b => shown(b) && /^\W*(?:continue|next|proceed)(?: to (?:shipping|delivery|payment|billing|review)(?: (?:method|address|details|info(?:rmation)?))?)?\W*$/i.test(words(b)));
  const names = buttons.filter(shown).map(words).filter(Boolean).slice(0, 8);
  const order = buttons.filter(b => /^purchase$/i.test(words(b)));
  return {squarespace: !!ctx, go: go.length === 1 ? words(go[0]) : '', goCount: go.length,
    stepCount: steps.length, names,
    order: order.length === 1 && !shown(order[0]) ? words(order[0]) : ''};
}"""
ADD_BUTTON = ".sqs-add-to-cart-button, [data-add-to-cart], button.product-add-to-cart"
ADD_STATE_JS = """() => { const b = document.querySelector('.sqs-add-to-cart-button, [data-add-to-cart]');
  if (!b) return 'missing';
  const off = b.disabled || b.getAttribute('aria-disabled') === 'true' || b.classList.contains('disabled');
  return off && !b.innerText.trim() ? 'sold-out' : (off ? 'off' : 'ok'); }"""
SAME_AS_SHIPPING = re.compile(
    r"billing (?:address )?(?:is )?(?:the )?same as shipping|use shipping address", re.IGNORECASE
)
SAME_AS_SHIPPING_BOX = 'input[type=checkbox][name="useShippingAddress"]'
CONTINUE = re.compile(r"^\s*continue\s*$", re.IGNORECASE)  # the payment step's own button, exactly
# A step's way on: navigator.py CONTINUE (continue / next / proceed, "to shipping|payment|...", an arrow).
STEP_ON = re.compile(
    r"^\W*(?:continue|next|proceed)(?: to (?:shipping|delivery|payment|billing|review)"
    r"(?: (?:method|address|details|info(?:rmation)?))?)?\W*$",
    re.IGNORECASE,
)
PURCHASE = re.compile(r"^\s*purchase\s*$", re.IGNORECASE)
CHECKOUT_LINK = re.compile(r"^\s*(?:checkout|check out|proceed to checkout)\s*$", re.IGNORECASE)
PAGE_TEXT_JS = "() => document.body ? document.body.innerText : ''"
SHIPPING_LINE = re.compile(r"^(?:standard\s+|estimated\s+)?(?:shipping|delivery)\b", re.I)
MAX_STEPS = 6
TRY_AGAIN = re.compile(r"please try again", re.IGNORECASE)
# Why a step didn't move on, in the page's own words: its error texts and its empty required boxes (labels
# only, never values).
STEP_HELD_JS = r"""() => {
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const errors = [...document.querySelectorAll('[role=alert], [aria-live] [class*="error" i], [class*="error-message" i]')]
    .filter(shown).map(e => e.innerText.trim()).filter(Boolean).slice(0, 3).map(t => t.slice(0, 60));
  const empty = [...document.querySelectorAll('input, select, textarea')].filter(el => shown(el)
    && (el.required || el.getAttribute('aria-required') === 'true' || el.getAttribute('aria-invalid') === 'true')
    && !String(el.value || '').trim()).map(el => ((el.labels && el.labels[0] && el.labels[0].innerText)
      || el.getAttribute('aria-label') || el.name || el.id || '').trim().slice(0, 30)).slice(0, 5);
  const unchosen = [...document.querySelectorAll('[role=radiogroup], [role=combobox], [aria-invalid=true], fieldset')]
    .filter(el => shown(el) && !el.querySelector('input:checked, [aria-checked=true], [aria-selected=true]'))
    .map(el => (el.getAttribute('aria-label') || (el.querySelector('legend') || {}).innerText || el.getAttribute('role') || '')
      .trim().slice(0, 30)).filter(Boolean).slice(0, 5);
  return {errors, empty, unchosen};
}"""

# A step whose fulfilment is set to pickup while shipping is offered (elementarycoffee.co, confirmation run
# 2026-12-11: step 2 showed only "North St. Shop Location / Pickup info", no Continue): the shipping choice is
# marked for a click. Labels only. Never picks pickup.
SHIP_INSTEAD_JS = r"""(mark) => {
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const text = el => ((el.labels && el.labels[0] && el.labels[0].innerText) || el.getAttribute('aria-label')
    || el.innerText || el.value || '').replace(/\s+/g, ' ').trim();
  const on = el => el.checked || el.getAttribute('aria-checked') === 'true' || el.getAttribute('aria-selected') === 'true'
    || el.getAttribute('aria-pressed') === 'true';
  const PICKUP = /pick ?-?up|in[- ]store|local pick/i, SHIP = /\b(?:ship|shipping|deliver|delivery|mail)\b/i;
  const choices = [...document.querySelectorAll('input[type=radio], [role=radio], [role=tab], button[aria-pressed]')]
    .filter(el => shown(el) || (el.labels && el.labels[0] && shown(el.labels[0])));
  const pickupOn = choices.some(el => on(el) && PICKUP.test(text(el)));
  const ship = choices.find(el => !on(el) && SHIP.test(text(el)) && !PICKUP.test(text(el)));
  if (!pickupOn || !ship) return '';
  const target = ship.tagName === 'INPUT' && !shown(ship) && ship.labels && ship.labels[0] ? ship.labels[0] : ship;
  target.setAttribute(mark, '1');
  return text(ship).slice(0, 40);
}"""
SHIP_MARK = "data-ec-ship-instead"
CARD_FRAME = re.compile(r"card|payment|pci", re.IGNORECASE)
# A step's choices for the diagnostics (labels and which one is on), never values.
CHOICES_JS = r"""() => [...document.querySelectorAll('input[type=radio], [role=radio], [role=tab]')]
  .map(el => (((el.labels && el.labels[0] && el.labels[0].innerText) || el.getAttribute('aria-label') || el.innerText || '')
    .replace(/\s+/g, ' ').trim().slice(0, 30) + ((el.checked || el.getAttribute('aria-checked') === 'true') ? '*' : '')))
  .filter(Boolean).slice(0, 6)"""


def is_cart_add(response) -> bool:
    """The store's add to cart: a POST to its shopping-cart API. A page's own cart read (a GET to the same path)
    once passed for the add and the walk went on to an empty checkout (notespiremusic.com, 2026-12-13)."""
    return "/api/commerce/shopping-cart" in response.url and response.request.method == "POST"


class Squarespace(Handler):
    name = "squarespace"
    tier = "tier1"

    def __init__(self):
        self._ships = True

    async def open_checkout(self, browser, order: Order, run, recipe: dict) -> Staged:
        page = await browser.new_page()
        async with run.stage("product page, add to cart"):
            response = await page.goto(order.product.url, wait_until="domcontentloaded", timeout=25000)
            if response is not None and response.status in (403, 429):
                raise Blocked(response.status, "its product page")
            await check_walls(page)
            await ensure_own_product(page, order)  # still the link's own product
            await self._add(page, order)
        async with run.stage("to checkout"):
            await self._to_checkout(page, order)
        async with run.stage("checkout steps"):
            self.network: collections.deque = collections.deque(maxlen=25)
            watch_network(page, self.network)
            try:
                await self._walk_steps(page, order, run)
            except StuckAtCheckout:
                log.info(
                    "squarespace stuck: network trouble during the steps: %s", list(self.network) or "none"
                )
                raise
        async with run.stage("shipping and tax"):
            prices = await self.wait_prices(page, cap_ms=10000, partial_after_ms=3000)
            if not prices.complete():
                raise StopBeforePayment("the Squarespace checkout never showed a total")
        return Staged(order=order, page=page, handler=self, tier=self.tier, prices=prices)

    async def _add(self, page, order: Order) -> None:
        for name, value in order.options.items():  # the store's own option dropdowns, by visible name
            with contextlib.suppress(Exception):
                await page.get_by_role(
                    "combobox", name=re.compile(re.escape(name), re.I)
                ).first.select_option(label=value, timeout=3000)
        # notespiremusic.com (2026-12-13): chosen right after the page's HTML, before Squarespace's own scripts had
        # set up the product form, so the store still said "Please select the Size option". Its scripts first.
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("load", timeout=10000)
        await choose_first_options(page)  # any option still unset: its first available choice (shared step)
        state = await page.evaluate(ADD_STATE_JS)
        if state == "sold-out":
            raise CannotBuy("the item is sold out on the store's page")
        if state != "ok":
            raise StopBeforePayment("the Squarespace add button wasn't found or is turned off")
        try:
            async with page.expect_response(
                is_cart_add, timeout=15000
            ) as added:  # the add itself, not a cart read
                await page.locator(ADD_BUTTON).first.click(timeout=5000)
            answer = await added.value
        except Exception:
            if words := await still_wants_options(page):
                raise StopBeforePayment(
                    f'the store still asks for an option ("{words}") that its page didn\'t offer'
                ) from None
            raise
        if answer.status in (403, 429):
            raise Blocked(answer.status, "its cart")
        if answer.status >= 400:
            raise StopBeforePayment(f"the store's cart refused the item ({answer.status})")

    async def _to_checkout(self, page, order: Order) -> None:
        await page.goto(f"{order.product.origin}/cart", wait_until="domcontentloaded", timeout=25000)
        await check_walls(page)
        # The cart draws its Checkout with its own script after the page loads (elementarycoffee.co: not there
        # yet at DOM ready): wait for it, a condition, not a sleep.
        control = (
            page.get_by_role("button", name=CHECKOUT_LINK)
            .or_(page.get_by_role("link", name=CHECKOUT_LINK))
            .first
        )
        with contextlib.suppress(Exception):
            await control.wait_for(state="visible", timeout=10000)
            await control.click(timeout=5000)
            await page.wait_for_url(re.compile(r"/checkout"), timeout=20000)
            await check_walls(page)
            return
        raise StopBeforePayment("the cart showed no Checkout button")

    async def _walk_steps(self, page, order: Order, run) -> None:
        """Fill each step in one pass and press its single Continue, until the payment step's shape shows
        (navigator.py SQUARESPACE_PAY_STEP_JS). Continue is never pressed beside card boxes."""
        for step in range(MAX_STEPS):
            await page.wait_for_timeout(300)
            await fill_once(page.main_frame, order.buyer.values())
            # The shipping address lives in Stripe's Address Element frame on physical goods (old playbook
            # squarespace.md, forms.py #156): relicblade.com's "Enter the required information" with no empty
            # box of its own.
            await self._address_element(page, order)
            if await self._ship_instead_of_pickup(page):
                run.note("the checkout was set to pickup; chose shipping")
            await self._step_choices(page)
            found = await self._step_drawn(page)
            if not found["squarespace"]:
                raise StopBeforePayment("not a Squarespace checkout")
            if await self._card_shown(page):
                if not (found["go"] and found["order"]):
                    raise StuckAtCheckout(
                        "this Squarespace payment step didn't show exactly one Continue and one Purchase"
                    )
                await self._continue_at_the_bottom(page)
                await untick_link_save(page)
                return
            if found["stepCount"] != 1:
                choices: list = []
                with contextlib.suppress(Exception):
                    choices = await page.evaluate(CHOICES_JS)
                raise StuckAtCheckout(
                    f"checkout step {step + 1}: no single way on (buttons: {', '.join(found['names']) or 'none'};"
                    f" choices: {', '.join(choices) or 'none'})"
                )
            before = await page.evaluate(PAGE_TEXT_JS)
            await page.get_by_role("button", name=STEP_ON).first.click(timeout=5000)
            try:  # the step changes its text: a condition, not a sleep
                await page.wait_for_function("t => document.body.innerText !== t", arg=before, timeout=10000)
            except Exception:
                held = await self._held(page)
                if human_check_refused(page, held, list(getattr(self, "network", []))):
                    # notespiremusic.com (11:42, 2026-12-13): two hCaptcha frames saying "Please try again" and a
                    # 400 from the store's checkout API on the customer details. A wall: never solved or got around.
                    raise Blocked(
                        403,
                        "its checkout: the store's human check (hCaptcha) turned the automated browser away",
                    ) from None
                raise StuckAtCheckout(
                    f"checkout step {step + 1}: Continue didn't move on (errors: {held.get('errors') or 'none shown'};"
                    f" empty required: {held.get('empty') or 'none'}; unchosen: {held.get('unchosen') or 'none'};"
                    f" in frames: {held.get('frames') or 'none'})"
                ) from None
        raise StuckAtCheckout("the Squarespace checkout didn't reach the payment step")

    async def _step_drawn(self, page, cap_s: float = 10.0) -> dict:
        """The step's shape once it has controls: notespiremusic.com (11:05, 2026-12-13) was read 5 s in, before the
        checkout had drawn anything ("buttons: none; choices: none"), and given up at once. A condition, capped."""
        loop = asyncio.get_running_loop()
        end = loop.time() + cap_s
        found = await page.evaluate(PAY_STEP_JS)
        while not found.get("names") and found.get("stepCount", 0) == 0 and loop.time() < end:
            await page.wait_for_timeout(300)
            found = await page.evaluate(PAY_STEP_JS)
        return found

    async def _address_element(self, page, order: Order) -> None:
        """Stripe's Address Element redraws after its country and state picks, so one pass doesn't hold
        (relicblade.com, 2026-12-11: "Please try again" in its frames after Continue). As the old engine's
        _fill_tagged did: fill, wait until the frames stop changing, fill again, tick "billing same as
        shipping", and fill once more while a frame still says "Please try again"."""
        values = order.buyer.values()
        if not await fill_address_elements(page, values):
            await self._same_as_shipping(page)
            return
        await self._frames_settle(page)
        await fill_address_elements(page, values)
        await self._same_as_shipping(page)
        for _ in range(2):
            await self._frames_settle(page)
            if not await self._address_says_try_again(page):
                return
            await fill_address_elements(page, values)

    async def _address_texts(self, page) -> list[str]:
        texts = []
        for frame in await stripe_address_frames(page):
            with contextlib.suppress(Exception):
                texts.append(await frame.evaluate(PAGE_TEXT_JS))
        return texts

    async def _frames_settle(self, page, cap_s: float = 4.0) -> None:
        """Until the address frames' text is the same on two reads 300 ms apart (a condition, capped)."""
        loop = asyncio.get_running_loop()
        end, last = loop.time() + cap_s, None
        while loop.time() < end:
            now = await self._address_texts(page)
            if now == last:
                return
            last = now
            await asyncio.sleep(0.3)

    async def _address_says_try_again(self, page) -> bool:
        return any(TRY_AGAIN.search(text or "") for text in await self._address_texts(page))

    async def _held(self, page) -> dict:
        """Why a step held, in the page's words, and also inside the store's address/payment frames (relicblade.com,
        confirmation run 2026-12-11: "errors: none shown" while Stripe's Address Element, an iframe, held the
        step). Labels and error texts only, never values; card frames are skipped."""
        held: dict = {}
        with contextlib.suppress(Exception):
            held = await page.evaluate(STEP_HELD_JS)
        inside = []
        for frame in page.frames[1:]:
            if CARD_FRAME.search(frame.url or ""):
                continue  # never read a card or payment frame
            with contextlib.suppress(Exception):
                found = await frame.evaluate(STEP_HELD_JS)
                words = (found.get("errors") or []) + [f"empty {label}" for label in found.get("empty") or []]
                inside += words
        held["frames"] = inside[:5]
        return held

    async def _ship_instead_of_pickup(self, page) -> bool:
        with contextlib.suppress(Exception):
            if await page.evaluate(SHIP_INSTEAD_JS, SHIP_MARK):
                target = page.locator(f"[{SHIP_MARK}]").first
                try:
                    await target.click(timeout=5000)
                finally:
                    with contextlib.suppress(Exception):
                        await target.evaluate(f"el => el.removeAttribute('{SHIP_MARK}')")
                await page.wait_for_timeout(300)
                return True
        return False

    async def _step_choices(self, page) -> None:
        """The old engine's step_choices.py, its own JS used as is (CHOICE_JS): an unchosen guest radio, else the
        cheapest of an unchosen shipping group (never pickup), "No" to a required yes/no. relicblade.com's
        step 3 said "Enter the required information" with no empty box: an unchosen rate."""
        from everything_checkout.legacy.step_choices import CHOICE_JS, MARK

        with contextlib.suppress(Exception):
            if await page.evaluate(CHOICE_JS):
                target = page.locator(f"[{MARK}]").first
                try:
                    await target.click(timeout=5000)
                finally:
                    with contextlib.suppress(Exception):
                        await target.evaluate(f"el => el.removeAttribute('{MARK}')")
                await page.wait_for_timeout(300)

    async def _card_shown(self, page) -> bool:
        with contextlib.suppress(card_mod.CardBoxesNotFound, Exception):
            await card_mod.find_boxes(page, (urlsplit(page.url).hostname or "").lower())
            return True
        return False

    async def _same_as_shipping(self, page) -> None:
        """navigator.py tick_same_as_shipping: ticked when it shows unticked; a box in a collapsed section
        is never touched."""
        boxes = page.locator(SAME_AS_SHIPPING_BOX).or_(page.get_by_role("checkbox", name=SAME_AS_SHIPPING))
        with contextlib.suppress(Exception):
            box = boxes.first
            if await boxes.count() and not await box.is_checked() and await box.is_visible():
                try:
                    await box.check(timeout=5000)
                except Exception:
                    await box.evaluate("el => el.click()")

    async def _continue_at_the_bottom(self, page) -> None:
        with contextlib.suppress(Exception):
            await page.get_by_role("button", name=CONTINUE).first.evaluate(
                "el => el.scrollIntoView({block: 'end', inline: 'nearest'})"
            )

    def final(self, prices: Prices) -> bool:
        return prices.complete() and (prices.shipping_cents is not None or not self._ships)

    async def read_prices(self, page) -> Prices:
        from everything_checkout.legacy.agent_pay.totals import (
            TotalUnknown,
            breakdown_from_text,
            total_from_text,
        )

        text = await page.evaluate(PAGE_TEXT_JS)
        lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
        try:
            total = total_from_text(lines, "")
        except TotalUnknown:
            return Prices()
        parts = breakdown_from_text(lines, total)
        self._ships = any(SHIPPING_LINE.match(line) for line in lines)

        def cents(value) -> int | None:
            return None if value is None else int(round(value * 100))

        return Prices(cents(parts.get("subtotal_usd")), cents(parts.get("shipping_usd")),
                      cents(parts.get("tax_usd")), cents(total))  # fmt: skip

    async def card_boxes(self, page, store_host: str) -> dict:
        host = (urlsplit(page.url).hostname or store_host).lower()
        loop = asyncio.get_running_loop()
        end = loop.time() + 15
        while loop.time() < end:
            with contextlib.suppress(card_mod.CardBoxesNotFound):
                return await card_mod.find_boxes(page, host)
            await asyncio.sleep(0.2)
        raise card_mod.CardBoxesNotFound("the card fields didn't show on the Squarespace checkout")

    async def preflight(self, page) -> str:
        await untick_link_save(page)
        found = await page.evaluate(PAY_STEP_JS)
        if not (found["go"] and found["order"]):
            return "the payment step no longer shows one Continue and one hidden Purchase"
        return ""

    async def pay_button_ready(self, page) -> bool:
        """The button pressed next is Continue (it opens the review page); Purchase comes after it."""
        with contextlib.suppress(Exception):
            button = page.get_by_role("button", name=CONTINUE).first
            return await button.is_visible() and await button.is_enabled()
        return False

    async def press_order(self, page) -> None:
        await page.get_by_role("button", name=CONTINUE).first.click(timeout=5000)
        purchase = page.get_by_role("button", name=PURCHASE).first
        await purchase.wait_for(state="visible", timeout=20000)
        await purchase.click(timeout=5000, no_wait_after=True)
