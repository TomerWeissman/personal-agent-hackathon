"""Gift search before/after: collect the 3 options each pipeline offers per friend (run where the agent runs: smol).
before = v1: fixed categories + curated stores (nf.ideas.ideas -> nf.search.search)
after  = v2: profile + open ideas + web search (cited shops) + store check + judge (nf.candidates.find)
Saved evidence only (~/hack-settings/evidence/<friend>.json), so both see the same quotes.
Output: ~/hack-settings/evals/gift_search_raw.json (product titles/stores/prices + the quote each answers; no chat text beyond those quotes)."""
import json, os, sys, time
from pathlib import Path
from nf import tracing
from nf.guard import budget_for
from nf.ideas import load_evidence

FRIENDS = sys.argv[1:] or ["Artem", "Megan", "Mathis", "Atai"]
os.environ.setdefault("NF_IDEAS_MODE", "category")   # v1 ideas path for 'before'


def opts(lst):
    return [{"title": o.title, "store": o.store, "price": o.price, "url": o.url, "quote": o.evidence.quote,
             "why": o.evidence.gift_angle} for o in lst]


def main():
    tracing.init()
    out = {}
    noop = lambda *a, **k: None
    for f in FRIENDS:
        name, ev = load_evidence(f)
        b = budget_for(0)
        rec = {"quotes": [e.quote for e in ev]}
        with tracing.run(friend=name, source="eval.gift_search", days_late=0):
            # before (v1)
            from nf import ideas as I, search as S
            t = time.time()
            os.environ["NF_IDEAS_MODE"] = "category"
            try:
                rec["before"] = opts(S.search(I.ideas(name, ev, b), b, noop))
            except Exception as e:
                rec["before"] = []; rec["before_error"] = f"{type(e).__name__}: {e}"[:200]
            rec["before_s"] = round(time.time() - t, 1)
            # after (v2)
            from nf import candidates as C
            t = time.time()
            os.environ["NF_IDEAS_MODE"] = "open"
            try:
                rec["after"] = opts(C.find(name, ev, b, noop))
            except Exception as e:
                rec["after"] = []; rec["after_error"] = f"{type(e).__name__}: {e}"[:200]
            rec["after_s"] = round(time.time() - t, 1)
        out[name] = rec
        print(name, "before", len(rec["before"]), rec["before_s"], "s | after", len(rec["after"]), rec["after_s"], "s", flush=True)
    p = Path.home() / "hack-settings" / "evals"; p.mkdir(parents=True, exist_ok=True)
    (p / "gift_search_raw.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    tracing.shutdown()


if __name__ == "__main__":
    main()
