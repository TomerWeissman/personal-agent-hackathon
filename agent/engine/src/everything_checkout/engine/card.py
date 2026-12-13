"""Typing the card into the payment frame(s), one box at a time (see type_card for why not concurrently).

Selectors forked from products/agent_card/prototype/src/agent_pay/browser.py SELECTORS (number, expiry,
month/year, code, name), and which frames may hold a card from prototype/src/agent_pay/card_frames.py
(the store's own site or a known processor; nothing else ever gets a card).

The card value is passed to locator.fill and checked by digit COUNT only (evaluated in the frame), so the
number never comes back into Python. On a miss the box is cleared and typed key by key once.
"""

import asyncio
import contextlib
import ipaddress
import re
from urllib.parse import urlsplit

from everything_checkout.engine import follow

# The old engine's card-frame rule, as is (prototype/src/agent_pay/card_frames.py on release/dec10-speed): only
# these processors' domains, Ecwid's own card form only on a store's payment step, and two hosted card fields
# only at their exact paths. Nothing broader (2026-12-11: our copy had allowed any ecwid.com, bigcommerce.com
# or paytrace.com frame).
PROCESSOR_DOMAINS = (
    "adyen.com", "adyenpayments.com", "authorize.net", "basistheory.com", "bluesnap.com", "braintree-api.com",
    "braintreegateway.com", "cardconnect.com", "chargebee.com", "checkout.com", "convergepay.com",
    "cybersource.com", "fastspring.com", "kape.com", "mollie.com", "multisafepay.com", "nordpayments.com",
    "paddle.com", "paypal.com", "paypalobjects.com", "recurly.com", "shopifycs.com", "shopifyinc.com",
    "snipcart.com", "spreedly.com", "squarecdn.com", "squareup.com", "stripe.com", "stripe.network",
    "tokenex.com", "verygoodvault.com", "wixapps.net", "worldpay.com",
)  # fmt: skip
ECWID_CARD_FORM_HOST = "creditcardform.ecwid.com"
ECWID_CARD_FORM_PATH = "/credit-card-form/"
ECWID_PAYMENT_STEP = re.compile(r"/checkout/payment/?$")
HOSTED_CARD_FIELDS = {
    "payments.bigcommerce.com": re.compile(
        r"/pay/[\w-]{12,}/[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/field", re.ASCII
    ),
    "secure.paytrace.com": re.compile(r"/hpf/all"),
}
SECOND_LEVEL_ENDINGS = {"ac", "co", "com", "edu", "gov", "net", "org"}
SHARED_PLATFORMS = {
    "bigcartel.com", "company.site", "github.io", "gumroad.com", "itch.io", "lemonsqueezy.com",
    "mybigcommerce.com", "myshopify.com", "mykajabi.com", "netlify.app", "onfastspring.com", "pages.dev",
    "substack.com", "teachable.com", "vercel.app", "wixsite.com",
}  # fmt: skip
SELECTORS = {
    "number": ['input[autocomplete="cc-number"]', 'input[name*="cardnumber" i]', 'input[name*="card_number" i]',
               'input[name*="card-number" i]', 'input[name="number"]', 'input[name*="ccnum" i]',
               'input[id*="card-number" i]', 'input[placeholder*="card number" i]'],
    "expiry": ['input[autocomplete="cc-exp"]', 'input[name*="exp-date" i]', 'input[name*="expiry" i]',
               'input[name="exp"]', 'input[placeholder*="MM / YY" i]', 'input[placeholder*="MM/YY" i]'],
    "code": ['input[autocomplete="cc-csc"]', 'input[name*="cvc" i]', 'input[name*="cvv" i]',
             'input[name*="csc" i]', 'input[name="verification_value"]', 'input[placeholder*="CVC" i]',
             'input[placeholder*="CVV" i]', 'input[placeholder*="CSC" i]',
             # id only, no name (Authorize.Net CIM on WooCommerce: wc-authorize-net-cim-credit-card-csc,
             # mistymountainsoap.com 2026-12-11); and by its accessible label, as the old engine's LABELS
             'input[id*="csc" i]', 'input[id*="cvv" i]', 'input[id*="cvc" i]',
             'input[aria-label*="security code" i]', 'input[aria-label*="CVV" i]'],
    "name": ['input[autocomplete="cc-name"]', 'input[name*="cardholder" i]', 'input[placeholder*="name on card" i]'],
}  # fmt: skip
VISIBLE_JS = "el => { const b = el.getBoundingClientRect(); return b.width > 2 && b.height > 2 && getComputedStyle(el).visibility !== 'hidden'; }"
SETTLE_S = 0.25
DIGITS_JS = "el => String(el.value || '').replace(/\\D/g, '').length"


class CardBoxesNotFound(Exception):
    pass


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _within(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def _site(host: str) -> str:
    """The old engine's site_of: registrable domain, an IP is its own site, each shared-platform shop is its own."""
    host = host.rstrip(".")
    with contextlib.suppress(ValueError):
        ipaddress.ip_address(host.strip("[]"))
        return host.strip("[]")
    if any(_within(host, platform) for platform in SHARED_PLATFORMS):
        return host
    labels = host.split(".")
    country = len(labels[-1]) == 2 and len(labels) > 2 and labels[-2] in SECOND_LEVEL_ENDINGS
    return ".".join(labels[-3:] if country else labels[-2:])


def _ecwid_card_form(url: str, page_url: str) -> bool:
    """Ecwid's hosted card form, framed by a store page on its payment step (the old rule exactly)."""
    parts = urlsplit(url)
    return (
        parts.scheme == "https"
        and parts.hostname == ECWID_CARD_FORM_HOST
        and parts.path.startswith(ECWID_CARD_FORM_PATH)
        and bool(ECWID_PAYMENT_STEP.search(urlsplit(page_url).path))
    )


def _hosted_card_field(url: str) -> bool:
    parts = urlsplit(url)
    path = HOSTED_CARD_FIELDS.get(parts.netloc)  # the whole netloc: no port, no user name
    return parts.scheme == "https" and path is not None and bool(path.fullmatch(parts.path))


def may_hold_card(frame, store_host: str) -> bool:
    """The frame and every frame above it are on the store's site, a known processor, or Ecwid's card form on a
    payment step; a hosted card field (exact host and path) only as the frame holding the boxes."""
    if not _site(store_host):
        return False
    top = frame
    while top.parent_frame is not None:
        top = top.parent_frame
    page_url = top.url
    if frame.parent_frame is not None and _hosted_card_field(frame.url):
        frame = frame.parent_frame
    while frame is not None:
        host = _host(frame.url)
        if frame.url in ("about:blank", "about:srcdoc") or not host:
            if frame.url.startswith(("data:", "blob:")):
                return False
            frame = frame.parent_frame
            continue
        if not (
            _site(host) == _site(store_host)
            or any(_within(host, d) for d in PROCESSOR_DOMAINS)
            or _ecwid_card_form(frame.url, page_url)
        ):
            return False
        frame = frame.parent_frame
    return True


async def _first_visible(frame, role: str):
    for selector in SELECTORS[role]:
        with contextlib.suppress(Exception):
            boxes = frame.locator(selector)
            for index in range(await boxes.count()):
                box = boxes.nth(index)
                if await box.evaluate(VISIBLE_JS):
                    return box
    return None


async def find_boxes(page, store_host: str) -> dict[str, list]:
    """{role: [frame, box]} for number, expiry, code, (name). Raises CardBoxesNotFound."""
    found: dict[str, list] = {}
    for frame in page.frames:
        if not may_hold_card(frame, store_host):
            continue
        for role in ("number", "expiry", "code", "name"):
            if role in found:
                continue
            box = await _first_visible(frame, role)
            if box is not None:
                found[role] = [frame, box]
    if not {"number", "expiry", "code"} <= found.keys():
        raise CardBoxesNotFound("the card fields were not found on this page")
    return found


def _why(error: Exception, value: str) -> str:
    """First line of a Playwright error, for diagnosis, with the typed value and any digit run scrubbed."""
    from everything_checkout.safety import scrub

    first = (str(error).strip().splitlines() or [""])[0]
    return scrub(f"{type(error).__name__}: {first}", [value])[:120]


async def type_box(box, value: str, digits: int | None) -> str:
    """fill, check by digit count (or non-empty), else clear and type key by key once.
    Returns "" when the box holds the value, else a short scrubbed reason."""
    why = ""

    async def ok() -> bool:
        nonlocal why
        await asyncio.sleep(SETTLE_S)  # the store's script may redraw the box (box_typing.py read_settled)
        try:
            if digits is None:
                return bool(await box.evaluate("el => !!String(el.value || '').trim()"))
            count = await box.evaluate(DIGITS_JS)
            why = why or f"kept {count} of {digits} digits"
            return count == digits
        except Exception as error:
            why = why or _why(error, value)
            return False

    try:
        await box.fill(value, timeout=5000)
    except Exception as error:
        why = _why(error, value)
    if await ok():
        return ""
    try:
        await box.fill("", timeout=3000)
        await box.press("End", timeout=2000)
        await box.press_sequentially(value, delay=30, timeout=10000)
    except Exception as error:
        why = why or _why(error, value)
    return "" if await ok() else (why or "value not kept")


async def type_card(boxes: dict[str, list], card, name: str) -> dict[str, str]:
    """Types every box, one after another. Not concurrently, even across frames: Playwright's fill inserts
    text into whatever has keyboard focus, and focus is page-wide, so concurrent fills in separate card
    frames send keys to the wrong frame (store.nonesuch.com, 2026-12-11).
    Returns {role: reason} for boxes that did not take the value (empty: all good)."""
    jobs = {
        "number": (card.reveal("number"), card.length("number")),
        "code": (card.reveal("cvc"), card.length("cvc")),
    }
    if "expiry" in boxes:
        jobs["expiry"] = (card.expiry(), 4)
    else:  # separate month and year (the old engine's finder), often dropdowns
        jobs["month"] = (card.reveal("month"), None)
        jobs["year"] = (card.reveal("year"), None)
    if "name" in boxes and name:
        jobs["name"] = (name, None)
    failed: dict[str, str] = {}
    try:
        for role, (value, digits) in jobs.items():
            box = boxes[role][1]
            await follow.scroll_into_view(box, boxes[role][0])  # live view only; a no-op without one
            if role == "name":
                with contextlib.suppress(Exception):
                    if (await box.input_value(timeout=1000)).strip():
                        continue
            if role in ("month", "year"):
                if not await set_month_or_year(box, role, value):
                    failed[role] = "no matching choice"
                continue
            if why := await type_box(box, value, digits):
                failed[role] = why
    finally:
        jobs.clear()
    return failed


# A month or year box: a <select> gets the option whose value or text means that month or year ("12",
# "12 - Dec", "December"; "30", "2030"); an input gets MM, or YY/YYYY by its length. The old engine's
# agent_pay/browser.py handles month/year as dropdown roles; this is the same idea in one evaluate.
SET_MONTH_YEAR_JS = r"""(el, [role, two]) => {
  const n = parseInt(two, 10);
  const names = ['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'];
  const fits = (text) => {
    const t = String(text || '').trim().toLowerCase();
    if (role === 'month') {
      const d = t.match(/^0?(\d{1,2})\b/);
      return (!!d && parseInt(d[1], 10) === n) || t.startsWith(names[n - 1]);
    }
    const d = t.match(/^(\d{2}|\d{4})$/) || t.match(/\b(\d{4})\b/);
    return !!d && parseInt(d[1], 10) % 100 === n;
  };
  if (el.tagName === 'SELECT') {
    const option = [...el.options].find(o => fits(o.value) || fits(o.text));
    if (!option) return false;
    el.value = option.value;
  } else {
    const long = role === 'year' && (el.maxLength === 4 || /yyyy/i.test(el.placeholder || ''));
    const value = role === 'month' ? String(n).padStart(2, '0') : (long ? String(2000 + n) : String(n).padStart(2, '0'));
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, value);
    el.dispatchEvent(new Event('input', {bubbles: true}));
  }
  el.dispatchEvent(new Event('change', {bubbles: true}));
  return true;
}"""


async def set_month_or_year(box, role: str, two_digits: str) -> bool:
    with contextlib.suppress(Exception):
        return bool(await box.evaluate(SET_MONTH_YEAR_JS, [role, two_digits]))
    return False


async def clear_card(boxes: dict[str, list]) -> None:
    """After a dry run: the typed card leaves the page before the page is closed."""
    for _frame, box in boxes.values():
        with contextlib.suppress(Exception):
            await box.fill("", timeout=2000)
