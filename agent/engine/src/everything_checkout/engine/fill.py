"""Contact and address in one pass: one page.evaluate names every box, sets every value and fires the events
the store's script listens to; one shared settle; one read-back; only boxes that lost their value are typed
again with locator.fill.

Field naming is forked from products/agent_card/checkout_worker/src/checkout_worker/forms.py (TAG_BOXES_JS:
autocomplete first, then name/id/placeholder/label words; card-like, password, coupon and newsletter boxes
are never touched; WooCommerce's selectWoo <select> counts as shown through its span; a company box is never
the street). Tick boxes: pre-ticked sign-up/marketing/save-my-info boxes are unticked (forms.py UNTICK_JS).
"""

import contextlib
import re

from everything_checkout.engine import follow

FILL_JS = r"""(values) => {
  const NEVER = /card|\bcc|ccnum|cvv|cvc|csc|security.?code|expir|exp.?date|iban|account.?number|routing|coupon|discount|gift|promo|search|password|reduction/i;
  const AUTO = {'email': 'email', 'given-name': 'first', 'family-name': 'last', 'name': 'name',
    'address-line1': 'line1', 'street-address': 'line1', 'address-line2': 'line2', 'address-level2': 'city',
    'address-level1': 'state', 'postal-code': 'zip', 'tel': 'phone', 'tel-national': 'phone',
    'country': 'country', 'country-name': 'country'};
  const WORDS = [['email', /e-?mail/i], ['name', /full.?name|your name|recipient/i],
    ['first', /first.?name|given|(?:^|[^a-z])fname/i], ['last', /last.?name|surname|family|(?:^|[^a-z])lname/i],
    ['line2', /address\W*(?:line)?\W*2\b|\bline\W*2\b|\bapt|suite|apartment|\bunit\b/i],
    ['line1', /address.?(?:line)?.?1|street|^address|address$|shipping.?address/i],
    ['city', /city|town|locality/i], ['country', /country/i], ['state', /state|province|region|zone/i],
    ['zip', /zip|postal|post.?code/i], ['phone', /phone|mobile|\btel\b/i], ['name', /^name$/i]];
  const SIGN_UP = /newsletter|subscribe|sign.?up|mailing.?list|marketing|news and offers|text me|sms|save my (?:info|information|details)|remember me|create an? account|opt.?in|first to (?:hear|know)|exclusive/i;
  const plainShown = el => { const b = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return b.width > 2 && b.height > 2 && s.visibility !== 'hidden' && s.display !== 'none' && !el.closest('[inert]'); };
  const shown = el => {
    if (el.tagName !== 'SELECT') return plainShown(el);
    const next = el.nextElementSibling;
    if (next && next.classList.contains('select2-container')) return plainShown(next);
    if (el.classList.contains('select2-hidden-accessible')) return !!el.parentElement && plainShown(el.parentElement);
    return plainShown(el);
  };
  const inSignUp = el => { if (el.closest('footer')) return true; const f = el.closest('form');
    if (!f) return !!el.closest('[class*="newsletter" i]');
    const n = f.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio])').length;
    return n <= 3 && /newsletter|subscribe|sign.?up|mailing|klaviyo|mailchimp/i.test(f.id + ' ' + f.className + ' ' + (f.action || '')); };
  const setter = (el, value) => {
    const proto = el.tagName === 'SELECT' ? HTMLSelectElement.prototype : el.tagName === 'TEXTAREA'
      ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
    for (const type of ['input', 'change']) el.dispatchEvent(new Event(type, {bubbles: true}));
    el.dispatchEvent(new FocusEvent('blur', {bubbles: false}));
    if (window.jQuery && el.tagName === 'SELECT') { try { window.jQuery(el).trigger('change'); } catch (e) {} }
  };
  const needed = el => !!(el.required || el.getAttribute('aria-required') === 'true');
  const same = (a, b) => String(a || '').trim().toLowerCase() === String(b || '').trim().toLowerCase();
  const pickOption = (el, wanted) => { for (const w of wanted) for (const o of el.options)
    if (w && (same(o.value, w) || same(o.text, w))) return o.value; return null; };
  const done = [], skipped = [];
  let n = 0;
  for (const el of document.querySelectorAll('input, select')) {
    el.removeAttribute('data-ec-n');
    const type = (el.tagName === 'INPUT' ? el.type : 'select').toLowerCase();
    if (el.tagName === 'INPUT' && !['text', 'email', 'tel', ''].includes(type)) continue;
    if (el.disabled || el.readOnly || !shown(el) || inSignUp(el)) continue;
    if (/^autofill_/.test(el.id)) continue;  // Shopify's hidden browser-autofill mirrors
    const label = el.labels && el.labels[0] ? el.labels[0].innerText : '';
    const name = (el.name || '').replace(/^(?:shipping|billing)Address\./i, '');
    const words = [name, el.id, el.placeholder, el.getAttribute('aria-label'), label].join(' ').replace(/[*:]/g, ' ').trim();
    const auto = (el.getAttribute('autocomplete') || '').toLowerCase().split(/\s+/)
      .filter(t => !t.startsWith('section-') && !['shipping', 'billing'].includes(t)).join(' ');
    if (auto.startsWith('cc-') || NEVER.test(words)) continue;
    if (auto === 'organization' || /\bcompany\b|organi[sz]ation/i.test(words)) continue;
    let role = AUTO[auto] || '';
    if (!role) for (const [r, p] of WORDS) if (p.test(words)) { role = r; break; }
    if (!role && type === 'email') role = 'email';
    if (!role || (role === 'phone' && el.tagName === 'SELECT')) continue;
    let wanted = values[role] || '';
    if (!wanted) continue;
    const preset = ['country', 'state', 'city', 'zip'].includes(role);
    if (el.tagName === 'SELECT') {
      const options = role === 'state' ? [values.state, values.state_name]
        : role === 'country' ? [values.country, 'US', 'USA', 'United States', 'United States (US)', 'United States of America'] : [wanted];
      const value = pickOption(el, options);
      if (value === null) { skipped.push(role); continue; }
      el.setAttribute('data-ec-n', String(n));
      if (el.value !== value) { setter(el, value); done.push({n, role, value, select: true, required: needed(el)}); }
      n++;
      continue;
    }
    if (role === 'state') wanted = values.state;
    if (role === 'country') { if (/^(us|usa|united states.*)$/i.test(el.value)) continue; wanted = 'United States'; }
    const current = el.value || '';
    if (current && !preset) { if (role !== 'phone' || current.replace(/\D/g, '').endsWith(wanted.replace(/\D/g, ''))) continue; }
    if (current && preset && (same(current, wanted) || (role === 'state' && same(current, values.state_name)))) continue;
    el.setAttribute('data-ec-n', String(n));
    setter(el, wanted);
    done.push({n, role, value: wanted, select: false, required: needed(el)});
    n++;
  }
  let unticked = 0;
  for (const box of document.querySelectorAll('input[type=checkbox]')) {
    const label = (box.labels && box.labels[0] ? box.labels[0].innerText : '') + ' ' + box.name + ' ' + box.id;
    if (box.checked && SIGN_UP.test(label) && !/terms|conditions|i agree/i.test(label)) { box.click(); unticked++; }
  }
  return {done, skipped, unticked};
}"""

READ_BACK_JS = """(ns) => ns.map(n => { const el = document.querySelector(`[data-ec-n="${n}"]`);
  return el ? String(el.value == null ? '' : el.value) : null; })"""

# Woo's order review greys out while it recomputes (forked from forms.py BUSY_JS).
BUSY_JS = """() => !!document.querySelector('.blockUI.blockOverlay, .woocommerce-checkout-review-order.processing, form.checkout.processing')"""


def matches(current: str | None, wanted: str) -> bool:
    """The same words, or the same digits once a mask formatted them, with at most a dial code in front
    (forked from forms.py _matches)."""
    if current is None:
        return False
    if " ".join(current.split()).lower() == " ".join(wanted.split()).lower():
        return True
    digits, kept = re.sub(r"\D", "", wanted), re.sub(r"\D", "", current)
    return len(digits) >= 5 and kept.endswith(digits) and len(kept) - len(digits) <= 3


def missed_roles(done: list[dict]) -> list[str]:
    """Roles a prefill should have set but didn't: everything filled here except an optional phone (a store
    that doesn't require it hasn't missed anything; www.loveletters.com, 2026-12-11)."""
    return sorted(
        {item["role"] for item in done if not (item["role"] == "phone" and not item.get("required"))}
    )


async def fill_once(frame, values: dict[str, str], settle_ms: int = 150) -> dict:
    """One pass over the frame. Returns {"filled": [...roles], "retyped": [...], "lost": [...]}"""
    result = await frame.evaluate(FILL_JS, values)
    await follow.show_marked(frame, "[data-ec-n]")  # live view only: the last box filled, e.g. the address
    typed = [item for item in result["done"] if not item["select"]]
    report = {"filled": [item["role"] for item in result["done"]], "retyped": [], "lost": [],
              "unticked": result["unticked"], "missed": missed_roles(result["done"])}  # fmt: skip
    if not typed:
        return report
    await frame.wait_for_timeout(settle_ms)
    read = await frame.evaluate(READ_BACK_JS, [item["n"] for item in typed])
    for item, current in zip(typed, read, strict=True):
        if matches(current, item["value"]):
            continue
        box = frame.locator(f'[data-ec-n="{item["n"]}"]')
        await follow.scroll_into_view(box, frame)
        with contextlib.suppress(Exception):
            await box.fill(item["value"], timeout=3000)
            if matches(await box.input_value(timeout=1000), item["value"]):
                report["retyped"].append(item["role"])
                continue
        report["lost"].append(item["role"])
    return report


async def wait_not_busy(page, cap_ms: int = 8000) -> None:
    with contextlib.suppress(Exception):
        await page.wait_for_function(f"() => !({BUSY_JS})()", polling=100, timeout=cap_ms)


# Stripe's Address Element (Squarespace's shipping address) lives in a js.stripe.com frame: filled too, but only
# its address boxes, never an email (that would wake Stripe Link) and never a frame that also holds a card box.
# Forked from products/agent_card/checkout_worker/src/checkout_worker/forms.py (STRIPE_ADDRESS_JS,
# stripe_address_frame, fill_buyer's address_only).
STRIPE_ADDRESS_JS = """() => !!document.querySelector('[id^="shippingAddress-"], [id^="billingAddress-"]')
  && !document.querySelector('input[autocomplete^="cc-"], input[name="cardnumber"], input[name="number"]')"""


def on_stripe(frame) -> bool:
    from urllib.parse import urlsplit

    host = (urlsplit(frame.url).hostname or "").lower()
    return host == "js.stripe.com" or host.endswith(".stripe.com")


async def stripe_address_frames(page, on_host=on_stripe) -> list:
    found = []
    for frame in page.frames:
        if frame is page.main_frame or not on_host(frame):
            continue
        with contextlib.suppress(Exception):
            if await frame.evaluate(STRIPE_ADDRESS_JS):
                found.append(frame)
    return found


async def fill_address_elements(page, values: dict[str, str], on_host=on_stripe) -> int:
    """Fills every Stripe Address Element frame with the address only (no email). Returns boxes filled."""
    address_only = {**values, "email": ""}
    filled = 0
    for frame in await stripe_address_frames(page, on_host):
        with contextlib.suppress(Exception):
            filled += len((await fill_once(frame, address_only))["filled"])
    return filled
