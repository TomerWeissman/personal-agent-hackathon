# ruff: noqa: E501 - embedded JavaScript and survey notes read better unwrapped
"""Milestone 2: timing survey. For each store, one session: product link -> full price (item, shipping, tax,
total on the checkout with a test address) -> card fields ready. Never types a card, never presses an order
or pay button: it stops at the payment page.

Run (one browser, gentle on the CPU):
    PLAYWRIGHT_BROWSERS_PATH=$HOME/ec/pw-browsers PYTHONPATH=<repo>/products/everything_checkout/src \
    nice -n 15 ~/ec/venv/bin/python products/everything_checkout/tools/survey.py [--only name,...] [--out file]

Results are appended one store at a time to docs/store-timings.json (so a restart loses at most one store);
stores already in that file are skipped unless --redo is given.

Reuses the package: stores.lookup.lookup (no-browser lookup), engine.browser.WarmBrowser (warm Chromium,
CDP blocking of images/fonts/media/trackers, session wiped after each store), engine.fill.fill_once (one-pass
contact + address fill), stores.shopify.prefill_url / parse_summary (Shopify Tier 1 route).
"""

import argparse
import asyncio
import contextlib
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from everything_checkout.engine.browser import WarmBrowser
from everything_checkout.engine.fill import fill_once, wait_not_busy
from everything_checkout.engine.models import Buyer
from everything_checkout.stores import lookup as lookup_mod
from everything_checkout.stores.shopify import NOT_YET, ON_CHECKOUT, parse_summary, prefill_url

HERE = Path(__file__).resolve().parent
STORES = HERE / "survey_stores.json"
OUT = HERE.parent / "docs" / "store-timings.json"
BUYER = Buyer(
    email="ec-survey@example.com", name="Jordan Avery", phone="3125550142",
    line1="233 S Wacker Dr", city="Chicago", state="IL", zip="60606",
)  # fmt: skip
STORE_CAP_S = 90  # whole browser session per store
SPACING_S = 20
MONEY = re.compile(r"[$£€]\s?([\d,]+(?:\.\d\d)?)\b")
DIGITAL = re.compile(r"gift ?card|e-?gift|download|digital|ebook|subscription|membership|class|course|ticket|"
                     r"donation|warranty|protection|insurance|sample|bundle|kit|box|club|custom|personaliz", re.I)  # fmt: skip

# Never clicked, whatever else matches: anything that pays, places, signs in or opens a wallet.
UNSAFE = re.compile(
    r"place|\bpay\b|pay now|buy|purchase|submit|complete|confirm|order now|subscribe|sign ?in|log ?in|"
    r"create (an )?account|register|apple|google|paypal|amazon|shop ?pay|venmo|klarna|afterpay|affirm|sezzle|"
    r"\blink\b|express|remove|delete|wishlist|coupon|discount|apply",
    re.I,
)
ADD_TO_CART = re.compile(r"^\s*(add to (cart|bag|basket)\b|add\s*$)", re.I)
TO_CHECKOUT = re.compile(r"^\s*(check ?out|proceed to check ?out|secure check ?out|go to check ?out|"
                         r"continue to check ?out|view cart|view bag|go to cart)\s*$", re.I)  # fmt: skip
CONTINUE = re.compile(r"^\s*(continue|next|continue to (shipping|delivery|payment|billing)( method)?|"
                      r"proceed to (shipping|payment)|save (and|&) continue|use this address|ship here|"
                      r"continue as (a )?guest|check ?out as (a )?guest|guest check ?out|ship to this address)\s*$",
                      re.I)  # fmt: skip
CHALLENGE = re.compile(r"just a moment|attention required|access denied|verify you are human|are you a robot|"
                       r"pardon our interruption|request unsuccessful|403 forbidden|429 too many|"
                       r"checking your browser|press (&|and) hold|unusual traffic", re.I)  # fmt: skip
CHECKOUT_PATH = re.compile(r"/checkouts?(/|$|\?)|/check-out|onepage|/checkout\.php|/payment", re.I)
PAYMENT_HOSTS = (
    "stripe.com", "stripe.network", "shopifyinc.com", "shopifycs.com", "braintreegateway.com",
    "braintree-api.com", "paypal.com", "squareup.com", "squarecdn.com", "adyen.com", "checkout.com",
    "authorize.net", "bigcommerce.com", "bigcommercecloud.com", "wix.com", "wixapps.net", "cybersource.com",
    "cardinalcommerce.com", "nmi.com", "chase.com", "worldpay.com", "globalpay", "afterpay.com", "klarna.com",
    "affirm.com", "bolt.com", "squarespace.com", "forter.com", "signifyd.com", "riskified.com",
)  # fmt: skip

FRAMES_JS = """() => [...document.querySelectorAll('iframe')].map(f => { const b = f.getBoundingClientRect();
  let host = ''; try { host = new URL(f.src, location.href).host } catch (e) {}
  return {host, name: (f.name || '').slice(0, 60), title: (f.title || '').slice(0, 60),
          w: Math.round(b.width), h: Math.round(b.height)}; })"""
# A visible card-number box in this frame (number count only: nothing is read or typed).
CARD_BOX_JS = """() => [...document.querySelectorAll('input')].filter(i => {
  const words = [i.autocomplete, i.name, i.id, i.placeholder, i.getAttribute('aria-label'), i.getAttribute('data-elements-stable-field-name')].join(' ');
  if (!/cc-number|card.?number|cardnumber|ccnum|cc_number|credit-card-number|^number\\b|encryptedCardNumber/i.test(words)) return false;
  const b = i.getBoundingClientRect(); const s = getComputedStyle(i);
  return b.width > 10 && b.height > 5 && s.visibility !== 'hidden' && s.display !== 'none'; }).length"""
TEXT_JS = "() => document.body ? document.body.innerText : ''"
# Buttons and links with their visible words; marks them so Python can click exactly one by index.
CLICKABLES_JS = """() => { let n = 0; const out = [];
  for (const el of document.querySelectorAll('button, input[type=submit], input[type=button], a, [role=button]')) {
    el.removeAttribute('data-ec-c');
    const b = el.getBoundingClientRect(); const s = getComputedStyle(el);
    if (b.width < 5 || b.height < 5 || s.visibility === 'hidden' || s.display === 'none' || el.disabled) continue;
    if (el.closest('footer, nav, header')) continue;
    const words = (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
    if (!words || words.length > 60) continue;
    el.setAttribute('data-ec-c', String(n)); out.push({n, words, tag: el.tagName}); n++; }
  return out; }"""
# First real option in each product-option <select> that has none chosen.
OPTIONS_JS = """() => { let chosen = 0;
  for (const sel of document.querySelectorAll('form select, [class*=product] select')) {
    if (sel.closest('footer, header, nav')) continue;
    if (sel.value && !/^(|0|-1|choose|select)/i.test(sel.value)) continue;
    const opt = [...sel.options].find(o => o.value && !o.disabled && !/choose|select|pick/i.test(o.text));
    if (!opt) continue;
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(sel, opt.value);
    sel.dispatchEvent(new Event('change', {bubbles: true})); chosen++; }
  for (const group of new Set([...document.querySelectorAll('form input[type=radio]')].map(r => r.name))) {
    const radios = [...document.querySelectorAll(`form input[type=radio][name="${CSS.escape(group)}"]`)];
    if (radios.some(r => r.checked) || /ship|payment|method/i.test(group)) continue;
    const r = radios.find(r => !r.disabled); if (r) { r.click(); chosen++; } }
  return chosen; }"""
# Pick a shipping method if none is chosen, and switch a payment-method radio to the card one if a wallet is
# selected (both are free choices on the checkout, nothing is charged by them).
RADIOS_JS = """() => { const notes = [];
  const label = r => ((r.labels && r.labels[0] ? r.labels[0].innerText : '') + ' ' + r.value + ' ' + r.id).toLowerCase();
  const groups = new Set([...document.querySelectorAll('input[type=radio]')].map(r => r.name));
  for (const g of groups) { const rs = [...document.querySelectorAll(`input[type=radio][name="${CSS.escape(g)}"]`)];
    if (/ship/i.test(g) && !rs.some(r => r.checked) && rs[0]) { rs[0].click(); notes.push('picked a shipping method'); }
    if (/payment/i.test(g)) { const card = rs.find(r => /card|stripe|credit|braintree_cc|square|authorize|woocommerce_payments$/.test(label(r)) && !/paypal|klarna|afterpay|affirm/.test(label(r)));
      if (card && !card.checked) { card.click(); notes.push('switched payment method to ' + label(card).trim().slice(0, 40)); } } }
  return notes; }"""
WOO_JS = """async ({slug, origin, buyer}) => {
  const base = origin + '/wp-json/wc/store/v1'; const out = {steps: []};
  const call = async (path, body) => { const t = performance.now();
    const r = await fetch(base + path, {method: body ? 'POST' : 'GET', credentials: 'include',
      headers: Object.assign({'Content-Type': 'application/json'}, out.nonce ? {'Nonce': out.nonce} : {}),
      body: body ? JSON.stringify(body) : undefined});
    out.nonce = r.headers.get('Nonce') || r.headers.get('X-WC-Store-API-Nonce') || out.nonce;
    let data = null; try { data = await r.json(); } catch (e) {}
    out.steps.push({path: path.split('?')[0], status: r.status, ms: Math.round(performance.now() - t)}); return {r, data}; };
  await call('/cart');
  const found = await call('/products?slug=' + encodeURIComponent(slug));
  const p = found.data && found.data[0]; if (!p) { out.error = 'product not found by slug'; return out; }
  out.product = {id: p.id, name: p.name, type: p.type, price: p.prices && p.prices.price, minor: p.prices && p.prices.currency_minor_unit};
  let body = {id: p.id, quantity: 1};
  if (p.type === 'variable' && p.variations && p.variations[0]) body = {id: p.variations[0].id, quantity: 1, variation: p.variations[0].attributes.map(a => ({attribute: a.name, value: a.value}))};
  const added = await call('/cart/add-item', body);
  if (added.r.status >= 300) { out.error = 'add-item ' + added.r.status + ' ' + JSON.stringify(added.data || '').slice(0, 160); return out; }
  const addr = {first_name: buyer.first, last_name: buyer.last, address_1: buyer.line1, city: buyer.city, state: buyer.state, postcode: buyer.zip, country: 'US', phone: buyer.phone};
  const upd = await call('/cart/update-customer', {billing_address: Object.assign({email: buyer.email}, addr), shipping_address: addr});
  const t = upd.data && upd.data.totals; if (t) out.totals = {minor: t.currency_minor_unit, items: t.total_items, shipping: t.total_shipping, tax: t.total_tax, total: t.total_price};
  out.needs_shipping = upd.data && upd.data.needs_shipping;
  out.rates = upd.data && upd.data.shipping_rates ? upd.data.shipping_rates.flatMap(p => p.shipping_rates || []).length : null;
  return out; }"""


def wait_for_cpu(limit: float = 6.0) -> None:
    while float(Path("/proc/loadavg").read_text().split()[0]) > limit:
        print("load above 6, waiting 30 s", flush=True)
        time.sleep(30)


def cents(text: str) -> int:
    return int(round(float(text.replace(",", "")) * 100))


LABELS = [
    ("subtotal", re.compile(r"^(subtotal|sub-total|items? subtotal|merchandise|item\(s\) total)\b", re.I)),
    ("shipping", re.compile(r"^(shipping|shipment|delivery|estimated shipping|shipping (&|and) handling|shipping \(|standard shipping)", re.I)),
    ("tax", re.compile(r"^(tax|taxes|estimated tax(es)?|sales tax|vat)\b", re.I)),
    ("total", re.compile(r"^(order total|grand total|estimated total|total due|total)\b(?!\s*savings)", re.I)),
]  # fmt: skip


def parse_totals(text: str) -> dict:
    """The order summary from the page's words: a label line, its money on the same or the next line.
    Later matches win (the summary sits below any cart or mini-cart echo)."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    found: dict = {}
    for i, line in enumerate(lines):
        for key, label in LABELS:
            if not label.search(line) or len(line) > 70:
                continue
            here = line
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if not MONEY.search(here) and not any(other.search(nxt) for _, other in LABELS):
                here = here + " " + nxt
            if key == "shipping" and re.search(r"\bfree\b", here, re.I) and not MONEY.search(here):
                found[key] = 0
            elif money := MONEY.findall(here):
                found[key] = cents(money[-1])
            elif key == "shipping" and re.search(r"calculat|enter|next step|tbd", here, re.I):
                found.pop(key, None)
            break
    return found


class Session:
    """One store, one browser page. Timestamps are ms since the browser was asked for the product link."""

    def __init__(self, page, origin: str):
        self.page = page
        self.origin = origin
        self.t0 = time.perf_counter()
        self.marks: dict[str, int] = {}
        self.notes: list[str] = []
        self.blocks: list[str] = []
        self.payment_hosts: set[str] = set()
        self.prices: dict = {}
        self.on_checkout = False
        page.on("response", self._response)

    def ms(self) -> int:
        return int((time.perf_counter() - self.t0) * 1000)

    def mark(self, name: str) -> None:
        self.marks.setdefault(name, self.ms())

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    def _response(self, response) -> None:
        with contextlib.suppress(Exception):
            if response.status in (403, 429) and response.request.resource_type in (
                "document",
                "xhr",
                "fetch",
            ):
                host = urlsplit(response.url).hostname or ""
                site = ".".join((urlsplit(self.origin).hostname or "").split(".")[-2:])
                if not host.endswith(site) and not re.search(
                    r"cloudflare|captcha|perimeterx|datadome|akamai", host
                ):
                    return
                entry = f"{response.status} {response.request.resource_type} {host}{urlsplit(response.url).path[:40]}"
                if entry not in self.blocks and len(self.blocks) < 8:
                    self.blocks.append(entry)

    async def challenge(self) -> str:
        with contextlib.suppress(Exception):
            title = await self.page.title()
            text = await self.page.evaluate(
                "() => document.body ? document.body.innerText.slice(0, 1500) : ''"
            )
            if CHALLENGE.search(title) or (len(text) < 1500 and CHALLENGE.search(text)):
                return f"challenge page: {title[:60] or text[:60]}".strip()
            frames = await self.page.evaluate(FRAMES_JS)
            for frame in frames:
                if (
                    re.search(
                        r"challenges\.cloudflare|hcaptcha|recaptcha|captcha-delivery|arkoselabs|px-captcha",
                        frame["host"],
                    )
                    and frame["w"] > 60
                    and frame["h"] > 60
                ):
                    return f"visible CAPTCHA ({frame['host']})"
        return ""

    async def debug(self) -> dict:
        """What the page looked like when the run stopped: summary words and frames (no card data exists here)."""
        out: dict = {}
        with contextlib.suppress(Exception):
            text = await self.page.evaluate(TEXT_JS)
            at = max(text.rfind("Total"), 0)
            out["text_near_total"] = text[max(at - 700, 0) : at + 300]
            out["parsed"] = parse_totals(text)
        with contextlib.suppress(Exception):
            out["frames"] = [f for f in await self.page.evaluate(FRAMES_JS) if f["w"] > 0][:12]
            out["frame_urls"] = [f.url[:90] for f in self.page.frames if "hcaptcha" not in f.url][:16]
        return out

    async def card_ready(self) -> bool:
        """A visible card-number box in the page or one of its frames. Notes the payment frame hosts seen."""
        page = self.page
        with contextlib.suppress(Exception):
            for frame in await page.evaluate(FRAMES_JS):
                if any(h in frame["host"] for h in PAYMENT_HOSTS) and frame["w"] > 20 and frame["h"] > 10:
                    self.payment_hosts.add(frame["host"])
                    if (
                        frame["w"] > 100
                        and frame["h"] > 40
                        and re.search(r"secure|card|payment", frame["title"] + frame["name"], re.I)
                    ):
                        self.mark("card_frame_visible")
        for frame in page.frames:
            host = urlsplit(frame.url).hostname or ""
            if (
                frame is not page.main_frame
                and not any(h in host for h in PAYMENT_HOSTS)
                and host != urlsplit(self.origin).hostname
            ):
                continue
            with contextlib.suppress(Exception):
                if await asyncio.wait_for(frame.evaluate(CARD_BOX_JS), 1.5):
                    if frame is not page.main_frame:
                        self.payment_hosts.add(host + " (card box)")
                    else:
                        self.payment_hosts.add("card box in the store's own page")
                    return True
        return False

    async def read_prices(self, shopify: bool = False) -> dict:
        text = ""
        with contextlib.suppress(Exception):
            text = await self.page.evaluate(TEXT_JS)
        if shopify:
            if NOT_YET.search(text):
                return {}
            got = parse_summary(text)
            prices = {
                "subtotal": got.subtotal_cents,
                "shipping": got.shipping_cents,
                "tax": got.tax_cents,
                "total": got.total_cents,
            }
            return {k: v for k, v in prices.items() if v is not None}
        return parse_totals(text)

    async def observe(self, shopify: bool = False) -> bool:
        """One look: full price and card fields. True when both are reached."""
        if self.on_checkout and "full_price" not in self.marks:
            prices = await self.read_prices(shopify)
            if prices.get("total") is not None and prices.get("shipping") is not None:
                if prices == self.prices:
                    self.mark("full_price")
                self.prices = prices
            elif prices:
                self.prices = prices
        if self.on_checkout and "card_ready" not in self.marks and await self.card_ready():
            self.mark("card_ready")
        return "full_price" in self.marks and "card_ready" in self.marks

    async def click(self, pattern: re.Pattern, what: str) -> str:
        """Clicks the first visible button or link whose words match `pattern` and not UNSAFE."""
        site = ".".join((urlsplit(self.origin).hostname or "").split(".")[-2:])
        frames = [self.page.main_frame] + [f for f in self.page.frames if f is not self.page.main_frame
                                           and (urlsplit(f.url).hostname or "").endswith(("wixapps.net", site))]  # fmt: skip
        for frame in frames:
            with contextlib.suppress(Exception):
                for item in await frame.evaluate(CLICKABLES_JS):
                    if pattern.search(item["words"]) and not UNSAFE.search(item["words"]):
                        await frame.locator(f'[data-ec-c="{item["n"]}"]').first.click(
                            timeout=4000, no_wait_after=True
                        )
                        self.note(f"clicked {what}: {item['words'][:40]!r} at {self.ms() / 1000:.1f} s")
                        return item["words"]
        return ""

    async def fill(self) -> None:
        for frame in [self.page.main_frame] + [f for f in self.page.frames if f is not self.page.main_frame
                                               and (urlsplit(f.url).hostname or "") == urlsplit(self.page.url).hostname]:  # fmt: skip
            with contextlib.suppress(Exception):
                report = await fill_once(frame, BUYER.values())
                if report["filled"]:
                    self.note(f"filled {','.join(sorted(set(report['filled'])))} at {self.ms() / 1000:.1f} s")
                if report["lost"]:
                    self.note(f"lost after fill: {','.join(report['lost'])}")
        with contextlib.suppress(Exception):
            for text in await self.page.evaluate(RADIOS_JS):
                self.note(text)

    async def watch(self, seconds: float, shopify: bool = False) -> bool:
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            if await self.observe(shopify):
                return True
            await asyncio.sleep(0.15)
        return False


# ---- product picking (not timed: it stands in for "the buyer found a product") ----


def pick_shopify(client: httpx.Client, origin: str) -> dict:
    data = client.get(f"{origin}/products.json", params={"limit": 250})
    if data.status_code != 200:
        return {"error": f"products.json {data.status_code}"}
    best = None
    for product in data.json().get("products") or []:
        if DIGITAL.search(product.get("title", "") + " " + product.get("product_type", "")):
            continue
        for variant in product.get("variants") or []:
            price = cents(variant["price"])
            if variant.get("available") and variant.get("requires_shipping", True) and 500 <= price <= 4000:
                if best is None or price < best[0]:
                    best = (price, product, variant)
                break
    if not best:
        return {"error": "no cheap physical product in products.json"}
    price, product, variant = best
    return {"url": f"{origin}/products/{product['handle']}?variant={variant['id']}", "variant_id": str(variant["id"]),
            "name": product["title"], "price_cents": price}  # fmt: skip


def pick_woo(client: httpx.Client, origin: str) -> dict:
    answer = client.get(f"{origin}/wp-json/wc/store/v1/products",
                        params={"per_page": 100, "orderby": "price", "order": "asc"})  # fmt: skip
    if answer.status_code != 200:
        return {"error": f"store api {answer.status_code}"}
    for product in answer.json():
        prices = product.get("prices") or {}
        unit = int(prices.get("currency_minor_unit", 2))
        price = int(prices.get("price") or 0) * 100 // (10**unit)
        if (product.get("is_purchasable") and product.get("is_in_stock") and 500 <= price <= 6000
                and not DIGITAL.search(product.get("name", ""))):  # fmt: skip
            return {
                "url": product["permalink"],
                "slug": product["slug"],
                "name": product["name"],
                "price_cents": price,
            }
    return {"error": "no cheap simple product in the store api"}


def pick_squarespace(client: httpx.Client, origin: str) -> dict:
    answer = client.get(f"{origin}/shop", params={"format": "json"})
    if answer.status_code != 200:
        return pick_sitemap(client, f"{origin}/sitemap.xml", r"/p/[^/]+$")
    best = None
    for item in answer.json().get("items") or []:
        for variant in (item.get("structuredContent") or {}).get("variants") or item.get("variants") or []:
            money = (variant.get("priceMoney") or {}).get("value")
            price = cents(money) if money else int(variant.get("price") or 0)
            stock = (
                variant.get("unlimited")
                or (variant.get("stock") or {}).get("unlimited")
                or (variant.get("qtyInStock") or (variant.get("stock") or {}).get("quantity") or 0) > 0
            )
            cheap = stock and 500 <= price <= 4000 and not DIGITAL.search(item.get("title", ""))
            if cheap and (best is None or price < best[0]):
                best = (price, item)
    if not best:
        return {"error": "no cheap product in shop?format=json"}
    return {"url": origin + best[1]["fullUrl"], "name": best[1].get("title", ""), "price_cents": best[0]}


def pick_sitemap(client: httpx.Client, url: str, pattern: str) -> dict:
    answer = client.get(url)
    if answer.status_code != 200:
        return {"error": f"{urlsplit(url).path} {answer.status_code}"}
    urls = [u for u in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", answer.text) if re.search(pattern, u)]
    urls = [u for u in urls if not DIGITAL.search(u)]
    return {"url": urls[0]} if urls else {"error": "no product in the sitemap"}


def pick_bigcommerce(client: httpx.Client, origin: str) -> dict:
    return pick_sitemap(client, f"{origin}/xmlsitemap.php?type=products&page=1", r"/[^/]+/?$")


def pick_wix(client: httpx.Client, origin: str) -> dict:
    answer = client.get(f"{origin}/store-products-sitemap.xml")
    if answer.status_code != 200:
        return {"error": f"store-products-sitemap.xml {answer.status_code}"}
    urls = [u for u in re.findall(r"<loc>([^<]+)</loc>", answer.text) if "/product-page/" in u]
    urls = [u for u in urls if not DIGITAL.search(u)]
    return {"url": urls[0]} if urls else {"error": "no product in the sitemap"}


PICKERS = {
    "bigcommerce": pick_bigcommerce,
    "shopify": pick_shopify,
    "woocommerce": pick_woo,
    "squarespace": pick_squarespace,
    "wix": pick_wix,
}


# ---- the timed runs ----


async def run_shopify(s: Session, url: str, variant_id: str) -> str:
    origin = s.origin
    await s.page.goto(prefill_url(origin, variant_id, 1, BUYER), wait_until="commit")
    with contextlib.suppress(Exception):
        await s.page.wait_for_url(ON_CHECKOUT, timeout=15000)
    s.mark("checkout_open")
    if not ON_CHECKOUT.search(urlsplit(s.page.url).path):
        if why := await s.challenge():
            return why
        return f"the cart link didn't open a checkout (landed on {urlsplit(s.page.url).path[:60]})"
    s.on_checkout = True
    with contextlib.suppress(Exception):
        await s.page.wait_for_selector("input[name=email], input[name=address1], input#email", timeout=15000)
    s.mark("form_ready")
    report = await fill_once(s.page.main_frame, BUYER.values())
    if report["filled"]:
        s.note(f"prefill missed {','.join(sorted(set(report['filled'])))}")
    await s.watch(STORE_CAP_S - s.ms() / 1000, shopify=True)
    return ""


async def run_woo(s: Session, url: str, slug: str) -> str:
    response = await s.page.goto(url, wait_until="domcontentloaded")
    s.mark("product_page")
    if response is not None and response.status >= 400:
        return f"product page answered {response.status}"
    if why := await s.challenge():
        return why
    slug = slug or urlsplit(url).path.rstrip("/").split("/")[-1]
    result = await s.page.evaluate(WOO_JS, {"slug": slug, "origin": s.origin,
                                             "buyer": {**BUYER.values(), "first": BUYER.first_name, "last": BUYER.last_name}})  # fmt: skip
    s.mark("store_api_cart")
    steps = ", ".join(f"{x['path']} {x['status']} {x['ms']}ms" for x in result.get("steps", []))
    s.note(f"store api: {steps}")
    if result.get("error"):
        return "store api: " + result["error"]
    if totals := result.get("totals"):
        unit = int(totals.get("minor") or 2)
        conv = {k: int(totals[k] or 0) * 100 // (10**unit) for k in ("items", "shipping", "tax", "total")}
        s.note(f"store api totals: {conv} rates={result.get('rates')}")
        if result.get("rates"):
            s.mark("store_api_full_price")
    response = await s.page.goto(s.origin + "/checkout/", wait_until="domcontentloaded")
    s.mark("checkout_open")
    if response is not None and response.status >= 400:
        return f"/checkout/ answered {response.status}"
    if not CHECKOUT_PATH.search(urlsplit(s.page.url).path):
        return f"/checkout/ went to {urlsplit(s.page.url).path[:60]}"
    s.on_checkout = True
    blocks = await s.page.evaluate(
        "() => !!document.querySelector('.wp-block-woocommerce-checkout, .wc-block-checkout')"
    )
    s.note("checkout: Woo blocks checkout" if blocks else "checkout: classic form.checkout")
    await s.click(re.compile(r"^\s*(continue|check ?out) as (a )?guest|^\s*guest check ?out", re.I), "guest")
    with contextlib.suppress(Exception):
        await s.page.wait_for_selector("#billing_email, #email, input[type=email]", timeout=10000)
    await s.fill()
    await wait_not_busy(s.page)
    await s.watch(STORE_CAP_S - s.ms() / 1000)
    return ""


async def click_soon(s: Session, pattern: re.Pattern, what: str, seconds: float) -> str:
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        if words := await s.click(pattern, what):
            return words
        await asyncio.sleep(0.4)
    return ""


async def run_generic(s: Session, url: str, platform: str) -> str:
    response = await s.page.goto(url, wait_until="domcontentloaded")
    s.mark("product_page")
    if response is not None and response.status >= 400:
        return f"product page answered {response.status}" + (f" ({w})" if (w := await s.challenge()) else "")
    if why := await s.challenge():
        return why
    if platform in ("wix", "squarespace"):
        # Their Add to cart is inert until the page's app has loaded (an early click silently adds nothing).
        with contextlib.suppress(Exception):
            await s.page.wait_for_load_state("load", timeout=10000)
        s.mark("page_loaded")
    added, end = "", time.perf_counter() + 12
    while not added and time.perf_counter() < end:
        with contextlib.suppress(Exception):
            if chosen := await s.page.evaluate(OPTIONS_JS):
                s.note(f"chose {chosen} product option(s)")
        added = await s.click(ADD_TO_CART, "add to cart")
        if not added:
            await asyncio.sleep(0.4)
    if not added:
        return "no Add to cart button found"
    s.mark("added")
    await asyncio.sleep(
        3.0 if platform in ("wix", "squarespace") else 2.0
    )  # the store's own add-to-cart call; Tier 2 would wait on its response
    if platform in ("bigcommerce", "magento"):
        await s.page.goto(
            s.origin + "/checkout" + ("/" if platform == "magento" else ""), wait_until="domcontentloaded"
        )
    elif platform == "wix" and await click_soon(s, TO_CHECKOUT, "to checkout (side cart)", 8):
        with contextlib.suppress(Exception):
            await s.page.wait_for_url(CHECKOUT_PATH, timeout=10000)
        if not CHECKOUT_PATH.search(urlsplit(s.page.url).path):
            await click_soon(s, TO_CHECKOUT, "to checkout", 8)
            with contextlib.suppress(Exception):
                await s.page.wait_for_url(CHECKOUT_PATH, timeout=10000)
    elif platform in ("wix", "squarespace"):
        # Their mini-carts are drawers that may not open headless; the cart page has the checkout button.
        await s.page.goto(
            s.origin + ("/cart-page" if platform == "wix" else "/cart"), wait_until="domcontentloaded"
        )
        s.mark("cart_page")
        for _ in range(20):
            if await s.click(TO_CHECKOUT, "to checkout"):
                break
            await asyncio.sleep(0.5)
        with contextlib.suppress(Exception):
            await s.page.wait_for_url(CHECKOUT_PATH, timeout=10000)
    else:
        for _ in range(3):
            if CHECKOUT_PATH.search(urlsplit(s.page.url).path):
                break
            if not await s.click(TO_CHECKOUT, "to checkout"):
                if platform == "squarespace":
                    await s.page.goto(s.origin + "/cart", wait_until="domcontentloaded")
                    continue
                break
            await asyncio.sleep(2.5)
    s.mark("checkout_open")
    s.on_checkout = True
    if why := await s.challenge():
        return why
    end = time.perf_counter() + STORE_CAP_S - s.ms() / 1000
    while time.perf_counter() < end:
        await s.fill()
        await wait_not_busy(s.page, 3000)
        if await s.watch(3.0):
            break
        if "full_price" in s.marks and "card_ready" not in s.marks:
            await s.click(
                re.compile(r"^\s*(credit|debit|card|credit card|credit or debit card)\b", re.I), "card method"
            )
        if not await s.click(CONTINUE, "continue"):
            await s.click(TO_CHECKOUT, "to checkout")
        await asyncio.sleep(1.0)
    if why := await s.challenge():
        return why
    return ""


async def survey_store(browser: WarmBrowser, store: dict) -> dict:
    origin = store["origin"].rstrip("/")
    result: dict = {"name": store["name"], "platform": store["platform"], "origin": origin,
                    "when": time.strftime("%Y-%m-%d %H:%M:%S")}  # fmt: skip
    client = httpx.Client(headers=lookup_mod.HEADERS, follow_redirects=True, timeout=10)
    pick: dict = {"url": store["url"]} if store.get("url") else {}
    try:
        if not pick and store["platform"] in PICKERS:
            try:
                pick = PICKERS[store["platform"]](client, origin)
            except Exception as exc:  # noqa: BLE001 - one store failing must not stop the survey
                pick = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        result["pick"] = pick
        if not pick.get("url"):
            result["stopped"] = "couldn't pick a product: " + pick.get("error", "")
            return result
        url = pick["url"]
        recipe = {"platform": store["platform"]} if store["platform"] in ("shopify", "woocommerce") else {}
        if store["platform"] == "shopify":
            recipe["lookup"] = "products.json"
        started = time.perf_counter()
        try:
            product = lookup_mod.lookup(url, recipe, client)
            result["lookup"] = {"ok": True, "route": product.lookup, "ms": int((time.perf_counter() - started) * 1000),
                                "name": product.name, "price_cents": product.price_cents}  # fmt: skip
        except Exception as exc:  # noqa: BLE001
            result["lookup"] = {"ok": False, "ms": int((time.perf_counter() - started) * 1000),
                                "error": f"{type(exc).__name__}: {str(exc)[:120]}"}  # fmt: skip
    finally:
        client.close()

    page = await browser.new_page(block=True)
    s = Session(page, origin)
    try:
        if store["platform"] == "shopify" and pick.get("variant_id"):
            result["route"] = "Shopify cart permalink with checkout prefill"
            stopped = await asyncio.wait_for(run_shopify(s, url, pick["variant_id"]), STORE_CAP_S + 10)
        elif store["platform"] == "woocommerce":
            result["route"] = "product page, in-page Store API cart + customer, then /checkout/"
            stopped = await asyncio.wait_for(run_woo(s, url, pick.get("slug", "")), STORE_CAP_S + 10)
        else:
            result["route"] = "Tier 2 walk: product page, Add to cart, checkout, fill, Continue"
            stopped = await asyncio.wait_for(run_generic(s, url, store["platform"]), STORE_CAP_S + 10)
    except TimeoutError:
        stopped = f"cap of {STORE_CAP_S} s reached"
    except Exception as exc:  # noqa: BLE001
        stopped = f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}"
    with contextlib.suppress(Exception):
        result["final_path"] = urlsplit(page.url).path[:80]
    if not stopped and "card_ready" not in s.marks:
        stopped = "card fields not seen" + (" and no full price" if "full_price" not in s.marks else "")
        if why := await s.challenge():
            stopped += f" ({why})"
    elif not stopped and "full_price" not in s.marks:
        stopped = "no full price read"
    if stopped:
        result["debug"] = await s.debug()
    result.update(marks_ms=s.marks, prices_cents=s.prices, payment_hosts=sorted(s.payment_hosts),
                  blocks=s.blocks, notes=s.notes, stopped=stopped)  # fmt: skip
    with contextlib.suppress(Exception):
        await page.close()
    await browser.forget_session()
    return result


def load(out: Path) -> list[dict]:
    with contextlib.suppress(Exception):
        return json.loads(out.read_text())
    return []


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="")
    parser.add_argument("--out", default=str(OUT))
    parser.add_argument("--redo", action="store_true")
    parser.add_argument("--profile", default=str(Path.home() / "ec" / "survey-browser"))
    args = parser.parse_args()
    out = Path(args.out)
    stores = json.loads(STORES.read_text())["stores"]
    if args.only:
        wanted = set(args.only.split(","))
        stores = [s for s in stores if s["name"] in wanted]
    results = load(out)
    done = {r["name"] for r in results}
    browser = WarmBrowser(Path(args.profile), headless=True)
    started = time.perf_counter()
    await browser.start()
    print(
        f"browser warm in {time.perf_counter() - started:.1f} s (pid of this script {os.getpid()})",
        flush=True,
    )
    try:
        first = True
        for store in stores:
            if store["name"] in done and not args.redo:
                continue
            if not first:
                await asyncio.sleep(SPACING_S)
            first = False
            wait_for_cpu()
            print(f"--> {store['name']} ({store['platform']})", flush=True)
            result = await survey_store(browser, store)
            print(json.dumps(result, indent=1), flush=True)
            results = [r for r in load(out) if r["name"] != store["name"]] + [result]
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(results, indent=1) + "\n")
    finally:
        await browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
