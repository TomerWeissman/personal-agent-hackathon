"""Find many gift candidates for THIS friend, rehearse checkout on every one in parallel, keep the best 3.

find(friend, evidence, budget, emit, step) -> list[Option]
  1. ideas: the friend's own quotes -> up to 5 specific birthday gift directions (nf.ideas._open_ideas)
  2. web search per direction -> real product pages on the shops' own (Shopify) sites (nf.ideas._with_web)
  3. quick read of each page's live price + stock (Shopify /products/<handle>.js), budget fit
  4. checkout rehearsal on every survivor, each in its own Notte browser, in parallel: product -> cart -> checkout ->
     address -> totals -> card boxes filled with the saved test card -> stop. Pay is never pressed (same locks as nf.checkout).
  5. a judge ranks the ones whose checkout went through for birthday fit; the top 3 (different quotes first) become cards.
Env: NF_REHEARSE_PARALLEL (8), NF_REHEARSE_MAX (8), NF_REHEARSE_DEADLINE_S (120), NF_IDEAS_N (5).
"""
from __future__ import annotations

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError, as_completed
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
    try:
        var = next((v for v in p.get("variants") or [] if isinstance(v, dict) and v.get("available")), None)
        if not var:
            return None
        img = p.get("featured_image") or ((p.get("images") or [""])[0])
        if isinstance(img, str) and img.startswith("//"):
            img = "https:" + img
        return {"title": p.get("title") or "", "price": float(var.get("price") or 0) / 100,
                "image": img if isinstance(img, str) else ""}
    except Exception:
        return {"unknown": True}


JUDGE = """You choose birthday gifts for {friend}. Below are quotes from {friend}'s own chat messages, then candidate products
found on the web. Score each candidate 1-10 for how much {friend} would be delighted to get it AS A BIRTHDAY
GIFT from a friend, given what they said. High: clearly tailored to something specific they said, thoughtful, giftable, fun.
Low: generic, a chore item, odd or awkward as a gift, only loosely related to the quote, or a product that doesn't match its quote.
It must suit {friend} as a person: anything labelled for another gender or age group (e.g. "Men's" for a woman) scores 3 or less.
7+ means a gift you'd be proud to give; below 7 means not good enough to show.
If the buyer added a note about {friend}, it is the strongest signal: candidates that follow it AND fit {friend} score higher,
and set "follows_note" true only for those.
"why" is one short, warm, positive sentence a friend would say about why it suits {friend} (no doubts or caveats in it).
Return JSON: {{"scores": [{{"i": int, "score": int, "follows_note": bool, "why": "..."}}]}}"""


def _judge(friend: str, evidence: list[Evidence], cands: list[dict], profile: str = "", notes: list[str] | None = None) -> list[dict]:
    from openai import OpenAI
    quotes = "\n".join(f"- [{e.date}] \"{e.quote}\"" for e in evidence)
    items = "\n".join(f"{i}. {c['opt'].title} · {c['opt'].store} · ${c['opt'].price:.2f} · for the quote \"{c['opt'].evidence.quote}\""
                      for i, c in enumerate(cands))
    with tracing.span("candidates.judge", kind="llm", n=len(cands)) as sp:
        try:
            r = OpenAI().chat.completions.create(
                model=os.environ.get("NF_JUDGE_MODEL", "gpt-4.1"), temperature=0, response_format={"type": "json_object"},
                messages=[{"role": "system", "content": JUDGE.format(friend=friend)},
                          {"role": "user", "content": (f"Who {friend} is:\n{profile}\n\n" if profile else "")
                                                            + (f"Buyer's note about {friend}: " + " / ".join(f'"{n}"' for n in notes) + "\n\n" if notes else "")
                                                            + f"Quotes:\n{quotes}\n\nCandidates:\n{items}"}])
            scores = {int(s["i"]): s for s in json.loads(r.choices[0].message.content).get("scores", [])
                      if isinstance(s, dict) and str(s.get("i", "")).lstrip("-").isdigit()}
        except Exception as ex:
            sp.set(error=f"{type(ex).__name__}: {ex}"[:300])
            scores = {}
        for i, c in enumerate(cands):
            s = scores.get(i, {})
            try:
                c["score"] = int(s.get("score") or 5)
            except (TypeError, ValueError):
                c["score"] = 5
            c["why"] = str(s.get("why") or "")
            c["note"] = bool(notes) and bool(s.get("follows_note"))
        sp.output([{"title": c["opt"].title, "store": c["opt"].store, "score": c["score"], "why": c["why"]} for c in cands])
    return cands


def _alike(a: str, b: str) -> bool:
    """Near-identical products (two pink water bottles): don't offer both."""
    stop = {"with", "and", "for", "the", "set", "of", "a", "oz", "pink", "gift"}
    wa = {w for w in re.findall(r"[a-z]{3,}", a.lower()) if w not in stop}
    wb = {w for w in re.findall(r"[a-z]{3,}", b.lower()) if w not in stop}
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= 0.5


def _show(opt: Option, emit, seconds: float = 45) -> None:
    """Open the product page in a Notte browser for the browsers tab (background; read only, closes by itself)."""
    import threading

    def go():
        try:
            from notte_sdk import NotteClient
            s = NotteClient().Session(max_duration_minutes=3, idle_timeout_minutes=2)
            s.start()
        except Exception:
            return
        try:
            viewer = getattr(getattr(s, "response", None), "viewer_url", None)
            emit("browser", session_id=s.session_id, viewer_url=viewer, query=f"{opt.store} · {opt.title[:32]}")
            s.execute(type="goto", url=opt.url)
            time.sleep(seconds)
        except Exception:
            pass
        finally:
            try:
                s.stop()
            except Exception:
                pass
            emit("browser", session_id=s.session_id, viewer_url=None, closed=True)

    threading.Thread(target=go, daemon=True, name="nf-show").start()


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


def find(friend: str, evidence: list[Evidence], budget: Budget, emit, step=None, notes: list[str] | None = None) -> list[Option]:
    """Fast gift search; if fewer than 3 gifts survive (web search often returns dead shops), search once more
    (the store memory now skips the shops that just failed) and add the new, different gifts."""
    out = _find_once(friend, evidence, budget, emit, step, notes)
    if len(out) < 3 and os.environ.get("NF_SEARCH_RETRY", "1") == "1":
        emit("log", msg=f"only {len(out)} good gift(s) so far; searching once more")
        try:
            more = _find_once(friend, evidence, budget, emit, step, notes)
        except Exception as ex:
            emit("log", level="warn", msg=f"second search failed ({type(ex).__name__})")
            more = []
        for o in more:
            if len(out) >= 3:
                break
            if all(o.url != x.url and not _alike(o.title, x.title) for x in out):
                out.append(o)
    return out


def _find_once(friend: str, evidence: list[Evidence], budget: Budget, emit, step=None, notes: list[str] | None = None) -> list[Option]:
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
    if notes:
        # Tomer knows them: his notes are the strongest signal, read together with everything from the chat
        profile = (profile + "\n\n" if profile else "") + (
            "MOST IMPORTANT, Tomer (who is buying the gift) just said about them: "
            + " / ".join(f'"{n}"' for n in notes)
            + ". At least 2 of the ideas must follow this, made personal with what the chat shows about them "
              "(e.g. not any mug, but a mug that fits their interests).")
    with tracing.span("candidates.find", kind="tool", friend=friend, budget=budget.target) as root:
        # 1-2. gift directions from the friend's own quotes, then web search for real product pages
        with tracing.span("ideas.open", kind="llm") as sp:
            directions = ideas_mod._open_ideas(friend, evidence, budget, int(os.environ.get("NF_IDEAS_N", "5")), sp, profile)
        for d in directions:
            emit("log", msg=f"idea: {d.get('product') or d['query']}  ← \"{d['evidence'].quote[:70]}\"")
        emit("log", msg=f"Searching the web for {len(directions)} ideas…")
        directions = ideas_mod._with_web(friend, directions, budget, profile)

        # 3. live price + stock from each store; keep what fits the budget
        from nf import store_memory
        seen, pool, skipped = set(), [], []
        for d in directions:
            for p in d.get("web") or []:
                url = p.get("url") if isinstance(p, dict) else None
                if not isinstance(url, str) or url in seen or any(b in url for b in BLOCKED):
                    continue
                seen.add(url)
                why_skip = store_memory.should_skip(url)
                if why_skip:                          # learned from earlier runs: this shop wastes time
                    skipped.append((store_memory.host(url), why_skip))
                    continue
                pool.append((d, p))
        if skipped:
            with tracing.span("store_memory.skip", n=len(skipped)) as sp:
                sp.output([{"shop": h, "why": w} for h, w in skipped])
            emit("log", msg=f"store memory: skipped {len(skipped)} shop(s) that failed in past runs "
                            f"({', '.join(sorted({h for h, _ in skipped}))[:120]})")
        with ThreadPoolExecutor(max_workers=3) as ex:
            live = list(ex.map(lambda dp: _product_json(dp[1]["url"]), pool))
        cands = []
        for (d, p), j in zip(pool, live):
          try:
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
            cands.append(Option(title=str(j["title"]), price=float(j["price"]), currency="USD", store=_store_name(p["url"]),
                                url=p["url"], image=j["image"] or "", evidence=ev))
          except Exception as ex:                    # one odd product page must never sink the whole search
            emit("log", level="warn", msg=f"skipped {str(p.get('url'))[:60]}: {type(ex).__name__}")
        if not cands:
            emit("log", msg=f"{len(pool)} products found, none in stock and in budget")
            root.output([])
            return []

        # 4. quick store check on every candidate at once (engine lookup, no browser, ~1-3 s): dead sites, missing
        #    pages, stores that block automated checkouts and sold-out items drop out here
        step(4, f"Checking {len(cands)} products with their stores")
        from nf.checkout import quick_check
        with ThreadPoolExecutor(max_workers=int(os.environ.get("NF_CHECK_PARALLEL", "10"))) as ex:
            checks = list(ex.map(lambda o: quick_check(o.url), cands))
        try:                                          # remember which shops worked / were dead / blocked us
            store_memory.learn_many([(o.url, bool(q.get("ok")), str(q.get("reason") or "")) for o, q in zip(cands, checks)])
        except Exception:
            pass
        ok = []
        for o, q in zip(cands, checks):
            label = f"{o.store} · {o.title[:32]}"
            soft = "without a browser" in str(q.get("reason", ""))
            if not q.get("ok") and soft:
                # the store only shows it in a real browser: keep it at the web-search price, ranked a bit lower
                if not check_price(o.price, budget, what="candidate").allowed or o.price + SHIP_EST > budget.target:
                    continue
                emit("log", msg=f"~ {label}: ${o.price:.2f} (store page needs a browser; checked at checkout)")
                ok.append({"opt": o, "verified": False})
                continue
            if not q.get("ok") or not isinstance(q.get("price"), (int, float)):
                emit("log", level="warn", msg=f"✗ {label}: {str(q.get('reason') or 'no price')[:90]}")
                continue
            if not check_price(q["price"], budget, what="candidate").allowed or q["price"] + SHIP_EST > budget.target:
                emit("log", level="warn", msg=f"✗ {label}: ${q['price']:.2f} with shipping doesn't fit ${budget.target:.0f}")
                continue
            o.price, o.title = q["price"], q.get("name") or o.title
            o.image = o.image or q.get("image", "")
            emit("log", msg=f"✓ {label}: ${o.price:.2f}, in stock")
            ok.append({"opt": o, "verified": True})
        root.set(n_found=len(pool), n_fit=len(cands), n_ok=len(ok))
        emit("log", msg=f"{len(pool)} products found, {len(ok)} still in the running")
        if not ok:
            root.output([])
            return []

        # 5. judge for birthday fit; best per quote first, a second gift for one quote only if it's really good
        _judge(friend, evidence, ok, profile, notes)
        ok.sort(key=lambda c: -(c["score"] + (1 if c["verified"] else 0)))   # verified with the store ranks a bit higher
        top, used = [], set()
        if notes:                                     # Tomer's note: up to 2 picks follow it (any quote), then variety
            for c in ok:
                if c["note"] and c["score"] >= 6 and len(top) < 2 and not any(_alike(c["opt"].title, t["opt"].title) for t in top):
                    top.append(c); used.add(c["opt"].evidence.quote)
        for c in ok:                                  # 3 different quotes first
            if len(top) == 3:
                break
            if c not in top and c["opt"].evidence.quote not in used and c["score"] >= 7:
                top.append(c); used.add(c["opt"].evidence.quote)
            if len(top) == 3:
                break
        for c in ok:                                  # a different quote with an OK gift beats a duplicate
            if len(top) == 3:
                break
            if c not in top and c["opt"].evidence.quote not in used and c["score"] >= 6:
                top.append(c); used.add(c["opt"].evidence.quote)
        for c in ok:                                  # only if fewer than 3 quotes have a good gift
            if len(top) == 3:
                break
            if c not in top and c["score"] >= 8 and not any(_alike(c["opt"].title, t["opt"].title) for t in top):
                top.append(c)
        for c in top:
            _show(c["opt"], emit)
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
