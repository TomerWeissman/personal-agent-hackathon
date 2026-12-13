# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/step_choices.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Choices a checkout step needs before its Continue goes on. Nothing here types, and nothing here can place
an order: each picks one radio by pressing its label, as a person would.

- A guest choice that isn't chosen: OpenCart's checkout opens on "Checkout Options" with "Register Account"
  chosen and "Guest Checkout" not, so its Continue led to a form with a password box, read as a sign-in wall
  (tinyosshop.com, 2026-11-15).
- A shipping method when none is chosen: BigCommerce leaves its rates unchosen on some stores and keeps
  CONTINUE disabled until one is (prostockhockey.com, starwest-botanicals.com, VPS runs 2026-11-15: three and
  six FedEx/USPS rates, none ticked). The cheapest is taken: the phone then shows the total with it.
- "No" to a store's own required yes/no question when neither is chosen: krausescandy.com's Wix checkout asks
  "Is this order being sent to someone else? *" and its Continue only said "Choose an option." until the
  steps ran out (VPS batch 5, 2026-12-02). Only a group whose answers are exactly "No" and "Yes".
- "Other" in a store's "How did you hear about us?" picker when nothing is picked: multipure.com's
  BigCommerce checkout said "How Did You Hear About Us? is required" under CONTINUE until the steps ran out
  (VPS batch 6, 2026-12-02). Only a picker that asks where the buyer heard of the store, and only its option
  that starts with "Other": a marketing question, whose neutral answer says nothing about the buyer.
"""

import contextlib
import logging

from everything_checkout.legacy.agent_pay.card_frames import on_the_stores_site
from playwright.sync_api import Page

from everything_checkout.legacy.departures import pressed

log = logging.getLogger(__name__)

MARK = "data-agent-pay-choice"
# What was marked for a press ("" if nothing): the label of an unchosen guest radio, or of the cheapest
# rate in a shipping group none of whose radios is chosen.
CHOICE_JS = r"""() => {
  const shown = el => { if (!el) return false; const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const labelOf = r => (r.labels && r.labels[0]) || r.closest('label');
  // Magento's rate radios have no label: aria-labelledby names the method, carrier and price cells.
  const labelledBy = r => (r.getAttribute('aria-labelledby') || '').split(/\s+/)
    .map(id => document.getElementById(id)).filter(Boolean).map(el => el.innerText).join(' ');
  const row = r => (r.closest('tr') || {}).innerText || '';
  const text = r => (labelOf(r) ? labelOf(r).innerText : labelledBy(r) || row(r)).replace(/\s+/g, ' ').trim();
  const mark = r => { const el = shown(labelOf(r)) ? labelOf(r) : r; el.setAttribute('MARK', '1');
    return text(r) || r.value || 'chosen'; };
  // Wix draws its own button over a hidden input.
  const drawn = r => r.closest('[role=radio], [data-hook="core-radio-button"]');
  const radios = [...document.querySelectorAll('input[type=radio]')].filter(r => !r.disabled
    && (shown(r) || shown(labelOf(r)) || shown(drawn(r))));
  const guest = /\bguest\b|without (?:an )?account/i;
  // Magento's Knockout gives each rate radio its own name (ko_unique_1, ko_unique_2...): one table is one
  // group (frontiercoop.com, 2026-12-01: four rates, none chosen, "The shipping method is missing").
  const knockout = r => /^ko_unique_\d+$/.test(r.name) && r.closest('table');
  const keyOf = r => knockout(r) || r.name;
  const groupOf = r => radios.filter(o => keyOf(r) ? keyOf(o) === keyOf(r) : o === r);
  const asGuest = radios.find(r => !r.checked && guest.test(`${text(r)} ${r.value}`));
  if (asGuest) return mark(asGuest);
  const shipping = /ship|deliver|carrier|postage|freight/i;
  const inShipping = r => shipping.test(`${r.name} ${r.id}`)
    || !!r.closest('[class*="shipping" i], [id*="shipping" i], [class*="delivery" i], [id*="delivery" i]');
  // Picking up at the store is never chosen for the buyer, however cheap.
  const pickup = /pick ?up|collect|in[- ]store|local/i;
  const price = r => { const t = text(r); if (/\bfree\b/i.test(t)) return 0;
    const m = t.match(/\$\s?(\d[\d,]*(?:\.\d{2})?)/); return m ? Number(m[1].replace(/,/g, '')) : Infinity; };
  const seen = new Set();
  for (const r of radios) {
    if (!r.name || seen.has(r.name) || !inShipping(r) || /pay|billing/i.test(r.name)) continue;
    seen.add(r.name);
    const group = groupOf(r);
    if (group.some(o => o.checked)) continue;
    const rates = group.filter(o => !pickup.test(text(o)) && price(o) < Infinity);
    if (!rates.length) continue;  // not a group of priced rates: left for the walk
    return mark(rates.reduce((a, b) => (price(b) < price(a) ? b : a)));
  }
  // A required question answered only "No" or "Yes", neither chosen: "No" is the plain order.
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
}""".replace("MARK", MARK)


# The picker's value for "Other" ("" if none): a shown <select> with nothing picked, labelled as a "how did
# you hear about us" question, that offers an option whose words start with "Other" ("Other (Let us know
# where in Comments Section)").
HEARD_OF_US_JS = r"""() => {
  const asks = new RegExp('\\b(?:how|where) did you (?:hear|find|learn)|heard? (?:about|of) us'
    + '|referr(?:al|ed) (?:source|by)', 'i');
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const labelOf = el => (el.labels && el.labels[0] ? el.labels[0].innerText
    : el.getAttribute('aria-label') || '');
  for (const select of document.querySelectorAll('select')) {
    if (select.disabled || !shown(select) || select.value) continue;
    if (!asks.test(`${labelOf(select)} ${select.name}`)) continue;
    const other = [...select.options].find(o => /^\s*other\b/i.test(o.text) && o.value);
    if (other) { select.setAttribute('MARK', '1'); return other.value; }
  }
  return '';
}""".replace("MARK", MARK)


def answer_heard_of_us(page: Page) -> bool:
    """ "Other" in an unanswered "How did you hear about us?" picker. True if one was set."""
    for frame in page.frames:
        if not on_the_stores_site(frame):
            continue
        with contextlib.suppress(Exception):
            value = frame.evaluate(HEARD_OF_US_JS)
            if not value:
                continue
            target = frame.locator(f"[{MARK}]").first
            try:
                target.select_option(value=value, timeout=5000, force=True)
            finally:
                with contextlib.suppress(Exception):
                    target.evaluate(f"el => el.removeAttribute('{MARK}')")
            log.info('answered "Other" to the store\'s "how did you hear about us"')
            return True
    return False


def make_step_choices(page: Page) -> bool:
    """Picks an unchosen guest radio, else the cheapest of an unchosen shipping group, on the store's own
    frames; then "Other" to a "how did you hear about us" picker. True if a choice was made."""
    return _press_a_choice(page) | answer_heard_of_us(page)


def _press_a_choice(page: Page) -> bool:
    for frame in page.frames:
        if not on_the_stores_site(frame):
            continue
        with contextlib.suppress(Exception):
            words = frame.evaluate(CHOICE_JS)
            if not words:
                continue
            target = frame.locator(f"[{MARK}]").first
            try:
                pressed(page)
                target.click(timeout=5000)
            finally:
                with contextlib.suppress(Exception):
                    target.evaluate(f"el => el.removeAttribute('{MARK}')")
            log.info("chose %r", words[:60])
            return True
    return False
