"""Blind A/B judge for the gift search eval (Claude, not GPT: the 'after' pipeline uses GPT as its own judge).
Reads ~/hack-settings/evals/gift_search_raw.json, writes evals/gift_search/results/gift_search.json (titles, stores, prices,
scores; the friends' quotes stay in ~/hack-settings)."""
import json, os, random, re
from pathlib import Path
from dotenv import load_dotenv
import anthropic

load_dotenv(Path.home() / "hack" / ".env")
MODEL = os.environ.get("NF_EVAL_JUDGE", "claude-sonnet-5-5")
RUBRIC = """You judge birthday gift suggestions for a friend of the user. You see what the friend said in their own chat
messages, then two sets of 3 gift options (A and B) from two different systems, in random order.
Score EACH set 1-10 on:
- personal: does each gift clearly follow from something specific this person said? (generic gifts score low)
- birthday: would they be delighted to unwrap it on their birthday? (chore items, odd or awkward gifts score low)
- variety: do the 3 options cover different sides of the person, or repeat one idea?
Then pick the set you would rather send the user. Missing options count as bad options.
Reply with JSON only: {"A": {"personal": int, "birthday": int, "variety": int}, "B": {...}, "winner": "A"|"B"|"tie", "why": str}"""


def fmt(opts):
    return "\n".join(f"- {o['title']} · {o['store']} · ${o['price']:.2f}" for o in opts) or "- (no options)"


def main():
    raw = json.loads((Path.home() / "hack-settings" / "evals" / "gift_search_raw.json").read_text())
    client, rng = anthropic.Anthropic(), random.Random(13)
    res = {"judge": MODEL, "friends": {}}
    for name, r in raw.items():
        flip = rng.random() < 0.5
        A, B = (r["after"], r["before"]) if flip else (r["before"], r["after"])
        quotes = "\n".join(f'- "{q}"' for q in r["quotes"])
        msg = client.messages.create(model=MODEL, max_tokens=600, temperature=0, system=RUBRIC,
                                     messages=[{"role": "user", "content": f"Friend: {name}\nWhat they said:\n{quotes}\n\nSet A:\n{fmt(A)}\n\nSet B:\n{fmt(B)}"}])
        txt = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        j = json.loads(re.search(r"\{.*\}", txt, re.S).group(0))
        before, after = (j["B"], j["A"]) if flip else (j["A"], j["B"])
        w = j.get("winner", "tie")
        winner = "tie" if w == "tie" else ("after" if (w == "A") == flip else "before")
        res["friends"][name] = {"before": {"scores": before, "n": len(r["before"]), "seconds": r["before_s"],
                                           "options": [{k: o[k] for k in ("title", "store", "price")} for o in r["before"]]},
                                "after": {"scores": after, "n": len(r["after"]), "seconds": r["after_s"],
                                          "options": [{k: o[k] for k in ("title", "store", "price")} for o in r["after"]]},
                                "winner": winner, "why": j.get("why", "")}
        print(name, "winner:", winner, "| before", before, "| after", after)
    for side in ("before", "after"):
        fr = res["friends"].values()
        res[side] = {k: round(sum(f[side]["scores"][k] for f in fr) / len(fr), 2) for k in ("personal", "birthday", "variety")}
        res[side]["avg_seconds"] = round(sum(f[side]["seconds"] for f in fr) / len(fr), 1)
        res[side]["avg_options"] = round(sum(f[side]["n"] for f in fr) / len(fr), 2)
    res["wins"] = {w: sum(f["winner"] == w for f in res["friends"].values()) for w in ("after", "before", "tie")}
    out = Path(__file__).with_name("results") / "gift_search.json"
    out.write_text(json.dumps(res, indent=1, ensure_ascii=False))
    print(json.dumps({k: res[k] for k in ("before", "after", "wins")}, indent=1))


if __name__ == "__main__":
    main()
