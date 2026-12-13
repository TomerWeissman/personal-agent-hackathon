# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/stuck_reasons.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Why a walk that found no way on stopped where it did, when the page itself says so. Each is read only once
the walk is lost (navigator._walk_to_pay_step), and only reads: nothing here presses, fills or types.

VPS batch 6 (worker 34cf5aea, 2026-12-02), each reproduced with a read-only look through the worker's own walk
(fake buyer, no card, the order guard on):

- serviceandrepair.sellfy.store: the seller's own required "Terms & conditions" text box under the email.
  Continue was pressed 7 times and the page never moved: only the buyer can answer a seller's question.
- hardwaxsolutions.com (PrestaShop): the guest form carries an invisible reCAPTCHA v3 (ETS module). Its
  Continue POSTed, the store answered 200 with the same step and no message, every time but one in four runs:
  the score check turned the browser away.
- maromausa.com (PrestaShop): the only payment option, "Pay online", says "You will be redirected to an
  external payment page": its card boxes show only on Stripe's page after "Pay Now" is pressed.
"""

import contextlib
import re

from everything_checkout.legacy.agent_pay.card_frames import on_the_stores_site
from playwright.sync_api import Page

from everything_checkout.legacy.jobs import NOT_OURS_TO_ANSWER

# A shown, enabled, required box still empty that is none of the buyer's details (forms.py tags those with
# data-agent-pay-role) and no card, coupon, search or password box: a seller's own question ("Terms &
# conditions", "How did you hear about us?"). Checkboxes and radios are step_choices.py's.
UNANSWERED_JS = r"""() => {
  const NOT_A_QUESTION = /card|cvv|cvc|csc|expir|coupon|discount|promo|gift|search|password|captcha/i;
  const shown = el => { const b = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return b.width > 2 && b.height > 2 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const labelOf = el => ((el.labels && el.labels[0] && el.labels[0].innerText)
    || el.getAttribute('aria-label') || el.placeholder || '')
    .replace(/[*:]/g, ' ').replace(/\s+/g, ' ').trim();
  const boxes = 'textarea, select, input:not([type]), input[type=text], input[type=number]';
  return [...document.querySelectorAll(boxes)]
    .filter(el => (el.required || el.getAttribute('aria-required') === 'true') && !el.disabled && !el.readOnly
      && !el.hasAttribute('data-agent-pay-role') && !String(el.value || '').trim() && shown(el)
      && !NOT_A_QUESTION.test(`${el.name} ${el.id} ${el.autocomplete} ${labelOf(el)}`))
    .map(el => ({
      label: labelOf(el).replace(/"/g, '').slice(0, 60),
      options: el.tagName !== 'SELECT' ? [] : [...el.options].filter(o => !o.disabled && o.value)
        .map(o => o.text.replace(/["()|]/g, '').replace(/\s+/g, ' ').trim().slice(0, 40))
        .filter(Boolean).slice(0, 12),
    }))
    .filter(q => q.label);
}"""
# A question the buyer alone can answer on the store's page (legal, money, identity, age: NOT_OURS_TO_ANSWER).
UNANSWERED = (
    "the store's checkout has a required question of its own ({boxes}) that only the buyer can answer, so "
    "your phone wasn't asked. Nothing was paid"
)
# One the caller can answer (milkbarstore.com's "Occasion", 2026-12-08): never guessed on a real order. The
# Checkout API files it as needs_checkout_answer and reads the questions and options back from these words
# (failures.checkout_questions), so keep their shape: "Label" (one of: A | B).
NEEDS_ANSWER = (
    "the store's checkout asks its own required question{s} {boxes}, which only the buyer can answer: "
    "ask them and retry with checkout_answers. Nothing was paid"
)


def _named(question: dict) -> str:
    options = question.get("options") or []
    return f'"{question["label"]}"' + (f" (one of: {' | '.join(options)})" if options else "")


def unanswered_words(questions: list[dict]) -> str | None:
    """NEEDS_ANSWER for the questions the caller may answer (checkout_answers), else UNANSWERED, else None.
    Each question: {"label", "options", "ours"} (ours: not a NOT_OURS_TO_ANSWER question)."""
    seen = list({q["label"]: q for q in questions if q.get("label")}.values())
    ours = [q for q in seen if q.get("ours")]
    if ours:
        return NEEDS_ANSWER.format(s="s" if len(ours) > 1 else "", boxes=", ".join(map(_named, ours)))
    if seen:
        return UNANSWERED.format(boxes=", ".join(f'"{q["label"]}"' for q in seen))
    return None


def unanswered_question(page: Page) -> str | None:
    """The words for the store's own required boxes still empty (unanswered_words), or None."""
    questions: list[dict] = []
    for frame in page.frames:
        if on_the_stores_site(frame):
            with contextlib.suppress(Exception):
                questions += frame.evaluate(UNANSWERED_JS)
    for question in questions:
        question["ours"] = not NOT_OURS_TO_ANSWER.search(question["label"])
    return unanswered_words(questions)


# A shown form that holds a bot check's answer box (reCAPTCHA, hCaptcha, Turnstile) and a shown step button
# ("Continue", "Next", "Proceed"): the step whose press the bot check judges. A sign-in form's own check
# (catclaws.com's, hidden behind its "Sign in" tab) isn't shown, and a footer sign-up's button says
# "Subscribe", so neither counts. The button's words, or "" when there is none.
BOT_CHECKED_STEP_JS = r"""() => {
  const ANSWER = '[name="g-recaptcha-response"], [name="h-captcha-response"], [name="cf-turnstile-response"]';
  const STEP = /^\W*(?:continue|next|proceed)\b/i;
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const words = el => (el.innerText || el.value || '').trim();
  for (const form of document.querySelectorAll('form')) {
    if (!shown(form) || !form.querySelector(ANSWER)) continue;
    const step = [...form.querySelectorAll('button:not([type=button]), input[type=submit]')]
      .find(el => shown(el) && STEP.test(words(el)));
    if (step) return words(step).slice(0, 40);
  }
  return '';
}"""
BOT_CHECK_REFUSED = (
    'the store\'s invisible bot check (reCAPTCHA or hCaptcha) on this step kept turning its "{words}" away '
    "without a message, so the walk couldn't go on. Nothing was paid"
)


def bot_check_refused(page: Page) -> str | None:
    """BOT_CHECK_REFUSED when the step the walk is stuck on is judged by an invisible bot check, or None."""
    for frame in page.frames:
        if on_the_stores_site(frame):
            with contextlib.suppress(Exception):
                words = frame.evaluate(BOT_CHECKED_STEP_JS)
                if words:
                    return BOT_CHECK_REFUSED.format(words=words)
    return None


# The chosen payment option's own note that the card is taken on another site: PrestaShop's stripe_official
# ("You will be redirected to an external payment page"), and the like. Read only with no card boxes shown.
PAID_ELSEWHERE = re.compile(
    r"\bredirected to (?:an? |the |our )?(?:(?:external|secure|third[- ]party|hosted|stripe)\W+)*"
    r"(?:payment|checkout|pay)\b",
    re.IGNORECASE,
)
CARD_AFTER_ORDER = (
    'this store takes the card only on its payment processor\'s own page, which opens after its "{button}" '
    'button is pressed (it says "{said}"), so there are no card boxes before that button and your phone '
    "wasn't asked. Nothing was paid"
)


def card_after_order(button: str, said: str) -> str:
    """`said`: the shown line that matched PAID_ELSEWHERE."""
    return CARD_AFTER_ORDER.format(button=button[:40], said=said[:80])


# --- No card way to pay at all (VPS batch 7, worker fed82ef1941e, 2026-12-02) ------------------------------
# Each is read only once the walk has an order button and no card boxes, after the card method was tried
# (payment_choice.py). Before these, all of them ended as agent_pay's "the card fields were not found".

# A shown payment option that is a card: Wix's "Credit / Debit Card", Woo's "Debit & Credit Cards", Shopify's
# "Credit card". One shown means a card way exists, so "PayPal only" is never said then.
CARD_OPTION_LINE = re.compile(
    r"^\W*(?:(?:credit|debit)\b.{0,12}\bcards?|cards?|pay (?:with|by) (?:credit |debit )?card)\W*$",
    re.IGNORECASE,
)
# corlutravels.com and blacksheepbikes.com (Wix: "After placing the order, you'll be redirected to PayPal to
# complete payment." above "Place Order & Pay"), nepacrafts.com (Shopify: "You'll be redirected to PayPal to
# complete your purchase" above "Pay now"): PayPal is the only option, and no card is ever asked on the store.
PAYPAL_REDIRECT = re.compile(r"\bredirected to paypal\b", re.IGNORECASE)
PAYPAL_REDIRECT_ONLY = (
    'this checkout takes PayPal only here (it says "{said}" and offers no card option), so there are no card '
    "boxes for Agent Pay. Nothing was paid"
)


def paypal_redirect_only(lines: list[str]) -> str | None:
    """PAYPAL_REDIRECT_ONLY when the page's lines say the order goes on to PayPal and show no card option."""
    said = next((line for line in lines if PAYPAL_REDIRECT.search(line)), "")
    if not said or any(CARD_OPTION_LINE.match(line) for line in lines):
        return None
    return PAYPAL_REDIRECT_ONLY.format(said=" ".join(said.split())[:80])


# Shopify draws each payment option as a "basic-<method>-collapsible" box. kometsales.com's only one is a
# manual method ("basic-customManualPayment-<id>-collapsible": "Komet Sales User", "Payment instructions"),
# paid outside the checkout: no card boxes, and "Complete order" would place the order unpaid. The method's
# name, or "" when any other method is offered.
SHOPIFY_MANUAL_ONLY_JS = r"""() => {
  const methods = [...document.querySelectorAll('[id^="basic-"][id$="-collapsible"]')];
  if (!methods.length || !methods.every(el => /manualpayment/i.test(el.id))) return '';
  const heading = methods[0].parentElement && methods[0].parentElement.querySelector('h3, strong');
  return ((heading && heading.innerText) || 'manual payment').trim().slice(0, 60);
}"""
MANUAL_PAYMENT_ONLY = (
    "this checkout offers no card payment here: its only way to pay is the store's own manual method "
    '("{name}"), settled outside the checkout, so there are no card boxes for Agent Pay. Nothing was paid'
)


def manual_payment_only(page: Page) -> str | None:
    for frame in page.frames:
        if on_the_stores_site(frame):
            with contextlib.suppress(Exception):
                name = frame.evaluate(SHOPIFY_MANUAL_ONLY_JS)
                if name:
                    return MANUAL_PAYMENT_ONLY.format(name=name)
    return None


# WooCommerce PayPal Payments' "Debit & Credit Cards" option (value "ppcp-card-button-gateway") is PayPal's
# own card button, with nothing of its own on the store's page. iliadbooks.com (Woo Blocks, local walks and
# the VPS) had it chosen beside "Place Order", and PayPal's button never drew there. The option's label, or
# "".
PAYPAL_CARD_BUTTON_JS = r"""() => {
  const chosen = document.querySelector('input[type=radio][value^="ppcp-card-button"]:checked');
  if (!chosen) return '';
  const label = (chosen.labels && chosen.labels[0]) || chosen.closest('label');
  return ((label && label.innerText) || 'Debit & Credit Cards').trim().slice(0, 60);
}"""
PAYPAL_CARD_BUTTON = (
    "this store's card option (\"{label}\") is PayPal's own card button, which showed no card boxes on the "
    "store's page before its order button, so there are no card boxes for Agent Pay. Nothing was paid"
)


def paypal_card_button(page: Page) -> str | None:
    for frame in page.frames:
        if on_the_stores_site(frame):
            with contextlib.suppress(Exception):
                label = frame.evaluate(PAYPAL_CARD_BUTTON_JS)
                if label:
                    return PAYPAL_CARD_BUTTON.format(label=label)
    return None


# Shopify's other payment option beside PayPal can be a hosted card processor: shop.m5stack.com (2026-12-05)
# offers "PayPal" (chosen first) and "Allinpay-CNP", which says "You'll be redirected to Allinpay-CNP to
# complete your purchase". Neither draws card boxes on the store's page: the card is typed on the processor's
# own page after "Pay now". Before this, PayPal's line alone made it "PayPal only", which was wrong: the
# person can pay by card there, on their own phone. The first such option's name, or "" (a card option whose
# boxes show, PayPal's own methods and manual methods are left to the checks above and below).
SHOPIFY_OFFSITE_METHOD_JS = r"""() => {
  for (const r of document.querySelectorAll('input[type=radio][id^="basic-"]')) {
    if (/paypal|manualpayment|-secondary$/i.test(r.id)) continue;
    const label = ((r.labels && r.labels[0] && r.labels[0].innerText) || '').trim().replace(/\s+/g, ' ');
    if (label) return label.slice(0, 60);
  }
  return '';
}"""
OFFSITE_CARD_METHOD = (
    'this store takes the card only on its payment processor\'s own page ("{name}", beside PayPal), which '
    "opens after its order button is pressed, so there are no card boxes for Agent Pay before that button "
    "and your phone wasn't asked. Nothing was paid"
)


def offsite_card_method(name: str) -> str | None:
    """OFFSITE_CARD_METHOD for a payment option's name, or None for "" or a plain card option's name."""
    name = " ".join((name or "").split())
    if not name or CARD_OPTION_LINE.match(name):
        return None
    return OFFSITE_CARD_METHOD.format(name=name[:60])


def shopify_offsite_card(page: Page) -> str | None:
    for frame in page.frames:
        if on_the_stores_site(frame):
            with contextlib.suppress(Exception):
                said = offsite_card_method(frame.evaluate(SHOPIFY_OFFSITE_METHOD_JS))
                if said:
                    return said
    return None


def no_card_way(page: Page, lines: list[str]) -> str | None:
    """Why the checkout has no card boxes before its order button (the checks above), or None. An offsite card
    processor beside PayPal is checked before PayPal's own line, so it's never called "PayPal only"."""
    return (
        manual_payment_only(page)
        or paypal_card_button(page)
        or shopify_offsite_card(page)
        or paypal_redirect_only(lines)
    )
