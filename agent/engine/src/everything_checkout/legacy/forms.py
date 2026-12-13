# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/forms.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Fills the buyer's details into a checkout. Never a card: card-like boxes and payment frames are skipped.

Each visible, empty box on the store's own frames is named by its autocomplete attribute first, then by its
name, id, placeholder and label. Only empty boxes are filled, except the country, state, city and ZIP, which
stores preset from the server's location (Wix: a California ZIP), so those are set whenever they differ.
WooCommerce's country and state are real <select>s shrunk to 1x1 px behind selectWoo's span: they count as
shown, and after one changes the page's totals get time to refresh. Footer and newsletter sign-up boxes are
never filled. Each typed value is re-read and, if dropped, typed key by key; only one that stuck counts.
Phone boxes go through phone_box.py (the number's own country in a dial-code picker). A searchable picker
(Lemon Squeezy's vue-select state) is opened, typed into and checked.

Tick boxes: pre-ticked sign-up, marketing, account and saved-details boxes are unticked; the store's own
"I agree to the terms" box is ticked (Tomer's minimal-guardrails policy), and the phone is told so.

Stripe's Address Element (Squarespace's shipping address) lives in a js.stripe.com frame. That frame is filled
too, but only its address boxes (ids shippingAddress-*/billingAddress-*), never an email box, which would wake
Stripe Link, and never a frame that also holds a card box. Stripe's Link Authentication Element (Lemon
Squeezy's email box) gets the checkout email, which can be the account's real one (#173, so Link may know
it). If Link then opens its code box, that box is closed with Link's own control and the fill goes on as a
guest (2026-11-12); if it can't be closed, or closing it emptied the email, the job stops.
"""

import contextlib
import logging
import os
import re
from urllib.parse import urlsplit

from everything_checkout.legacy.agent_pay.browser import SIGN_UP, TERMS, CheckoutError, link_code_box_open
from everything_checkout.legacy.agent_pay.card_frames import on_the_stores_site
from playwright.sync_api import Frame, Locator, Page

from everything_checkout.legacy.box_typing import SETTLE_MS, type_in
from everything_checkout.legacy.jobs import Buyer
from everything_checkout.legacy.phone_box import fill_phone
from everything_checkout.legacy.stripe_link import LINK_CODE_STOP, close_link_code_box

log = logging.getLogger(__name__)
# What ends the job from here, with a reason safe for the relay: a required phone box that only takes US
# numbers (PhoneNeedsUS), or Link's code box (LinkCodeStop).
FormStop = CheckoutError


class LinkCodeStop(CheckoutError):
    """Stripe Link opened its code box after the email went in. The text is safe to send to the relay."""


ROLE_ATTRIBUTE = "data-agent-pay-role"
# A searchable picker's own box, filled by choosing an option rather than typing.
PICK_ATTRIBUTE = "data-agent-pay-pick"
# The choice a searchable picker shows (vue-select's .vs__selected), which its search box doesn't hold.
PICKED_TEXT_JS = """el => { const root = el.closest('.v-select') || el.closest('[role=combobox]');
  const shown = root && root.querySelector('.vs__selected, [class*="singleValue"]');
  return shown ? shown.innerText.trim() : ''; }"""
# The option a searchable picker has highlighted (the one Enter chooses), in the list its box controls.
HIGHLIGHTED_JS = """el => { const id = el.getAttribute('aria-controls');
  const root = el.closest('.v-select') || el.closest('[role=combobox]') || document;
  const list = (id && document.getElementById(id)) || root.querySelector('[role=listbox]');
  const on = list && list.querySelector('.vs__dropdown-option--highlight, [role=option][aria-selected=true]');
  return on ? on.innerText.trim() : ''; }"""
# How far down a filtered list the keyboard looks for the exact option ("Kansas" lists "Arkansas" first).
MAX_OPTION_STEPS = 12
CARD_BOX_JS = """() => !!document.querySelector(
  'input[autocomplete^="cc-"], input[name="cardnumber"], input[name="number"]')"""
LINK_EMAIL_BOX = 'input[type="email"], input[name="email"], input[autocomplete="email"]'
# How long Link's code box gets to open after the email went in.
LINK_APPEAR_MS = 2500
# Each tagged box's own number, so a box the page removes is skipped instead of shifting the others.
NUMBER_ATTRIBUTE = "data-agent-pay-n"
# Tags each box with what it's for. Card-like boxes, passwords, hidden boxes and sign-up forms get no tag, so
# they're never touched.
TAG_BOXES_JS = r"""(addressOnly) => {
  const NEVER = new RegExp('card|\\bcc|ccnum|cvv|cvc|csc|security.?code|expir|exp.?date|iban' +
    '|account.?number|routing|coupon|discount|gift|promo|search|password', 'i');
  const AUTO = {
    'email': 'email', 'given-name': 'first', 'family-name': 'last', 'name': 'name',
    'address-line1': 'line1', 'street-address': 'line1', 'address-line2': 'line2',
    'address-level2': 'city', 'address-level1': 'state', 'postal-code': 'zip',
    'tel': 'phone', 'tel-national': 'phone', 'country': 'country', 'country-name': 'country',
  };
  // A full-name box is checked before first and last: Gumroad's ":r3:fullName" holds "lName", which once
  // got it only the last name. "Name on card" (cardholder) is the full name too.
  const FULL_NAME = /full.?name|your name|recipient|card.?holder|name on (?:the )?card/i;
  const WORDS = [
    ['email', /e-?mail/i], ['name', FULL_NAME], ['first', /first.?name|given|(?:^|[^a-z])fname/i],
    ['last', /last.?name|surname|family|(?:^|[^a-z])lname/i],
    // Magento labels its boxes "Street Address: Line 2" (colon and space between, frontiercoop.com
    // 2026-12-01), which a one-letter gap missed: line 2 got the street through /street/.
    ['line2', /address\W*(?:line)?\W*2\b|\bline\W*2\b|\bapt|suite|apartment|\bunit\b/i],
    ['line1', /address.?(?:line)?.?1|street|^address|address$|shipping.?address/i],
    // Country before state: Wix's "Country/Region" box once matched "region" and got the state.
    ['city', /city|town|locality/i], ['country', /country/i], ['state', /state|province|region|zone/i],
    ['zip', /zip|postal|post.?code/i], ['phone', /phone|mobile|\btel\b/i],
    ['name', /^(?:full.?)?name$|your name|recipient|full.?name/i],
  ];
  // A box folded away inside a closed section still has its own size: selenepets.com's Whop checkout folds
  // its billing address into an inert "height: 0; overflow: hidden" box while "Use shipping address as
  // billing address" is ticked. Tagged, its five boxes never kept a value and were counted as refused, so
  // the job stopped before the phone (VPS batch 7, local walk 2026-12-02).
  const folded = el => {
    if (el.closest('[inert]')) return true;
    for (let up = el.parentElement; up && up !== document.body; up = up.parentElement) {
      const style = getComputedStyle(up);
      if (!/hidden|clip/.test(`${style.overflowX} ${style.overflowY}`)) continue;
      const box = up.getBoundingClientRect();
      if (box.width < 2 || box.height < 2) return true;
    }
    return false;
  };
  const plainShown = el => {
    const box = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return box.width > 2 && box.height > 2 && style.visibility !== 'hidden' && style.display !== 'none'
      && !folded(el);
  };
  // WooCommerce's selectWoo/select2 shrinks the real <select> to 1x1 px and shows a span after it instead.
  const shown = el => {
    const next = el.nextElementSibling;
    // Select2 3.x draws its box before the <select> it hides (display: none): ultrasabers.com's state box was
    // never tagged, so Woo's guessed "Texas" stayed beside the buyer's 94103 and shipping was never priced
    // (VPS batch 5 and a read-only look, 2026-12-02).
    const before = el.previousElementSibling;
    if (el.tagName !== 'SELECT') return plainShown(el);
    if (next && next.classList.contains('select2-container')) return plainShown(next);
    if (before && before.classList.contains('select2-container') && before.id === `s2id_${el.id}`)
      return plainShown(before);
    if (el.classList.contains('select2-hidden-accessible'))
      return !!el.parentElement && plainShown(el.parentElement);
    return plainShown(el);
  };
  // A footer or newsletter sign-up box (Squarespace's "Sign Up" block) is never the checkout's.
  const SIGN_UP_FORM = /newsletter|subscribe|sign.?up|mailing.?list|klaviyo|mailchimp|mc-embedded/i;
  const inSignUp = el => {
    if (el.closest('footer')) return true;
    const form = el.closest('form');
    if (!form) return !!el.closest('[class*="newsletter" i], [id*="newsletter" i]');
    const fields = form.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio])');
    const submits = [...form.querySelectorAll('button, input[type=submit]')]
      .map(b => b.innerText || b.value || '').join(' ');
    const about = [form.id, form.className, form.getAttribute('action') || '', submits].join(' ');
    return fields.length <= 3 && SIGN_UP_FORM.test(about);
  };
  let tagged = 0;
  for (const el of document.querySelectorAll('input, select')) {
    el.removeAttribute('data-agent-pay-role');
    el.removeAttribute('data-agent-pay-n');
    el.removeAttribute('data-agent-pay-pick');
    // The browser's own reading: Wix's phone box is type="phone", which browsers treat as text.
    const type = (el.tagName === 'INPUT' ? el.type : el.getAttribute('type') || 'text').toLowerCase();
    // A searchable picker's own box (Lemon Squeezy's vue-select state): only its placeholder and label say
    // what it's for, as its aria-label is "Search for option".
    const pick = type === 'search' && !!el.closest('[role=combobox], .v-select');
    if (el.tagName === 'INPUT' && !pick && !['text', 'email', 'tel', ''].includes(type)) continue;
    if (el.disabled || el.readOnly || !shown(el) || inSignUp(el)) continue;
    if (addressOnly && !/^(?:shipping|billing)Address-/.test(el.id)) continue;
    const label = el.labels && el.labels[0] ? el.labels[0].innerText : '';
    // "Address*" (Wix): the required-field star and colons would keep ^address / address$ from matching.
    // BigCommerce prefixes every box's name with its address ("shippingAddress.customFields.field_26"), which
    // /shipping.?address/ read as the street: multipure.com's "How Did You Hear About Us?" picker and its
    // Comments box were tagged line1 (VPS batch 6, 2026-12-02). Only what follows the prefix names the box.
    const name = (el.name || '').replace(/^(?:shipping|billing)Address\./i, '');
    const named = pick ? [el.placeholder, label]
      : [name, el.id, el.placeholder, el.getAttribute('aria-label'), label];
    const words = named.join(' ').replace(/[*:]/g, ' ').trim();
    const auto = (el.getAttribute('autocomplete') || '').toLowerCase().split(/\s+/).filter(
      token => !token.startsWith('section-') && !['shipping', 'billing'].includes(token)).join(' ');
    // The cardholder's name is no card detail: on the store's own page it gets the buyer's full name.
    const holder = (auto === 'cc-name' || /card.?holder|name on (?:the )?card/i.test(words))
      && !/number|cvv|cvc|csc|expir|security/i.test(words);
    if (!holder && (auto.startsWith('cc-') || NEVER.test(words))) continue;
    // A company box is never the street: BigCommerce's is named "shippingAddress.company", and /shipping
    // address/ gave it "1 Main St" (starwest-botanicals.com, read-only look 2026-12-02).
    if (auto === 'organization' || /\bcompany\b|organi[sz]ation/i.test(words)) continue;
    let role = holder ? 'name' : AUTO[auto] || '';
    if (!role) for (const [name, pattern] of WORDS) if (pattern.test(words)) { role = name; break; }
    // An email box with no name, label or autocomplete (Gumroad's checkout) still says what it is.
    if (!role && type === 'email') role = 'email';
    if (addressOnly && role === 'email') continue;
    if (pick && !['state', 'country'].includes(role)) continue;
    if (role) {
      if (pick) el.setAttribute('data-agent-pay-pick', '1');
      el.setAttribute('data-agent-pay-role', role);
      el.setAttribute('data-agent-pay-n', String(tagged++));
    }
  }
  return tagged;
}"""
# What a sign-up, marketing, account or saved-details box says: agent_pay's wording, plus "Yes, I want to
# receive emails from ..." (MailerLite on Woo) and Sellfy's "Remember my details on this browser".
SIGN_UP_WORDS = (
    SIGN_UP.pattern
    + r"|create an? account|save (?:my|this) (?:info|information|details)"
    + r"|remember (?:me|my (?:details|info|information))|\blink\b"
    + r"|receive (?:e-?mails?|news|updates|offers|texts?|sms|promotions)|keep me (?:updated|posted|informed)"
    # A store's own wording for Shopify's email box: "Be the first to hear about limited edition vinyl".
    + r"|first to (?:hear|know|find out)|exclusive (?:offers|deals|access|news)"
)
TICK_WORDS = {"signUp": SIGN_UP_WORDS, "terms": TERMS.pattern}
# A box's words: its label, its aria-label, the label around it, or a short parent's text.
LABEL_OF_JS = r"""const labelOf = box => {
    const parent = box.parentElement ? box.parentElement.innerText || '' : '';
    return (box.labels && box.labels[0] && box.labels[0].innerText) || box.getAttribute('aria-label')
      || (box.closest('label') || {}).innerText || (parent.length < 300 ? parent : '') || box.name || '';
  };"""
# Pre-ticked boxes that would sign the buyer up, save their details or create an account. Never a terms box.
UNTICK_JS = (
    r"""({signUp, terms}) => {
  const SIGN_UP = new RegExp(signUp, 'i'), TERMS = new RegExp(terms, 'i');
  """
    + LABEL_OF_JS
    + r"""
  const isTicked = box => box.tagName === 'INPUT' ? box.checked : box.getAttribute('aria-checked') === 'true';
  let unticked = 0;
  for (const box of document.querySelectorAll('input[type=checkbox], [role=checkbox]')) {
    const label = labelOf(box);
    const agreement = box.id === 'terms' || (TERMS.test(label) && !SIGN_UP.test(label));
    // Its name too: Shopify's boxes are marketing_opt_in and sms_marketing_opt_in, whatever the store wrote.
    const signsUp = SIGN_UP.test(`${label} ${box.name || ''} ${box.id}`);
    if (!isTicked(box) || agreement || !signsUp) continue;
    box.click();
    // A box whose script put the tick back: its label, as a person would click.
    if (isTicked(box) && box.labels && box.labels[0]) box.labels[0].click();
    if (!isTicked(box)) unticked++;
  }
  return unticked;
}"""
)
# Tomer's minimal-guardrails policy: the store's own "I agree to the terms" box is ticked before the phone is
# asked, never one that also signs up, saves details or makes an account. Woo's is #terms. Each box ticked
# here is marked, so the approval can say the terms were agreed to.
AGREED_ATTRIBUTE = "data-agent-pay-agreed"
TICK_TERMS_JS = (
    r"""({signUp, terms}) => {
  const SIGN_UP = new RegExp(signUp, 'i'), TERMS = new RegExp(terms, 'i');
  const shown = el => { if (!el) return false; const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  """
    + LABEL_OF_JS
    + r"""
  let ticked = 0;
  for (const box of document.querySelectorAll('input[type=checkbox]')) {
    if (box.checked || box.disabled) continue;
    const label = labelOf(box);
    if (!(box.id === 'terms' || TERMS.test(label)) || SIGN_UP.test(label)) continue;
    if (!shown(box) && !shown(box.labels && box.labels[0]) && !shown(box.closest('label'))) continue;
    box.click();
    if (box.checked) { box.setAttribute('data-agent-pay-agreed', '1'); ticked++; }
  }
  return ticked;
}"""
)
AGREED_JS = f"() => !!document.querySelector('input[{AGREED_ATTRIBUTE}]:checked')"
# WooCommerce greys its order review out while it recomputes shipping and tax after a country or state change.
# Magento shows a spinner over its shipping methods while it asks for rates, and its Next button stays hidden
# until they come: frontiercoop.com's walk read the page then and ended as a lost way (2026-12-01).
BUSY_JS = """() => !!document.querySelector(
  '.blockUI.blockOverlay, .woocommerce-checkout-review-order.processing, form.checkout.processing')
  || [...document.querySelectorAll('.loading-mask, [data-role="spinner"], [data-role="checkout-loader"]')]
    .some(el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0
      && getComputedStyle(el).visibility !== 'hidden'; })"""
TOTALS_WAIT_MS = 10000
POLL_MS = 250
# How long an address box gets to show its suggestions before its list is closed (Wix asks its own place
# service, /api/wix-atlas-service-web/v2/predict, a moment after the words change).
SUGGESTIONS_MS = 800

# A Stripe frame holding Stripe's Address Element and no card box.
STRIPE_ADDRESS_JS = """() => !!document.querySelector('[id^="shippingAddress-"], [id^="billingAddress-"]')
  && !document.querySelector('input[autocomplete^="cc-"], input[name="cardnumber"], input[name="number"]')"""
# Stores preset these from the server's location: set them to the buyer's whenever they differ.
PRESET_ROLES = {"country", "state", "city", "zip"}
COUNTRY_NAMES = ["US", "USA", "United States", "United States (US)", "United States of America"]
SELECTED_JS = "el => [el.value, el.selectedIndex >= 0 ? el.options[el.selectedIndex].text : '']"


def values_for(buyer: Buyer) -> dict[str, str]:
    return {
        # An alias Stripe Link doesn't know, so it never asks the buyer for a code.
        # Already the checkout email (runner.with_checkout_email): real or plus-alias, per account.
        "email": buyer.email,
        "first": buyer.first_name,
        "last": buyer.last_name,
        "name": buyer.name,
        "line1": buyer.line1,
        "line2": buyer.line2,
        "city": buyer.city,
        "state": buyer.state,
        "zip": buyer.zip,
        "phone": buyer.mobile,
        "country": buyer.country,
    }


# Each option's value and label, read once: select_option waits its whole timeout for an option that isn't
# there, and trying each of the US's names by value and by label cost 5 s a miss. multipure.com's checkout
# (VPS batch 6, 2026-12-02) spent 50 to 100 s in every fill, and the job ran out of its 3 minutes.
OPTIONS_JS = "el => [...el.options].map(o => [o.value, (o.label || o.text || '').trim()])"


def _choose(select: Locator, role: str, buyer: Buyer) -> bool:
    """A picker: the state by code or name, the country as US by code or name. True only if it changed;
    select_option fires the input and change events selectWoo and Woo's checkout listen to."""
    if role not in ("state", "country"):
        return False
    wanted = [buyer.state, buyer.state_name] if role == "state" else COUNTRY_NAMES
    if any(_same(text, wanted) for text in select.evaluate(SELECTED_JS)):
        return False
    value = _option_for(select.evaluate(OPTIONS_JS), wanted)
    if value is None:
        return False
    with contextlib.suppress(Exception):
        # force: selectWoo's real <select> is 1x1 px, which Playwright's checks would wait on.
        select.select_option(value=value, timeout=5000, force=True)
        return True
    return False


def _option_for(options: list[list[str]], wanted: list[str]) -> str | None:
    """The value of the first option whose value or label is one of `wanted`, in `wanted`'s order."""
    for word in (w.strip().lower() for w in wanted if w):
        for value, label in options:
            if word in (value.strip().lower(), label.lower()):
                return value
    return None


def _same(current: str, wanted: list[str]) -> bool:
    return current.strip().lower() in {value.strip().lower() for value in wanted if value}


def _pick_option(box: Locator, words: str) -> None:
    """A combobox (Wix's state box): after typing, the listed option with exactly these words."""
    with contextlib.suppress(Exception):
        option = box.page.get_by_role("option", name=words, exact=True)
        if option.count():
            option.first.click(timeout=5000)


def _close_suggestions(box: Locator) -> None:
    """An address box that suggests places as you type (Wix's Address, aria-autocomplete="both"): its list is
    closed with Escape, which keeps the typed words. Left open, the next Tab or blur picks the first
    suggestion, and Wix then rewrites City, State and ZIP from that place (live, 2026-12-01: "350 5th Ave"
    then Tab gave Brooklyn, 11215-2813). Only while the box says its list is open."""
    with contextlib.suppress(Exception):
        box.page.wait_for_timeout(SUGGESTIONS_MS)
        if box.get_attribute("aria-expanded") == "true":
            box.press("Escape")


def _fill_one(box: Locator, role: str, value: str, buyer: Buyer) -> bool:
    if box.evaluate("el => el.tagName") == "SELECT":
        return _choose(box, role, buyer)
    current = box.input_value()
    wanted = {"state": [value, buyer.state_name], "country": [value, *COUNTRY_NAMES]}
    wanted = wanted.get(role, [value])
    if not value or (current and (role not in PRESET_ROLES or _same(current, wanted))):
        return False
    combobox = box.get_attribute("role") == "combobox"
    combobox_words = {"state": buyer.state_name, "country": "United States"}
    typed = combobox_words.get(role, value) if combobox else value
    if combobox:
        box.fill(typed, timeout=10000)
        _pick_option(box, typed)
        if role not in combobox_words:
            _close_suggestions(box)
        return True
    # Read back after the page settled, typed key by key only into an empty box, and counted only if it stuck:
    # a billing ZIP that differs from the saved one fails the bank's address check.
    if type_in(box, typed, _matches):
        return True
    log.warning("a %s box didn't keep the buyer's value", role)
    return False


def _matches(value: str, typed: str) -> bool:
    """The same words, or the same digits once a mask has formatted them ("94103", "(415) 555-0100"), with
    at most a dial code in front. The value twice is no match."""
    if " ".join(value.split()).lower() == " ".join(typed.split()).lower():
        return True
    digits, kept = re.sub(r"\D", "", typed), re.sub(r"\D", "", value)
    return len(digits) >= 5 and kept.endswith(digits) and len(kept) - len(digits) <= 3


def _is_select(box: Locator) -> bool:
    with contextlib.suppress(Exception):
        return box.evaluate("el => el.tagName") == "SELECT"
    return False


def _picked_text(box: Locator) -> str:
    return box.evaluate(PICKED_TEXT_JS) or ""


def _highlight(box: Locator, words: str) -> bool:
    """Arrow down the filtered list until the exact option is highlighted. False if it never is."""
    for _ in range(MAX_OPTION_STEPS):
        if _same(box.evaluate(HIGHLIGHTED_JS) or "", [words]):
            return True
        box.press("ArrowDown")
    return False


def _fill_pick(frame: Frame, box: Locator, role: str, buyer: Buyer) -> bool:
    """A searchable picker (Lemon Squeezy's vue-select state): opened, the name typed, the exact option
    highlighted with the keyboard and chosen with Enter, then checked. True only if the picker now shows it.

    The keyboard, not a click: on Lemon Squeezy's live checkout (2026-11-10) a real click on an option closes
    the list without choosing it (the press blurs the search box first), while Enter on the highlighted option
    chooses it. A click is the fallback only when the keyboard never reaches the exact option."""
    words = buyer.state_name if role == "state" else "United States"
    wanted = [buyer.state, buyer.state_name] if role == "state" else COUNTRY_NAMES
    if not words or _same(_picked_text(box), wanted):
        return False
    box.click(timeout=5000)
    box.press_sequentially(words, delay=20, timeout=10000)
    frame.page.wait_for_timeout(POLL_MS)
    if _highlight(box, words):
        box.press("Enter")
    else:
        option = frame.get_by_role("option", name=words, exact=True)
        if option.count() and option.first.is_visible():
            option.first.click(timeout=5000)
    frame.page.wait_for_timeout(POLL_MS)
    if _same(_picked_text(box), wanted):
        return True
    log.warning("a %s picker didn't take the buyer's choice", role)
    return False


def _fill_tagged_box(frame: Frame, box: Locator, values: dict[str, str], buyer: Buyer) -> bool:
    role = box.get_attribute(ROLE_ATTRIBUTE, timeout=2000) or ""
    if box.get_attribute(PICK_ATTRIBUTE):
        return _fill_pick(frame, box, role, buyer)
    if role == "phone" and not _is_select(box):
        return fill_phone(frame, box, values["phone"])
    return _fill_one(box, role, values.get(role, ""), buyer)


BATCH_FILL = "CHECKOUT_BATCH_FILL"
# Each tagged box's facts in one read (what _fill_tagged_box asks box by box), and every tagged box's value.
BOX_FACTS_JS = """() => [...document.querySelectorAll('[data-agent-pay-n]')].map(el => ({
  n: Number(el.getAttribute('data-agent-pay-n')), role: el.getAttribute('data-agent-pay-role') || '',
  pick: !!el.getAttribute('data-agent-pay-pick'), select: el.tagName === 'SELECT',
  combobox: el.getAttribute('role') === 'combobox',
  value: el.tagName === 'SELECT' ? '' : String(el.value == null ? '' : el.value)}))"""
# How long a box found a moment ago gets to answer: a store that redraws its form (Ecwid) drops our tags, and
# a call on a box that is gone would otherwise wait the page's whole default timeout (30 s) per box.
GONE_MS = 2000
VALUES_JS = """() => Object.fromEntries([...document.querySelectorAll('[data-agent-pay-n]')]
  .map(el => [el.getAttribute('data-agent-pay-n'), String(el.value == null ? '' : el.value)]))"""


def batch_fill() -> bool:
    return os.environ.get(BATCH_FILL, "0") == "1"


def _fill_tagged(frame: Frame, buyer: Buyer, address_only: bool) -> tuple[int, bool]:
    """How many boxes were filled, and whether a picker changed (the page may rebuild the boxes after it)."""
    if batch_fill():
        return _fill_tagged_batched(frame, buyer, address_only)
    filled, picked = 0, False
    values = values_for(buyer)
    tagged = frame.evaluate(TAG_BOXES_JS, address_only)
    for index in range(tagged):
        box = frame.locator(f'[{NUMBER_ATTRIBUTE}="{index}"]')
        # Gone: the page rebuilt it after an earlier box changed (Woo's state box after the country).
        if not box.count():
            continue
        try:
            changed = _fill_tagged_box(frame, box, values, buyer)
        except FormStop:
            raise
        except Exception:
            continue
        filled += changed
        picked = picked or (changed and _is_select(box))
    return filled, picked


def _plain_value(fact: dict, current: str, values: dict[str, str], buyer: Buyer) -> str:
    """For a plain text box (no picker, select, combobox or phone): what _fill_one would type into it now,
    or "" when it would leave the box alone. The same rules as _fill_one."""
    role = fact["role"]
    value = values.get(role, "")
    wanted = {"state": [value, buyer.state_name], "country": [value, *COUNTRY_NAMES]}.get(role, [value])
    if not value or (current and (role not in PRESET_ROLES or _same(current, wanted))):
        return ""
    return value


def _fill_tagged_batched(frame: Frame, buyer: Buyer, address_only: bool) -> tuple[int, bool]:
    """CHECKOUT_BATCH_FILL=1: _fill_tagged with the same boxes, values and keys, read back once.

    The boxes' facts (role, kind, value) are read in one call instead of box by box, so a plain box that
    already holds what it should costs no call at all (the navigator fills the page again on every step), and
    a box the page redrew away is given GONE_MS, not the page's 30 s. A plain text box gets the same fill() as
    type_in's first try (the browser's own input events), but the page's moment to redraw (box_typing's
    SETTLE_MS) is waited once for all of them, and every value is read back in one call. A box that didn't
    keep its value then goes through type_in as before (cleared, typed key by key, read back). Pickers,
    selects, comboboxes and phone boxes take the usual path box by box, and after one of them changes the
    page (Woo rebuilds its state box after the country) the rest of the pass goes box by box too."""
    filled, picked = 0, False
    values = values_for(buyer)
    tagged = frame.evaluate(TAG_BOXES_JS, address_only)
    facts = {fact["n"]: fact for fact in frame.evaluate(BOX_FACTS_JS)} if tagged else {}
    typed: list[tuple[int, str, str]] = []
    one_by_one = False
    for index in range(tagged):
        fact = facts.get(index)
        plain = (
            fact is not None
            and not one_by_one
            and not (fact["pick"] or fact["select"] or fact["combobox"] or fact["role"] == "phone")
        )
        # A plain box that already holds what it should (the next steps' passes): nothing to ask the page.
        if plain and not _plain_value(fact, fact["value"], values, buyer):
            continue
        box = frame.locator(f'[{NUMBER_ATTRIBUTE}="{index}"]')
        if not box.count():
            continue
        try:
            if plain:
                value = _plain_value(fact, box.input_value(timeout=GONE_MS), values, buyer)
                if value:
                    box.fill(value, timeout=10000)
                    typed.append((index, fact["role"], value))
                continue
            if fact is not None and not one_by_one:
                changed = _fill_known_box(frame, box, fact, values, buyer)
            else:
                changed = _fill_tagged_box(frame, box, values, buyer)
        except FormStop:
            raise
        except Exception:
            continue
        filled += changed
        picked = picked or (changed and (fact["select"] if fact is not None else _is_select(box)))
        # A picker, select or combobox that changed can make the page redraw its boxes: box by box from here.
        one_by_one = one_by_one or bool(changed and (fact is None or fact["role"] != "phone"))
    return filled + _kept_or_retyped(frame, typed), picked


def _fill_known_box(frame: Frame, box: Locator, fact: dict, values: dict[str, str], buyer: Buyer) -> bool:
    """_fill_tagged_box, with the box's role and kind from the one read (no call per attribute)."""
    role = fact["role"]
    if fact["pick"]:
        return _fill_pick(frame, box, role, buyer)
    if role == "phone" and not fact["select"]:
        return fill_phone(frame, box, values["phone"], read_ms=GONE_MS)
    return _fill_one(box, role, values.get(role, ""), buyer)


def _kept_or_retyped(frame: Frame, typed: list[tuple[int, str, str]]) -> int:
    """How many of the boxes filled in one go kept their value: one shared settle, one read back; a box that
    lost it goes through type_in (cleared, then typed key by key) as box by box."""
    if not typed:
        return 0
    frame.page.wait_for_timeout(SETTLE_MS)
    read: dict = {}
    with contextlib.suppress(Exception):
        read = frame.evaluate(VALUES_JS)
    kept = 0
    for index, role, value in typed:
        if _matches(read.get(str(index), ""), value):
            kept += 1
            continue
        box = frame.locator(f'[{NUMBER_ATTRIBUTE}="{index}"]')
        try:
            if box.count() and type_in(box, value, _matches):
                kept += 1
                continue
        except Exception:  # noqa: BLE001 - as box by box: a box that fails counts as not filled
            pass
        log.warning("a %s box didn't keep the buyer's value", role)
    return kept


def stripe_authentication_frame(frame: Frame) -> bool:
    """Stripe's Link Authentication Element (Lemon Squeezy's email box): js.stripe.com, with no card box."""
    host = (urlsplit(frame.url).hostname or "").lower()
    if host != "js.stripe.com" or "elements-inner-authentication" not in frame.url:
        return False
    with contextlib.suppress(Exception):
        return not frame.evaluate(CARD_BOX_JS)
    return False


def fill_link_email(page: Page, frame: Frame, buyer: Buyer) -> int:
    """The email in Stripe's authentication frame. Link can know it (an account's real email, #173) and open
    its code box: that box is closed with Link's own control and the checkout goes on as a guest. Only if it
    can't be closed does the job stop. A code is never entered."""
    box = frame.locator(LINK_EMAIL_BOX).first
    if not box.count() or not box.is_visible() or box.input_value():
        return 0
    # The same checkout email as every other box (decided once: runner.with_checkout_email after #173).
    email = values_for(buyer)["email"]
    kept = type_in(box, email, _matches)
    for _ in range(LINK_APPEAR_MS // POLL_MS):
        page.wait_for_timeout(POLL_MS)
        if link_code_box_open(page.frames):
            # capturedforyou.lemonsqueezy.com, 2026-11-12 (pur_f313254ae3081fe3421d02c6): the real email
            # opened Link's code box and the job stopped here without trying Link's own way out.
            try:
                closed = close_link_code_box(page)
            except Exception:
                closed = False
            # "Not you?" closes the box by forgetting the email: a form left with no email can't be sent.
            if not closed or not box.input_value():
                raise LinkCodeStop(LINK_CODE_STOP)
            log.info("closed Stripe Link's code box after the email; going on as a guest")
            break
    return int(kept)


def wait_until_idle(frame: Frame) -> None:
    """After a country or state change, until the store has recomputed shipping and tax (at most 10 s)."""
    page = frame.page
    page.wait_for_timeout(POLL_MS)
    with contextlib.suppress(Exception):
        page.wait_for_load_state("networkidle", timeout=3000)
    for _ in range(TOTALS_WAIT_MS // POLL_MS):
        with contextlib.suppress(Exception):
            if not frame.evaluate(BUSY_JS):
                return
        page.wait_for_timeout(POLL_MS)


def _set_tick_boxes(frame: Frame) -> None:
    with contextlib.suppress(Exception):
        frame.evaluate(UNTICK_JS, TICK_WORDS)
    with contextlib.suppress(Exception):
        frame.evaluate(TICK_TERMS_JS, TICK_WORDS)


def stripe_address_frame(frame: Frame) -> bool:
    host = (urlsplit(frame.url).hostname or "").lower()
    if not (host == "js.stripe.com" or host.endswith(".stripe.com")):
        return False
    with contextlib.suppress(Exception):
        return bool(frame.evaluate(STRIPE_ADDRESS_JS))
    return False


def fill_frame(frame: Frame, buyer: Buyer, address_only: bool = False) -> int:
    if not address_only:
        # First, so a box that a sign-up tick shows (Shopify's SMS phone under "Text me") is gone, not filled.
        with contextlib.suppress(Exception):
            frame.evaluate(UNTICK_JS, TICK_WORDS)
    filled, picked = _fill_tagged(frame, buyer, address_only)
    if picked:
        # Woo rebuilds the state box when the country changes, so a second pass reaches the new one.
        wait_until_idle(frame)
        more, picked = _fill_tagged(frame, buyer, address_only)
        filled += more
        if picked:
            wait_until_idle(frame)
    if not address_only:
        _set_tick_boxes(frame)
    return filled


def agreed_to_terms(page: Page) -> bool:
    """Whether a terms box this worker ticked is still ticked, on any of the store's frames."""
    for frame in page.frames:
        if on_the_stores_site(frame):
            with contextlib.suppress(Exception):
                if frame.evaluate(AGREED_JS):
                    return True
    return False


# The buyer boxes a store checks before it takes an order, by TAG_BOXES_JS's roles.
CHECKED_ROLES = {"email", "first", "last", "name", "line1", "city", "state", "zip", "country"}
# After TAG_BOXES_JS: each tagged box's role, whether it's empty, required (attribute, aria or a label ending
# in "*", as Wix's "City*"), or marked invalid by the store, and its label for the message.
TAGGED_STATE_JS = r"""() => [...document.querySelectorAll('[data-agent-pay-role]')].map(el => {
  const label = ((el.labels && el.labels[0] && el.labels[0].innerText) || el.getAttribute('aria-label') || '')
    .trim();
  return {role: el.getAttribute('data-agent-pay-role'), empty: !String(el.value || '').trim(),
    required: el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test(label),
    invalid: el.getAttribute('aria-invalid') === 'true',
    label: label.replace(/[*:]|\d/g, '').replace(/\s+/g, ' ').trim().slice(0, 40)};
})"""


def form_gaps(page: Page, buyer: Buyer) -> list[str]:
    """The store's own buyer boxes that would make it refuse the order: a required one that's empty though
    the buyer has that detail, or one the store already marks invalid. Named by their labels. abridgeclub.com
    (Wix, pur_2702f1164199d771a711abbc): its City box was empty when the phone was asked, and the press then
    got "City* is invalid"."""
    values = values_for(buyer)
    gaps: list[str] = []
    for frame in page.frames:
        if not on_the_stores_site(frame):
            continue
        with contextlib.suppress(Exception):
            frame.evaluate(TAG_BOXES_JS, False)
            for box in frame.evaluate(TAGGED_STATE_JS):
                if box["role"] not in CHECKED_ROLES:
                    continue
                missing = box["empty"] and box["required"] and bool(values.get(box["role"]))
                if missing or box["invalid"]:
                    gaps.append(box["label"] or box["role"])
    return list(dict.fromkeys(gaps))


# A country picker (tagged by TAG_BOXES_JS) whose options hold no United States: the store doesn't ship there.
# prolineautoparts.ca's Woo checkout kept Canada and its "Province" box, so the buyer's 62701 stayed "Please
# enter a valid postal code" after every fill (VPS batch 7, 2026-12-02). The picker's label, or "".
NO_US_COUNTRY_JS = r"""(names) => {
  const wanted = names.map(name => name.toLowerCase());
  for (const el of document.querySelectorAll('select[data-agent-pay-role="country"]')) {
    const options = [...el.options].flatMap(o => [o.value, (o.label || o.text || '')])
      .map(words => words.trim().toLowerCase());
    if (options.length && !options.some(words => wanted.includes(words)))
      return ((el.labels && el.labels[0] && el.labels[0].innerText) || 'Country').trim().slice(0, 40);
  }
  return '';
}"""


def no_us_country(page: Page) -> str:
    """The label of a country picker on the store's frames that offers no United States, or "". Read after
    form_gaps, which tags the boxes."""
    for frame in page.frames:
        if on_the_stores_site(frame):
            with contextlib.suppress(Exception):
                label = frame.evaluate(NO_US_COUNTRY_JS, COUNTRY_NAMES)
                if label:
                    return label
    return ""


def fill_buyer(page: Page, buyer: Buyer) -> int:
    """How many boxes were filled. Payment processors' frames are skipped (they hold card boxes, and some an
    email box that would wake Stripe Link), except Stripe's Address Element, for its address boxes only, and
    Stripe's authentication frame, for its email box only. Raises FormStop to end the job."""
    filled = 0
    for frame in page.frames:
        try:
            if stripe_authentication_frame(frame):
                filled += fill_link_email(page, frame, buyer)
                continue
            address_only = not on_the_stores_site(frame) and stripe_address_frame(frame)
            if on_the_stores_site(frame) or address_only:
                filled += fill_frame(frame, buyer, address_only)
        except FormStop:
            raise
        except Exception:
            continue
    log.info("filled %d buyer boxes", filled)
    return filled
