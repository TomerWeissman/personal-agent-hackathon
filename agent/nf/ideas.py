"""Evidence -> 3 gift search ideas, each tied to one evidence line, priced under the budget.

ideas(friend, evidence: list[Evidence], budget) -> list[dict(query, category, max_price, evidence)]
"""
from __future__ import annotations
import json, os
from urllib.parse import urlsplit
from pathlib import Path

import yaml
from dotenv import load_dotenv

from nf import tracing
from nf.types import Budget, Evidence

load_dotenv(Path.home() / "hack" / ".env", override=False)
MODEL = os.environ.get("NF_IDEAS_MODEL", "gpt-4.1")
STORES_PATH = Path(__file__).with_name("stores.yaml")
DEFAULT_CATEGORIES = ["audio", "ramen_kitchen", "outdoor", "fitness", "soccer_fan", "music"]


def _store_cats() -> dict:
    try:
        data = yaml.safe_load(STORES_PATH.read_text()) or {}
        cats = data.get("categories", data)
        if isinstance(cats, dict) and cats:
            return cats
    except Exception:
        pass
    return {}


def categories() -> list[str]:
    return [str(k) for k in _store_cats().keys()] or DEFAULT_CATEGORIES


def catalog_hints() -> str:
    """One line per category: its stores and products known to check out (so queries match what they sell)."""
    lines = []
    for cat, stores in _store_cats().items():
        names, prods = [], []
        for st in stores or []:
            if isinstance(st, dict):
                names.append(st.get("name", ""))
                prods += [t.get("product", "") for t in st.get("tested", []) or [] if isinstance(t, dict)]
        lines.append(f"- {cat}: stores {', '.join(names)}; e.g. {'; '.join(prods[:4])}")
    return "\n".join(lines)


_KEYWORDS = {"ramen_kitchen": ["ramen", "noodle", "japan", "cook", "kitchen", "bowl", "food", "bak"],
             "outdoor": ["hike", "hiking", "outdoor", "camp", "beach", "trail", "mountain", "sock", "hat"],
             "audio": ["music", "earbud", "headphone", "podcast", "audio", "speaker"],
             "music": ["album", "vinyl", "band", "concert", "record", "cd", "song"],
             "fitness": ["gym", "yoga", "run", "workout", "fitness", "pilates", "lift"],
             "soccer_fan": ["soccer", "football", "world cup", "fifa", "belgium", "jersey", "match"]}


def guess_category(text: str, cats: list[str]) -> str | None:
    t = (text or "").lower()
    best, hits = None, 0
    for c in cats:
        n = sum(k in t for k in _KEYWORDS.get(c, [c.replace("_", " ")]))
        if n > hits:
            best, hits = c, n
    return best


SYSTEM = """You pick birthday gifts for a friend of the user. You get numbered evidence lines quoted from the friend's own chat messages.
Return JSON: {"ideas": [{"evidence_index": int, "query": str, "category": str, "why": str}, ...]} with EXACTLY 3 ideas.
Rules:
- Each idea uses a DIFFERENT evidence line (evidence_index refers to the numbered list). Prefer the most specific, gift-worthy lines; skip vague lines like "yess".
- category: MUST be one of the allowed categories (each maps to curated stores, listed below with products they sell). Never invent a category. If an evidence line fits no category, pick a different evidence line instead.
- query: 1-3 words that the category's stores' search box will match (e.g. "noodle bowl", "hiking socks", "earbuds", "yoga block", "scarf", "CD"). A physical product that ships, not gift cards, experiences or travel.
- The product must be easy to find for well under the max price in USD (shipping is added on top).
- why: one short sentence linking the gift to the quote."""


SYSTEM_OPEN = """You pick birthday gifts for a friend of the user. You get numbered evidence lines quoted from the friend's own chat messages.
The gifts must be TRULY tailored to THIS person: each one should only make sense for someone who said that exact line. Use the
specifics they mention (a place, team, food, hobby, brand, trip, thing they lack or broke). Never generic gifts (mugs, candles,
socks, gift cards, chocolates) unless the quote itself is about that.
First read ALL the quotes together and think about who this person is. Every idea must be something a friend would be
delighted to unwrap on their birthday: personal, fun or meaningful, never a chore item, never awkward.
Return JSON: {"ideas": [{"evidence_index": int, "product": str, "query": str, "stores": [str, ...], "why": str}, ...]} with EXACTLY N_IDEAS ideas
(if there are fewer good evidence lines than that, return fewer).
Rules:
- Each idea uses a DIFFERENT evidence line. Prefer the most specific, gift-worthy lines.
- product: the specific physical product you'd buy (e.g. "Tonkotsu ramen kit with chashu seasoning").
- query: 1-3 plain words the store's own search box will match (e.g. "ramen kit", "trail running vest", "Arsenal scarf").
- stores: 4 web domains (e.g. "shop.example.com") of real online shops that sell this, run on Shopify, and ship in the US.
  Prefer independent brands and specialty shops (their own Shopify store). Never Amazon, Target, Walmart, Etsy, eBay or big-box sites.
- The product must sell for well under the max price in USD (shipping is added on top). It ships; no experiences or travel.
- why: one short sentence linking the gift to the quote."""


WEB_MODEL = os.environ.get("NF_WEB_MODEL", "gpt-4.1")
WEB_PROMPT = """You are shopping on the web for a birthday gift for {friend}. The gift must be as tailored as possible: it should
only make sense for someone who said this, in their own chat with the user ({date}):
  "{quote}"
Gift direction: {product} (why: {why}).
{profile}
It is for their BIRTHDAY: something they'd be delighted to unwrap, not a chore item.
Search the web and find 6 REAL products that fit this person specifically (use the exact places, foods, teams, hobbies, brands
they mention). Each must be sold on the maker's or a specialty shop's OWN website running on Shopify (product URLs look like
https://<shop>/products/<handle>), in stock, shipping to the US, priced at most ${max_item:.0f} USD. Never Amazon, Etsy, eBay,
Target, Walmart or big-box sites. No gift cards, experiences or travel.
Only list products whose page you actually found in your search results (never guess a URL).
Reply with ONLY a JSON object, no prose: {{"products": [{{"name": str, "url": str, "price": number, "why": str}}, ...]}}"""


def _web_find(friend: str, idea: dict, budget: Budget, profile: str = "") -> list[dict]:
    """One web search per idea: real product pages for THIS quote. Returns [{name, url, price, why}]."""
    import re as _re
    from openai import OpenAI
    e = idea["evidence"]
    prompt = WEB_PROMPT.format(friend=friend, date=e.date, quote=e.quote, product=idea.get("product") or idea["query"],
                               why=idea.get("why", ""), max_item=max(5.0, budget.target - 10),
                               profile=f"More about {friend}: {profile}" if profile else "")
    with tracing.span("ideas.web_search", kind="llm", model=WEB_MODEL, quote=e.quote, direction=idea.get("product")) as sp:
        r = OpenAI().responses.create(model=WEB_MODEL, tools=[{"type": "web_search_preview"}], input=prompt)
        txt = r.output_text or ""
        m = _re.search(r"\{.*\}", txt, _re.S)
        try:
            prods = json.loads(m.group(0)).get("products", []) if m else []
        except Exception:
            prods = []
        # only shops the search actually visited (cited sources), never a URL the model made up
        cited = set()
        for item in getattr(r, "output", []) or []:
            for part in getattr(item, "content", None) or []:
                for an in getattr(part, "annotations", None) or []:
                    u = getattr(an, "url", "") or ""
                    if u:
                        cited.add((urlsplit(u).hostname or "").lower().removeprefix("www."))
        out = []
        for p in prods:
            url = str(p.get("url", "")).split("?")[0].split("#")[0]
            host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
            if cited and host not in cited:
                continue
            if "/products/" in url and url.startswith("https://") and not any(
                    b in url for b in ("amazon.", "etsy.", "ebay.", "target.", "walmart.")):
                out.append({"name": str(p.get("name", ""))[:120], "url": url, "price": p.get("price"), "why": p.get("why", "")})
        sp.output(out)
        return out[:6]


def _with_web(friend: str, out: list[dict], budget: Budget, profile: str = "") -> list[dict]:
    """Adds 'urls' (real product pages found by web search) to each idea, searches run in parallel."""
    if os.environ.get("NF_WEB_SEARCH", "1") == "0" or not out:
        return out
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=len(out)) as ex:
        futs = [tracing.submit(ex, _web_find, friend, d, budget, profile) for d in out]
        for d, f in zip(out, futs):
            try:
                found = f.result(timeout=float(os.environ.get("NF_WEB_SEARCH_TIMEOUT_S", "60")))
            except Exception:
                found = []
            d["urls"] = [p["url"] for p in found]
            d["web"] = found
    return out


def _open_ideas(friend: str, evidence: list[Evidence], budget: Budget, n: int, sp, profile: str = "") -> list[dict]:
    """No fixed categories: a specific product + candidate Shopify stores per evidence line."""
    from openai import OpenAI
    lines = "\n".join(f"{i}. [{e.date}] {e.sender}: \"{e.quote}\" (angle: {e.gift_angle})" for i, e in enumerate(evidence))
    user = (f"Friend: {friend}\nMax price per gift: ${budget.target:.0f} USD (hard cap ${budget.cap:.0f})\n"
            + (f"\nWho {friend} is (from the whole chat):\n{profile}\n" if profile else "") + f"\nEvidence:\n{lines}")
    r = OpenAI().chat.completions.create(
        model=MODEL, temperature=0.5, response_format={"type": "json_object"},
        messages=[{"role": "system", "content": SYSTEM_OPEN.replace("N_IDEAS", str(n))}, {"role": "user", "content": user}])
    raw = json.loads(r.choices[0].message.content).get("ideas", [])
    cats, out, used = categories(), [], set()
    for it in raw:
        try:
            idx = int(it["evidence_index"])
        except Exception:
            continue
        q = str(it.get("query", "")).strip()
        if idx in used or not (0 <= idx < len(evidence)) or not q:
            continue
        used.add(idx)
        stores = [str(d).strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0]
                  for d in (it.get("stores") or []) if str(d).strip()]
        stores = [d for d in stores if "." in d and not any(b in d for b in ("amazon.", "target.", "walmart.", "etsy.", "ebay."))]
        e = evidence[idx]
        out.append({"query": q, "product": str(it.get("product", "")).strip(), "stores": stores[:4],
                    # curated category only as a fallback if none of the open stores has it
                    "category": guess_category(f"{q} {e.quote} {e.gift_angle}", cats) or "other",
                    "max_price": float(budget.target), "evidence": e, "why": it.get("why", "")})
        if len(out) == n:
            break
    sp.output([{"query": d["query"], "product": d["product"], "stores": d["stores"], "evidence": d["evidence"].quote}
               for d in out])
    return out


def _fallback(evidence: list[Evidence], budget: Budget, cats: list[str], n: int = 3) -> list[dict]:
    """Keyword mapping; evidence lines that fit no category are skipped."""
    out = []
    for e in evidence:
        cat = guess_category(f"{e.quote} {e.gift_angle}", cats)
        if not cat:
            continue
        q = (e.gift_angle or e.quote).split(",")[0].strip()[:40]
        out.append({"query": q, "category": cat, "max_price": budget.target, "evidence": e, "why": "fallback mapping"})
        if len(out) >= n:
            break
    return out


def ideas(friend: str, evidence: list[Evidence], budget: Budget, n: int = 3) -> list[dict]:
    evidence = [e if isinstance(e, Evidence) else Evidence.from_dict(e) for e in evidence]
    cats = categories()
    with tracing.span("ideas.generate", kind="llm", friend=friend, model=MODEL, budget_target=budget.target,
                      n_evidence=len(evidence)) as sp:
        if not evidence:
            sp.output({"ideas": [], "reason": "no evidence"})
            return []
        if os.environ.get("NF_IDEAS_MODE", "open") == "open":
            try:
                out = _open_ideas(friend, evidence, budget, n, sp)
                if out:
                    return _with_web(friend, out, budget)
            except Exception as ex:
                sp.set(open_error=f"{type(ex).__name__}: {ex}"[:300])
        lines = "\n".join(f"{i}. [{e.date}] {e.sender}: \"{e.quote}\" (angle: {e.gift_angle})" for i, e in enumerate(evidence))
        user = (f"Friend: {friend}\nMax price per gift: ${budget.target:.0f} USD (hard cap ${budget.cap:.0f})\n"
                f"Allowed categories: {', '.join(cats)}\nCategory stores and products:\n{catalog_hints()}\n\nEvidence:\n{lines}")
        try:
            from openai import OpenAI
            r = OpenAI().chat.completions.create(
                model=MODEL, temperature=0.4, response_format={"type": "json_object"},
                messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}])
            raw = json.loads(r.choices[0].message.content).get("ideas", [])
        except Exception as ex:
            sp.set(error=f"{type(ex).__name__}: {ex}"[:300])
            out = _fallback(evidence, budget, cats, n)
            sp.output([{k: (v.quote if k == "evidence" else v) for k, v in d.items()} for d in out])
            return out
        out, used = [], set()
        for it in raw:
            try:
                idx = int(it["evidence_index"])
            except Exception:
                continue
            if idx in used or not (0 <= idx < len(evidence)) or not str(it.get("query", "")).strip():
                continue
            used.add(idx)
            cat = it.get("category")
            if cat not in cats:
                cat = guess_category(f"{it.get('query','')} {evidence[idx].quote} {evidence[idx].gift_angle}", cats)
                if not cat:
                    continue
            out.append({"query": str(it["query"]).strip(), "category": cat, "max_price": float(budget.target),
                        "evidence": evidence[idx], "why": it.get("why", "")})
            if len(out) == n:
                break
        # top up from unused evidence if the model returned fewer than n
        for i, e in enumerate(evidence):
            if len(out) >= n:
                break
            if i not in used:
                out += [d | {"why": "top-up"} for d in _fallback([e], budget, cats, 1)]
        sp.output([{"query": d["query"], "category": d["category"], "max_price": d["max_price"],
                    "evidence": d["evidence"].quote, "evidence_date": d["evidence"].date} for d in out])
        return out


def load_evidence(friend: str) -> tuple[str, list[Evidence]]:
    """Load ~/hack-settings/evidence/<first name>.json -> (full name, evidence list)."""
    p = Path.home() / "hack-settings" / "evidence" / f"{friend.split()[0].lower()}.json"
    d = json.loads(p.read_text())
    sigs = d.get("signals", d if isinstance(d, list) else [])
    ev = [Evidence.from_dict(s) for s in sigs if s.get("verified", True)]
    return d.get("friend", friend) if isinstance(d, dict) else friend, ev


if __name__ == "__main__":
    import argparse
    from nf.guard import budget_for
    ap = argparse.ArgumentParser(); ap.add_argument("--friend", default="Megan"); ap.add_argument("--days-late", type=int, default=0)
    a = ap.parse_args()
    tracing.init()
    name, ev = load_evidence(a.friend)
    with tracing.run(name, step="ideas_only"):
        res = ideas(name, ev, budget_for(a.days_late))
    for d in res:
        print(json.dumps({**d, "evidence": d["evidence"].__dict__}, ensure_ascii=False))
    tracing.shutdown()
