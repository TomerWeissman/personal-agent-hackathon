"""The method ladder's last rung: the old engine's own walk (legacy/navigator.py) as a Handler.

How it runs: our warm Chromium exposes a loopback DevTools port (browser.py). We open a page and give it a
marker URL; a worker thread starts sync Playwright, connects over CDP to the same browser, finds that page by
its marker and runs `navigator.reach_pay_step` on it: product page, options, add to cart, cart, checkout
steps, buyer details, consents, payment-method choice, up to the pay step. Then it disconnects and the page
is ours again. So no second browser, and the same page continues.

Everything after the pay step is ours, never the old code's: finding the card boxes, typing the card from
our payment slot, reading the total (with the old engine's pure-text totals reader), the price rule and cap,
the dry-run stop, the single press, the outcome. The old walk never sees a card.
"""

import asyncio
import contextlib
import logging
import re
import uuid
from urllib.parse import urlsplit

from everything_checkout.engine import card as card_mod
from everything_checkout.engine.models import Order, Prices
from everything_checkout.engine.payment_choice import choose_card_method, open_stripe_card_row
from everything_checkout.safety import (
    plain,  # noqa: E402
    scrub,
)
from everything_checkout.stores.base import CannotBuy, Handler, Staged, StopBeforePayment
from everything_checkout.stores.lookup import Blocked

log = logging.getLogger(__name__)
WALK_TIMEOUT_S = 150
SHIPPING_LINE = re.compile(r"^(?:standard\s+|estimated\s+)?(?:shipping|delivery)\b", re.I)
PAGE_TEXT_JS = "() => document.body ? document.body.innerText : ''"


class LegacyStuck(StopBeforePayment):
    """The old walk stopped before the pay step; its own words (scrubbed) say why."""


def wall_or_stuck(error: Exception, words: str) -> Exception:
    """The old walk's walls.py Wall is a dead end: a CAPTCHA, block page or 4xx also backs the store off
    (Blocked); any other wall (an account sign-in required) ends the purchase (CannotBuy). Else stuck."""
    from everything_checkout.legacy.walls import Wall

    if not isinstance(error, Wall):
        return LegacyStuck(plain(words, error))
    if re.search(r"captcha|block|answered 4\d\d|bot|security verification|queue", words, re.I):
        return Blocked(403, "a CAPTCHA or bot check before payment (found by the old walk)")
    if re.search(r"sign-?in|account", words, re.I):
        return CannotBuy("the store's checkout needs an account sign-in; guest checkout isn't offered")
    return CannotBuy(f"the store stopped the checkout: {words[:120]}")


def legacy_job(order: Order, url: str):
    """The old engine's Job for this order: the buyer, the item budget (item price plus the price rule's slack,
    never above our cap) and the link (with Shopify's ?variant= when a variant was chosen)."""
    from everything_checkout.legacy.jobs import Buyer as LegacyBuyer
    from everything_checkout.legacy.jobs import Job
    from everything_checkout.safety import HARD_CAP_CENTS, slack_cents

    buyer = order.buyer
    budget_cents = min(HARD_CAP_CENTS, order.item_cents + slack_cents(order.item_cents))
    if not getattr(order.product, "price_known", True):
        budget_cents = HARD_CAP_CENTS  # no price before the checkout: the hard cap is the walk's item budget
    return Job(
        job_id="ec-" + uuid.uuid4().hex[:10], account_id="everything-checkout", url=url,
        description=order.product.name[:200], quantity=order.quantity, max_item_usd=budget_cents / 100,
        buyer=LegacyBuyer(name=buyer.name, email=buyer.email, line1=buyer.line1, line2=buyer.line2,
                          city=buyer.city, state=buyer.state, zip=buyer.zip, mobile=buyer.phone,
                          country=buyer.country or "US"),
    )  # fmt: skip


def walk_url(order: Order) -> str:
    url = order.product.url
    if order.variant and order.product.platform == "shopify" and "variant=" not in url:
        url += ("&" if "?" in url else "?") + f"variant={order.variant.id}"
    return url


def _walk_sync(cdp_url: str, marker: str, job, url: str) -> dict:
    """In a worker thread: the old walk on our page, through CDP. Returns the pay step as plain data."""
    from playwright.sync_api import sync_playwright

    from everything_checkout.legacy import navigator

    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(cdp_url, timeout=10000)
        page = next((p for context in browser.contexts for p in context.pages if p.url == marker), None)
        if page is None:
            raise LegacyStuck("the fallback walk couldn't find its page")
        page.set_default_timeout(15000)
        step = navigator.reach_pay_step(page, job, url)
        return {"pay_button": step.pay_button, "after_card_button": step.after_card_button,
                "agreed_terms": step.agreed_terms, "url": page.url}  # fmt: skip


LEGACY_ROLES = ("number", "expiry", "month", "year", "code")


def _mark_card_boxes_sync(cdp_url: str, mark: str) -> list[str]:
    """In a worker thread: the old engine's own card-box finder (agent_pay/browser.py find_card_box: labels,
    password CVV boxes, words beside boxes, month/year dropdowns, gift-card boxes ruled out) on our page. It
    only marks the boxes it finds (data-ec-card=<role>); it never sees a card."""
    from playwright.sync_api import sync_playwright

    from everything_checkout.legacy.agent_pay.browser import find_card_box

    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(cdp_url, timeout=10000)
        page = None
        for context in browser.contexts:
            for candidate in context.pages:
                with contextlib.suppress(Exception):
                    if candidate.evaluate("() => window.__ecMark || ''") == mark:
                        page = candidate
        if page is None:
            return []
        found = []
        for role in LEGACY_ROLES:
            with contextlib.suppress(Exception):
                box = find_card_box(page.frames, role)
                if box is not None:
                    box.evaluate("(el, role) => el.setAttribute('data-ec-card', role)", role)
                    found.append(role)
        return found


async def legacy_card_boxes(browser, page) -> dict:
    """{role: [frame, box]} from the old finder's marks, or {} if it found no usable set."""
    mark = uuid.uuid4().hex
    await page.evaluate("mark => { window.__ecMark = mark; }", mark)
    roles = await asyncio.wait_for(asyncio.to_thread(_mark_card_boxes_sync, browser.cdp_url(), mark), 60)
    boxes: dict = {}
    for frame in page.frames:
        for role in roles:
            with contextlib.suppress(Exception):
                box = frame.locator(f'[data-ec-card="{role}"]').first
                if role not in boxes and await box.count():
                    boxes[role] = [frame, box]
    log.info("the old card finder marked: %s", ",".join(roles) or "nothing")
    has_expiry = "expiry" in boxes or {"month", "year"} <= boxes.keys()
    return boxes if {"number", "code"} <= boxes.keys() and has_expiry else {}


# Diagnosis only, never values: which frames, which visible inputs (name, type, autocomplete) and which
# payment choices a pay step shows when no card box was found.
DESCRIBE_JS = r"""() => {
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 2 && b.height > 2; };
  const inputs = [...document.querySelectorAll('input, select, iframe')].filter(shown).slice(0, 25)
    .map(el => el.tagName === 'IFRAME' ? 'iframe:' + (el.name || el.title || '').slice(0, 30)
      : `${el.tagName.toLowerCase()}:${el.type || ''}:${el.name || el.id || ''}:${el.autocomplete || ''}`.slice(0, 60));
  const methods = [...document.querySelectorAll('input[type=radio]')].filter(r => /pay/i.test(r.name || ''))
    .map(r => ((r.labels && r.labels[0] && r.labels[0].innerText) || r.value || '').trim().slice(0, 40));
  return {inputs, methods};
}"""


async def describe_pay_step(page) -> str:
    hosts = sorted({urlsplit(f.url).hostname or f.url[:20] for f in page.frames})
    seen: dict = {}
    with contextlib.suppress(Exception):
        seen = await page.evaluate(DESCRIBE_JS)
    roles = {}
    for role, selectors in card_mod.SELECTORS.items():
        for frame in page.frames:
            for selector in selectors:
                with contextlib.suppress(Exception):
                    match = frame.locator(selector)
                    if count := await match.count():
                        shown = await match.first.evaluate(card_mod.VISIBLE_JS, timeout=2000)
                        allowed = card_mod.may_hold_card(frame, urlsplit(page.url).hostname or "")
                        roles.setdefault(role, f"{selector} n={count} shown={shown} allowed={allowed}")
    url = urlsplit(page.url)
    return scrub(
        f"page={url.scheme}://{url.hostname}{url.path} frames={hosts} ours={roles} "
        f"inputs={seen.get('inputs')} methods={seen.get('methods')}"
    )[:2000]


class LegacyHandler(Handler):
    name = "legacy"
    tier = "legacy"

    def __init__(self):
        self.step: dict = {}
        self._ships = True  # the page shows a shipping line (read_prices keeps this current)

    async def open_checkout(self, browser, order: Order, run, recipe: dict) -> Staged:
        self._browser = browser
        page = await browser.new_page()
        marker = f"about:blank#ec-legacy-{uuid.uuid4().hex}"
        await page.goto(marker)
        job = legacy_job(order, walk_url(order))
        async with run.stage("old engine walk to the pay step"):
            try:
                self.step = await asyncio.wait_for(
                    asyncio.to_thread(_walk_sync, browser.cdp_url(), marker, job, walk_url(order)),
                    WALK_TIMEOUT_S,
                )
            except TimeoutError:
                with contextlib.suppress(Exception):
                    await page.close()  # the walk's thread fails on its next step
                raise LegacyStuck("the fallback walk took too long") from None
            except StopBeforePayment:
                raise
            except Exception as error:
                words = scrub(str(error)).strip().splitlines()[0][:200] if str(error).strip() else ""
                raise wall_or_stuck(error, words) from None
        async with run.stage("shipping and tax"):
            prices = await self.wait_prices(page, cap_ms=10000, partial_after_ms=4000)
            if not prices.complete():
                raise StopBeforePayment("the fallback reached the pay step but no total could be read")
        return Staged(order=order, page=page, handler=self, tier=self.tier, prices=prices)

    async def read_prices(self, page) -> Prices:
        from everything_checkout.legacy.agent_pay.totals import (
            TotalUnknown,
            breakdown_from_text,
            total_from_text,
        )
        from everything_checkout.stores.hosted import stripe_page_total

        stripe = await stripe_page_total(page)  # Stripe's own hosted checkout: its summary's amount
        if stripe is not None:
            self._ships = False
            return Prices(None, None, None, stripe)
        text = await page.evaluate(PAGE_TEXT_JS)
        lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
        button = ""
        with contextlib.suppress(Exception):
            button = await self._pay_button(page).inner_text(timeout=1000)
        try:
            total = total_from_text(lines, button)
        except TotalUnknown:
            return Prices()
        parts = breakdown_from_text(lines, total)
        self._ships = any(SHIPPING_LINE.match(line) for line in lines)

        def cents(value) -> int | None:
            return None if value is None else int(round(value * 100))

        return Prices(cents(parts.get("subtotal_usd")), cents(parts.get("shipping_usd")),
                      cents(parts.get("tax_usd")), cents(total))  # fmt: skip

    def final(self, prices: Prices) -> bool:
        """A total is final once its shipping has a value, when the page shows a shipping line at all
        (sightglasscoffee.com showed the total before its shipping rate loaded)."""
        return prices.complete() and (prices.shipping_cents is not None or not self._ships)

    def _pay_button(self, page):
        name = self.step.get("pay_button") or "Place order"
        return page.get_by_role("button", name=name, exact=True).first

    async def card_boxes(self, page, store_host: str) -> dict:
        host = (urlsplit(page.url).hostname or store_host).lower()
        loop = asyncio.get_running_loop()
        end, nudged, old_finder = loop.time() + 20, loop.time() + 3, loop.time() + 5
        while loop.time() < end:
            with contextlib.suppress(card_mod.CardBoxesNotFound):
                return await card_mod.find_boxes(page, host)
            if loop.time() > nudged:  # once: a card method or Stripe's folded Card row may hide the boxes
                nudged = end
                await choose_card_method(page, frames=list(page.frames))
                await open_stripe_card_row(page)
            if loop.time() > old_finder:  # then the old engine's broader finder, every few seconds
                old_finder = loop.time() + 4
                try:
                    if boxes := await legacy_card_boxes(self._browser, page):
                        return boxes
                except Exception as error:
                    log.info(
                        "the old card finder failed: %s", scrub(f"{type(error).__name__}: {error}")[:200]
                    )
            await asyncio.sleep(0.2)
        log.info("no card boxes on %s: %s", host, await describe_pay_step(page))
        raise card_mod.CardBoxesNotFound("the card fields were not found on the fallback's pay step")

    async def pay_button_ready(self, page) -> bool:
        """The button pressed next: on a review-page checkout (card, then review) that is the review button,
        since Place order only shows after it. In a dry run neither is ever pressed."""
        with contextlib.suppress(Exception):
            after = self.step.get("after_card_button")
            button = (
                page.get_by_role("button", name=after, exact=True).first if after else self._pay_button(page)
            )
            return await button.is_visible() and await button.is_enabled()
        return False

    def review_step(self) -> bool:
        """A review page between the card and Place order: its total is never read again after Review, so the
        engine refuses real orders here (review round 2, A3); dry runs stop before either button anyway."""
        return bool(self.step.get("after_card_button"))

    async def press_order(self, page) -> None:
        if after := self.step.get("after_card_button"):
            # A review step (old engine PRD-0026): its button only shows the order; Place order comes after.
            await page.get_by_role("button", name=after, exact=True).first.click(timeout=5000)
            await self._pay_button(page).wait_for(state="visible", timeout=20000)
        await self._pay_button(page).click(timeout=5000, no_wait_after=True)
