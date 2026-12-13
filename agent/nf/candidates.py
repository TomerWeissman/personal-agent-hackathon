"""Find many gift candidates for THIS friend, rehearse checkout on every one in parallel, keep the best 3.

find(friend, evidence, budget, emit, step) -> list[Option]
  1. ideas: the friend's own quotes -> up to 5 specific birthday gift directions (nf.ideas._open_ideas)
  2. web search per direction -> real product pages on the shops' own (Shopify) sites (nf.ideas._with_web)
  3. quick read of each page's live price + stock (Shopify /products/<handle>.js), budget fit
  4. checkout rehearsal on every survivor, each in its own Notte browser, in parallel: product -> cart -> checkout ->
     address -> totals -> card boxes filled with the saved test card -> stop. Pay is never pressed (same locks as nf.checkout).
  5. a judge ranks the ones whose checkout went through for birthday fit; the top 3 (different quotes first) become cards.
Env: NF_REHEARSE_PARALLEL (5), NF_REHEARSE_MAX (16), NF_REHEARSE_DEADLINE_S (210), NF_IDEAS_N (5).
"""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from urllib.parse import urlsplit

from nf import tracing
from nf.guard import check_price
from nf.types import Budget, Evidence, Option

SHIP_EST = float(os.environ.get("NF_OPEN_SHIP_EST", "10"))
BLOCKED = ("amazon.", "etsy.", "ebay.", "target.", "walmart.")


def _store_name(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    for p in ("www.", "shop.", "store."):
        host = host.removeprefix(p)
    base = host.split(".")[0]
    return base[:1].upper() + base[1:]


def _product_json(url: str) -> dict | None:
    """Live title/price/stock/image from the store itself (Shopify product JSON). None if not a Shopify product."""
    import httpx
    try:
        r = httpx.get(url.rstrip("/") + ".js", timeout=8, follow_redirects=True,
                      headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"})
        if r.status_code in (404, 410):
            return None                      # definitely not a product page
        if r.status_code != 200:
            return {"unknown": True}         # rate limit / bot wall: let the checkout rehearsal decide
        p = r.json()
    except Exception:
        return {"unknown": True}
    var = next((v for v in p.get("variants") or [] if v.get("available")), None)
    if not var:
        return None
    img = p.get("featured_image") or ((p.get("images") or [""])[0])
    if isinstance(img, str) and img.startswith("//"):
        img = "https:" + img
    return {"title": p.get("title", ""), "price": float(var.get("price", 0)) / 100, "image": img or ""}


JUDGE = """You choose birthday gifts for {friend}. Below are quotes from {friend}'s own chat messages, then candidate products
whose checkout was verified to work. Score each candidate 1-10 for how much {friend} would be delighted to get it AS A BIRTHDAY
GIFT from a friend, given what they said. High: clearly tailored to something specific they said, thoughtful, giftable, fun.
Low: generic, a chore item, odd or awkward as a gift, only loosely related to the quote, or a product that doesn't match its quote.
Return JSON: {{"scores": [{{"i": int, "score": int, "why": "one short sentence a friend would say about why it suits {friend}"}}]}}"""


def _judge(friend: str, evidence: list[Evidence], cands: list[dict], profile: str = "") -> list[dict]:
    from openai import OpenAI
    quotes = "\n".join(f"- [{e.date}] \"{e.quote}\"" for e in evidence)
    items = "\n".join(f"{i}. {c['opt'].title} · {c['opt'].store} · ${c['total']:.2f} total · for the quote \"{c['opt'].evidence.quote}\""
                      for i, c in enumerate(cands))
    with tracing.span("candidates.judge", kind="llm", n=len(cands)) as sp:
        try:
            r = OpenAI().chat.completions.create(
                model=os.environ.get("NF_JUDGE_MODEL", "gpt-4.1"), temperature=0, response_format={"type": "json_object"},
                messages=[{"role": "system", "content": JUDGE.format(friend=friend)},
                          {"role": "user", "content": (f"Who {friend} is:\n{profile}\n\n" if profile else "")
                                                            + f"Quotes:\n{quotes}\n\nCandidates:\n{items}"}])
            scores = {int(s["i"]): s for s in json.loads(r.choices[0].message.content).get("scores", [])}
        except Exception as ex:
            sp.set(error=f"{type(ex).__name__}: {ex}"[:300])
            scores = {}
        for i, c in enumerate(cands):
            s = scores.get(i, {})
            c["score"], c["why"] = int(s.get("score", 5)), str(s.get("why", ""))
        sp.output([{"title": c["opt"].title, "store": c["opt"].store, "score": c["score"], "why": c["why"]} for c in cands])
    return cands


def _rehearse(opt: Option, budget: Budget, emit) -> dict:
    """Full checkout path up to the filled card, Pay never pressed. Only browser tiles + one summary line reach the screen."""
    from nf.checkout import checkout
    label = f"{opt.store} · {opt.title[:32]}"

    def quiet(kind, **data):
        if kind == "browser":
            emit("browser", **{**data, "query": label})

    t0 = time.time()
    r = checkout(opt, budget, emit=quiet, hold_s=0)
    ok = r.status == "paid_test_mode"
    reason = (r.proof or {}).get("reason") or r.status
    sub = (r.proof or {}).get("subtotal")
    if ok and sub:
        opt.price = float(sub)           # the price the store itself showed at checkout
    emit("log", level=None if ok else "warn",
         msg=(f"✓ {label}: checkout works, total ${r.total:.2f} ({time.time()-t0:.0f}s)" if ok
              else f"✗ {label}: {str(reason)[:90]}"))
    return {"opt": opt, "ok": ok, "total": r.total, "reason": reason}


def find(friend: str, evidence: list[Evidence], budget: Budget, emit, step=None) -> list[Option]:
    from nf import ideas as ideas_mod
    step = step or (lambda n, title, **k: emit("step", n=n, title=title, **k))
    evidence = [e if isinstance(e, Evidence) else Evidence.from_dict(e) for e in evidence]
    profile = ""
    try:
        from nf import evidence as ev_mod
        profile = ev_mod.LAST_PROFILE.get("profile") or ""
    except Exception:
        pass
    if profile:
        emit("log", msg=f"profile: {profile[:160]}")
    with tracing.span("candidates.find", kind="tool", friend=friend, budget=budget.target) as root:
        # 1-2. gift directions from the friend's own quotes, then web search for real product pages
        with tracing.span("ideas.open", kind="llm") as sp:
            directions = ideas_mod._open_ideas(friend, evidence, budget, int(os.environ.get("NF_IDEAS_N", "5")), sp, profile)
        for d in directions:
            emit("log", msg=f"idea: {d.get('product') or d['query']}  ← \"{d['evidence'].quote[:70]}\"")
        emit("log", msg=f"Searching the web for {len(directions)} ideas…")
        directions = ideas_mod._with_web(friend, directions, budget, profile)

        # 3. live price + stock from each store; keep what fits the budget
        seen, pool = set(), []
        for d in directions:
            for p in d.get("web") or []:
                url = p["url"]
                if url in seen or any(b in url for b in BLOCKED):
                    continue
                seen.add(url)
                pool.append((d, p))
        with ThreadPoolExecutor(max_workers=3) as ex:
            live = list(ex.map(lambda dp: _product_json(dp[1]["url"]), pool))
        cands = []
        for (d, p), j in zip(pool, live):
            if not j:
                continue
            if j.get("unknown"):
                try:
                    j = {"title": p.get("name") or p["url"].rsplit("/", 1)[-1].replace("-", " "),
                         "price": float(p.get("price") or 0), "image": ""}
                except Exception:
                    continue
                if not j["price"]:
                    continue
            if not check_price(j["price"], budget, what="candidate").allowed or j["price"] + SHIP_EST > budget.target:
                continue
            ev = d["evidence"]
            ev = Evidence(quote=ev.quote, date=ev.date, sender=ev.sender, kind=ev.kind, msg_id=ev.msg_id,
                          gift_angle=d.get("why") or ev.gift_angle)
            cands.append(Option(title=j["title"], price=j["price"], currency="USD", store=_store_name(p["url"]),
                                url=p["url"], image=j["image"], evidence=ev))
        # round-robin across quotes so every idea gets rehearsed
        by_q: dict[str, list[Option]] = {}
        for o in cands:
            by_q.setdefault(o.evidence.quote, []).append(o)
        order, i = [], 0
        while any(i < len(v) for v in by_q.values()):
            order += [v[i] for v in by_q.values() if i < len(v)]
            i += 1
        order = order[:int(os.environ.get("NF_REHEARSE_MAX", "16"))]
        emit("log", msg=f"{len(pool)} products found, {len(cands)} in stock and in budget; rehearsing checkout on {len(order)}")
        root.set(n_found=len(pool), n_fit=len(cands), n_rehearsed=len(order))
        if not order:
            root.output([])
            return []

        # 4. checkout rehearsal on every candidate, in parallel
        step(4, f"Rehearsing checkout on {len(order)} products")
        deadline = time.time() + float(os.environ.get("NF_REHEARSE_DEADLINE_S", "210"))
        ex = ThreadPoolExecutor(max_workers=int(os.environ.get("NF_REHEARSE_PARALLEL", "5")))
        results = []
        try:
            futs = [tracing.submit(ex, _rehearse, o, budget, emit) for o in order]
            for o, f in zip(order, futs):
                try:
                    results.append(f.result(timeout=max(0.1, deadline - time.time())))
                except TimeoutError:
                    emit("log", level="warn", msg=f"✗ {o.store}: rehearsal too slow; dropped")
                except Exception as e:
                    emit("log", level="warn", msg=f"✗ {o.store}: {type(e).__name__}")
        finally:
            ex.shutdown(wait=False)
        passed = [r for r in results if r["ok"]]
        emit("log", msg=f"{len(passed)} of {len(order)} checkouts work")
        if not passed:
            root.output([])
            return []

        # 5. rank for birthday fit; top 3, different quotes first
        _judge(friend, evidence, passed, profile)
        passed.sort(key=lambda c: (-c["score"], c["total"]))
        top, used = [], set()
        for c in passed:
            if c["opt"].evidence.quote not in used and c["score"] >= 5:
                top.append(c); used.add(c["opt"].evidence.quote)
            if len(top) == 3:
                break
        for c in passed:
            if len(top) == 3:
                break
            if c not in top and c["score"] >= 8:   # a second gift for the same quote only if it's really good
                top.append(c)
        out = []
        for c in top:
            o = c["opt"]
            if c["why"]:
                o.evidence.gift_angle = c["why"]
            o.checkout_tested = True
            out.append(o)
            emit("log", msg=f"pick: {o.title[:50]} · {o.store} · score {c['score']}/10 · {c['why'][:80]}")
        root.output([{"title": o.title, "store": o.store, "price": o.price, "url": o.url} for o in out])
        return out
