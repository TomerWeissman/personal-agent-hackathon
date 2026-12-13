"""Eval 1: trigger parsing. Runs a parser over the labelled messages and scores it.

Usage (from ~/hack/repo):
  ~/hack/.venv/bin/python evals/trigger_parsing/run.py --parser baseline_v1 --tag v1
  ~/hack/.venv/bin/python evals/trigger_parsing/run.py --parser parser_v2 --tag v2
  ~/hack/.venv/bin/python evals/trigger_parsing/run.py --parser nf.parse --tag ws2   # WS2's parse(text, chat)
Splits: dataset.jsonl (public, 30) and dataset_holdout.jsonl (held out, 10), reported separately.
Each case is one traceroot span (eval.trigger_case) under one trace per run (eval.trigger_parsing),
with input text, prediction, gold label and pass/fail per field, so failures can be filtered in traceroot.
Writes results/<tag>.json. Parser contract: parse(text, chat) -> dict | nf.types.Trigger | None.
"""
import argparse, datetime as dt, importlib, json, os, sys, time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, is_dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path[:0] = [str(HERE), str(REPO / "agent")]
from dotenv import load_dotenv
load_dotenv(Path.home() / "hack" / ".env")

TRACE = None
try:  # prefer WS3's wrapper; fall back to traceroot directly
    from nf import tracing as _nft  # noqa
    TRACE = "nf"
except Exception:
    pass
import traceroot
from traceroot import observe, update_current_span, update_current_trace


def init_tracing():
    if not os.environ.get("TRACEROOT_API_KEY"):
        print("traceroot: no key, running untraced"); return False
    os.environ.setdefault("TRACEROOT_GIT_REPO", "TomerWeissman/personal-agent-hackathon")  # repo link for source view
    try:
        traceroot.initialize(git_repo=os.environ["TRACEROOT_GIT_REPO"])
        return True
    except Exception as e:
        print("traceroot init failed:", type(e).__name__); return False


def norm(s):
    return "".join(c for c in (s or "").lower() if c.isalnum())


def normalize(pred):
    if pred is None:
        return {"is_trigger": False, "friend": None, "birthday": None, "days_late": None}
    if is_dataclass(pred):
        d = asdict(pred)
        return {"is_trigger": True, "friend": d.get("friend_name"), "birthday": str(d.get("birthday")) if d.get("birthday") else None,
                "days_late": d.get("days_late")}
    return {"is_trigger": bool(pred.get("is_trigger")), "friend": pred.get("friend") or pred.get("friend_name"),
            "birthday": str(pred["birthday"]) if pred.get("birthday") else None, "days_late": pred.get("days_late")}


def score(gold, p):
    names = {norm(gold["friend"]), *map(norm, gold["friend_aliases"])} - {""}
    pf = norm(p["friend"])
    who_ok = bool(pf) and (pf in names or any(n and (n in pf or pf in n) for n in names))
    r = {"is_trigger": p["is_trigger"] == gold["is_trigger"]}
    if gold["is_trigger"]:  # field accuracy measured on true triggers
        r["who"] = p["is_trigger"] and who_ok
        r["when"] = p["is_trigger"] and p["birthday"] == gold["birthday"]
        try:
            r["days_late"] = p["is_trigger"] and int(p["days_late"]) == gold["days_late"]
        except (TypeError, ValueError):
            r["days_late"] = False
    r["all"] = all(r.values())
    return r


def make_case_fn(parse, tag, split):
    @observe(name="eval.trigger_case", type="tool")
    def case(c):
        t0 = time.time()
        try:
            raw = parse(c["text"], c["chat"])
            err = None
        except Exception as e:
            raw, err = None, f"{type(e).__name__}: {e}"[:200]
        usage = raw.pop("_usage", None) if isinstance(raw, dict) else None
        p = normalize(raw)
        s = score(c["label"], p)
        out = {"id": c["id"], "category": c["category"], "pred": p, "gold": c["label"], "score": s, "error": err,
               "ms": int((time.time() - t0) * 1000), "usage": usage}
        update_current_span(input={"text": c["text"], "chat": c["chat"]}, output=p,
                            metadata={"eval": "trigger_parsing", "tag": tag, "split": split, "case": c["id"],
                                      "category": c["category"], "pass": s["all"],
                                      "failed_fields": ",".join(k for k, v in s.items() if not v and k != "all"),
                                      "gold": json.dumps(c["label"], ensure_ascii=False)})
        return out
    return case


def summarize(rows):
    keys = ["is_trigger", "who", "when", "days_late", "all"]
    out = {}
    for k in keys:
        vals = [r["score"][k] for r in rows if k in r["score"]]
        out[k] = {"acc": round(sum(vals) / len(vals), 3) if vals else None, "n": len(vals)}
    tp = sum(r["pred"]["is_trigger"] and r["gold"]["is_trigger"] for r in rows)
    fp = sum(r["pred"]["is_trigger"] and not r["gold"]["is_trigger"] for r in rows)
    fn = sum(not r["pred"]["is_trigger"] and r["gold"]["is_trigger"] for r in rows)
    out["trigger_precision"] = round(tp / (tp + fp), 3) if tp + fp else None
    out["trigger_recall"] = round(tp / (tp + fn), 3) if tp + fn else None
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--parser", default="baseline_v1", help="module exposing parse(text, chat)")
    ap.add_argument("--tag", default=None)
    ap.add_argument("--splits", default="public,holdout")
    a = ap.parse_args()
    tag = a.tag or a.parser.split(".")[-1]
    parse = importlib.import_module(a.parser).parse
    traced = init_tracing()
    files = {"public": HERE / "dataset.jsonl", "holdout": HERE / "dataset_holdout.jsonl"}

    @observe(name="eval.trigger_parsing", type="agent")
    def run_all():
        update_current_trace(tags=["eval", "trigger_parsing", tag], metadata={"parser": a.parser, "tag": tag})
        res = {}
        for split in a.splits.split(","):
            cases = [json.loads(l) for l in files[split].read_text().splitlines() if l.strip()]
            fn = make_case_fn(parse, tag, split)
            # contextvars don't cross threads by default; copy them so case spans nest under the run trace
            import contextvars
            with ThreadPoolExecutor(8) as ex:
                futs = [ex.submit(contextvars.copy_context().run, fn, c) for c in cases]
                rows = [f.result() for f in futs]
            res[split] = {"summary": summarize(rows), "cases": rows}
        return res

    res = run_all()
    tok = [r["usage"] for s in res.values() for r in s["cases"] if r["usage"]]
    meta = {"parser": a.parser, "tag": tag, "today": "2026-12-13", "run_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "traced": traced, "tokens_in": sum(t["in"] for t in tok), "tokens_out": sum(t["out"] for t in tok)}
    out = HERE / "results" / f"{tag}.json"
    out.write_text(json.dumps({"meta": meta, **res}, indent=1, ensure_ascii=False))
    print(f"\n== {tag} ({a.parser})")
    print(f"{'split':8} {'trigger':>8} {'who':>6} {'when':>6} {'late':>6} {'all':>6}  P/R")
    for split, s in res.items():
        m = s["summary"]
        print(f"{split:8} {m['is_trigger']['acc']:>8} {m['who']['acc']:>6} {m['when']['acc']:>6} {m['days_late']['acc']:>6} {m['all']['acc']:>6}  "
              f"{m['trigger_precision']}/{m['trigger_recall']}")
        for r in s["cases"]:
            if not r["score"]["all"]:
                bad = [k for k, v in r["score"].items() if not v and k != "all"]
                print(f"   FAIL {r['id']} [{r['category']}] {bad} pred={r['pred']} gold_friend={r['gold']['friend']} "
                      f"gold_bd={r['gold']['birthday']} late={r['gold']['days_late']}" + (f" err={r['error']}" if r["error"] else ""))
    print("wrote", out.relative_to(REPO))
    if traced:
        traceroot.flush()


if __name__ == "__main__":
    main()
