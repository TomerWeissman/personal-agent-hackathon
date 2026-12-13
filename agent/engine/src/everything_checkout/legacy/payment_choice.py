# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/payment_choice.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Getting a checkout to show card boxes when another way to pay is chosen first. Nothing here types, and
nothing here can place an order: it picks the store's card payment method and opens Stripe's Card option.

mrsrichardsonsclass.com (WooCommerce, 2026-11-10, read-only on the live page): PayPal was the default
payment method, so the order button said "Proceed to PayPal" and no card boxes showed. The worker found no way
on and pressed the header's "CHECKOUT" link 7 times, each one reloading /checkout, which emptied the email and
name (Woo keeps only the address across a reload). Choosing the "Payment options" (stripe) method turned the
button into "Place order" and showed Stripe's Payment Element folded as an accordion ("Card" / "Bank"), and
pressing its "Card" row showed the card boxes.
"""

import contextlib
import logging
import re
from urllib.parse import urlsplit

from everything_checkout.legacy.agent_pay.card_frames import on_the_stores_site
from playwright.sync_api import Frame, Page

from everything_checkout.legacy.departures import pressed

log = logging.getLogger(__name__)

# A store's payment-method radios: Woo's name="payment_method", others' "payment...method", and Ecwid's
# unnamed radios inside its payment step (.ec-cart-step--payment, labelled "PayPal" / "Credit or debit card",
# ladyandthecarpenter.com 2026-11-10). The card one is chosen by its value, its module or its label; a wallet,
# pay-later, bank or cash one never is. PrestaShop's radios (name="payment-option") have no value: its module
# name (data-module-name="stripe_official", "a4pmyvirtualmerchant", "ps_checkout-paypal") says which is which.
# What gets pressed is the radio itself when it is on top at its centre, else its label, as a person
# would: a label reads like an order ("Pay with Credit Card", catclaws.com, VPS batch 6, 2026-12-02), a
# radio never does.
CHOOSE_CARD_METHOD_JS = r"""() => {
  const card = /stripe|card|credit|debit|braintree_cc|square|woocommerce_payments|authorize|payment options/i;
  const other = new RegExp('paypal|venmo|klarna|afterpay|affirm|sezzle|zip|bank|ach|sepa|ideal|cod|cash|bacs'
    + '|cheque|invoice|crypto|apple|google|amazon|link|gift|store credit|account funds'
    + '|credit[ _-]?(?:key|terms|line)|net ?\\d+|alipay|wechat|bancontact|\\beps\\b|p24|przelewy|boleto|oxxo'
    + '|multibanco|giropay|sofort|konbini|pix|blik|twint|direct debit|becs', 'i');
  const brands = /visa|master ?card|amex|american express|discover|jcb|diners|union ?pay|maestro/gi;
  const radios = [...new Set(document.querySelectorAll('input[type=radio][name="payment_method"], '
    + 'input[type=radio][name*="payment" i][name*="method" i], '
    + '[class*="payment" i] input[type=radio]:not([name*="ship" i]):not([name*="deliver" i])'))];
  const labelOf = r => (r.labels && r.labels[0]) || r.closest('label');
  const text = r => (labelOf(r) ? labelOf(r).innerText : '');
  const shown = r => { const b = (labelOf(r) || r).getBoundingClientRect();
    return b.width > 0 && b.height > 0; };
  // A saved card (Woo Blocks' saved tokens, "Mastercard ending in 4444") is never chosen: the store would
  // charge a card the phone never approved.
  const saved = r => /token|saved/i.test(`${r.name} ${r.value}`) || /ending in|\d{4}|•|\*{3}/i.test(text(r));
  // Stripe's other methods share its prefix (stripe_alipay, stripe_sepa): only its card ones count.
  const stripeCard = v => !/^stripe/i.test(v) || /^stripe(?:_cc|_card)?$/i.test(v);
  const isCard = r => {
    if (saved(r) || !stripeCard(r.value)) return false;
    const words = `${r.value} ${r.getAttribute('data-module-name') || ''} ${text(r)}`.replace(brands, ' ');
    return card.test(words) && !other.test(words);
  };
  const chosen = radios.find(r => r.checked);
  if (chosen && isCard(chosen)) return '';
  const target = radios.find(r => shown(r) && !r.checked && isCard(r));
  if (!target) return '';
  target.scrollIntoView({block: 'center', inline: 'nearest'});  // off screen, nothing is on top of it
  const box = target.getBoundingClientRect();
  const onTop = box.width > 0 && box.height > 0 &&
    document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2) === target;
  (onTop ? target : (labelOf(target) || target)).setAttribute('data-agent-pay-card-method', '1');
  return target.getAttribute('data-module-name') || target.value || 'card';
}"""
CARD_METHOD = "[data-agent-pay-card-method]"
# Stripe's Payment Element, folded: a "Card" row (an accordion button, or a tab) not open yet.
STRIPE_CARD_ROW = re.compile(r"^\s*card\b", re.IGNORECASE)


def _stripe_frames(page: Page) -> list[Frame]:
    return [frame for frame in page.frames if (frame.url.split("/")[2:3] or [""])[0] == "js.stripe.com"]


def choose_card_method(page: Page) -> bool:
    """Picks the store's card payment method when another (PayPal) is chosen. True if it changed."""
    for frame in page.frames:
        if not on_the_stores_site(frame):
            continue
        with contextlib.suppress(Exception):
            value = frame.evaluate(CHOOSE_CARD_METHOD_JS)
            if not value:
                continue
            target = frame.locator(CARD_METHOD).first
            try:
                pressed(page)
                target.click(timeout=5000)
            finally:
                with contextlib.suppress(Exception):
                    target.evaluate("el => el.removeAttribute('data-agent-pay-card-method')")
            log.info("chose the card payment method (%s)", re.sub(r"[^\w-]", "", value)[:30])
            return True
    return False


# Stripe's own hosted checkout (buy.stripe.com, checkout.stripe.com) folds its methods in its own page, not in
# a frame: a "Card" row over "Cash App Pay" and "Bank", whose button ("Pay with card") has no size, so a
# person presses the row. buy.stripe.com/14AdR91jf8Vj2wu7ur1Jm01 showed no card boxes until it was pressed,
# and the job ended "the card fields were not found" (VPS run 2026-12-01; read-only look the same day). Read
# by host, as only Stripe writes that page.
HOSTED_STRIPE_HOSTS = ("buy.stripe.com", "checkout.stripe.com")
HOSTED_CARD_ROW = ".card-accordion-item-cover"


def _open_hosted_card_row(page: Page) -> bool:
    if (urlsplit(page.url).hostname or "").lower() not in HOSTED_STRIPE_HOSTS:
        return False
    with contextlib.suppress(Exception):
        row = page.main_frame.locator(HOSTED_CARD_ROW).first
        if row.count() and row.is_visible():
            pressed(page)
            row.click(timeout=5000)
            log.info("opened Stripe's Card option")
            return True
    return False


def open_stripe_card_row(page: Page) -> bool:
    """Opens the "Card" row of a folded Stripe Payment Element, or of Stripe's hosted checkout. Only Stripe's
    own frame (or page) is looked at, so a store's "Gift cards" link can't be the one pressed. True if it
    pressed one."""
    if _open_hosted_card_row(page):
        return True
    for frame in _stripe_frames(page):
        for role in ("button", "tab"):
            with contextlib.suppress(Exception):
                rows = frame.get_by_role(role, name=STRIPE_CARD_ROW)
                for index in range(min(rows.count(), 3)):
                    row = rows.nth(index)
                    opened = row.get_attribute("aria-expanded") or row.get_attribute("aria-selected")
                    if opened == "false" and row.is_visible():
                        pressed(page)
                        row.click(timeout=5000)
                        log.info("opened Stripe's Card option")
                        return True
    return False
