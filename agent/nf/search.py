"""Ideas -> Options: one Notte session per idea (parallel, max 3), curated store first, web fallback.

search(ideas, budget, emit) -> list[Option]
Never checks out, never presses anything: it only loads public search pages and reads them.
Only viewer URLs are emitted (never debug_url / cdp_url). Sessions are always stopped.
"""
from __future__ import annotations
import json, os, re, time
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path
from urllib.parse import quote_plus, urljoin

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel

from nf import tracing
from nf.guard import check_price
from nf.types import Budget, Evidence, Option

load_dotenv(Path.home() / "hack" / ".env", override=False)
STORES_PATH = Path(__file__).with_name("stores.yaml")
MAX_SESSIONS = 3
SESSION_MINUTES = int(os.environ.get("NF_SEARCH_SESSION_MINUTES", "6"))

# Used when stores.yaml (WS1) is missing or has no entry for a category. Pre-tested 12:55 PT: Target search
# pages scrape cleanly through Notte (~35s); Amazon returned an error page.
DEFAULT_STORE = {"name": "Target", "search_url": "https://www.target.com/s?searchTerm={q}"}
# Open web fallback: a second general store (no captcha solving, no bot-wall bypass; if blocked we just move on).
FALLBACK_STORES = [{"name": "Walmart", "search_url": "https://www.walmart.com/search?q={q}"}]


class _Product(BaseModel):
    title: str
    price: float | None = None
    currency: str = "USD"
    url: str = ""
    relevant: bool = True


class _Results(BaseModel):
    products: list[_Product]


def _noop_emit(kind, **data):
    pass


def _raw_categories() -> dict:
    try:
        data = yaml.safe_load(STORES_PATH.read_text()) or {}
    except Exception:
        return {}
    cats = data.get("categories", data)
    return cats if isinstance(cats, dict) else {}


def load_stores() -> dict[str, list[dict]]:
    """stores.yaml -> {category: [{name, search_url with {q}, tested: [...], ship_est}]}."""
    out: dict[str, list[dict]] = {}
    for cat, v in _raw_categories().items():
        items = v if isinstance(v, list) else (v.get("stores") if isinstance(v, dict) and "stores" in v else [v])
        stores = []
        for s in items or []:
            if isinstance(s, dict) and (s.get("search_url") or s.get("search")):
                tested = [t for t in s.get("tested", []) or [] if isinstance(t, dict) and t.get("result", "pass") == "pass"]
                ships = [float(t["total"]) - float(t["price"]) for t in tested if t.get("total") and t.get("price")]
                stores.append({"name": s.get("name") or s.get("store") or "store",
                               "search_url": s.get("search_url") or s.get("search"),
                               "platform": s.get("platform", ""), "tested": tested,
                               "ship_est": max(ships) if ships else 0.0, "curated": True})
        if stores:
            out[str(cat)] = stores
    return out


OPEN_SHIP_EST = float(os.environ.get("NF_OPEN_SHIP_EST", "10"))   # unknown store: assume ~$10 shipping when fitting the budget


def _store_name(domain: str) -> str:
    d = domain.removeprefix("www.").removeprefix("shop.").removeprefix("store.")
    base = d.split(".")[0]
    return base[:1].upper() + base[1:]


# Shopify product JSON for the page we're on (same origin, read only): /products/<handle>.js
_PRODUCT_JS = """(async () => {
  const r = await fetch(location.pathname.replace(/\\/$/, '') + '.js');
  if (!r.ok) return JSON.stringify({error: r.status});
  const p = await r.json();
  const v = (p.variants || []).find(v => v.available) || null;
  return JSON.stringify({title: p.title, price: (v ? v.price : p.price) / 100, available: !!v,
    image: p.featured_image || ((p.images || [])[0] || ''), variant: v ? v.id : null});
})()"""


def _product_page(s, url: str, budget: Budget, emit) -> dict | None:
    """Open a product page found by web search; read its live price and stock from the store itself."""
    with tracing.span("search.product_page", kind="tool", url=url) as sp:
        try:
            s.execute(type="goto", url=url)
            raw = s.evaluate_js(_PRODUCT_JS)
            p = json.loads(raw) if isinstance(raw, str) else {}
        except Exception as ex:
            sp.output({"error": f"{type(ex).__name__}: {str(ex)[:200]}"})
            return None
        sp.output(p)
        if not p or p.get("error") or not p.get("available") or not p.get("price"):
            return None
        if not _fits(float(p["price"]), OPEN_SHIP_EST, budget) or not _claim(url):
            emit("log", msg=f"{_store_name(_origin(url).split('//')[1])}: ${float(p['price']):.2f} doesn't fit the budget")
            return None
        img = p.get("image") or ""
        if img.startswith("//"):
            img = "https:" + img
        return {"title": p["title"], "price": float(p["price"]), "url": url, "image": img, "how": "web search"}


def _search_url(store: dict, query: str) -> str:
    u = store["search_url"]
    return u.replace("{q}", quote_plus(query)).replace("{query}", quote_plus(query))


def _origin(url: str) -> str:
    from urllib.parse import urlparse
    u = urlparse(url)
    return f"{u.scheme}://{u.netloc}"


_IMG_JS = """(() => {
  const m = document.querySelector('meta[property="og:image"], meta[name="og:image"], meta[name="twitter:image"]');
  if (m && m.content) return m.content;
  const imgs = [...document.images].filter(i => i.naturalWidth >= 200 && i.src.startsWith('http'));
  imgs.sort((a, b) => b.naturalWidth * b.naturalHeight - a.naturalWidth * a.naturalHeight);
  return imgs.length ? imgs[0].src : '';
})()"""

# Shopify predictive search, fetched from inside the store page in the Notte browser (same origin, read only).
_SUGGEST_JS = """(async () => {
  const r = await fetch('/search/suggest.json?q=' + encodeURIComponent(%s) + '&resources[type]=product&resources[limit]=10');
  if (!r.ok) return JSON.stringify({error: r.status});
  const j = await r.json();
  const ps = (((j || {}).resources || {}).results || {}).products || [];
  return JSON.stringify(ps.map(p => ({title: p.title, price: parseFloat(p.price || p.price_min || '0'),
    url: p.url, image: (p.image || (p.featured_image || {}).url || ''), available: p.available !== false})));
})()"""


def _queries(idea_query: str) -> list[str]:
    """Idea query, then shorter forms (category-level match is enough at a curated store)."""
    words = [w for w in re.findall(r"[A-Za-z']+", idea_query.lower()) if len(w) > 2]
    qs = [idea_query]
    if len(words) >= 2:
        qs.append(" ".join(words[-2:]))
    if words:
        qs.append(words[-1].rstrip("s") if words[-1].endswith("s") and len(words[-1]) > 4 else words[-1])
    seen, out = set(), []
    for q in qs:
        if q and q.lower() not in seen:
            seen.add(q.lower()); out.append(q)
    return out


import threading
_taken_lock = threading.Lock()
_taken: set[str] = set()   # product URLs already used by another idea in this search() call


def _claim(url: str) -> bool:
    with _taken_lock:
        if url in _taken:
            return False
        _taken.add(url)
        return True


def _fits(price: float, ship_est: float, budget: Budget) -> bool:
    """Item price passes the guard, and the estimated checkout total (item + this store's shipping) fits too."""
    if not check_price(price, budget, what="search_result").allowed:
        return False
    return price + ship_est <= budget.target


def _stems(text: str) -> set[str]:
    return {w[:4] for w in re.findall(r"[a-z]+", (text or "").lower()) if len(w) > 2}


def _shopify_search(s, store: dict, query: str, budget: Budget, emit) -> dict | None:
    origin = _origin(store["search_url"])
    want = _stems(query) - {"gift", "set", "pack", "for"}
    for q in _queries(query):
        with tracing.span("search.store", kind="tool", store=store["name"], query=q, method="shopify_suggest") as ssp:
            try:
                raw = s.evaluate_js(_SUGGEST_JS % json.dumps(q))
                items = json.loads(raw) if isinstance(raw, str) else []
                if isinstance(items, dict):
                    raise RuntimeError(f"suggest http {items.get('error')}")
            except Exception as ex:
                ssp.output({"error": f"{type(ex).__name__}: {str(ex)[:200]}"})
                return None
            cands = [it for it in items if it.get("available") and it.get("price") and it.get("url")]
            # loose relevance: the title shares at least one word stem with the idea query (Shopify search is fuzzy)
            cands = [it for it in cands if not want or (_stems(it["title"]) & want)]
            ok = [it for it in cands if _fits(float(it["price"]), store["ship_est"], budget)]
            # prefer the priciest item that still fits (nicer gift), else nothing
            best = None
            for it in sorted(ok, key=lambda it: -float(it["price"])):
                if _claim(urljoin(origin, it["url"].split("?")[0])):
                    best = it
                    break
            ssp.output({"n": len(items), "n_fit": len(ok), "best": best})
        if best:
            img = best.get("image") or ""
            if img.startswith("//"):
                img = "https:" + img
            return {"title": best["title"], "price": float(best["price"]), "url": urljoin(origin, best["url"].split("?")[0]),
                    "image": img, "how": f"search '{q}'"}
        emit("log", msg=f"{store['name']}: nothing in budget for '{q}'")
    return None


def _scrape_search(s, store: dict, query: str, budget: Budget, emit) -> dict | None:
    url = _search_url(store, query)
    with tracing.span("search.store", kind="tool", store=store["name"], url=url, query=query, method="notte_scrape") as ssp:
        try:
            s.execute(type="goto", url=url)
            r = s.scrape(response_format=_Results, instructions=(
                f"Extract up to 8 product search results in page order. For each: title, numeric price in USD "
                f"(lowest listed price, null if none), the product page URL, and relevant=true only if it is a "
                f"physical giftable product that matches '{query}' (false for food, refills, ads, accessories "
                f"for something else)."))
            data = getattr(r, "data", None) or r
            products = list(getattr(data, "products", []) or [])
        except Exception as ex:
            ssp.output({"error": f"{type(ex).__name__}: {str(ex)[:200]}"})
            emit("log", level="warn", msg=f"{store['name']} failed for '{query}': {type(ex).__name__}")
            return None
        ok = [p for p in products if p.url and p.price is not None and p.relevant
              and check_price(p.price, budget, what="search_result").allowed]
        good = [p for p in ok if p.price >= 0.4 * budget.target]
        best = max(good, key=lambda p: p.price) if good else (ok[0] if ok else None)
        ssp.output({"n_products": len(products), "best": best.model_dump() if best else None})
    if not best:
        return None
    image = ""
    try:
        s.execute(type="goto", url=urljoin(url, best.url))
        image = str(s.evaluate_js(_IMG_JS) or "").strip().strip('"')
        image = "" if image in ("null", "undefined") else image
    except Exception:
        pass
    return {"title": best.title, "price": float(best.price), "url": urljoin(url, best.url), "image": image,
            "how": f"scrape '{query}'"}


def _pretested(stores: list[dict], budget: Budget) -> tuple[dict, dict] | None:
    """Category's pre-tested products (checkout verified end to end) whose known total fits the budget."""
    fits = []
    for st in stores:
        for t in st["tested"]:
            price, total = float(t.get("price") or 0), float(t.get("total") or t.get("price") or 0)
            if price and total <= budget.target and check_price(price, budget, what="pretested").allowed:
                fits.append((total, st, t))
    if not fits:
        return None
    for total, st, t in sorted(fits, key=lambda x: -x[0]):
        if _claim(t["url"]):
            break
    else:
        return None
    return st, {"title": t["product"], "price": float(t["price"]), "url": t["url"], "image": "", "how": "pre-tested"}


def _make(store: dict, hit: dict, ev: Evidence, sid: str | None, tested: bool) -> Option:
    o = Option(title=hit["title"], price=hit["price"], currency="USD", store=store["name"], url=hit["url"],
               image=hit.get("image", ""), evidence=ev, notte_session_id=sid)
    o.checkout_tested = tested      # extra attribute (not in the contract): True = store passed checkout pre-test
    return o


def _one(idea: dict, budget: Budget, emit) -> Option | None:
    from notte_sdk import NotteClient
    ev = idea["evidence"] if isinstance(idea["evidence"], Evidence) else Evidence.from_dict(idea["evidence"])
    query, cat = idea["query"], idea.get("category", "other")
    curated = load_stores().get(cat, [])
    with tracing.span("search.idea", kind="tool", query=query, category=cat, max_price=budget.target,
                      evidence=ev.quote, curated=[c["name"] for c in curated]) as sp:
        s = NotteClient().Session(max_duration_minutes=SESSION_MINUTES, idle_timeout_minutes=3)
        t0 = time.time()
        s.start()
        try:
            viewer = getattr(getattr(s, "response", None), "viewer_url", None)
            emit("browser", session_id=s.session_id, viewer_url=viewer, query=query)
            # -1) web search found real product pages for THIS quote: open each, read live price + stock
            for url in idea.get("urls") or []:
                dom = _origin(url).split("//")[1]
                store = {"name": _store_name(dom), "search_url": f"https://{dom}/search?q={{q}}&type=product",
                         "platform": "shopify", "tested": [], "ship_est": OPEN_SHIP_EST, "curated": False}
                emit("log", msg=f"Checking {store['name']}: {url.split('/products/')[-1][:60]}")
                hit = _product_page(s, url, budget, emit)
                if hit:
                    opt = _make(store, hit, ev, s.session_id, False)
                    emit("log", msg=f"Found {opt.title[:60]} ${opt.price:.2f} at {opt.store} ({time.time()-t0:.0f}s)")
                    sp.output({"tier": "web_product", **hit, "store": store["name"]})
                    return opt
            # 0) open: the stores the idea model named for THIS gift (any Shopify shop; checkout not pre-tested)
            doms = [_origin(u).split("//")[1] for u in idea.get("urls") or []] + list(idea.get("stores") or [])
            for dom in list(dict.fromkeys(doms))[:4]:
                store = {"name": _store_name(dom), "search_url": f"https://{dom}/search?q={{q}}&type=product",
                         "platform": "shopify", "tested": [], "ship_est": OPEN_SHIP_EST, "curated": False}
                emit("log", msg=f"Searching {store['name']} for '{query}'")
                try:
                    s.execute(type="goto", url=_search_url(store, query))
                except Exception as ex:
                    emit("log", level="warn", msg=f"{store['name']} did not load: {type(ex).__name__}")
                    continue
                hit = _shopify_search(s, store, query, budget, emit)
                if hit:
                    if not hit.get("image"):
                        try:
                            s.execute(type="goto", url=hit["url"])
                            img = str(s.evaluate_js(_IMG_JS) or "").strip().strip('"')
                            hit["image"] = "" if img in ("null", "undefined") else img
                        except Exception:
                            pass
                    opt = _make(store, hit, ev, s.session_id, False)
                    emit("log", msg=f"Found {opt.title[:60]} ${opt.price:.2f} at {opt.store} ({time.time()-t0:.0f}s)")
                    sp.output({"tier": "open_store", **hit, "store": store["name"]})
                    return opt
            # 1) curated stores: live search (category-level match is enough)
            for store in curated:
                emit("log", msg=f"Searching {store['name']} for '{query}' (max ${budget.target:.0f} incl. ~${store['ship_est']:.0f} shipping)")
                try:
                    s.execute(type="goto", url=_search_url(store, query))
                except Exception as ex:
                    emit("log", level="warn", msg=f"{store['name']} did not load: {type(ex).__name__}")
                    continue
                hit = _shopify_search(s, store, query, budget, emit) if store.get("platform", "shopify") == "shopify" else None
                if hit is None and store.get("platform") != "shopify":
                    hit = _scrape_search(s, store, query, budget, emit)
                if hit:
                    if not hit.get("image"):
                        try:
                            s.execute(type="goto", url=hit["url"])
                            img = str(s.evaluate_js(_IMG_JS) or "").strip().strip('"')
                            hit["image"] = "" if img in ("null", "undefined") else img
                        except Exception:
                            pass
                    opt = _make(store, hit, ev, s.session_id, True)
                    emit("log", msg=f"Found {opt.title[:60]} ${opt.price:.2f} at {opt.store} ({time.time()-t0:.0f}s)")
                    sp.output({"tier": "curated_search", **hit, "store": store["name"]})
                    return opt
            # 2) pre-tested products of this category (checkout verified)
            pt = _pretested(curated, budget)
            if pt:
                store, hit = pt
                try:
                    s.execute(type="goto", url=hit["url"])
                    img = str(s.evaluate_js(_IMG_JS) or "").strip().strip('"')
                    hit["image"] = "" if img in ("null", "undefined") else img
                except Exception:
                    pass
                opt = _make(store, hit, ev, s.session_id, True)
                emit("log", msg=f"Using pre-tested {opt.title[:60]} ${opt.price:.2f} at {opt.store}")
                sp.output({"tier": "pretested", **hit, "store": store["name"]})
                return opt
            # 3) open web fallback (checkout not pre-tested). Off by default: live demo offers only stores
            #    whose checkout is known to finish. NF_TESTED_ONLY=0 turns it back on.
            if os.environ.get("NF_TESTED_ONLY", "1") != "0":
                emit("log", msg=f"No checkout-tested match for '{query}' within budget; dropping this idea")
                sp.output(None)
                return None
            for store in [DEFAULT_STORE] + FALLBACK_STORES:
                emit("log", msg=f"No curated match for '{query}'; trying {store['name']} (checkout not pre-tested)")
                hit = _scrape_search(s, store, query, budget, emit)
                if hit:
                    opt = _make(store, hit, ev, s.session_id, False)
                    sp.output({"tier": "web_fallback", **hit, "store": store["name"]})
                    return opt
            sp.output(None)
            return None
        finally:
            try:
                s.stop()
            except Exception:
                pass
            emit("browser", session_id=s.session_id, viewer_url=None, closed=True)


def search(ideas: list[dict], budget: Budget, emit=None) -> list[Option]:
    emit = emit or _noop_emit
    ideas = list(ideas)[:MAX_SESSIONS]
    with tracing.span("search.run", kind="tool", n_ideas=len(ideas), target=budget.target, cap=budget.cap) as sp:
        results: list[Option | None] = [None] * len(ideas)
        with _taken_lock:
            _taken.clear()
        # Deadline for the whole search: a slow idea is dropped instead of holding up every card.
        # Its thread still stops its Notte session in finally.
        deadline = time.time() + float(os.environ.get("NF_SEARCH_DEADLINE_S", "75"))
        ex = ThreadPoolExecutor(max_workers=MAX_SESSIONS)
        try:
            futs = [tracing.submit(ex, _one, idea, budget, emit) for idea in ideas]
            for i, f in enumerate(futs):
                try:
                    results[i] = f.result(timeout=max(0.1, deadline - time.time()))
                except TimeoutError:
                    emit("log", level="warn", msg=f"search for '{ideas[i].get('query')}' too slow; dropped")
                except Exception as e:
                    emit("log", level="warn", msg=f"search failed for '{ideas[i].get('query')}': {type(e).__name__}: {str(e)[:200]}")
        finally:
            ex.shutdown(wait=False)
        opts = [o for o in results if o is not None]
        # final guard pass (belt and braces): nothing over budget leaves this module
        opts = [o for o in opts if check_price(o.price, budget, what="option_final").allowed]
        # checkout-tested stores first (stable), so run.py's default pick lands on a store checkout can finish
        sp.output([{"title": o.title, "price": o.price, "store": o.store} for o in opts])
        return opts


if __name__ == "__main__":
    import argparse
    from dataclasses import asdict
    from nf.events import emit as _emit
    from nf.guard import budget_for
    from nf.ideas import ideas as make_ideas, load_evidence
    ap = argparse.ArgumentParser(); ap.add_argument("--friend", default="Megan"); ap.add_argument("--days-late", type=int, default=0)
    a = ap.parse_args()
    tracing.init()
    name, ev = load_evidence(a.friend)
    with tracing.run(name, step="search_only"):
        b = budget_for(a.days_late)
        ids = make_ideas(name, ev, b)
        for d in ids:
            _emit("log", msg=f"idea: {d['query']} [{d['category']}] <= ${d['max_price']:.0f} from \"{d['evidence'].quote}\"")
        opts = search(ids, b, _emit)
    print("\n=== OPTIONS ===")
    for o in opts:
        print(json.dumps({**asdict(o), "checkout_tested": getattr(o, "checkout_tested", None)}, ensure_ascii=False))
    tracing.shutdown()
