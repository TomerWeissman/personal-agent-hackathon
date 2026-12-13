"""Hosted Stripe checkouts, tier 1: Stripe Payment Links and Checkout (buy.stripe.com, checkout.stripe.com),
Gumroad (its own checkout with Stripe's card fields) and Lemon Squeezy (/checkout/buy/...). The page IS the
checkout: no cart. Ported from the old engine (release/dec10-speed): navigator.py HOSTED_CHECKOUT_HOSTS,
_hosted_checkout, _choose_usd_on_stripe, GUMROAD_TIER/GUMROAD_TIERS, the membership stop (SUBSCRIBE_BUTTON,
RECURRING_PRICE); payment_choice.py HOSTED_STRIPE_HOSTS and the folded "Card" row; stripe_link.py's "never
answer Link" (Link's save box unticked, its code box never typed).

Never a press beside card boxes before the dry run's stop; in a dry run nothing that pays is pressed.
"""

import asyncio
import contextlib
import json
import logging
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from everything_checkout.engine import card as card_mod
from everything_checkout.engine.fill import fill_address_elements, fill_once
from everything_checkout.engine.models import Order, Prices
from everything_checkout.engine.payment_choice import untick_link_save
from everything_checkout.safety import scrub
from everything_checkout.stores.base import CannotBuy, Handler, Staged, StopBeforePayment, check_walls
from everything_checkout.stores.lookup import Blocked

log = logging.getLogger(__name__)
HOSTED_STRIPE_HOSTS = ("buy.stripe.com", "checkout.stripe.com")
PARENT_CHECKOUT = ("gumroad.com",)  # Gumroad's checkout lives on gumroad.com, not the seller's subdomain
LEMON_CHECKOUT = re.compile(r"/checkout/buy/", re.IGNORECASE)
HOSTED_CARD_ROW = ".card-accordion-item-cover"  # Stripe's folded "Card" row on its own hosted page
STRIPE_CARD_ROW = re.compile(r"^\s*card\s*$", re.IGNORECASE)
STRIPE_CURRENCY_OPTIONS = "button.CurrencyOptionButton"
FORM_WAIT_S = 15.0
GUMROAD_PRESS_AFTER_S = 3.0  # no card boxes this long on a Gumroad product page: press its own buy button
# Gumroad's own buy button on a product page (handmadeselling.gumroad.com, 2026-12-13: ?wanted=true no longer opened
# the checkout; the old engine's walk pressed this and reached the card fields).
GUMROAD_BUY = re.compile(r"^\W*(?:i want this!?|add to cart|buy this|buy now|purchase)\W*$", re.I)
# Gumroad's versions: one button per tier ("$2.99+ Buy MACRO", "$5.99+ ... BUNDLE").
GUMROAD_TIER = re.compile(r"^\$\s?\d[\d.,]*\+?\s+\S")
GUMROAD_TIERS = (
    "the item has options to choose (its versions: {names}) and the link doesn't pick one, so nothing was "
    "added. Send the link to the exact option"
)
SUBSCRIBE_BUTTON = re.compile(
    r"^\W*(?:subscribe(?: now)?|get started|start (?:trial|subscription))\W*$", re.I
)
RECURRING_PRICE = re.compile(
    r"(?:US)?\$\s?\d[\d.,]*\s*(?:a|per|/|every)\s*(?:\d+\s*)?(?:months?|mo|years?|yr|weeks?)\b"
    r"|\bthen \$\s?\d[\d.,]*\s*(?:per|a|/)\s*(?:month|year)\b|\bbilled (?:monthly|annually|yearly)\b",
    re.IGNORECASE,
)
MEMBERSHIP = (
    "this is a membership or subscription (it charges again later: {words}), which this checkout doesn't "
    "buy, so nothing was added"
)
PAY_BUTTON = re.compile(
    r"^\s*(?:pay|buy|complete (?:order|purchase)|place order|purchase|donate|give|book|confirm)\b",
    re.IGNORECASE,
)
PAGE_TEXT_JS = "() => document.body ? document.body.innerText : ''"
STRIPE_SUBMIT = (
    "button.SubmitButton, button[data-testid=hosted-payment-submit-button], form button[type=submit]"
)
READY_WAIT_S = 6.0
READY_JS = """el => !el.disabled && el.getAttribute('aria-disabled') !== 'true' && el.getAttribute('aria-busy') !== 'true'
  && !/SubmitButton--processing/.test(el.className || '')"""
# Stripe's "customer chooses price" (pay what you want / donation amount): its own amount box. The buyer chooses;
# we never guess an amount.
CUSTOMER_PRICE = "this link asks the buyer to choose the amount, so nothing was added"
CUSTOMER_PRICE_JS = r"""() => {
  const shown = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const box = document.querySelector('#customUnitAmount, input[name=customUnitAmount], [data-testid*="custom-unit-amount" i]');
  if (box && shown(box)) return true;
  return /\b(?:pay what you want|name your (?:own )?price|choose (?:the |your )?amount|enter (?:an |the )?amount)\b/i
    .test(document.body ? document.body.innerText : '');
}"""
# Why Stripe's submit button stays off, for the log: found or not, its label and state, Stripe's own messages
# near the form, and which kinds of boxes the page has (no values, no card data).
STRIPE_STATE_JS = r"""() => {
  const shown = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const button = document.querySelector('button.SubmitButton, button[data-testid=hosted-payment-submit-button]');
  const messages = [...document.querySelectorAll('[role=alert], .FieldError, [class*="Error" i], [aria-live]')]
    .filter(shown).map(e => (e.innerText || '').trim().slice(0, 80)).filter(Boolean).slice(0, 5);
  const boxes = [...document.querySelectorAll('input, select, textarea')].filter(shown)
    .map(el => (el.getAttribute('autocomplete') || el.name || el.id || el.type || '').slice(0, 30)).slice(0, 15);
  return {
    found: !!button, label: button ? (button.innerText || '').trim().slice(0, 40) : '',
    disabled: button ? (button.disabled || button.getAttribute('aria-disabled') === 'true') : null,
    shown: button ? shown(button) : false, messages, boxes, frames: document.querySelectorAll('iframe').length,
    code_box: !!document.querySelector('input[autocomplete="one-time-code"]'),
  };
}"""
STRIPE_TERMS_JS = """() => {
  const box = document.querySelector('#termsOfServiceConsentCheckbox, input[name=termsOfServiceConsentCheckbox]');
  if (box && !box.checked) { box.click(); return true; }
  return false;
}"""
EMPTY_REQUIRED_JS = r"""() => [...document.querySelectorAll('input, select, textarea')].filter(el => {
  const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0
    && (el.required || el.getAttribute('aria-required') === 'true' || el.getAttribute('aria-invalid') === 'true')
    && (el.type === 'checkbox' ? !el.checked : !String(el.value || '').trim()); })
  .map(el => ((el.labels && el.labels[0] && el.labels[0].innerText) || el.getAttribute('aria-label') || el.name || '')
    .trim().slice(0, 30)).slice(0, 5)"""
BUTTONS_JS = r"""() => [...document.querySelectorAll('button, a[role=button], input[type=submit]')]
  .filter(b => { const r = b.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
  .map(b => (b.innerText || b.value || '').replace(/\s+/g, ' ').trim()).filter(Boolean).slice(0, 40)"""


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().rstrip(".")


def _within(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def is_hosted(url: str) -> bool:
    """A link this handler takes: a Stripe-hosted page, a Gumroad product or checkout, a Lemon Squeezy buy link."""
    host = host_of(url)
    if host in HOSTED_STRIPE_HOSTS or _within(host, "gumroad.com"):
        return True
    return _within(host, "lemonsqueezy.com") and bool(LEMON_CHECKOUT.search(urlsplit(url).path))


def checkout_url(url: str) -> str:
    """Where the checkout itself opens. Gumroad: the product link with ?wanted=true (its own straight-to-checkout
    switch, old navigator.py). Stripe and Lemon Squeezy buy links already are the checkout."""
    parts = urlsplit(url)
    if _within(host_of(url), "gumroad.com"):
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query["wanted"] = "true"
        return urlunsplit(parts._replace(query=urlencode(query)))
    return url


def gumroad_tiers(buttons: list[str]) -> str:
    tiers = [words for words in buttons if GUMROAD_TIER.search(words)]
    if len(tiers) > 1:
        return GUMROAD_TIERS.format(names=", ".join(words.split(" ", 1)[0] for words in tiers[:4]))
    return ""


def membership(buttons: list[str], text: str) -> str:
    """A recurring charge (a subscription or membership): its words, else ""."""
    found = RECURRING_PRICE.search(text or "")
    if found:
        return found.group(0)[:60]
    subscribe = [words for words in buttons if SUBSCRIBE_BUTTON.search(words)]
    pays = [words for words in buttons if PAY_BUTTON.search(words)]
    if subscribe and not pays:
        return subscribe[0][:60]
    return ""


class Hosted(Handler):
    name = "hosted"
    tier = "tier1"

    async def open_checkout(self, browser, order: Order, run, recipe: dict) -> Staged:
        if not is_hosted(order.product.url):
            raise StopBeforePayment("not a hosted checkout link")
        page = await browser.new_page()
        async with run.stage("open the hosted checkout"):
            response = await page.goto(
                checkout_url(order.product.url), wait_until="domcontentloaded", timeout=25000
            )
            if response is not None and response.status in (403, 429):
                raise Blocked(response.status, "the hosted checkout")
            await check_walls(page)
            await self._refuse_what_it_cant_buy(page)
            await self._card_form(page)
        async with run.stage("fill email and address"):
            await fill_once(page.main_frame, order.buyer.values())
            await fill_address_elements(page, order.buyer.values())
            await untick_link_save(page)  # Stripe Link: never saved, never answered (stripe_link.py)
        async with run.stage("shipping and tax"):
            prices = await self.wait_prices(page, cap_ms=10000, partial_after_ms=2000)
            if not prices.complete():
                raise StopBeforePayment("the hosted checkout never showed a total")
        return Staged(order=order, page=page, handler=self, tier=self.tier, prices=prices)

    async def _refuse_what_it_cant_buy(self, page) -> None:
        customer_price = False
        with contextlib.suppress(Exception):
            customer_price = host_of(page.url) in HOSTED_STRIPE_HOSTS and await page.evaluate(
                CUSTOMER_PRICE_JS
            )
        if customer_price:
            raise CannotBuy(CUSTOMER_PRICE)
        buttons, text = [], ""
        with contextlib.suppress(Exception):
            buttons = await page.evaluate(BUTTONS_JS)
            text = await page.evaluate(PAGE_TEXT_JS)
        if _within(host_of(page.url), "gumroad.com") and (why := gumroad_tiers(buttons)):
            raise CannotBuy(why)
        if words := membership(buttons, text):
            raise CannotBuy(MEMBERSHIP.format(words=words))

    async def _card_form(self, page) -> None:
        """Waits for the card boxes (they draw seconds after the page), opening Stripe's folded "Card" row,
        and picks US dollars in Stripe's currency switch. Nothing that pays is pressed."""
        host = host_of(page.url)
        loop = asyncio.get_running_loop()
        end = loop.time() + FORM_WAIT_S
        opened, pressed = False, False
        started = loop.time()
        while loop.time() < end:
            with contextlib.suppress(card_mod.CardBoxesNotFound, Exception):
                await card_mod.find_boxes(page, host_of(page.url) or host)
                break
            if not opened:
                opened = await self._open_card_row(page)
            if (
                not pressed
                and loop.time() - started > GUMROAD_PRESS_AFTER_S
                and _within(host_of(page.url), "gumroad.com")
            ):
                pressed = await self._gumroad_buy(page)
                if pressed:
                    end = max(end, loop.time() + FORM_WAIT_S)  # the checkout page draws its card boxes anew
            await asyncio.sleep(0.25)
        await self._choose_usd(page)

    async def _gumroad_buy(self, page) -> bool:
        """The product page's own buy button ("I want this!", "Add to cart"), once; then Gumroad's checkout. Never
        a pay button: those are only on the checkout, and only ever read there."""
        with contextlib.suppress(Exception):
            for role in ("link", "button"):
                control = page.get_by_role(role, name=GUMROAD_BUY).first
                if await control.count() and await control.is_visible():
                    await control.click(timeout=5000)
                    with contextlib.suppress(Exception):
                        await page.wait_for_url(re.compile(r"/checkout"), timeout=10000)
                    log.info(
                        "gumroad: pressed the product's own buy button; now at %s",
                        urlsplit(page.url).path[:60],
                    )
                    return True
        return False

    async def _open_card_row(self, page) -> bool:
        with contextlib.suppress(Exception):
            if host_of(page.url) in HOSTED_STRIPE_HOSTS:
                row = page.locator(HOSTED_CARD_ROW).first
                if await row.count() and await row.is_visible():
                    await row.click(timeout=5000)
                    return True
            for frame in page.frames:
                if "stripe" not in (frame.url or ""):
                    continue
                for role in ("button", "tab"):
                    row = frame.get_by_role(role, name=STRIPE_CARD_ROW).first
                    if (
                        await row.count()
                        and await row.is_visible()
                        and await row.get_attribute("aria-expanded") in ("false", None)
                    ):
                        await row.click(timeout=5000)
                        return True
        return False

    async def _choose_usd(self, page) -> None:
        with contextlib.suppress(Exception):
            options = page.locator(STRIPE_CURRENCY_OPTIONS)
            shown = [
                (options.nth(i), await options.nth(i).inner_text()) for i in range(await options.count())
            ]
            if any(await o.get_attribute("aria-pressed") == "true" and is_usd(w) for o, w in shown):
                return
            usd = next((o for o, w in shown if is_usd(w)), None)
            if usd is not None:
                await usd.click(timeout=5000)
                await page.wait_for_timeout(500)

    async def read_prices(self, page) -> Prices:
        from everything_checkout.legacy.agent_pay.totals import (
            TotalUnknown,
            breakdown_from_text,
            total_from_text,
        )

        stripe = await stripe_page_total(page)
        if stripe is not None:
            return Prices(None, 0, None, stripe)  # Stripe's summary: the total (digital: no shipping line)
        text = await page.evaluate(PAGE_TEXT_JS)
        lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
        try:
            total = total_from_text(lines, "")
        except TotalUnknown:
            return Prices()
        parts = breakdown_from_text(lines, total)

        def cents(value) -> int | None:
            return None if value is None else int(round(value * 100))

        return Prices(cents(parts.get("subtotal_usd")), cents(parts.get("shipping_usd")) or 0,
                      cents(parts.get("tax_usd")), cents(total))  # fmt: skip

    async def card_boxes(self, page, store_host: str) -> dict:
        host = host_of(page.url) or store_host
        loop = asyncio.get_running_loop()
        end = loop.time() + FORM_WAIT_S
        while loop.time() < end:
            with contextlib.suppress(card_mod.CardBoxesNotFound):
                return await card_mod.find_boxes(page, host)
            await asyncio.sleep(0.2)
        raise card_mod.CardBoxesNotFound("the card fields didn't show on the hosted checkout")

    async def preflight(self, page) -> str:
        await untick_link_save(page)
        with contextlib.suppress(Exception):
            await page.evaluate(STRIPE_TERMS_JS)  # a seller's "I agree to the terms" box Stripe requires
        return ""

    async def _pay(self, page):
        """The button pressed next. On Stripe's own hosts: its submit button by Stripe's markup, the same element
        for the ready check and the press (drelizabethrodgers, 2026-12-12: Stripe's button was found, shown and
        enabled, but "Pay or Donate by its words, first in the page" picked another, hidden button). Elsewhere, or
        without Stripe's markup: the first VISIBLE button whose words say pay."""
        if host_of(getattr(page, "url", "")) in HOSTED_STRIPE_HOSTS:
            submit = page.locator(STRIPE_SUBMIT)
            with contextlib.suppress(Exception):
                if await submit.count():
                    return submit.first
        by_words = page.get_by_role("button", name=PAY_BUTTON)
        with contextlib.suppress(Exception):
            for index in range(await by_words.count()):
                if await by_words.nth(index).is_visible():
                    return by_words.nth(index)
        return by_words.first

    async def pay_button_ready(self, page) -> bool:
        """Shown, not disabled (disabled or aria-disabled) and not busy (aria-busy, Stripe's processing class);
        never judged by its full text (Stripe keeps a hidden "Processing" label in it). Stripe enables it a
        moment after the last field is valid, so it is waited for (a condition, up to READY_WAIT_S)."""
        loop = asyncio.get_running_loop()
        end = loop.time() + READY_WAIT_S
        while True:
            with contextlib.suppress(Exception):
                button = await self._pay(page)
                if await button.is_visible() and await button.evaluate(READY_JS):
                    return True
            if loop.time() >= end:
                break
            await asyncio.sleep(0.2)
        with contextlib.suppress(Exception):
            log.info(
                "hosted pay button not ready; empty required: %s", await page.evaluate(EMPTY_REQUIRED_JS)
            )
        with contextlib.suppress(Exception):
            state = await page.evaluate(STRIPE_STATE_JS)
            log.info("hosted pay button state: %s", scrub(json.dumps(state))[:600])  # labels and flags only
        return False

    async def press_order(self, page) -> None:
        await (await self._pay(page)).click(timeout=5000, no_wait_after=True)


async def stripe_page_total(page) -> int | None:
    """The total on Stripe's own hosted checkout from its order summary's parts (old engine: browser.py
    STRIPE_TOTAL_JS and totals.stripe_total): Stripe shows it as the summary's amount, not beside a "Total"
    label, so a page-text reader finds none (buy.stripe.com, 2026-12-11: "no total could be read"). Only on
    Stripe's own hosts; None elsewhere, when the parts name no single US dollar amount, or in another currency."""
    if host_of(getattr(page, "url", "")) not in HOSTED_STRIPE_HOSTS:
        return None
    from everything_checkout.legacy.agent_pay.browser import STRIPE_TOTAL_JS
    from everything_checkout.legacy.agent_pay.totals import TotalUnknown, stripe_total

    with contextlib.suppress(Exception):
        reading = await page.evaluate(STRIPE_TOTAL_JS)
        with contextlib.suppress(TotalUnknown):
            total = stripe_total(reading)
            return None if total is None else int(round(total * 100))
    return None


def is_usd(words: str) -> bool:
    return "$" in words and not re.search(r"[€£¥₹]|\b(?:EUR|GBP|CAD|AUD|JPY|INR|MXN)\b", words)
