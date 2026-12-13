"""The demo chat's known-good catalog (Tomer, 2026-12-13): products from stores whose checkouts we have filled
(Shopify and WooCommerce stores that reached "card fields ready" in our dry runs), so the chat can always offer
something it can check out.

- STORES lists them (from reliability-data/results.jsonl and the public runs logs, 2026-12-13).
- `refresh` fetches each store's catalog at most once a day: Shopify /products.json?limit=250, WooCommerce
  /wp-json/wc/store/v1/products?per_page=100, Squarespace /shop?format=json. One request per store, through the
  machine-wide politeness budget, 60 s between stores; a 403/429 or an error skips the store until the next day
  and drops its rows (stale rows would not be trusted anyway). Safe to run daily from a scheduler: one run at a
  time (file lock), atomic write, rows of stores no longer listed are dropped. Run (the chat reads --out):
      cd ~/ec/repo/products/everything_checkout && nice -n 15 ~/ec/venv/bin/python -m \
          everything_checkout.widget.demo_catalog --refresh --out ~/ec/landing-data/demo_catalog.json
- The file holds per product: title, url, price, in stock, tags, type, store, and the first in-stock variant.
  USD only, at most $250, nothing on the chat's "never" list, no downloads or donations, one row per title per
  store. widget/demo_catalog.json is the bundled copy (used when the data folder has none).
- `search(query)` scores titles (3), tags and type (1) by shared words (plural-tolerant); top 5 in stock.
"""

import argparse
import contextlib
import fcntl
import json
import logging
import os
import re
import time
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger(__name__)
CATALOG = Path(__file__).parent / "demo_catalog.json"
DAY_S = 86400
GAP_S = 60
PRICE_CAP_CENTS = 25000  # safety.HARD_CAP_CENTS
STORES = [  # (origin, platform)
    ("https://artxnikki.com", "shopify"),
    ("https://baronfig.com", "shopify"),
    ("https://bugsdirect.com", "shopify"),
    ("https://darla.com", "shopify"),
    ("https://greerchicago.com", "shopify"),
    ("https://savannahbee.com", "shopify"),
    ("https://sightglasscoffee.com", "shopify"),
    ("https://stuckonyoudesigncompany.com", "shopify"),
    ("https://summermooncoffee.com", "shopify"),
    ("https://sunnydayco.com", "shopify"),
    ("https://www.brooklinen.com", "shopify"),
    ("https://www.deathwishcoffee.com", "shopify"),
    ("https://www.mollyjogger.com", "shopify"),
    ("https://www.puravidabracelets.com", "shopify"),
    ("https://www.tentree.com", "shopify"),
    ("https://www.theartofshaving.com", "shopify"),
    ("https://yearandday.com", "shopify"),
    ("https://chocolatenecessities.com", "woocommerce"),
    ("https://jototheworld.com", "woocommerce"),
    ("https://mistymountainsoap.com", "woocommerce"),
    ("https://shoplaurakelly.com", "woocommerce"),
    ("https://www.firebrand.marketing", "woocommerce"),
    ("https://offermanwoodshop.com", "woocommerce"),
    ("https://strictlymedicinalseeds.com", "woocommerce"),
    ("https://www.relicblade.com", "squarespace"),
    ("https://www.thenoblepaperie.com", "squarespace"),
    ("https://www.elementarycoffee.co", "squarespace"),
]
# Products from BigCommerce, Wix and Ecwid stores that passed our dry runs (results.jsonl, 2026-12-11..13), for
# when Shopify rests: these platforms have no public product list to fetch, so each is a known page. Not
# "fresh" (the gate still looks them up), prices as seen in the run.
STATIC_ITEMS = [
    ("Chick Charms Gold Nugget Plant", "https://mountaincrestgardens.com/chick-charms-gold-nugget-plug/", 699,
     "bigcommerce", ["plant", "succulent", "garden"]),
    ("Pin-Ups for Vets Logo Bumper Sticker", "https://pinupsforvets.mybigcommerce.com/pin-ups-for-vets-logo-bumper-sticker/",
     599, "bigcommerce", ["sticker"]),
    ("Grand Canyon Miniscape Sticker", "https://www.hydrascapestickers.com/product-page/grand-canyon-miniscape", 749,
     "wix", ["sticker"]),
    ("Banff Miniscape Sticker", "https://www.hydrascapestickers.com/product-page/banff-miniscape", 749, "wix",
     ["sticker"]),
    ("Shop Small Y'all Sticker", "https://www.styledwithstrength.org/product-page/shop-small-yall-sticker-women-small-business-stickers",
     400, "wix", ["sticker"]),
    ("Acrylic Nail Powder", "https://www.houseofsuppliez.com/product-page/acrylic-powder-20", 1500, "wix",
     ["nail", "beauty"]),
    ("KQC Bumper Sticker", "https://www.ladyandthecarpenter.com/store/KQC-Bumper-Stickers-p708820194", 350, "ecwid",
     ["sticker"]),
]  # fmt: skip
# Never offered as an opening suggestion (Tomer, 2026-12-13).
EXCLUDED_PICKS = {
    "https://sunnydayco.com/products/shop-local-small-vinyl-sticker-waterproof-scratch-resistant"
}
NEVER = re.compile(
    r"subscri|membership|gift ?card|e-?gift|wine|beer|whisk|vodka|bourbon|spirits|tobacco|vape|cbd|thc|knife|knives|"
    r"gun|ammo|adult|supplement|medicin|deposit|donation|warranty|insurance|sample pack fee",
    re.I,
)
WORD = re.compile(r"[a-z0-9]+")
# Not the physical item someone asked for: patterns, PDFs, downloads (a "mug rug crochet pattern" is not a mug).
DIGITAL = re.compile(r"\bpdf\b|\bpattern\b|download|digital|printable|e-?book|template|\bfile\b|svg\b", re.I)
# Checkout add-ons, not products: "round up for charity", donations, tips.
DONATION = re.compile(r"round ?up|donat|\btip\b|gratuity|shipping protection|package protection", re.I)


def offerable(title: str, tags=()) -> bool:
    """Something the chat may offer: not on the never list, not a download or pattern, not a donation."""
    text = unescape(str(title or "")) + " " + " ".join(str(t) for t in tags or ())
    return bool(str(title or "").strip()) and not (NEVER.search(text) or DIGITAL.search(unescape(str(title or "")))
                                                    or DONATION.search(unescape(str(title or ""))))  # fmt: skip


def stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ves"):
        return word[:-3] + "f"  # scarves -> scarf
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def words(text: str) -> set[str]:
    return {stem(w) for w in WORD.findall(unescape(text or "").lower()) if len(w) >= 3}


def last_word(text: str) -> str:
    found = [stem(w) for w in WORD.findall(unescape(text or "").lower()) if len(w) >= 3]
    return found[-1] if found else ""


_PARSED: dict[
    str, tuple[float, dict]
] = {}  # path -> (mtime, parsed): read the file again only when it changes


def _read(path: Path) -> dict:
    with contextlib.suppress(OSError):
        mtime = path.stat().st_mtime
        hit = _PARSED.get(str(path))
        if hit and hit[0] == mtime:
            return hit[1]
        with contextlib.suppress(ValueError):
            found = json.loads(path.read_text())
            if isinstance(found, dict) and isinstance(found.get("products"), list):
                _PARSED[str(path)] = (mtime, found)
                return found
    return {"stores": {}, "products": []}


def load(path: Path = CATALOG, static: bool = True) -> dict:
    found = _read(Path(path))
    data = {"stores": found.get("stores", {}), "products": list(found["products"])}  # callers may filter
    if static:
        have = {p["url"] for p in data["products"]}
        data["products"] = data["products"] + [
            {"title": t, "url": u, "price_cents": c, "in_stock": True, "tags": tags, "type": "", "platform": plat,
             "store": urlsplit(u).hostname.removeprefix("www."), "variant": "", "static": True}
            for t, u, c, plat, tags in STATIC_ITEMS if u not in have
        ]  # fmt: skip
    return data


def fresh(item: dict, catalog: dict, now: float | None = None) -> bool:
    """Fetched from the store's own product list within a day, in stock, a USD price within the cap."""
    if (
        item.get("static")
        or not item.get("in_stock")
        or not 0 < item.get("price_cents", 0) <= PRICE_CAP_CENTS
    ):
        return False
    host = urlsplit(item["url"]).hostname or ""
    state = catalog.get("stores", {}).get(host, {})
    return bool(state.get("ok")) and (now or time.time()) - state.get("at", 0) < DAY_S


def search(query: str, catalog: dict | None = None, limit: int = 5) -> list[dict]:
    """Top matches in stock whose title, type or tags hold the item word (the query's last word): title words
    count 3, tag and type words 1, the item word in the title +4, as its last word +3."""
    asked = words(query)
    tokens = [stem(w) for w in WORD.findall((query or "").lower()) if len(w) >= 3]
    noun = tokens[-1] if tokens else ""  # the item itself ("scarf" in "black scarf") counts most
    scored = []
    for item in (catalog or load())["products"]:
        if not item.get("in_stock") or not offerable(item.get("title", "")):
            continue
        score = 3 * len(asked & words(item.get("title", ""))) + len(
            asked & words(" ".join([*item.get("tags", []), item.get("type", "")]))
        )
        if noun and noun not in words(
            " ".join([item.get("title", ""), item.get("type", ""), *item.get("tags", [])])
        ):
            continue  # the item itself must match ("scarf"): a black print is not a black scarf
        if noun and noun in words(item.get("title", "") + " " + item.get("type", "")):
            score += 4
            if last_word(item.get("title", "")) == noun:  # "Diner Mug" is a mug; "a Mug's Game" is not
                score += 3
        if score:
            scored.append((score, -int(item.get("price_cents", 0)), item))
    scored.sort(key=lambda s: (s[0], s[1]), reverse=True)
    return [s[2] for s in scored[:limit]]


def result_row(item: dict) -> dict:
    """What the model sees for a match."""
    return {"name": unescape(item["title"]), "url": item["url"], "store": item["store"],
            "price": f"${item['price_cents'] / 100:.2f}"}  # fmt: skip


# --- refresh ---------------------------------------------------------------------------------------------------


def _cents(value, minor: int = 2) -> int:
    with contextlib.suppress(TypeError, ValueError):
        if isinstance(value, str) and "." not in value:
            return int(value) * (1 if minor == 2 else 10 ** (2 - minor))
        return int(round(float(value) * 100))
    return 0


def image_of(images) -> str:
    """The first picture's https URL from a product list (Shopify images[0].src, Woo Store API images[0].src),
    or "" (the page then shows a neutral placeholder)."""
    with contextlib.suppress(TypeError, AttributeError, IndexError, KeyError):
        src = str(images[0].get("src") or "")
        src = "https:" + src if src.startswith("//") else src
        if src.startswith("https://") and len(src) < 600 and not re.search(r"[\s\"'<>]", src):
            return src
    return ""


def shopify_items(origin: str, data: dict) -> list[dict]:
    items = []
    for product in data.get("products") or []:
        variants = product.get("variants") or []
        first = next((v for v in variants if v.get("available")), None)
        tags = product.get("tags") or []
        tags = [t.strip() for t in tags.split(",")] if isinstance(tags, str) else [str(t) for t in tags]
        title = str(product.get("title", ""))
        price = _cents((first or (variants[0] if variants else {})).get("price"))
        if (
            not product.get("handle")
            or NEVER.search(title + " " + " ".join(tags))
            or not 0 < price <= PRICE_CAP_CENTS
        ):
            continue
        items.append({
            "title": title[:120], "url": f"{origin}/products/{product['handle']}", "price_cents": price,
            "in_stock": first is not None, "tags": tags[:20], "type": str(product.get("product_type", ""))[:60],
            "store": urlsplit(origin).hostname.removeprefix("www."), "platform": "shopify",
            "variant": str(first["id"]) if first else "", "image": image_of(product.get("images")),
        })  # fmt: skip
    return items


def woo_items(origin: str, data: list) -> list[dict]:
    items = []
    for product in data or []:
        prices = product.get("prices") or {}
        if (prices.get("currency_code") or "USD").upper() != "USD":
            continue
        price = _cents(prices.get("price"), int(prices.get("currency_minor_unit", 2) or 2))
        title = unescape(re.sub(r"<[^>]+>", "", str(product.get("name", ""))))
        tags = [str(t.get("name", "")) for t in product.get("tags") or []] + [
            str(c.get("name", "")) for c in product.get("categories") or []
        ]
        if (
            not product.get("permalink")
            or NEVER.search(title + " " + " ".join(tags))
            or not 0 < price <= PRICE_CAP_CENTS
        ):
            continue
        items.append({
            "title": title[:120], "url": product["permalink"], "price_cents": price,
            "in_stock": bool(product.get("is_in_stock")),
            "tags": tags[:20], "type": str(product.get("type", "")), "platform": "woocommerce",
            "store": urlsplit(origin).hostname.removeprefix("www."), "variant": "",
            "image": image_of(product.get("images")),
        })  # fmt: skip
    return items


def squarespace_items(origin: str, data: dict) -> list[dict]:
    """A Squarespace shop page's JSON (/shop?format=json): items with variants, prices in money or cents."""
    items = []
    for product in data.get("items") or []:
        variants = product.get("variants") or []

        def in_stock(v):
            stock = v.get("stock") or {}
            return bool(stock.get("unlimited") or stock.get("quantity", 0) > 0 or v.get("unlimited")
                        or v.get("qtyInStock", 0) > 0)  # fmt: skip

        first = next((v for v in variants if in_stock(v)), None)
        pick = first or (variants[0] if variants else {})
        money = pick.get("priceMoney") or {}
        if money and (money.get("currency") or "USD").upper() != "USD":
            continue
        price = _cents(money.get("value")) if money.get("value") else int(pick.get("price") or 0)
        title = unescape(str(product.get("title", "")))
        tags = [str(t) for t in product.get("tags") or []] + [str(c) for c in product.get("categories") or []]
        path = product.get("fullUrl") or ""
        if not path or NEVER.search(title + " " + " ".join(tags)) or not 0 < price <= PRICE_CAP_CENTS:
            continue
        items.append({
            "title": title[:120], "url": origin + path, "price_cents": price, "in_stock": first is not None,
            "tags": tags[:20], "type": "", "platform": "squarespace",
            "store": urlsplit(origin).hostname.removeprefix("www."), "variant": str(pick.get("id", "")),
        })  # fmt: skip
    return items


def tidy(items: list[dict]) -> list[dict]:
    """At refresh: only offerable rows, one per title per store (the cheapest)."""
    best: dict[tuple, dict] = {}
    for item in items:
        if not offerable(item.get("title", ""), item.get("tags", [])):
            continue
        key = (item.get("store"), unescape(item.get("title", "")).strip().lower())
        if key not in best or item.get("price_cents", 0) < best[key].get("price_cents", 0):
            best[key] = item
    return list(best.values())


def refresh(
    path: Path = CATALOG,
    stores=STORES,
    budget=None,
    fetch=None,
    sleep=time.sleep,
    now=time.time,
    seed: Path | None = None,
    force: set | None = None,
) -> dict:
    """Fetch stores whose list is older than a day, one request each, politely; keep the rest as they were.
    One run at a time (a lock next to `path`); `seed` (the bundled catalog) starts a new file."""
    from everything_checkout.stores import lookup as lookup_mod

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            log.info("catalog: another refresh is running; nothing to do")
            return load(path, static=False)
        start = path if path.exists() or seed is None else Path(seed)
        catalog = json.loads(json.dumps(load(start, static=False)))  # a private copy
        listed = {urlsplit(origin).hostname for origin, _ in stores}
        catalog["products"] = [p for p in catalog["products"] if urlsplit(p["url"]).hostname in listed]
        catalog["stores"] = {h: v for h, v in catalog["stores"].items() if h in listed}
        if fetch is None:
            import httpx

            client = httpx.Client(headers=lookup_mod.HEADERS, follow_redirects=True, timeout=15)

            def fetch(url):
                answer = client.get(url)
                if answer.status_code in (403, 429):
                    raise PermissionError(answer.status_code)
                answer.raise_for_status()
                return answer.json()

        fetched = 0
        for origin, platform in stores:
            host = urlsplit(origin).hostname
            state = catalog["stores"].get(host, {})
            if force is not None and host not in force:
                continue  # --force: only these stores, fetched whatever their age
            if force is None and now() - state.get("at", 0) < DAY_S:
                continue
            if budget is not None:
                allowed, _left = budget.lookup_allowed(host, 1)
                if not allowed:
                    continue
                budget.record_lookup(host)
            if fetched:
                sleep(GAP_S)
            fetched += 1
            others = [p for p in catalog["products"] if urlsplit(p["url"]).hostname != host]
            try:
                if platform == "shopify":
                    items = shopify_items(origin, fetch(f"{origin}/products.json?limit=250"))
                elif platform == "squarespace":
                    items = squarespace_items(origin, fetch(f"{origin}/shop?format=json"))
                else:
                    items = woo_items(origin, fetch(f"{origin}/wp-json/wc/store/v1/products?per_page=100"))
            except Exception as error:  # 403/429 or a store error: skip it until tomorrow, its rows dropped
                log.info("catalog: %s skipped (%s)", host, type(error).__name__)
                catalog["products"] = others
                catalog["stores"][host] = {"at": now(), "ok": False, "count": 0}
                continue
            items = tidy(items)
            catalog["products"] = others + items
            catalog["stores"][host] = {"at": now(), "ok": True, "count": len(items)}
            log.info("catalog: %s %d products", host, len(items))
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(catalog, indent=0, sort_keys=True))
        os.replace(tmp, path)
        return catalog


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--out", default="", help="the catalog file to refresh (default: the bundled one)")
    parser.add_argument(
        "--force", default="", help="comma-separated store hosts to fetch now, whatever their age"
    )
    parser.add_argument("--search", default="")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if args.refresh:
        from everything_checkout.politeness import VisitBudget

        out = Path(args.out).expanduser() if args.out else CATALOG
        force = {h.strip() for h in args.force.split(",") if h.strip()} or None
        catalog = refresh(
            out, budget=VisitBudget(pacing=False), seed=CATALOG, force=force
        )  # machine-wide budget
        print(
            len(catalog["products"]),
            "products from",
            sum(1 for s in catalog["stores"].values() if s.get("ok")),
            "stores",
        )
    if args.search:
        for row in search(args.search):
            print(result_row(row))


if __name__ == "__main__":
    main()
