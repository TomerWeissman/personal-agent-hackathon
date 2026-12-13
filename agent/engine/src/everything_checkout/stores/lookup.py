"""Product lookup on link paste, with no browser: the store's own product API, else the page's JSON-LD.

Shopify: /products/<handle>.js (often 429 when hit hard), then /products.json?limit=250 (found fast and
reliable on store.nonesuch.com, 2026-12-10), then the page's JSON-LD. The route that worked is kept in the
recipe and tried first next time, so one paste costs the store one request.
WooCommerce: /wp-json/wc/store/v1/products?slug=<slug>, else JSON-LD. Some Woo hosts answer 403 to any
non-browser client (mamaslearningcorner.com, nginx, 2026-12-10): then the engine looks the product up in
the warm browser instead (stores/woocommerce.py).
Politeness: one request per route, a 403/429 stops at once and backs the store off in the recipe.
"""

import contextlib
import json
import re
import time
from html import unescape
from urllib.parse import urlsplit

import httpx

from everything_checkout.engine.identity import leads_elsewhere
from everything_checkout.engine.models import Product, Variant

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
SHOPIFY_PATH = re.compile(r"/products/([^/?#]+)")
WOO_PATH = re.compile(r"/(?:product|shop|products?-?\w*)/([^/?#]+)/?$")
JSON_LD = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I)


class Blocked(Exception):
    """The store answered 403 or 429: stop asking it for a while."""

    def __init__(self, status: int, where: str, plain: bool = False):
        super().__init__(f"the store answered {status} to {where}")
        self.status = status
        self.plain = plain  # a plain request (no browser): a 403 there gets one try in the real browser


class NotFound(Exception):
    pass


def cents(value) -> int:
    """'13.00' -> 1300; 1300 (Shopify .js, already cents) stays when `is_cents`."""
    text = str(value).replace(",", "").strip()
    return int(round(float(text) * 100))


def store_name(url: str) -> str:
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    return host


def _get(client: httpx.Client, url: str, **params):
    answer = client.get(url, params=params or None)
    if answer.status_code in (403, 429):
        raise Blocked(answer.status_code, urlsplit(url).path, plain=True)
    return answer


def _shopify_variants(raw: list[dict], option_names: list[str], price_in_cents: bool) -> list[Variant]:
    variants = []
    for item in raw:
        values = [item.get(f"option{i}") for i in (1, 2, 3)]
        options = {name: value for name, value in zip(option_names, values, strict=False) if value}
        price = int(item["price"]) if price_in_cents else cents(item["price"])
        variants.append(
            Variant(
                str(item["id"]), item.get("title") or "", price, bool(item.get("available", True)), options
            )
        )
    return variants


def _shopify_product(url: str, data: dict, price_in_cents: bool, route: str) -> Product:
    names = [o["name"] if isinstance(o, dict) else str(o) for o in data.get("options") or []]
    variants = _shopify_variants(data.get("variants") or [], names, price_in_cents)
    choices: dict[str, list[str]] = {}
    for name in names:
        values = list(dict.fromkeys(v.options[name] for v in variants if name in v.options))  # store's order
        if len(values) > 1:
            choices[name] = values
    asked = re.search(r"[?&]variant=(\d+)", url)
    chosen = next((v for v in variants if asked and v.id == asked.group(1)), None)
    chosen = chosen or next((v for v in variants if v.available), variants[0] if variants else None)
    return Product(
        url=url, platform="shopify", name=data.get("title", ""), store=store_name(url),
        price_cents=chosen.price_cents if chosen else 0, product_id=str(data.get("id", "")),
        handle=data.get("handle", ""), options=choices, variants=variants, lookup=route,
        image=_shopify_image(data),
    )  # fmt: skip


def _shopify_image(data: dict) -> str:
    """products.js: featured_image or images[0] ("//cdn.shopify.com/..."); products.json: images[0].src."""
    raw = data.get("featured_image") or next(iter(data.get("images") or []), "")
    if isinstance(raw, dict):
        raw = raw.get("src", "")
    raw = str(raw or "")
    url = "https:" + raw if raw.startswith("//") else raw
    return url if url.startswith("https://") and len(url) < 600 and '"' not in url else ""


class LeadsElsewhere(NotFound):
    """The link redirected to another product, a collection or the home page: nothing is carted."""


class ReadInBrowser(NotFound):
    """A Shopify store whose catalog answered but doesn't list the item (or a Shopify page with no variant
    ids): the engine reads the product in the browser instead of asking the store again here."""


def lookup_shopify(client: httpx.Client, url: str, first: str = "", allow_json_ld: bool = True) -> Product:
    """ONE request (manager, 2026-12-11): /products/<handle>.js when the link has a handle (the exact item, its
    variant ids and prices in cents; a big catalog's /products.json pages the item out: www.loveletters.com),
    /products.json only when there is no handle. A 404 means it isn't a Shopify catalog (greenmountaingrills.com
    is WooCommerce with /products/ links): the page is read once instead. A 200 without the item: ReadInBrowser.
    A 429/403 raises Blocked: the engine backs off, then that store's lookups go browser-first."""
    parts = urlsplit(url)
    found = SHOPIFY_PATH.search(parts.path)
    origin = f"{parts.scheme}://{parts.netloc}"
    if found:
        answer = _get(client, f"{origin}/products/{found.group(1)}.js")
        if answer.status_code == 200 and (why := leads_elsewhere(url, str(answer.url))):
            raise LeadsElsewhere(why)  # redirected to another product's data: never carted
        if answer.status_code == 200:
            with contextlib.suppress(ValueError, KeyError, TypeError):
                return _shopify_product(url, answer.json(), True, "products.js")
            raise ReadInBrowser("the store's product answer wasn't readable")
    else:
        answer = _get(client, f"{origin}/products.json", limit=250)
        if answer.status_code == 200:
            raise ReadInBrowser("no product handle in the link")
    if answer.status_code != 404 or not allow_json_ld:
        raise ReadInBrowser(f"the store's product answer was {answer.status_code}")
    return lookup_json_ld(client, url)


def lookup_woo(client: httpx.Client, url: str, page_fallback: bool = True) -> Product:
    parts = urlsplit(url)
    # /product/<slug>/, but also /store/<shop>/<slug> and other permalinks: the last path part is the slug
    # (offermanwoodshop.com, 2026-12-11, crashed here before).
    found = WOO_PATH.search(parts.path)
    slug = found.group(1) if found else next((p for p in reversed(parts.path.split("/")) if p), "")
    if not slug:
        return lookup_json_ld(client, url, "woocommerce")
    answer = _get(client, f"{parts.scheme}://{parts.netloc}/wp-json/wc/store/v1/products", slug=slug)
    with contextlib.suppress(ValueError):
        if answer.status_code == 200 and answer.json():
            return woo_product(url, answer.json()[0], "store-api")
    if not page_fallback:
        raise NotFound("not in the store's Store API")
    # No Store API answer: let the page say what it is. A /shop/<slug> link is Squarespace's too
    # (elementarycoffee.co was taken for WooCommerce, 2026-12-11).
    return lookup_json_ld(client, url)


def woo_product(url: str, data: dict, route: str) -> Product:
    prices = data.get("prices") or {}
    unit = int(prices.get("currency_minor_unit", 2))
    price = int(prices.get("price") or 0) * (100 // (10**unit) if unit <= 2 else 1)
    options = {a["name"]: [t["name"] for t in a.get("terms") or []] for a in data.get("attributes") or []
               if a.get("has_variations")}  # fmt: skip
    return Product(
        url=url, platform="woocommerce", name=unescape(data.get("name", "")), store=store_name(url),
        price_cents=price, currency=prices.get("currency_code", "USD"), product_id=str(data.get("id", "")),
        handle=data.get("slug", ""), options=options, lookup=route,
    )  # fmt: skip


def parse_json_ld(html: str) -> dict | None:
    """The first schema.org Product in the page's JSON-LD (also inside @graph)."""
    for block in JSON_LD.findall(html):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            item = stack.pop(0)
            if not isinstance(item, dict):
                continue
            stack.extend(item.get("@graph") or [])
            kind = item.get("@type")
            if kind == "Product" or (isinstance(kind, list) and "Product" in kind):
                return item
    return None


VARIANT_IN_URL = re.compile(r"[?&]variant=(\d+)")


def product_from_json_ld(url: str, item: dict, platform: str) -> Product:
    all_offers = item.get("offers") or {}
    if isinstance(all_offers, dict) and isinstance(all_offers.get("offers"), list):  # AggregateOffer
        all_offers = all_offers["offers"]
    offers_list = all_offers if isinstance(all_offers, list) else [all_offers]
    offers = offers_list[0] if offers_list else {}
    price = offers.get("price") or offers.get("lowPrice") or 0
    product = Product(
        url=url, platform=platform, name=unescape(str(item.get("name", ""))), store=store_name(url),
        price_cents=cents(price), currency=offers.get("priceCurrency", "USD"), product_id=str(item.get("sku", "")),
        lookup="json-ld",
    )  # fmt: skip
    if platform == "shopify":
        # Shopify's own JSON-LD names each variant in its offer URL (?variant=<id>): enough for the cart link
        # when /products/<handle>.js isn't served (headless storefronts such as drsquatch.com).
        for offer in offers_list:
            if not isinstance(offer, dict) or not (found := VARIANT_IN_URL.search(str(offer.get("url", "")))):
                continue
            available = "OutOfStock" not in str(offer.get("availability", ""))
            product.variants.append(
                Variant(
                    found.group(1), str(offer.get("name", "")), cents(offer.get("price") or price), available
                )
            )
    return product


META_PRICE = re.compile(
    r'<meta[^>]+(?:itemprop=["\']price["\']|property=["\'](?:product|og):price:amount["\'])[^>]*content=["\']([\d.,]+)',
    re.I,
)
META_CURRENCY = re.compile(
    r'<meta[^>]+(?:itemprop=["\']priceCurrency["\']|property=["\'](?:product|og):price:currency["\'])[^>]*content=["\']([A-Z]{3})',
    re.I,
)
BC_PRICE = re.compile(
    r'"price"\s*:\s*\{[^{}]*?"(?:with|without)_tax"\s*:\s*\{[^{}]*?"value"\s*:\s*([\d.]+)', re.S
)
BC_PRODUCT_ID = re.compile(r'(?:name=["\']product_id["\'][^>]*value=["\'](\d+)|"product_id"\s*:\s*"?(\d+))')
OG_TITLE = re.compile(r'<meta[^>]+property=["\']og:title["\'][^>]*content=["\']([^"\']+)', re.I)
TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def product_from_meta(url: str, html: str, platform: str) -> Product | None:
    """No JSON-LD: the page's price meta tags, or BigCommerce's BCData (Stencil stores, 2026-12-11)."""
    found = META_PRICE.search(html) or (BC_PRICE.search(html) if platform == "bigcommerce" else None)
    if not found:
        return None
    title = OG_TITLE.search(html) or TITLE.search(html)
    currency = META_CURRENCY.search(html)
    product_id = BC_PRODUCT_ID.search(html)
    return Product(
        url=url, platform=platform, name=unescape(" ".join((title.group(1) if title else "").split()))[:200],
        store=store_name(url), price_cents=cents(found.group(1)), currency=currency.group(1) if currency else "USD",
        product_id=next((g for g in product_id.groups() if g), "") if product_id else "", lookup="meta",
    )  # fmt: skip


def detect_platform(html: str) -> str:
    if "cdn.shopify.com" in html or "Shopify.shop" in html:
        return "shopify"
    if "BCData" in html or "cdn11.bigcommerce.com" in html or "stencil-utils" in html:
        return "bigcommerce"
    # Before the Woo markers: a Squarespace page matched them (elementarycoffee.co, 2026-12-11).
    if any(
        m in html for m in ("static1.squarespace.com", "assets.squarespace.com", "Static.SQUARESPACE_CONTEXT")
    ):
        return "squarespace"
    if "static.wixstatic.com" in html or "wix-thunderbolt" in html:
        return "wix"
    # Ecwid (Lightspeed E-Series) and its Instant Site: the storefront script, wherever the store is (Builder B).
    if "app.ecwid.com" in html or "ecwid-instantsite" in html or "window.ec.config" in html:
        return "ecwid"
    if "Magento_" in html or "mage/cookies" in html or "x-magento-init" in html or "/static/version" in html:
        return "magento"
    if "woocommerce" in html or "wc-block" in html or "/wp-json/" in html:
        return "woocommerce"
    return "generic"


def lookup_json_ld(client: httpx.Client, url: str, platform: str = "") -> Product:
    answer = _get(client, url)
    if answer.status_code != 200:
        raise NotFound(f"the product page answered {answer.status_code}")
    if why := leads_elsewhere(url, str(answer.url)):
        raise ReadInBrowser(why)  # the browser may still be shown the product; it says the same if not
    html = answer.text
    explicit = bool(platform)
    platform = platform or detect_platform(html)
    if platform == "woocommerce" and not explicit:
        with contextlib.suppress(NotFound):  # the Store API gives the product id the Woo fast path needs
            return lookup_woo(client, url, page_fallback=False)
    item = parse_json_ld(html)
    product = product_from_json_ld(url, item, platform) if item else product_from_meta(url, html, platform)
    if platform == "shopify" and (product is None or not product.variants):
        # A Shopify page without variant ids in its data: no second request here, the browser reads it.
        raise ReadInBrowser("a Shopify page without variant ids")
    if item:
        return product
    if product:
        return product
    raise NotFound("the page has no product data to read the price from")


GENERIC_TITLE = re.compile(
    r"^\W*(?:(?:stripe|secure|gumroad|lemon squeezy|square|ecwid)\s*)?(?:checkout|check out|pay(?:ment)?|cart|"
    r"shop|store|home|order)?\W*$",
    re.IGNORECASE,
)


def unpriced(url: str, title: str = "") -> Product:
    """A product whose price shows only on its checkout (hosted and script-drawn stores). Its name is the page's
    own title when there is one, for the wrong-item guard."""
    from everything_checkout.stores.hosted import is_hosted

    name = re.split(r"\s+[|–—-]\s+", unescape(title or "").strip())[0][:200]
    if GENERIC_TITLE.search(name):
        name = ""  # "Checkout", "Stripe Checkout", "Pay": not the item's name, so the guard can't use it
    return Product(url=url, platform="hosted" if is_hosted(url) else "generic", name=name, store=store_name(url),
                   price_cents=0, lookup="none", price_known=False)  # fmt: skip


ECWID_HOST = re.compile(r"(?:^|\.)(?:company\.site|ecwid\.com)$", re.IGNORECASE)


def guess_platform(url: str, recipe: dict) -> str:
    from everything_checkout.stores.hosted import is_hosted

    if is_hosted(url):
        return "hosted"
    if ECWID_HOST.search(urlsplit(url).hostname or ""):
        return "ecwid"  # Instant Site HTML may carry no Ecwid marker (swordfern, 2026-12-13)
    if recipe.get("platform"):
        return recipe["platform"]
    path = urlsplit(url).path
    if SHOPIFY_PATH.search(path):
        return "shopify"
    if WOO_PATH.search(path):
        return "woocommerce"
    return "generic"


def lookup(url: str, recipe: dict, client: httpx.Client | None = None) -> Product:
    """Raises Blocked or NotFound. Never opens a browser."""
    started = time.perf_counter()
    own = client is None
    client = client or httpx.Client(headers=HEADERS, follow_redirects=True, timeout=8)
    try:
        platform = guess_platform(url, recipe)
        if platform == "shopify":
            product = lookup_shopify(client, url, recipe.get("lookup", ""))
        elif platform == "woocommerce":
            product = lookup_woo(client, url)
        elif platform == "hosted":
            product = lookup_json_ld(client, url)
            product.platform = "hosted"
        elif platform == "ecwid":
            product = lookup_json_ld(client, url)
            product.platform = "ecwid"
        else:
            product = lookup_json_ld(client, url)
    finally:
        if own:
            client.close()
    product.lookup_ms = int((time.perf_counter() - started) * 1000)
    return product
