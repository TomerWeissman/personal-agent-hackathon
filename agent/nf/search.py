"""Ideas -> Options: one Notte session per idea (parallel, max 3), curated store first, web fallback.

search(ideas, budget, emit) -> list[Option]
Never checks out, never presses anything: it only loads public search pages and reads them.
Only viewer URLs are emitted (never debug_url / cdp_url). Sessions are always stopped.
"""
from __future__ import annotations
import json, os, re, time
from concurrent.futures import ThreadPoolExecutor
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


def load_stores() -> dict[str, list[dict]]:
    """stores.yaml -> {category: [{name, search_url with {q}}]}; tolerant of a few shapes."""
    try:
        data = yaml.safe_load(STORES_PATH.read_text()) or {}
    except Exception:
        return {}
    cats = data.get("categories", data)
    out: dict[str, list[dict]] = {}
    if isinstance(cats, dict):
        for cat, v in cats.items():
            items = v if isinstance(v, list) else (v.get("stores") if isinstance(v, dict) and "stores" in v else [v])
            stores = []
            for s in items or []:
                if isinstance(s, dict) and (s.get("search_url") or s.get("search")):
                    stores.append({"name": s.get("name") or s.get("store") or "store",
                                   "search_url": s.get("search_url") or s.get("search")})
            if stores:
                out[str(cat)] = stores
    return out


def _stores_for(category: str) -> list[dict]:
    st = load_stores()
    curated = st.get(category, [])
    seen, out = set(), []
    for s in curated + [DEFAULT_STORE] + FALLBACK_STORES:
        if s["name"] not in seen:
            seen.add(s["name"]); out.append(s)
    return out


def _search_url(store: dict, query: str) -> str:
    u = store["search_url"]
    return u.replace("{q}", quote_plus(query)).replace("{query}", quote_plus(query))


_IMG_JS = """(() => {
  const m = document.querySelector('meta[property="og:image"], meta[name="og:image"], meta[name="twitter:image"]');
  if (m && m.content) return m.content;
  const imgs = [...document.images].filter(i => i.naturalWidth >= 200 && i.src.startsWith('http'));
  imgs.sort((a, b) => b.naturalWidth * b.naturalHeight - a.naturalWidth * a.naturalHeight);
  return imgs.length ? imgs[0].src : '';
})()"""


def _pick(products: list[_Product], budget: Budget, base_url: str, query: str):
    """Guard every candidate; prefer relevant items between 40% and 100% of the target, highest first."""
    allowed = []
    for p in products:
        if not p.url or p.price is None or not p.relevant:
            continue
        v = check_price(p.price, budget, what="search_result")
        if v.allowed:
            p.url = urljoin(base_url, p.url)
            allowed.append(p)
    if not allowed:
        return None
    good = [p for p in allowed if p.price >= 0.4 * budget.target]
    pool = good or allowed
    return max(pool, key=lambda p: p.price) if good else pool[0]


def _one(idea: dict, budget: Budget, emit) -> Option | None:
    from notte_sdk import NotteClient
    ev = idea["evidence"] if isinstance(idea["evidence"], Evidence) else Evidence.from_dict(idea["evidence"])
    query, cat = idea["query"], idea.get("category", "other")
    with tracing.span("search.idea", kind="tool", query=query, category=cat, max_price=budget.target,
                      evidence=ev.quote) as sp:
        s = NotteClient().Session(max_duration_minutes=SESSION_MINUTES, idle_timeout_minutes=3)
        t0 = time.time()
        s.start()
        try:
            viewer = getattr(getattr(s, "response", None), "viewer_url", None)
            emit("browser", session_id=s.session_id, viewer_url=viewer, query=query)
            for store in _stores_for(cat):
                url = _search_url(store, query)
                emit("log", msg=f"Searching {store['name']} for '{query}' (max ${budget.target:.0f})")
                with tracing.span("search.store", kind="tool", store=store["name"], url=url, query=query) as ssp:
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
                        continue
                    best = _pick(products, budget, url, query)
                    ssp.output({"n_products": len(products), "best": best.model_dump() if best else None})
                if not best:
                    emit("log", msg=f"No in-budget match at {store['name']} for '{query}'")
                    continue
                image = ""
                try:
                    s.execute(type="goto", url=best.url)
                    image = str(s.evaluate_js(_IMG_JS) or "").strip().strip('"')
                    if image in ("null", "undefined"):
                        image = ""
                except Exception:
                    pass
                opt = Option(title=best.title, price=float(best.price), currency=best.currency or "USD",
                             store=store["name"], url=best.url, image=image, evidence=ev,
                             notte_session_id=s.session_id)
                emit("log", msg=f"Found {opt.title[:60]} ${opt.price:.2f} at {opt.store} ({time.time()-t0:.0f}s)")
                sp.output({"title": opt.title, "price": opt.price, "store": opt.store, "url": opt.url, "image": bool(image)})
                return opt
            sp.output(None)
            return None
        finally:
            try:
                s.stop()
            except Exception:
                pass


def search(ideas: list[dict], budget: Budget, emit=None) -> list[Option]:
    emit = emit or _noop_emit
    ideas = list(ideas)[:MAX_SESSIONS]
    with tracing.span("search.run", kind="tool", n_ideas=len(ideas), target=budget.target, cap=budget.cap) as sp:
        results: list[Option | None] = [None] * len(ideas)
        with ThreadPoolExecutor(max_workers=MAX_SESSIONS) as ex:
            futs = [tracing.submit(ex, _one, idea, budget, emit) for idea in ideas]
            for i, f in enumerate(futs):
                try:
                    results[i] = f.result()
                except Exception as e:
                    emit("error", msg=f"search failed for '{ideas[i].get('query')}': {type(e).__name__}: {str(e)[:200]}")
        opts = [o for o in results if o is not None]
        # final guard pass (belt and braces): nothing over budget leaves this module
        opts = [o for o in opts if check_price(o.price, budget, what="option_final").allowed]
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
        print(json.dumps(asdict(o), ensure_ascii=False))
    tracing.shutdown()
