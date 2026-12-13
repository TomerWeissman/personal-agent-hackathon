"""Tier 2: the fast generic walk for any store without a platform handler (rung (b) of the method ladder).

Ported from the old engine (release/dec10-speed), not reinvented:
- control words: checkout_worker/navigator.py ADD_TO_CART, CHECKOUT, VIEW_CART, ADDRESS_AS_TYPED, GUEST,
  CONTINUE, ORDER, NOT_A_STEP, CLOSE_POPUP, FEWEST_COOKIES, and the order of `_next_control`; another item's
  add button (related, up-sell, header, menu) is never the item's own (navigator OTHER_ITEMS_JS idea);
- walls: checkout_worker/walls.py WALL_STATUSES, WALL_TEXT, WALL_TITLE, the short-page rule, LOGIN_ONLY_JS;
- step choices: checkout_worker/step_choices.py CHOICE_JS (guest radio, cheapest shipping rate never pickup,
  "No" to a required yes/no) and HEARD_OF_US_JS ("Other");
- terms: checkout_worker/forms.py TICK_TERMS_JS with agent_pay/browser.py TERMS and forms.py SIGN_UP_WORDS;
- contact and address: engine/fill.py (forked from forms.py); card method: engine/payment_choice.py
  (forked from payment_choice.py); card boxes and allowed frames: engine/card.py (prototype card_frames.py);
- totals: prototype agent_pay/totals.py (labelled lines, amount on the line or the next one, other currency).

Tier 2 rules from the brief: one page per step; every control on a step is named and chosen in ONE
page.evaluate (CONTROLS_JS), every box filled in one evaluate (fill_once); waits are conditions only (a
response, the address changing, the pressed control going away, the store's busy layer lifting), never a
fixed sleep; what worked is kept per store domain (`recipe_facts`, saved by the runner) and tried first.

Never types a card and never presses an order button: ORDER words are only ever read. When the walk can't
go on it raises GenericStuck with the reason and the page, before any card, so the runner can hand the same
purchase to the next rung (the old engine's handling) or report it.
"""

import asyncio
import contextlib
import logging
import re
from urllib.parse import urljoin, urlsplit

from everything_checkout.engine import card as card_mod
from everything_checkout.engine.fill import fill_once, wait_not_busy
from everything_checkout.engine.identity import ensure_own_product
from everything_checkout.engine.models import Order, Prices
from everything_checkout.engine.payment_choice import choose_card_method
from everything_checkout.safety import scrub
from everything_checkout.stores.base import CannotBuy, Handler, Staged, StopBeforePayment, words_outcome
from everything_checkout.stores.lookup import Blocked
from everything_checkout.stores.options import FIRST_CHOICE_JS

log = logging.getLogger(__name__)

MAX_STEPS = 8  # navigator.py MAX_STEPS
STEP_WAIT_MS = 10000
ADD_WAIT_MS = 8000
PAGE_MS = 20000

# --- words, from checkout_worker/navigator.py (see each pattern's history there) ---
ICONS = r"[\s-]*"
ADD_TO_CART = re.compile(
    r"\badd to (?:(?:my |your )?shopping |my )?(?:cart|bag|basket|order)\b"
    r"|^\W*add\b[^.]{1,80}\bto (?:your |the )?(?:shopping )?(?:cart|bag|basket)\b"
    r"|^\W*(?:buy|purchase|order|get)(?: (?:it|this|one))?(?: now)?\W*$"
    r"|^\W*i want (?:this|it|one)\W*$"
    r"|^\W*pre-?order(?: (?:it|this|one))?(?: now)?\W*$",
    re.IGNORECASE,
)
CHECKOUT = re.compile(
    rf"^{ICONS}(?:proceed to |go to |secure )?check ?out\b"
    r"(?!\s+(?:the|our|these|this|that|those|more|all|other|some|new|related|similar|latest|my)\b)"
    rf"|^{ICONS}continue to checkout",
    re.IGNORECASE,
)
VIEW_CART = re.compile(rf"^{ICONS}(?:continue to|view|go to|see) (?:my |your )?(?:cart|bag|basket)\b", re.I)
ADDRESS_AS_TYPED = re.compile(
    r"^\s*(?:it is correct|(?:use|keep) (?:the |my )?address (?:as entered|i entered|as typed)"
    r"|use (?:the )?(?:original|entered) address|(?:yes,? )?(?:this|my) address is correct)\s*$",
    re.IGNORECASE,
)
GUEST = re.compile(
    rf"^{ICONS}(?:(?:continue|check ?out|proceed|shop|buy|order|pay|go on)(?: to check ?out)?"
    r" as (?:a )?guest\b"
    r"|guest(?: check ?out| purchase| order)?\W*$)"
    r"|continue without|without (?:an )?account|i want to proceed without|skip sign",
    re.IGNORECASE,
)
TRAILING_ARROW = r"[→➜➔›»>]?"
CONTINUE = re.compile(
    rf"^{ICONS}(?:continue|next|proceed)(?: to (?:shipping|delivery|payment|billing|review)"
    rf"(?: (?:method|address|details|info(?:rmation)?))?)?{ICONS}{TRAILING_ARROW}{ICONS}$",
    re.IGNORECASE,
)
ORDER = re.compile(
    rf"^{ICONS}(?:pay(?: now)?|place (?:my |your )?order|complete (?:order|purchase|checkout)"
    r"|submit (?:my )?order|confirm (?:and pay|(?:my |your )?order|purchase)|purchase|finali[sz]e order"
    r"|pay \$[\d.,]+)\b",
    re.IGNORECASE,
)
NOT_A_STEP = re.compile(
    r"\bpay in \d|interest[- ]free|instal(?:l)?ments?|\bpay later\b|\blearn more\b|express checkout"
    r"|pay (?:securely )?with\b(?![\w\s/-]{0,25}\bcards?\b)"
    r"|\b(?:paypal|venmo|klarna|afterpay|affirm|sezzle|apple pay|google pay|g ?pay|shop ?pay|amazon pay)\b"
    r"|\blink\b"
    r"|^(?!.*\b(?<!gift )(?<!gift)cards?\b).*\bgift ?cards?\b",
    re.IGNORECASE,
)
CLOSE_POPUP = re.compile(
    r"^\s*(?:(?:close|dismiss)(?: (?:this )?(?:dialog|pop-?up|modal|banner|overlay|window|newsletter|offer"
    r"|announcement|notification|message|form|site preferences|cookie (?:banner|bar|notice|consent)"
    r"|sign[- ]?up(?: form)?))?|no,? thanks|关闭|關閉)\s*$",
    re.IGNORECASE,
)
FEWEST_COOKIES = re.compile(
    r"^\s*(?:(?:reject|decline)(?: all)?(?: (?:optional |non-essential )?cookies)?|necessary only"
    r"|only necessary"
    r"|accept (?:only )?(?:essential|necessary)(?: cookies)?(?: only)?"
    r"|(?:essential|necessary) (?:cookies )?only|only (?:essential|necessary) cookies"
    r"|do not sell or share(?: my (?:personal )?(?:info|information|data))?)\s*$",
    re.IGNORECASE,
)
# A store's own add-to-cart call (navigator.py CART_ADD), the condition the add waits on.
CART_ADD = re.compile(
    r"add[-_]?to[-_]?cart|/cart/add|add[-_]item|cart\.php|/carts?\b|/api/storefront/cart", re.I
)
ON_A_CHECKOUT = re.compile(r"check-?out|/order|/payment|/cart", re.I)

# --- walls, from checkout_worker/walls.py ---
WALL_STATUSES = {403, 405, 429}
WALL_TEXT = re.compile(
    r"access denied|performing security verification|request\W{1,3}(?:filtered|blocked)"
    r"|verify (?:that )?you are (?:a )?human|are you a robot|checking your browser|you have been blocked"
    r"|unusual traffic|pardon our interruption|you are now in line|queue-it|attention required|bot detection"
    r"|访问被拒绝|no vpns? allowed",
    re.IGNORECASE,
)
WALL_TITLE = re.compile(r"^\s*just a moment\b", re.IGNORECASE)
SHORT_PAGE, TOP_TEXT = 2500, 300
LOGIN_ONLY_JS = """() => {
  const shown = el => { const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && b.right > 0 && b.left < innerWidth
      && !el.closest('header, nav, [role=banner], [role=navigation]'); };
  const ticks = document.querySelectorAll('#createaccount, input[type=checkbox][name="createaccount"]');
  const optional = [...ticks].some(box => !box.checked);
  const forOptionalAccount = el => optional
    && (el.name === 'account_password' || !!el.closest('.create-account, .woocommerce-account-fields'));
  const password = [...document.querySelectorAll('input[type=password]')]
    .some(el => shown(el) && !forOptionalAccount(el));
  const text = document.body ? document.body.innerText : '';
  const guest = /guest|without (?:an )?account|continue as|no account|checkout as|skip sign/i.test(text);
  return password && !guest;
}"""
PAGE_WORDS_JS = """() => { const body = document.body ? document.body.innerText : '';
  const heads = [...document.querySelectorAll('h1, h2, h3')].map(h => h.innerText).join(' ');
  return {title: document.title || '', top: body.slice(0, 300), length: body.length, heads: heads.slice(0, 400)}; }"""

# --- terms and step choices, from forms.py and step_choices.py ---
TERMS = r"terms|conditions|i agree|i accept|i have read|privacy policy"
SIGN_UP_WORDS = (
    r"newsletter|offers|marketing|promotion|email me|e-?mails? from|text me|sign me up|subscribe"
    r"|create an? account|save (?:my|this) (?:info|information|details)"
    r"|remember (?:me|my (?:details|info|information))|\blink\b"
    r"|receive (?:e-?mails?|news|updates|offers|texts?|sms|promotions)|keep me (?:updated|posted|informed)"
    r"|first to (?:hear|know|find out)|exclusive (?:offers|deals|access|news)"
)
TICK_TERMS_JS = r"""({signUp, terms}) => {
  const SIGN_UP = new RegExp(signUp, 'i'), TERMS = new RegExp(terms, 'i');
  const shown = el => { if (!el) return false; const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const labelOf = box => {
    const parent = box.parentElement ? box.parentElement.innerText || '' : '';
    return (box.labels && box.labels[0] && box.labels[0].innerText) || box.getAttribute('aria-label')
      || (box.closest('label') || {}).innerText || (parent.length < 300 ? parent : '') || box.name || '';
  };
  let ticked = 0;
  for (const box of document.querySelectorAll('input[type=checkbox]')) {
    if (box.checked || box.disabled) continue;
    const label = labelOf(box);
    if (!(box.id === 'terms' || TERMS.test(label)) || SIGN_UP.test(label)) continue;
    if (!shown(box) && !shown(box.labels && box.labels[0]) && !shown(box.closest('label'))) continue;
    box.click();
    if (box.checked) ticked++;
  }
  return ticked;
}"""
# Pre-ticked boxes that would sign the buyer up, save their details or make an account (forms.py UNTICK_JS,
# with its full SIGN_UP_WORDS; engine/fill.py's shorter list missed "Email me offers"). Never a terms box.
UNTICK_JS = r"""({signUp, terms}) => {
  const SIGN_UP = new RegExp(signUp, 'i'), TERMS = new RegExp(terms, 'i');
  const labelOf = box => {
    const parent = box.parentElement ? box.parentElement.innerText || '' : '';
    return (box.labels && box.labels[0] && box.labels[0].innerText) || box.getAttribute('aria-label')
      || (box.closest('label') || {}).innerText || (parent.length < 300 ? parent : '') || box.name || '';
  };
  const isTicked = box => box.tagName === 'INPUT' ? box.checked : box.getAttribute('aria-checked') === 'true';
  let unticked = 0;
  for (const box of document.querySelectorAll('input[type=checkbox], [role=checkbox]')) {
    const label = labelOf(box);
    const agreement = box.id === 'terms' || (TERMS.test(label) && !SIGN_UP.test(label));
    const signsUp = SIGN_UP.test(`${label} ${box.name || ''} ${box.id}`);
    if (!isTicked(box) || agreement || !signsUp) continue;
    box.click();
    if (isTicked(box) && box.labels && box.labels[0]) box.labels[0].click();
    if (!isTicked(box)) unticked++;
  }
  return unticked;
}"""
CHOICE_MARK = "data-ec-choice"
CHOICE_JS = r"""() => {
  const shown = el => { if (!el) return false; const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const labelOf = r => (r.labels && r.labels[0]) || r.closest('label');
  const labelledBy = r => (r.getAttribute('aria-labelledby') || '').split(/\s+/)
    .map(id => document.getElementById(id)).filter(Boolean).map(el => el.innerText).join(' ');
  const row = r => (r.closest('tr') || {}).innerText || '';
  const text = r => (labelOf(r) ? labelOf(r).innerText : labelledBy(r) || row(r)).replace(/\s+/g, ' ').trim();
  const mark = r => { const el = shown(labelOf(r)) ? labelOf(r) : r; el.setAttribute('MARK', '1');
    return text(r) || r.value || 'chosen'; };
  const drawn = r => r.closest('[role=radio], [data-hook="core-radio-button"]');
  const radios = [...document.querySelectorAll('input[type=radio]')].filter(r => !r.disabled
    && (shown(r) || shown(labelOf(r)) || shown(drawn(r))));
  const guest = /\bguest\b|without (?:an )?account/i;
  const knockout = r => /^ko_unique_\d+$/.test(r.name) && r.closest('table');
  // Radios without a name (Ecwid's delivery options, swordfernstudios.company.site, 2026-12-13) group by their
  // container, so they are still chosen.
  const groupIds = new Map();
  const containerOf = r => r.closest('[role=radiogroup], fieldset, [class*="radiogroup" i], [class*="radio-group" i], '
    + '[class*="shipping" i], [class*="delivery" i]') || (r.parentElement && r.parentElement.parentElement) || r;
  const keyOf = r => { const k = knockout(r) || r.name; if (k) return k; const c = containerOf(r);
    if (!groupIds.has(c)) groupIds.set(c, `group-${groupIds.size}`); return groupIds.get(c); };
  const groupOf = r => radios.filter(o => keyOf(o) === keyOf(r));
  const asGuest = radios.find(r => !r.checked && guest.test(`${text(r)} ${r.value}`));
  if (asGuest) return mark(asGuest);
  const shipping = /ship|deliver|carrier|postage|freight/i;
  const onShippingPage = /deliver|shipping/i.test(location.pathname);  // Ecwid's /checkout/delivery
  const inShipping = r => onShippingPage || shipping.test(`${r.name} ${r.id}`)
    || !!r.closest('[class*="shipping" i], [id*="shipping" i], [class*="delivery" i], [id*="delivery" i]');
  const pickup = /pick ?up|collect|in[- ]store|local/i;
  const price = r => { const t = text(r); if (/\bfree\b/i.test(t)) return 0;
    const m = t.match(/\$\s?(\d[\d,]*(?:\.\d{2})?)/); return m ? Number(m[1].replace(/,/g, '')) : Infinity; };
  const seen = new Set();
  for (const r of radios) {
    if (seen.has(keyOf(r)) || !inShipping(r) || /pay|billing/i.test(r.name)) continue;
    seen.add(keyOf(r));
    const group = groupOf(r);
    if (group.some(o => o.checked)) continue;
    const rates = group.filter(o => !pickup.test(text(o)) && price(o) < Infinity);
    if (rates.length) return mark(rates.reduce((a, b) => (price(b) < price(a) ? b : a)));
    // No price in the labels (swordfernstudios.company.site, 2026-12-13: "USPS Priority Mail · Estimated
    // arrival on ..."): the first delivery option the store lists, never pickup.
    const first = group.find(o => !o.disabled && !pickup.test(text(o)));
    if (first) return mark(first);
  }
  const answer = r => (r.getAttribute('aria-label') || text(r) || r.value || '').trim();
  const required = r => r.required || !!r.closest('[aria-required="true"]');
  for (const r of radios) {
    const group = groupOf(r);
    const answers = group.map(answer).map(a => a.toLowerCase()).sort().join('|');
    if (!required(r) || answers !== 'no|yes' || group.some(o => o.checked)) continue;
    const no = group.find(o => /^no$/i.test(answer(o)));
    const button = labelOf(no) || drawn(no);
    (shown(button) ? button : no).setAttribute('MARK', '1');
    return `${answer(no)}`;
  }
  return '';
}""".replace("MARK", CHOICE_MARK)
HEARD_OF_US_JS = r"""() => {
  const asks = new RegExp('\\b(?:how|where) did you (?:hear|find|learn)|heard? (?:about|of) us'
    + '|referr(?:al|ed) (?:source|by)', 'i');
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const labelOf = el => (el.labels && el.labels[0] ? el.labels[0].innerText : el.getAttribute('aria-label') || '');
  for (const select of document.querySelectorAll('select')) {
    if (select.disabled || !shown(select) || select.value) continue;
    if (!asks.test(`${labelOf(select)} ${select.name}`)) continue;
    const other = [...select.options].find(o => /^\s*other\b/i.test(o.text) && o.value);
    if (other) { select.value = other.value; select.dispatchEvent(new Event('change', {bubbles: true}));
      return other.value; }
  }
  return '';
}"""
# Product options: the first choice that can be bought in each unchosen picker (the old dry run took the
# first in-stock option the same way, checkout_api dry_run.first_in_stock), in the product form only.
OPTIONS_JS = FIRST_CHOICE_JS  # shared by every rung (stores/options.py)

# One evaluate per step: every visible, pressable control on the page, named as a person reads it, checked
# against the step words in order; the first of each kind is marked for the press. Never an order button.
PICK = "data-ec-pick"
CONTROLS_JS = r"""({kinds, notStep, order, pick}) => {
  const NOT_STEP = new RegExp(notStep, 'i'), ORDER = new RegExp(order, 'i');
  document.querySelectorAll(`[${pick}]`).forEach(el => el.removeAttribute(pick));
  const nameOf = el => (el.getAttribute('aria-label') || el.innerText || el.value || el.title || '')
    .replace(/\s+/g, ' ').trim().slice(0, 120);
  const shown = el => { const b = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return b.width > 2 && b.height > 2 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0'
      && !el.closest('[inert], [aria-hidden="true"]'); };
  const enabled = el => !el.disabled && el.getAttribute('aria-disabled') !== 'true';
  const onTop = el => { const b = el.getBoundingClientRect();
    if (b.bottom < 0 || b.top > innerHeight || b.right < 0 || b.left > innerWidth) return true;  // scrolled to on press
    const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
    return !hit || el === hit || el.contains(hit) || hit.contains(el); };
  // Another item's add button or a header/menu link is never the item's own (navigator OTHER_ITEMS_JS).
  const otherItem = el => !!el.closest('header, nav, footer, [role=navigation], [class*="related" i], '
    + '[id*="related" i], [class*="upsell" i], [class*="up-sell" i], [class*="recently" i], '
    + '[class*="recommend" i], [class*="cross-sell" i], [class*="you-may" i]');
  const inLayer = el => { for (let n = el; n && n !== document.body; n = n.parentElement) {
      const s = getComputedStyle(n); if (n.getAttribute('role') === 'dialog' || n.getAttribute('aria-modal') === 'true'
        || s.position === 'fixed' || s.position === 'sticky') return true; } return false; };
  const underBar = el => { const b = el.getBoundingClientRect();
    const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
    return !!hit && inLayer(hit) && !inLayer(el) && !hit.closest('[role=dialog], [aria-modal="true"]'); };
  const all = [...document.querySelectorAll('button, a[href], [role=button], input[type=submit], input[type=button]')]
    .filter(el => shown(el) && enabled(el));
  const found = {}; let orderShown = false; let n = 0;
  for (const el of all) {
    const name = nameOf(el);
    if (!name) continue;
    if (ORDER.test(name) && !NOT_STEP.test(name)) { orderShown = true; continue; }  // only ever read
    if (NOT_STEP.test(name)) continue;
    for (const [kind, src] of kinds) {
      if (found[kind] || !new RegExp(src, 'i').test(name)) continue;
      if (kind === 'add' && otherItem(el)) continue;
      if ((kind === 'close' || kind === 'cookies') && !inLayer(el)) continue;
      // The item's own add button under a fixed or sticky bar (a site banner; hammerstep.wixsite.com, 2026-12-13)
      // still counts: its press falls back to the element's own click.
      if (!onTop(el) && !(kind === 'add' && underBar(el))) continue;
      const mark = `${kind}-${n++}`;
      el.setAttribute(pick, mark);
      found[kind] = {mark, name, href: el.getAttribute('href') || ''};
    }
  }
  return {found, orderShown};
}"""
ORDER_BUTTON_JS = r"""({order, notStep, pick}) => {
  const ORDER = new RegExp(order, 'i'), NOT_STEP = new RegExp(notStep, 'i');
  const nameOf = el => (el.getAttribute('aria-label') || el.innerText || el.value || '').replace(/\s+/g, ' ').trim();
  for (const el of document.querySelectorAll('button, input[type=submit], [role=button]')) {
    const b = el.getBoundingClientRect();
    if (b.width < 2 || b.height < 2 || getComputedStyle(el).visibility === 'hidden') continue;
    const name = nameOf(el);
    if (ORDER.test(name) && !NOT_STEP.test(name)) { el.setAttribute(pick, 'order');
      return {name, enabled: !el.disabled && el.getAttribute('aria-disabled') !== 'true'}; }
  }
  return null;
}"""
SUMMARY_TEXT_JS = "() => document.body ? document.body.innerText.slice(0, 20000) : ''"

# --- totals, from prototype agent_pay/totals.py (labelled lines, the amount on the line or the next) ---
MONEY = re.compile(r"(?:US)?\$\s?((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)(?![\d.,]*\d)")
OTHER_CURRENCY = re.compile(r"[£€¥₹]|\b(?:EUR|GBP|CAD|AUD|NZD|JPY|CHF|MXN|ILS|INR|SEK|NOK|DKK|BRL)\b")
LABELS = {
    "subtotal": re.compile(r"^\s*(?:sub-?\s?total|items? (?:sub)?total|merchandise)\b", re.I),
    "shipping": re.compile(r"^\s*(?:shipping|delivery|postage|freight|handling)\b", re.I),
    "tax": re.compile(r"^\s*(?:(?:estimated |sales )?tax(?:es)?|gst|hst|vat)\b", re.I),
    "total": re.compile(r"^\s*(?:(?:grand|order|estimated) )?total\b(?!\s*savings)|^\s*amount due\b", re.I),
}
FREE = re.compile(r"\bfree\b", re.I)
LONGEST_LABEL_LINE = 60


# What a stuck page shows, for diagnosis (2026-12-13 re-check: Ecwid and Wix rungs stuck with no clue why): its
# path, headings, buttons (disabled ones marked) and visible error or alert texts. Never input values (a checkout
# holds the buyer's details), never the card.
PAGE_STATE_JS = r"""() => {
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 2 && b.height > 2; };
  const text = el => (el.getAttribute('aria-label') || el.innerText || el.value || '').replace(/\s+/g, ' ').trim();
  const heads = [...document.querySelectorAll('h1, h2, h3')].filter(shown).map(text).filter(Boolean).slice(0, 8);
  const buttons = [...document.querySelectorAll('button, a[href], [role=button], input[type=submit]')]
    .filter(shown).map(el => (el.disabled || el.getAttribute('aria-disabled') === 'true' ? '[off] ' : '')
      + text(el).slice(0, 40)).filter(t => t.replace('[off] ', '')).slice(0, 60);
  const alerts = [...document.querySelectorAll('[role=alert], [class*=error i], [class*=warning i], [class*=notice i]')]
    .filter(shown).map(text).filter(Boolean).map(t => t.slice(0, 120)).slice(0, 6);
  const labelOf = el => ((el.labels && el.labels[0]) || el.closest('label') || {}).innerText || el.name || el.id || '';
  const radios = [...document.querySelectorAll('input[type=radio]')].filter(r => shown(r) || shown(r.closest('label') || r))
    .map(r => (r.disabled ? '[off] ' : r.checked ? '[x] ' : '[ ] ') + labelOf(r).replace(/\s+/g, ' ').trim().slice(0, 40)).slice(0, 12);
  const empty = [...document.querySelectorAll('input[required], select[required], textarea[required], [aria-required=true]')]
    .filter(el => shown(el) && !el.value).map(el => labelOf(el).replace(/\s+/g, ' ').trim().slice(0, 40)).slice(0, 10);
  return {path: location.pathname + location.hash.slice(0, 40), heads, buttons, alerts, radios, empty};
}"""


async def log_add_candidates(page) -> None:
    with contextlib.suppress(Exception):
        log.info("add buttons seen: %s", await page.evaluate(ADD_WHY_JS, ADD_TO_CART.pattern))


async def log_page_state(page, where: str) -> None:
    with contextlib.suppress(Exception):
        state = await page.evaluate(PAGE_STATE_JS)
        log.info("stuck page (%s): %s", where, scrub(str(state))[:1500])


# Diagnosis only: every add-to-cart-like control and why the walk didn't take it (no buyer data on a product page).
ADD_WHY_JS = r"""(src) => { const ADD = new RegExp(src, 'i');
  const name = el => (el.getAttribute('aria-label') || el.innerText || el.value || '').replace(/\s+/g, ' ').trim();
  return [...document.querySelectorAll('button, a[href], [role=button], input[type=submit], input[type=button], div, span')]
    .filter(el => ADD.test(name(el)) && name(el).length < 40 && !el.querySelector('button, a, [role=button]'))
    .slice(0, 5).map(el => { const b = el.getBoundingClientRect(), s = getComputedStyle(el), why = [];
      if (b.width <= 2 || b.height <= 2) why.push('no size'); if (s.opacity === '0') why.push('opacity 0');
      if (s.visibility === 'hidden' || s.display === 'none') why.push('hidden');
      if (el.closest('[aria-hidden="true"], [inert]')) why.push('aria-hidden');
      if (el.disabled || el.getAttribute('aria-disabled') === 'true') why.push('disabled');
      if (!el.matches('button, a[href], [role=button], input')) why.push(`a ${el.tagName.toLowerCase()} without a button role`);
      const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
      if (hit && hit !== el && !el.contains(hit) && !hit.contains(el))
        why.push(`covered by ${hit.tagName.toLowerCase()}.${String(hit.className || '').slice(0, 30)}`);
      return `${el.tagName.toLowerCase()} "${name(el)}": ${why.join(', ') || 'looks pressable'}`; }); }"""
# A delivery step whose every option is turned off: the store ships nothing this order qualifies for
# (emperorsoasis.company.site, 2026-12-13: "USPS Priority Mail Available for orders ..." disabled).
NO_DELIVERY_JS = r"""() => { if (!/deliver|shipping/i.test(location.pathname)) return '';
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const radios = [...document.querySelectorAll('input[type=radio]')].filter(r => shown(r) || shown(r.closest('label') || r));
  if (!radios.length || radios.some(r => !r.disabled)) return '';
  const label = r => (((r.labels && r.labels[0]) || r.closest('label') || r.parentElement || {}).innerText || '');
  return label(radios[0]).replace(/\s+/g, ' ').trim().slice(0, 120); }"""
STEP_SIGNATURE_JS = """() => location.href + '|' + (document.body ? document.body.innerText.length : 0)
  + '|' + [...document.querySelectorAll('input[type=radio]')].map(r => r.checked ? 1 : 0).join('')"""


class GenericStuck(StopBeforePayment):
    """The generic walk can't go on. Raised before any card is typed; `page` is left open for the next rung
    of the method ladder (the runner closes it if nothing takes over)."""

    def __init__(self, reason: str, step: str, page=None):
        super().__init__(f"{step}: {reason}")
        self.reason, self.step, self.page = reason, step, page


def _cents(text: str) -> int | None:
    found = MONEY.search(text)
    if found:
        return int(round(float(found.group(1).replace(",", "")) * 100))
    return 0 if FREE.search(text) else None


def parse_totals(text: str) -> Prices:
    """Item subtotal, shipping, tax and total from a checkout's text (totals.py breakdown_from_text, in
    short). The amount is on the label's line or the line right after it; the last labelled total wins
    (summaries put it last). Another currency marks the prices so the walk stops."""
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    found: dict[str, int] = {}
    total_line = ""
    for index, line in enumerate(lines):
        if len(line) > LONGEST_LABEL_LINE:
            continue
        for part, label in LABELS.items():
            if part == "total" and LABELS["subtotal"].search(line):
                continue
            if not label.search(line):
                continue
            rest = label.sub("", line, count=1)
            amount = _cents(rest)
            source = rest
            if amount is None and index + 1 < len(lines) and len(lines[index + 1]) <= LONGEST_LABEL_LINE:
                amount, source = _cents(lines[index + 1]), lines[index + 1]
            if part == "total" and re.search(r"\d", source) and OTHER_CURRENCY.search(source):
                total_line = f"{line} {source}"  # a total in another currency: no dollar amount to read
            if amount is None:
                continue
            if part == "total" or part not in found:
                found[part] = amount
                if part == "total":
                    total_line = f"{line} {source}"
            break
    prices = Prices(
        subtotal_cents=found.get("subtotal"),
        shipping_cents=found.get("shipping"),
        tax_cents=found.get("tax"),
        total_cents=found.get("total") or None,
    )
    if total_line and OTHER_CURRENCY.search(total_line):
        prices.currency = "other"
    return prices


def wall_in(words: dict) -> str:
    """walls.py block_page: wall words count only in the title, a heading or the top of a short page."""
    if WALL_TITLE.search(words.get("title", "")):
        return f'the store showed a block page ("{words["title"].strip()[:40]}")'
    if words.get("length", 0) <= SHORT_PAGE:
        for text in (words.get("title", ""), words.get("heads", ""), words.get("top", "")[:TOP_TEXT]):
            if found := WALL_TEXT.search(text):
                return f'the store showed a block page ("{found.group(0)}")'
    return ""


class Generic(Handler):
    name = "generic"
    tier = "generic"

    def __init__(self):
        self.facts: dict = {}  # what worked on this store, for the recipe (recipe_facts)

    # --- the walk ----------------------------------------------------------------------------------------

    async def open_checkout(self, browser, order: Order, run, recipe: dict) -> Staged:
        known = dict((recipe or {}).get("generic") or {})
        page = await browser.new_page()
        try:
            await self._to_cart(page, order, run, known)
            await self._to_checkout(page, run, known)
            prices = await self._walk_steps(page, order, run)
        except GenericStuck as stuck:
            await log_page_state(page, f"{self.tier} {stuck.step}")
            raise
        except Blocked:
            await _close(page)
            raise
        except StopBeforePayment as error:
            await log_page_state(page, f"{self.tier} walk")
            raise GenericStuck(str(error), "walk", page) from None
        except Exception as error:  # a Playwright error's text can quote typed values: kind only
            await log_page_state(page, f"{self.tier} walk ({type(error).__name__})")
            raise GenericStuck(f"the walk stopped ({type(error).__name__})", "walk", page) from None
        return Staged(order=order, page=page, handler=self, tier=self.tier, prices=prices)

    async def _goto(self, page, url: str, what: str):
        response = await page.goto(url, wait_until="domcontentloaded", timeout=PAGE_MS)
        status = response.status if response is not None else None
        if status in WALL_STATUSES:
            raise Blocked(status, what)
        await self._check_wall(page, what)
        if status is not None and status in (404, 410):
            raise GenericStuck("the page was not found", what, page)
        return response

    async def _check_wall(self, page, step: str) -> None:
        words = {}
        with contextlib.suppress(Exception):
            words = await page.evaluate(PAGE_WORDS_JS)
        if why := wall_in(words):
            raise GenericStuck(why, step, page)

    async def _to_cart(self, page, order: Order, run, known: dict) -> None:
        """Rung entry: a cart link when the recipe or a subclass has one, else the product page's own add."""
        if link := self.cart_link(order, known):
            async with run.stage("cart link"):
                await self._goto(page, link, "cart link")
                self.facts["cart_link"] = True
            return
        async with run.stage("product page"):
            await self._goto(page, order.product.url, "product page")
            await ensure_own_product(page, order)  # still the link's own product
        async with run.stage("options and add to cart"):
            await self._clear_layers(page)
            with contextlib.suppress(Exception):
                if chosen := await page.evaluate(OPTIONS_JS):
                    run.note(f"chose the first available choice in {chosen} product option(s)")
            if not await self._press_add(page):
                await log_add_candidates(page)
                raise GenericStuck(
                    'no "Add to cart" button was found on the product page', "add to cart", page
                )

    def cart_link(self, order: Order, known: dict) -> str:
        """A link that puts the item in the cart as it opens (BigCommerce overrides this). None here."""
        return ""

    async def _press_add(self, page) -> bool:
        """Presses the item's own add button and waits for the store's add call (a condition, not a sleep)."""
        loop = asyncio.get_running_loop()
        end = loop.time() + ADD_WAIT_MS / 1000
        while loop.time() < end:
            controls = await self._controls(page, [("add", ADD_TO_CART)])
            add = controls["found"].get("add")
            if add:
                before = page.url
                waiter = asyncio.ensure_future(
                    page.wait_for_event(
                        "requestfinished", lambda r: bool(CART_ADD.search(r.url)), timeout=ADD_WAIT_MS
                    )
                )
                await self._press(page, add["mark"])
                done, _ = await asyncio.wait({waiter}, timeout=ADD_WAIT_MS / 1000)
                if not done:
                    waiter.cancel()
                    if page.url == before:
                        return False
                with contextlib.suppress(Exception):
                    await page.wait_for_load_state("domcontentloaded", timeout=5000)
                self.facts["add"] = add["name"][:40]
                return True
            await page.wait_for_timeout(200)  # poll for a late-drawn button (condition: it shows)
        return False

    async def _to_checkout(self, page, run, known: dict) -> None:
        async with run.stage("to checkout"):
            if path := known.get("checkout_path"):
                await self._goto(page, urljoin(page.url, path), "checkout")
                return
            for _ in range(3):
                if ON_A_CHECKOUT.search(urlsplit(page.url).path) and "/cart" not in urlsplit(page.url).path:
                    break
                await self._clear_layers(page)
                controls = await self._controls(
                    page, [("guest", GUEST), ("checkout", CHECKOUT), ("cart", VIEW_CART)]
                )
                found = controls["found"]
                pick = found.get("checkout") or found.get("guest") or found.get("cart")
                if not pick:
                    break
                await self._press_and_wait(page, pick["mark"])
            if not ON_A_CHECKOUT.search(urlsplit(page.url).path):
                # The old navigator's _go_to_cart: the store's own cart page holds its checkout button.
                await self._goto(page, urljoin(page.url, "/cart"), "cart page")
                controls = await self._controls(page, [("checkout", CHECKOUT)])
                if pick := controls["found"].get("checkout"):
                    await self._press_and_wait(page, pick["mark"])
            path = urlsplit(page.url).path
            if ON_A_CHECKOUT.search(path) and "/cart" not in path:
                self.facts["checkout_path"] = path if not re.search(r"\d{6,}|[0-9a-f]{20,}", path) else ""

    async def _walk_steps(self, page, order: Order, run) -> Prices:
        values = order.buyer.values()
        host = urlsplit(page.url).hostname or ""
        async with run.stage("checkout steps"):
            tried_card_method = False
            step, waited_on, stalls = 0, -1, 0
            while step < MAX_STEPS:
                await self._check_wall(page, f"checkout step {step + 1}")
                await self._clear_layers(page)
                if await _safe_eval(page, LOGIN_ONLY_JS):
                    controls = await self._controls(page, [("guest", GUEST)])
                    if guest := controls["found"].get("guest"):
                        await self._press_and_wait(page, guest["mark"])
                        step += 1
                        continue
                    raise GenericStuck("the checkout needs an account (sign-in only)", "checkout", page)
                report = await fill_once(page.main_frame, values)
                if report["lost"]:
                    run.note(f"the checkout didn't keep {', '.join(report['lost'])}")
                await self._step_choices(page)
                await wait_not_busy(page, 5000)
                boxes = await self._boxes_now(page, host)
                if not boxes and not tried_card_method and await _order_shown(page):
                    tried_card_method = True
                    with contextlib.suppress(Exception):
                        await choose_card_method(page)
                    boxes = await self._boxes_now(page, host)
                order_button = await _safe_eval(page, ORDER_BUTTON_JS, _order_args())
                if boxes and order_button:
                    self.facts["steps"] = step + 1
                    break
                controls = await self._controls(
                    page,
                    [
                        ("address", ADDRESS_AS_TYPED),
                        ("guest", GUEST),
                        ("continue", CONTINUE),
                        ("checkout", CHECKOUT),
                    ],
                )
                found = controls["found"]
                if boxes and found.get("continue"):
                    # A Continue after the card (a review page): the old engine's after_card_button, legacy's.
                    raise GenericStuck("the card step continues to a review page", "pay step", page)
                pick = (
                    found.get("address")
                    or found.get("guest")
                    or found.get("continue")
                    or found.get("checkout")
                )
                if not pick:
                    if waited_on != step and await _page_grows(page):
                        # A checkout drawn by its script after the page loaded (BigCommerce's React checkout,
                        # mountaincrestgardens.com, 2026-12-11): read it again once it has changed.
                        waited_on = step
                        continue
                    why = "card boxes without an order button" if boxes else "no way on to the payment step"
                    raise GenericStuck(why, f"checkout step {step + 1}", page)
                before = await _safe_eval(page, STEP_SIGNATURE_JS)
                await self._press_and_wait(page, pick["mark"])
                step += 1
                if before and before == await _safe_eval(page, STEP_SIGNATURE_JS):
                    stalls += 1
                    if stalls >= 2 and (none := await _safe_eval(page, NO_DELIVERY_JS)):
                        raise CannotBuy(
                            f'the store offers no delivery for this order (its options are turned off: "{none}")'
                        )
                    if stalls >= 2:  # swordfern (2026-12-13): 8 presses on one unchanged page, 2 min a rung
                        raise GenericStuck(f'Continue didn\'t move on ("{pick.get("name", "")[:40]}" pressed twice, '
                                           "the page unchanged)", f"checkout step {step}", page)  # fmt: skip
                else:
                    stalls = 0
            if step >= MAX_STEPS:
                raise GenericStuck("the payment step wasn't reached in 8 steps", "checkout", page)
        async with run.stage("shipping and tax"):
            await self._tick_terms(page)
            prices = await self.wait_prices(page, cap_ms=8000)
            if prices.currency != "USD":
                raise GenericStuck("the checkout isn't in US dollars", "total", page)
            if not prices.complete():
                raise GenericStuck("no total was read on the payment step", "total", page)
        return prices

    async def _boxes_now(self, page, host: str) -> dict:
        """Card boxes on this step, if any (a platform with its own finder overrides this)."""
        return await _boxes(page, host)

    # --- one-evaluate helpers ----------------------------------------------------------------------------

    async def _controls(self, page, kinds: list[tuple[str, re.Pattern]]) -> dict:
        args = {"kinds": [[k, p.pattern] for k, p in kinds], "pick": PICK, **_order_args()}
        result = await _safe_eval(page, CONTROLS_JS, args)
        return result or {"found": {}, "orderShown": False}

    async def _press(self, page, mark: str) -> None:
        control = page.locator(f'[{PICK}="{mark}"]').first
        name = ""
        with contextlib.suppress(Exception):
            name = await control.evaluate(
                "el => (el.getAttribute('aria-label') || el.innerText || el.value || '')"
            )
        if ORDER.search(" ".join(name.split())):  # never, whatever marked it
            raise GenericStuck("refused to press an order button during the walk", "walk", page)
        try:
            await control.click(timeout=5000)
        except Exception:
            # Covered by a bar or a notice (swordfernstudios.company.site's Continue, 2026-12-13: the walk stopped
            # on a click timeout): the element's own click, the same control (never an order button, above).
            await control.evaluate("el => { el.scrollIntoView({block: 'center'}); el.click(); }")

    async def _press_and_wait(self, page, mark: str) -> None:
        """Press, then wait for a condition: the address changes, or the pressed control goes away or is
        turned off, or the store's busy layer lifts. Capped; never a fixed sleep."""
        before = page.url
        control = page.locator(f'[{PICK}="{mark}"]').first
        await self._press(page, mark)
        loop = asyncio.get_running_loop()
        end = loop.time() + STEP_WAIT_MS / 1000
        while loop.time() < end:
            if page.url != before:
                with contextlib.suppress(Exception):
                    await page.wait_for_load_state("domcontentloaded", timeout=PAGE_MS)
                break
            gone = True
            with contextlib.suppress(Exception):
                gone = not (await control.is_visible(timeout=200)) or not (
                    await control.is_enabled(timeout=200)
                )
            if gone:
                break
            await page.wait_for_timeout(100)
        await wait_not_busy(page, 5000)

    async def _clear_layers(self, page) -> None:
        """Cookie bars (fewest cookies) and pop-ups (their own close), each only inside a dialog or fixed
        layer (navigator _clear_popups, in short)."""
        for _ in range(3):
            controls = await self._controls(page, [("cookies", FEWEST_COOKIES), ("close", CLOSE_POPUP)])
            found = controls["found"]
            pick = found.get("cookies") or found.get("close")
            if not pick:
                return
            with contextlib.suppress(Exception):
                await self._press(page, pick["mark"])
                await page.locator(f'[{PICK}="{pick["mark"]}"]').first.wait_for(state="hidden", timeout=1500)

    async def _step_choices(self, page) -> None:
        with contextlib.suppress(Exception):
            if chose := await page.evaluate(CHOICE_JS):
                log.info("step choice: %s", str(chose)[:60])
                target = page.locator(f"[{CHOICE_MARK}]").first
                try:
                    await target.click(timeout=5000)
                except Exception:
                    # Ecwid's styled delivery radios (swordfernstudios.company.site, 2026-12-13): the marked label
                    # wasn't clickable in time and nothing was chosen. The element's own click, then its radio.
                    await target.evaluate("el => { el.click(); const r = el.querySelector('input[type=radio]') "
                                          "|| (el.control || null); if (r && !r.checked) r.click(); }")  # fmt: skip
                await target.evaluate(f"el => el.removeAttribute('{CHOICE_MARK}')")
        with contextlib.suppress(Exception):
            await page.evaluate(HEARD_OF_US_JS)

    async def _tick_terms(self, page) -> None:
        """The store's own terms box ticked (never one that also signs up), sign-up boxes unticked."""
        words = {"signUp": SIGN_UP_WORDS, "terms": TERMS}
        for script in (UNTICK_JS, TICK_TERMS_JS):
            with contextlib.suppress(Exception):
                await page.evaluate(script, words)

    # --- the Handler contract ----------------------------------------------------------------------------

    def recipe_facts(self) -> dict:
        """What worked on this store, to save as recipe["generic"] (cart link, checkout path, steps)."""
        return {k: v for k, v in self.facts.items() if v not in ("", None)}

    async def read_prices(self, page) -> Prices:
        text = await page.evaluate(SUMMARY_TEXT_JS)
        return parse_totals(text)

    async def card_boxes(self, page, store_host: str) -> dict:
        boxes = await _boxes(page, store_host, wait_ms=8000)
        if not boxes:
            with contextlib.suppress(Exception):
                await choose_card_method(page)
            boxes = await _boxes(page, store_host, wait_ms=8000)
        if not boxes:
            raise card_mod.CardBoxesNotFound("the card fields didn't show on the payment step")
        return boxes

    async def preflight(self, page) -> str:
        await self._tick_terms(page)
        if await _safe_eval(page, LOGIN_ONLY_JS):
            return "the checkout asks for a password"
        return ""

    async def pay_button_ready(self, page) -> bool:
        found = await _safe_eval(page, ORDER_BUTTON_JS, _order_args())
        return bool(found and found.get("enabled"))

    async def press_order(self, page) -> None:
        """The one press, made by the engine only after its own checks; never called during the walk."""
        await page.locator(f'[{PICK}="order"]').first.click(timeout=5000, no_wait_after=True)

    async def outcome(self, page, cap_ms: int = 90000) -> tuple[str, str]:
        return await words_outcome(page, cap_ms)


def _order_args() -> dict:
    return {"order": ORDER.pattern, "notStep": NOT_A_STEP.pattern, "pick": PICK}


async def _safe_eval(page, script: str, arg=None):
    with contextlib.suppress(Exception):
        return await (page.evaluate(script, arg) if arg is not None else page.evaluate(script))
    return None


async def _order_shown(page) -> bool:
    return bool(await _safe_eval(page, ORDER_BUTTON_JS, _order_args()))


async def _boxes(page, host: str, wait_ms: int = 1500) -> dict:
    """Card boxes in frames that may hold a card (card.find_boxes), polled briefly: payment frames draw late."""
    loop = asyncio.get_running_loop()
    end = loop.time() + wait_ms / 1000
    while True:
        with contextlib.suppress(card_mod.CardBoxesNotFound, Exception):
            return await card_mod.find_boxes(page, host)
        if loop.time() >= end:
            return {}
        await asyncio.sleep(0.15)


GROWTH_JS = """() => [document.body ? document.body.innerText.length : 0,
  document.querySelectorAll('input, button, iframe').length]"""


async def _page_grows(page, cap_ms: int = STEP_WAIT_MS) -> bool:
    """Waits (polling, capped) until the page shows more text, boxes, buttons or frames than now; then a beat
    for it to finish drawing (two equal reads). False if nothing changed."""
    first = await _safe_eval(page, GROWTH_JS) or [0, 0]
    loop = asyncio.get_running_loop()
    end = loop.time() + cap_ms / 1000
    changed, last = False, first
    while loop.time() < end:
        await asyncio.sleep(0.2)
        now = await _safe_eval(page, GROWTH_JS) or last
        if changed and now == last:
            return True
        changed = changed or now != first
        last = now
    return changed


async def _close(page) -> None:
    with contextlib.suppress(Exception):
        await page.close()
