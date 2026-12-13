"""Eval 2: gift-evidence grounding, v1 vs v2 evidence extractor.

Reads private evidence files in ~/hack-settings/evidence/ (never copied into the repo):
  v1 = <friend>.json            (agent/nf/evidence.py first version)
  v2 = <friend>.v2.<ts>.json    (latest per friend; WS2's v2 extractor)
Per version, over all quotes: % verbatim in the cited chat message (the extractor's own code check,
`verified` in v1 / `verbatim` in v2), % in the friend's own words (sender == friend), % with >= 4 words,
% passing all three ("grounded"). Optional --fixture adds the invented bench chat as a sanity case.
Writes results/grounding.json with NUMBERS ONLY (no quote text, friend first names only; --anon
replaces them with F1..Fn). Each friend/version is a traceroot span with the same numbers.
Usage: ~/hack/.venv/bin/python evals/grounding/run.py [--anon]
"""
import argparse, glob, json, os, re, sys
from pathlib import Path
from dotenv import load_dotenv
load_dotenv(Path.home() / "hack" / ".env")
import traceroot
from traceroot import observe, update_current_span

EVID = Path.home() / "hack-settings" / "evidence"
HERE = Path(__file__).resolve().parent


def words(q):
    return len((q or "").split())  # whitespace words, same as nf.evidence v2


def metrics(sigs, friend_first):
    n = len(sigs)
    if not n:
        return {"n": 0}
    verb = [bool(s.get("verbatim", s.get("verified"))) for s in sigs]
    own = [(s.get("sender") or "").split()[:1] == [friend_first] or (s.get("sender") or "").lower().split()[:1] == [friend_first.lower()] for s in sigs]
    four = [words(s.get("quote")) >= 4 for s in sigs]
    allok = [a and b and c for a, b, c in zip(verb, own, four)]
    pct = lambda xs: round(100 * sum(xs) / n, 1)
    m = {"n": n, "verbatim_pct": pct(verb), "own_words_pct": pct(own), "min4_words_pct": pct(four), "grounded_pct": pct(allok),
         "median_words": sorted(words(s.get("quote")) for s in sigs)[n // 2],
         "long_quotes_gt25w": sum(words(s.get("quote")) > 25 for s in sigs),
         "verbatim_pct_quotes_le25w": round(100 * sum(v for v, s in zip(verb, sigs) if words(s.get("quote")) <= 25) /
                                            max(1, sum(words(s.get("quote")) <= 25 for s in sigs)), 1),
         "grounded_n": sum(allok)}
    if any("not_sensitive" in s for s in sigs):
        m["not_sensitive_pct"] = pct([bool(s.get("not_sensitive")) for s in sigs])
    return m


def load():
    out = {}
    for f in sorted(EVID.glob("*.json")):
        parts = f.name.split(".")
        friend = parts[0]
        ver = "v2" if len(parts) > 2 and parts[1] == "v2" else "v1"
        prev = out.get(friend, {}).get(ver)
        if prev is None or f.name > prev.name:  # latest timestamp wins
            out.setdefault(friend, {})[ver] = f
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--anon", action="store_true", help="replace friend names with F1..Fn in the output")
    a = ap.parse_args()
    traced = False
    if os.environ.get("TRACEROOT_API_KEY"):
        os.environ.setdefault("TRACEROOT_GIT_REPO", "TomerWeissman/personal-agent-hackathon")
        traceroot.initialize(git_repo=os.environ["TRACEROOT_GIT_REPO"]); traced = True

    files = load()
    names = {f: (f"F{i+1}" if a.anon else f) for i, f in enumerate(sorted(files))}

    @observe(name="eval.grounding_friend", type="tool", capture_input=False, capture_output=False)
    def one(friend, ver, path):
        d = json.loads(path.read_text())
        m = metrics(d.get("signals", []), (d.get("friend") or friend).split()[0])
        update_current_span(output=m, metadata={"eval": "grounding", "version": ver, "friend": names[friend], **m})
        return m

    @observe(name="eval.grounding", type="agent", capture_input=False, capture_output=False)
    def run():
        per, pooled = {}, {"v1": [], "v2": []}
        for friend, vers in sorted(files.items()):
            for ver, path in sorted(vers.items()):
                per.setdefault(names[friend], {})[ver] = one(friend, ver, path)
                d = json.loads(path.read_text())
                first = (d.get("friend") or friend).split()[0]
                pooled[ver] += [{**s, "sender": "FRIEND" if (s.get("sender") or "").split()[:1] == [first] else "OTHER"} for s in d.get("signals", [])]
        total = {v: metrics(s, "FRIEND") for v, s in pooled.items() if s}
        for v in total:
            total[v]["friends_with_3plus_grounded"] = sum(1 for f in per.values() if v in f and f[v]["grounded_n"] >= 3)
        return per, total

    per, total = run()
    res = {"friends": len(files), "pooled": total, "per_friend": per,
           "note": "numbers only; quotes stay in ~/hack-settings/evidence. verbatim = extractor's code check against the cited message."}
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "grounding.json").write_text(json.dumps(res, indent=1))
    print(f"{'version':8} {'n':>3} {'verbatim':>9} {'own':>6} {'>=4w':>6} {'grounded':>9}")
    for v, m in total.items():
        print(f"{v:8} {m['n']:>3} {m['verbatim_pct']:>8}% {m['own_words_pct']:>5}% {m['min4_words_pct']:>5}% {m['grounded_pct']:>8}%")
    for f, vs in per.items():
        print("  ", f, {v: (m["verbatim_pct"], m["own_words_pct"], m["min4_words_pct"]) for v, m in vs.items()})
    if traced:
        traceroot.flush()


if __name__ == "__main__":
    main()
