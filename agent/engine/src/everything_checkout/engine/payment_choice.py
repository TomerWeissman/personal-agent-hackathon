"""Getting a checkout to show card boxes when another way to pay is chosen first. Nothing here types and
nothing here can place an order: it picks the store's card payment method (a radio, or its label).

Forked from products/agent_card/checkout_worker/src/checkout_worker/payment_choice.py (CHOOSE_CARD_METHOD_JS,
choose_card_method), made async, with Shopify's payment section added to the radio selector. Learned there:
PayPal can be the default (mrsrichardsonsclass.com, Woo); a saved card is never chosen; Stripe's other methods
(stripe_alipay, stripe_sepa) are not cards; press the radio when it is on top, else its label.
"""

import contextlib
import logging
import re

log = logging.getLogger(__name__)

CHOOSE_CARD_METHOD_JS = r"""() => {
  const card = /stripe|card|credit|debit|braintree_cc|square|woocommerce_payments|authorize|payment options/i;
  const other = new RegExp('paypal|venmo|klarna|afterpay|affirm|sezzle|zip|bank|ach|sepa|ideal|cod|cash|bacs'
    + '|cheque|invoice|crypto|apple|google|amazon|link|gift|store credit|account funds|shop pay|shop_pay'
    + '|credit[ _-]?(?:key|terms|line)|net ?\\d+|alipay|wechat|bancontact|\\beps\\b|p24|przelewy|boleto|oxxo'
    + '|multibanco|giropay|sofort|konbini|pix|blik|twint|direct debit|becs', 'i');
  const brands = /visa|master ?card|amex|american express|discover|jcb|diners|union ?pay|maestro/gi;
  const radios = [...new Set(document.querySelectorAll('input[type=radio][name="payment_method"], '
    + 'input[type=radio][name*="payment" i][name*="method" i], '
    + '[class*="payment" i] input[type=radio]:not([name*="ship" i]):not([name*="deliver" i]), '
    + '[id*="payment" i] input[type=radio]:not([name*="ship" i]):not([name*="deliver" i]), '
    + 'section[aria-label*="payment" i] input[type=radio], fieldset[aria-label*="payment" i] input[type=radio]'))];
  const labelOf = r => (r.labels && r.labels[0]) || r.closest('label');
  const text = r => (labelOf(r) ? labelOf(r).innerText : '') + ' ' + (r.getAttribute('aria-label') || '');
  const shown = r => { const b = (labelOf(r) || r).getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const saved = r => /token|saved/i.test(`${r.name} ${r.value}`) || /ending in|\d{4}|•|\*{3}/i.test(text(r));
  const stripeCard = v => !/^stripe/i.test(v) || /^stripe(?:_cc|_card)?$/i.test(v);
  const isCard = r => {
    if (saved(r) || !stripeCard(r.value)) return false;
    const words = `${r.value} ${r.getAttribute('data-module-name') || ''} ${text(r)}`.replace(brands, ' card ');
    return card.test(words) && !other.test(words);
  };
  const chosen = radios.find(r => r.checked);
  if (chosen && isCard(chosen)) return '';
  const target = radios.find(r => shown(r) && !r.checked && isCard(r));
  if (!target) return '';
  target.scrollIntoView({block: 'center', inline: 'nearest'});
  const box = target.getBoundingClientRect();
  const onTop = box.width > 0 && box.height > 0 &&
    document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2) === target;
  (onTop ? target : (labelOf(target) || target)).setAttribute('data-ec-card-method', '1');
  return target.getAttribute('data-module-name') || target.value || 'card';
}"""
CARD_METHOD = "[data-ec-card-method]"


async def choose_card_method(page, frames=None) -> str:
    """Picks the card payment method where another one is chosen. Returns what was chosen, or ""."""
    for frame in frames if frames is not None else [page.main_frame]:
        with contextlib.suppress(Exception):
            value = await frame.evaluate(CHOOSE_CARD_METHOD_JS)
            if not value:
                continue
            target = frame.locator(CARD_METHOD).first
            try:
                await target.click(timeout=5000)
            finally:
                with contextlib.suppress(Exception):
                    await target.evaluate("el => el.removeAttribute('data-ec-card-method')")
            chosen = re.sub(r"[^\w-]", "", str(value))[:30] or "card"
            log.info("chose the card payment method (%s)", chosen)
            return chosen
    return ""


# Stripe's Payment Element folded as an accordion: a "Card" row not open yet. Only Stripe's own frames are
# looked at, so a store's "Gift cards" link can't be pressed (old engine payment_choice.open_stripe_card_row).
STRIPE_CARD_ROW = re.compile(r"^\s*card\b", re.IGNORECASE)


def stripe_frames(page) -> list:
    return [f for f in page.frames if (f.url.split("/")[2:3] or [""])[0] == "js.stripe.com"]


async def open_stripe_card_row(page) -> bool:
    for frame in stripe_frames(page):
        for role in ("button", "tab"):
            with contextlib.suppress(Exception):
                rows = frame.get_by_role(role, name=STRIPE_CARD_ROW)
                for index in range(min(await rows.count(), 3)):
                    row = rows.nth(index)
                    opened = await row.get_attribute("aria-expanded") or await row.get_attribute(
                        "aria-selected"
                    )
                    if opened == "false" and await row.is_visible():
                        await row.click(timeout=5000)
                        log.info("opened Stripe's Card option")
                        return True
    return False


# Stripe Link's "save my info" boxes, unticked with their own checkbox only (old engine stripe_link.py).
UNTICK_LINK_JS = r"""() => {
  const SAVE = /with link\b|save my (?:info|information|details)|securely save/i;
  let unticked = 0;
  for (const box of document.querySelectorAll('input[type=checkbox], [role=checkbox]')) {
    const ticked = box.tagName === 'INPUT' ? box.checked : box.getAttribute('aria-checked') === 'true';
    const label = (box.labels && box.labels[0] && box.labels[0].innerText) || box.getAttribute('aria-label')
      || (box.closest('label') || {}).innerText || '';
    if (ticked && SAVE.test(label)) { box.click(); unticked++; }
  }
  return unticked;
}"""


async def untick_link_save(page) -> int:
    unticked = 0
    for frame in [page.main_frame, *stripe_frames(page)]:
        with contextlib.suppress(Exception):
            unticked += int(await frame.evaluate(UNTICK_LINK_JS) or 0)
    return unticked
