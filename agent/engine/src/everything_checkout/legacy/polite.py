# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/polite.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""A lighter, politer visitor: two switches the Checkout API turns on per walk thread (`on()`), for dry runs
only (WALK_POLITE=1, STORE_API_CART=1 in its env). Off, every function here is a no-op and the walk is
exactly as before. Nothing here hides who we are or gets around a check: no other User-Agent, no fingerprint
change, no CAPTCHA work. A bot check on a page still ends the walk as one (walls.py).

1. Pacing (`pace(page)`): before each page load and each press, the walk waits until a few hundred ms have
   passed since its last one, as a person would, instead of firing them back to back. Only the time still
   missing is waited, so a step that already took that long waits nothing.
2. The cart through WooCommerce's own Store API (`woo_cart(page, job)`): on a Woo product page, the item is
   added with /wp-json/wc/store/v1/cart/add-item, the shipping address is set with cart/update-customer and
   the totals are read, all from the page itself (same origin, the browser's own cookies, so its cart session
   is the checkout's), then the checkout page is opened in the browser only for the payment fields. It skips
   the product page's buttons, pop-ups and the cart page. Any answer but a clean add leaves the cart as it
   was and the walk goes on as before, by the buttons, which say why in the store's own words.
"""

import contextlib
import logging
import random
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger(__name__)
_state = threading.local()

# The gap a person leaves between two page loads or presses: drawn once per gap, so the walk has no rhythm.
GAP_MIN_S = 0.3
GAP_MAX_S = 0.7


@contextlib.contextmanager
def on(pacing: bool = False, store_api: bool = False) -> Iterator[None]:
    before = (getattr(_state, "pacing", False), getattr(_state, "store_api", False))
    _state.pacing, _state.store_api, _state.last = pacing, store_api, None
    try:
        yield
    finally:
        _state.pacing, _state.store_api = before
        _state.last = None


def pacing() -> bool:
    return getattr(_state, "pacing", False)


def store_api() -> bool:
    return getattr(_state, "store_api", False)


def gap_left(last: float | None, now: float, gap: float) -> float:
    """Seconds still to wait for `gap` to have passed since `last` (None: nothing done yet)."""
    if last is None:
        return 0.0
    return max(0.0, gap - (now - last))


def pace(page=None, rng=random, clock=time.monotonic, sleep=time.sleep) -> float:
    """Before a page load or a press, with pacing on: waits what is left of a short, person-like gap since
    the last one. Returns the seconds waited. Never raises."""
    if not pacing():
        return 0.0
    waited = gap_left(getattr(_state, "last", None), clock(), rng.uniform(GAP_MIN_S, GAP_MAX_S))
    if waited > 0:
        with contextlib.suppress(Exception):
            if page is not None:
                page.wait_for_timeout(waited * 1000)
            else:
                sleep(waited)
    _state.last = clock()
    return waited


# --- WooCommerce's Store API -------------------------------------------------------------------------------

# What the product page tells about itself: whether it is a Woo product page at all, its product id, its cart
# form's own fields (anything a person must fill besides quantity and options sends the walk to the buttons),
# its variations, the REST root, the checkout and cart addresses.
WOO_PAGE_JS = """() => {
  const form = document.querySelector('form.cart');
  const api = document.querySelector('link[rel="https://api.w.org/"]');
  const woo = !!(form && (document.body.classList.contains('woocommerce')
    || document.body.classList.contains('woocommerce-page') || window.wc_add_to_cart_params || window.wcSettings));
  if (!woo) return null;
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const known = /^(quantity|add-to-cart|product_id|variation_id|attribute_.+|gtm4wp_.*|_wpnonce|_wp_http_referer)$/;
  const extra = [...form.querySelectorAll('input, select, textarea')].filter(el =>
    el.type !== 'hidden' && el.type !== 'submit' && el.type !== 'button' && !known.test(el.name || '')
    && shown(el)).map(el => el.name || el.id || el.type);
  const idFrom = form.querySelector('[name="add-to-cart"]') || form.querySelector('[name="product_id"]');
  let id = idFrom ? idFrom.value : (form.getAttribute('data-product_id') || '');
  if (!id) { const m = document.body.className.match(/\\bpostid-(\\d+)\\b/); if (m) id = m[1]; }
  let variations = null;
  if (form.classList.contains('variations_form')) {
    try { variations = JSON.parse(form.getAttribute('data-product_variations') || 'null'); } catch (e) {}
    variations = Array.isArray(variations)
      ? variations.map(v => ({id: String(v.variation_id), attributes: v.attributes || {}})) : 'later';
  }
  const pages = (window.wcSettings && window.wcSettings.storePages) || {};
  const sameSite = href => { try { return new URL(href, location.href).host === location.host; } catch (e) {
    return false; } };
  const link = [...document.querySelectorAll('a[href]')].map(a => a.href)
    .find(href => sameSite(href) && /\\/checkout\\/?$/.test(new URL(href).pathname));
  return {
    id: String(id || ''),
    variable: form.classList.contains('variations_form'),
    variations,
    extra,
    api: api ? api.href : '',
    checkout: (pages.checkout && pages.checkout.permalink) || link || '',
    cart: (pages.cart && pages.cart.permalink)
      || (window.wc_add_to_cart_params && window.wc_add_to_cart_params.cart_url) || '',
  };
}"""

# One Store API call from the page: same origin, the browser's cookies (its cart session), a 10 s cap.
STORE_API_JS = """async ({url, method, body, nonce}) => {
  const stop = new AbortController(); setTimeout(() => stop.abort(), 10000);
  const headers = {'Accept': 'application/json'};
  if (body) headers['Content-Type'] = 'application/json';
  if (nonce) { headers['Nonce'] = nonce; headers['X-WC-Store-API-Nonce'] = nonce; }
  try {
    const answer = await fetch(url, {method, headers, credentials: 'same-origin', signal: stop.signal,
      body: body ? JSON.stringify(body) : undefined});
    let data = null;
    try { data = await answer.json(); } catch (e) {}
    return {status: answer.status, nonce: answer.headers.get('Nonce') || answer.headers.get('X-WC-Store-API-Nonce')
      || '', data};
  } catch (e) { return {status: 0, nonce: '', data: null}; }
}"""


@dataclass(frozen=True)
class WooCart:
    """What the Store API left: the cart's total in minor units and its currency, and the page opened."""

    total_minor: int | None
    currency: str
    opened: str


def store_api_root(api_href: str, page_url: str) -> str:
    """The Store API's address: the site's REST root (its <link rel="https://api.w.org/">) + wc/store/v1.
    A ?rest_route= root (sites without pretty links) keeps its query form."""
    parts = urlsplit(page_url)
    root = api_href or f"{parts.scheme}://{parts.netloc}/wp-json/"
    if "rest_route=" in root:
        return root.split("rest_route=")[0] + "rest_route=/wc/store/v1"
    return root.rstrip("/") + "/wc/store/v1"


def _api_url(root: str, path: str) -> str:
    return root + path  # /wp-json/wc/store/v1/cart, or ?rest_route=/wc/store/v1/cart


def asked_variation(url: str, info: dict) -> tuple[str, list[dict]] | None:
    """(variation id, its attributes for add-item) for a variable product whose link names a variation
    (?variant=<id>) and whose page carries its variations; None when the walk must choose by the buttons."""
    asked = (parse_qs(urlsplit(url).query).get("variant") or [""])[0]
    variations = info.get("variations")
    if not asked or not isinstance(variations, list):
        return None
    chosen = next((v for v in variations if v.get("id") == asked), None)
    if chosen is None:
        return None
    attributes = [
        {"attribute": name.removeprefix("attribute_"), "value": value}
        for name, value in (chosen.get("attributes") or {}).items()
        if value
    ]
    # An attribute left as "any" on the variation has no value here: the buttons choose it.
    if len(attributes) != len(chosen.get("attributes") or {}):
        return None
    return asked, attributes


def address(buyer) -> dict:
    return {
        "first_name": buyer.first_name,
        "last_name": buyer.last_name,
        "address_1": buyer.line1,
        "address_2": buyer.line2,
        "city": buyer.city,
        "state": buyer.state,
        "postcode": buyer.zip,
        "country": buyer.country or "US",
        "phone": buyer.mobile,
    }


def cart_holds(cart: object, item_id: str, quantity: int) -> bool:
    """The cart holds exactly this item at this quantity, and nothing else."""
    if not isinstance(cart, dict):
        return False
    items = cart.get("items")
    if not isinstance(items, list) or len(items) != 1:
        return False
    item = items[0]
    return str(item.get("id")) == item_id and int(item.get("quantity") or 0) == quantity


def cart_total(cart: object) -> tuple[int | None, str]:
    totals = cart.get("totals") if isinstance(cart, dict) else None
    if not isinstance(totals, dict):
        return None, ""
    with contextlib.suppress(TypeError, ValueError):
        return int(totals.get("total_price")), str(totals.get("currency_code") or "")
    return None, str(totals.get("currency_code") or "")


def _call(page, url: str, method: str = "GET", body: dict | None = None, nonce: str = "") -> dict:
    pace(page)
    try:
        answer = page.evaluate(STORE_API_JS, {"url": url, "method": method, "body": body, "nonce": nonce})
    except Exception:
        return {"status": 0, "nonce": "", "data": None}
    return answer if isinstance(answer, dict) else {"status": 0, "nonce": "", "data": None}


def woo_cart(page, job, open_page) -> WooCart | None:
    """With the Store API switch on and the walk on a Woo product page: the item in the cart through the Store
    API, the shipping address set, the totals read, and the checkout (else the cart) opened with
    `open_page(url)`. None when anything is off (not Woo, an option or field the buttons must handle, the API
    closed or refusing): then nothing was added and the walk adds by the buttons as before."""
    if not store_api():
        return None
    try:
        info = page.evaluate(WOO_PAGE_JS)
    except Exception:
        return None
    if not isinstance(info, dict) or not info.get("id") or info.get("extra"):
        return None
    item_id, variation = info["id"], []
    if info.get("variable"):
        found = asked_variation(job.url, info)
        if not found:
            return None
        item_id, variation = found
    root = store_api_root(info.get("api") or "", page.url)
    before = _call(page, _api_url(root, "/cart"))
    if before["status"] != 200 or not isinstance(before.get("data"), dict) or before["data"].get("items"):
        return None  # no Store API here, or a cart that isn't empty: the buttons, as before
    body: dict = {"id": int(item_id), "quantity": job.quantity}
    if variation:
        body["variation"] = variation
    added = _call(page, _api_url(root, "/cart/add-item"), "POST", body, before["nonce"])
    if added["status"] not in (200, 201) or not cart_holds(added.get("data"), item_id, job.quantity):
        log.info("store api add answered %s; adding by the buttons", added["status"])
        if added["status"] in (200, 201):  # something else is in the cart: taken out again
            nonce = added["nonce"] or before["nonce"]
            for item in (added.get("data") or {}).get("items") or []:
                _call(page, _api_url(root, "/cart/remove-item"), "POST", {"key": item.get("key")}, nonce)
        return None
    nonce = added["nonce"] or before["nonce"]
    where = address(job.buyer)
    customer = {"shipping_address": where, "billing_address": {**where, "email": job.buyer.email}}
    updated = _call(page, _api_url(root, "/cart/update-customer"), "POST", customer, nonce)
    cart = updated["data"] if updated["status"] == 200 else added["data"]
    total, currency = cart_total(cart)
    log.info("store api cart: %s %s", total, currency)
    target = info.get("checkout") or info.get("cart") or ""
    if target:
        pace(page)
        open_page(target)
    return WooCart(total, currency, target)

