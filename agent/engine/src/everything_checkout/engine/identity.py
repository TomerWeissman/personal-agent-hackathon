"""The product we cart is the link's own product, and the checkout holds it (Builder B, 2026-12-11: the old
engine's lindsayletters "pass" carted a home-page product for $108.39 after the link redirected home).

Two checks, both before any card is typed:
- leads_elsewhere(asked, landed): a product page that redirected to another product, a collection or the home
  page. The store's own canonical for the same item (same handle or slug, any locale or collection prefix,
  another host) is fine. ensure_own_product() reads the landed page and also accepts the same product id.
- check_line_items(order, summary, page_text): the checkout's line items against the looked-up product name,
  the chosen options and the quantity. The names it read are returned for the run's results.
"""

import contextlib
import logging
import re
from urllib.parse import unquote, urlsplit

from everything_checkout.stores.base import CannotBuy

log = logging.getLogger(__name__)
LEADS_ELSEWHERE = "the link leads to another page ({where}), not the product, so nothing was added"
OTHER_ITEM = "the checkout shows a different item ({items}) than the link's {name}, so nothing was paid"
EXTRA_ITEM = "the cart also has another item ({items}), so nothing was paid"
OTHER_OPTION = "the checkout doesn't show the chosen {option} ({value}), so nothing was paid"
OTHER_QTY = "the checkout shows quantity {seen}, not {wanted}, so nothing was paid"
COLLECTION = re.compile(r"/(?:collections|category|categories|product-category|shop)/?$", re.IGNORECASE)
NOT_A_SLUG = {"products", "product", "p", "shop", "item", "items", "store", "en", "en-us", "en-gb"}
# The landed page's own product id: Shopify's analytics meta, Woo's add-to-cart value, else none.
PRODUCT_ID_JS = r"""() => {
  try { const m = window.ShopifyAnalytics && ShopifyAnalytics.meta && ShopifyAnalytics.meta.product;
    if (m && m.id) return String(m.id); } catch (e) {}
  const woo = document.querySelector('[name="add-to-cart"][value]');
  return woo ? String(woo.value) : '';
}"""


ECWID_ID = re.compile(r"(?:-p|/p/)(\d{4,})$")


def _slug(url: str) -> str:
    """The product's slug in a link, Ecwid's forms included: /store/Name-p123 and the old /store#!/Name/p/123
    both give "name" (the product id is read by _ecwid_id)."""
    split = urlsplit(url)
    path = unquote(split.path)
    if split.fragment.startswith("!/"):  # Ecwid's hash links: the product lives in the fragment
        path = unquote(split.fragment[1:])
    path = ECWID_ID.sub("", path.rstrip("/"))
    parts = [p for p in path.split("/") if p]
    while parts and parts[-1].lower() in NOT_A_SLUG:
        parts.pop()
    if not parts:
        return ""
    return re.sub(r"\.(?:html?|php|js|json)$", "", parts[-1].lower())


def _ecwid_id(url: str) -> str:
    split = urlsplit(url)
    found = ECWID_ID.search(
        unquote(split.fragment if split.fragment.startswith("!/") else split.path).rstrip("/")
    )
    return found.group(1) if found else ""


def leads_elsewhere(asked: str, landed: str) -> str:
    """ "" when the landed address is still the asked product, else the message. A hosted checkout the link is
    known to open (Stripe's own pages, Gumroad's checkout on gumroad.com) is not "elsewhere"."""
    if not landed or not asked:
        return ""
    from everything_checkout.stores.hosted import HOSTED_STRIPE_HOSTS, PARENT_CHECKOUT

    landed_host, asked_host = (
        (urlsplit(landed).hostname or "").lower(),
        (urlsplit(asked).hostname or "").lower(),
    )
    if landed_host in HOSTED_STRIPE_HOSTS or any(
        (asked_host == p or asked_host.endswith("." + p))
        and (landed_host == p or landed_host.endswith("." + p))
        for p in PARENT_CHECKOUT
    ):
        return ""
    # A hosted store's own checkout on the same seller host: Lemon Squeezy's /checkout/buy/<id> opens
    # /checkout/cart/<uuid> (2026-12-11, three sellers).
    if (
        landed_host == asked_host
        and CHECKOUT_PATH.search(urlsplit(asked).path)
        and CHECKOUT_PATH.search(urlsplit(landed).path)
    ):
        return ""
    # The same product under another form of its link on the same site (Ecwid: /store/Name-p123 landing on
    # /store/name; cabinfeveralaska.com, 2026-12-11): the same Ecwid id, or the same slug once the id is off.
    if landed_host.removeprefix("www.") == asked_host.removeprefix("www."):
        asked_id, landed_id = _ecwid_id(asked), _ecwid_id(landed)
        if asked_id and landed_id:
            return "" if asked_id == landed_id else LEADS_ELSEWHERE.format(where=_where(landed))
    want, got = _slug(asked), _slug(landed)
    path = urlsplit(landed).path
    if want and (not got or COLLECTION.search(path)):
        return LEADS_ELSEWHERE.format(where=_where(landed))
    if want and got and want != got:
        return LEADS_ELSEWHERE.format(where=_where(landed))
    return ""


# Lemon Squeezy's own checkout: /checkout/buy/<id>, /checkout/cart/<uuid>, and plain /checkout (where a client
# without its script lands after the 302: lemonsqueezy.com, 2026-12-11).
CHECKOUT_PATH = re.compile(r"^/checkout(?:/(?:buy|cart)/|/?$)", re.IGNORECASE)


def _where(url: str) -> str:
    """host + path, with long ids (cart tokens, uuids) left out."""
    parts = urlsplit(url)
    path = re.sub(r"[0-9a-f]{8}-[0-9a-f-]{20,}|[A-Za-z0-9_-]{24,}", "…", parts.path or "/")
    return (parts.hostname or "") + path


async def ensure_own_product(page, order) -> None:
    """After any product page opened: still the link's product, else CannotBuy before anything is carted. A
    different address is accepted only when the page names the same product id as the lookup."""
    why = leads_elsewhere(order.product.url, getattr(page, "url", ""))
    if not why:
        return
    if order.product.product_id:
        landed_id = ""
        with contextlib.suppress(Exception):
            landed_id = await page.evaluate(PRODUCT_ID_JS)
        if landed_id and landed_id == str(order.product.product_id):
            return  # the store's own canonical address for the same item
    raise CannotBuy(why)


# ---- line items ------------------------------------------------------------------------------------------------
# The order summary: the smallest block around the "Subtotal" line that also holds item lines. Text only.
SUMMARY_JS = r"""() => {
  const body = document.body; if (!body) return {summary: '', page: '', rows: []};
  const page = (body.innerText || '').slice(0, 20000);
  // Table headers and visually hidden cells are not items (Shopify's order summary has hidden "Item" and
  // "Value" headers: baronfig.com, 2026-12-11, a false stop).
  const HEAD = 'th, thead, [role=columnheader], .visually-hidden, .sr-only, [class*="visually-hidden" i], [class*="VisuallyHidden"]';
  const hidden = el => { if (!el) return true; if (el.closest(HEAD)) return true;
    const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return (r.width <= 1 && r.height <= 1) || cs.visibility === 'hidden' || cs.display === 'none'
      || /rect\(0/.test(cs.clip || '') || cs.clipPath === 'inset(50%)'; };
  const text = root => { const out = []; const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT); let n;
    while ((n = w.nextNode())) { const t = (n.textContent || '').trim(); if (t && !hidden(n.parentElement)) out.push(t); }
    return out.join('\n'); };
  // Totals rows and section headings are never items (Shopify's "Cost summary" with Subtotal, Shipping,
  // Estimated taxes, Total: puravidabracelets.com, deathwishcoffee.com, 2026-12-11, false stops).
  const TOTALS = /^(?:sub ?total|shipping|delivery|estimated tax(?:es)?|taxes|tax|total|discount|duties|tip|gift card|cost summary|order summary|shopping cart|your cart|add a tip|no tip|tip|donate|donation|gift message|gift note|add a gift)\b/i;
  const HEADS = /^(?:item|items|value|product|products|product image|image|description|quantity|qty|price|total|\(?\s*(?:optional|required)\s*\)?|discount code|tax id|email|card information|name on card|country or region|zip|postal code|phone)$/i;
  const itemish = line => /[a-z]{3}/i.test(line) && !TOTALS.test(line.trim()) && !HEADS.test(line.trim())
    && !/^[$€£]/.test(line.trim());
  const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  let node, label = null;
  while ((node = walker.nextNode())) {
    if (/^\s*subtotal\b/i.test(node.textContent || '') && !hidden(node.parentElement)) { label = node.parentElement; break; }
  }
  let el = label, summary = '', box = null;
  // Never as high as the checkout form itself (its "Contact" or "Delivery" headings are not items).
  const FORM = 'input[type=email], input[autocomplete*="email"], input[autocomplete*="address"], input[name*="address" i], input[name=email], input[aria-label*="email" i]';
  for (let i = 0; el && i < 10; i++, el = el.parentElement) {
    if (el.querySelector(FORM)) break;
    const t = text(el);
    const at = t.search(/(?:^|\n)\s*subtotal\b/i);  // what comes before the Subtotal line: the items
    const before = at > 0 ? t.slice(0, at) : '';
    if (before.split('\n').some(itemish)) { summary = t.slice(0, 4000); box = el; break; }
  }
  // Item rows by their own markup: table rows or role=row with data cells, header rows skipped.
  // An item row has a product-like label (not a totals label); rows with the product picture (Shopify's line
  // items carry the image and quantity badge) are preferred when there are any.
  const rows = [], pictured = [];
  for (const row of box ? box.querySelectorAll('tr, [role=row]') : []) {
    if (hidden(row) || row.querySelector('th, [role=columnheader]') && !row.querySelector('td, [role=cell]')) continue;
    const lines = text(row).split('\n').map(l => l.trim()).filter(l => l && !/^\d{1,3}$/.test(l));  // no qty badge
    if (!lines.length || !lines.some(itemish) || TOTALS.test(lines.find(l => /[a-z]/i.test(l)) || '')) continue;
    const t = lines.join(' / ').slice(0, 160);
    (row.querySelector('img') ? pictured : rows).push(t);
  }
  return {summary, page, rows: (pictured.length ? pictured : rows).slice(0, 8)};
}"""
LABEL_LINE = re.compile(
    r"^(?:sub ?total|shipping|delivery|tax(?:es)?|estimated taxes|total|discount|gift card|quantity|qty|order summary"
    r"|your order|cart|product|price|edit|remove|show order summary|hide order summary|including .*|usd|cad)\b",
    re.IGNORECASE,
)
AMOUNT = re.compile(r"(?:usd|cad)?\s*[$€£]\s*[\d.,]+(?:\s*(?:usd|cad))?|\b\d+[.,]\d{2}\b", re.IGNORECASE)
QTY = re.compile(r"\b(?:qty|quantity)\b\s*:?\s*(\d{1,3})\b|(?:^|\s)[×x]\s*(\d{1,3})\b", re.IGNORECASE)
STOP_WORDS = {"the", "and", "for", "with", "from", "set", "pack", "edition"}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (text or "").lower())).strip()


def item_lines(summary: str) -> list[str]:
    """The summary's lines before Subtotal that read like item names (no prices, labels or bare numbers)."""
    head = re.split(r"\n\s*subtotal\b", summary or "", maxsplit=1, flags=re.IGNORECASE)[0]
    lines = []
    for raw in head.splitlines():
        line = AMOUNT.sub("", raw).strip(" \t-–:")  # "Blue Mug × 1   $12.00" keeps its name part
        if len(line) < 3 or LABEL_LINE.search(line) or not re.search(r"[A-Za-z]", line):
            continue
        lines.append(re.sub(r"\s+", " ", line)[:80])
    return lines[:6]


NAME_SPLIT = re.compile(r"\s+[—–-]\s+|\s*[|:(]\s*")


def _name_found(name: str, text: str) -> bool:
    """The product's name in the checkout's text: most of its words, or (a checkout shortens long names) its
    leading part. myhappyrose.com, 2026-12-11: the link's "Clearify Inhaler — handmade ..." showed as
    "Clearify Inhaler"; a name cut short or with a subtitle still matches, another product's name doesn't."""
    if _words_found(name, text):
        return True
    head = NAME_SPLIT.split(name.strip(), maxsplit=1)[0]
    if head != name.strip() and len(_norm(head)) >= 6 and _words_found(head, text):
        return True
    wanted = _norm(name).split()
    for line in (text or "").splitlines():
        shown = _norm(line).split()
        # The line is the name's leading words (at least two, unless the name is one word), cut where the
        # store cut it.
        long_enough = len(" ".join(shown)) >= 6 and len(shown) >= min(2, len(wanted))
        if shown and long_enough and (wanted[: len(shown)] == shown or shown[: len(wanted)] == wanted):
            return True
    return False


def _names(product) -> list[str]:
    """The product's name, and its link's own words (handle or slug): a store's page can carry an SEO title in
    its product data (shopgocozy.com, 2026-12-11: "Pink + Red Cherry Pattern Computer Wallpaper Background —
    Go Cozy" for the link .../sweet-cherry-pie-desktop-wallpaper, whose checkout said "Sweet Cherry Pie! Desktop
    Wallpaper")."""
    names = [product.name] if product.name else []
    slug = _slug(product.url).replace("-", " ").replace("_", " ")
    if len(slug.split()) >= 2 and not slug.replace(" ", "").isdigit():
        names.append(slug)
    return names


def _words_found(name: str, text: str) -> bool:
    words = [w for w in _norm(name).split() if len(w) >= 3 and w not in STOP_WORDS] or _norm(name).split()
    if not words:
        return True
    hay = f" {_norm(text)} "
    found = sum(1 for w in words if f" {w} " in hay)
    return found / len(words) >= 0.6


HEADER_WORDS = {
    "item",
    "items",
    "value",
    "product",
    "products",
    "description",
    "quantity",
    "qty",
    "price",
    "total",
    "image",
    "product image",
    "cost",
    "amount",
    "details",
}


TOTALS = re.compile(
    r"^\W*(?:sub ?total|shipping|delivery|estimated tax(?:es)?|taxes|tax|total|discount|duties|tip|gift card"
    r"|cost summary|order summary|shopping cart|your cart"
    r"|add a tip|no tip|tip|donate|donation|gift message|gift note|add a gift)\b",
    re.IGNORECASE,
)


# A form's own label or hint, never an item (Lemon Squeezy, 2026-12-11: "(optional)" was read as the line item).
FORM_LABEL = re.compile(
    r"^\W*(?:\(?\s*(?:optional|required)\s*\)?|discount code|coupon(?: code)?|promo(?:tion)? code|gift card code"
    r"|tax id|vat (?:id|number)|email(?: address)?|card(?: information| number| details)?|name on card"
    r"|cardholder(?: name)?|billing address|country(?: or region)?|zip(?: code)?|postal code|phone(?: number)?"
    r"|full name|first name|last name|quantity|qty)\W*(?:\(\s*(?:optional|required)\s*\))?\W*$",
    re.IGNORECASE,
)


def _header_like(line: str) -> bool:
    """A table header, a totals row, a section heading or a form's own label: never an item. Text with fewer
    than two letters of words is unreadable, not an item either."""
    words = _norm(line).split()
    if sum(len(w) for w in words if re.search(r"[a-z]", w)) < 2:
        return True
    return all(word in HEADER_WORDS for word in words) or bool(TOTALS.search(line) or FORM_LABEL.search(line))


def check_line_items(order, summary: str, page_text: str, rows: list | None = None) -> tuple[list[str], str]:
    """(line item names read, problem or ""). A match when ANY line item (or the summary) names the product.
    A mismatch only when real item lines were read and none of them, nor the summary, names it; header-only or
    unreadable summaries are not judged (baronfig.com: hidden "Item"/"Value" headers caused a false stop)."""
    lines = [AMOUNT.sub("", str(row)).strip(" /") for row in rows or []] + item_lines(summary)
    items = list(dict.fromkeys(line for line in lines if line and not _header_like(line)))[:6]
    name = order.product.name
    names = _names(order.product)
    if name:
        named = any(_name_found(n, line) for n in names for line in items) or any(
            _name_found(n, summary) for n in names
        )
        if not named:
            if items:
                return items, OTHER_ITEM.format(items="; ".join(items), name=f'"{name}"')
            if lines:  # only headers or totals were read: not judged, but say so
                log.warning(
                    "line items not judged: only headers or totals were read (%s)", "; ".join(lines)[:120]
                )
            return items, ""
    if not (summary or items):
        return items, ""
    # The right item plus another one (a leftover, an upsell): never paid for. Judged on the item rows only
    # (one row per line item), so an item's own variant line is never taken for a second item.
    row_items = [
        r for r in (AMOUNT.sub("", str(row)).strip(" /") for row in rows or []) if r and not _header_like(r)
    ]
    extra = [r for r in row_items if not any(_name_found(n, r) for n in names)]
    if name and len(row_items) >= 2 and extra and len(extra) < len(row_items):
        return items, EXTRA_ITEM.format(items="; ".join(extra[:3]))
    chosen = dict(order.options or {})
    if not chosen and order.variant is not None and order.product.options:
        chosen = dict(order.variant.options or {})
    text = f" {_norm(summary + ' ' + ' '.join(items))} "
    for option, value in chosen.items():
        # Only real choices: never Shopify's "Default Title" placeholder (single-variant products,
        # theartofshaving.com 2026-12-11) nor an option the store lists with one value only.
        values = (order.product.options or {}).get(option) or []
        if value == "Default Title" or len(values) < 2:
            continue
        if value and _norm(value) and f" {_norm(value)} " not in text:
            return items, OTHER_OPTION.format(option=option, value=value)
    head = re.split(r"\n\s*subtotal\b", summary or "", maxsplit=1, flags=re.IGNORECASE)[0]
    seen = QTY.search(head)
    if seen:
        number = int(seen.group(1) or seen.group(2))
        if number != order.quantity:
            return items, OTHER_QTY.format(seen=number, wanted=order.quantity)
    return items, ""


async def read_line_items(page, order) -> tuple[list[str], str]:
    """A page that can't be read at all (no text) is not judged here; any text that is read is."""
    found = {"summary": "", "page": ""}
    with contextlib.suppress(Exception):
        found = await page.evaluate(SUMMARY_JS) or found
    if not isinstance(found, dict) or not (found.get("summary") or found.get("page") or "").strip():
        return [], ""
    return check_line_items(order, found.get("summary", ""), found.get("page", ""), found.get("rows") or [])
