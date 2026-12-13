"""Cheap birthday screen: one small-model call per batch of messages -> list[bool].

Usage: python -m nf.screen "Happy birthday Megan!!" "lunch at 1?"
"""
import os, sys, json
from nf import tg_common  # noqa: F401  (loads .env)
from openai import OpenAI

MODEL = os.environ.get("NF_SCREEN_MODEL", "gpt-4.1-mini")
BATCH = 40
_client = None

SYSTEM = """You screen chat messages for a birthday-reminder agent. For each numbered message decide if it says or implies
that a specific person's birthday is today, was recently (e.g. yesterday, 3 days ago), or is very soon,
including birthday wishes ("HBD", "happy bday X", "mazal tov", "יום הולדת שמח", "c'est l'anniversaire de"), any language.
Say false for unrelated messages, generic talk about birthdays with no person/time, or birthday parties of
fictional/unknown entities. Return JSON {"results":[true|false,...]} with exactly one entry per message, in order."""


def _oai():
    global _client
    if _client is None: _client = OpenAI()
    return _client


def screen(texts: list[str]) -> list[bool]:
    out = []
    for i in range(0, len(texts), BATCH):
        chunk = [(t or "").replace("\n", " ")[:400] for t in texts[i:i + BATCH]]
        user = "\n".join(f"{j + 1}. {t}" for j, t in enumerate(chunk))
        try:
            r = _oai().chat.completions.create(model=MODEL, temperature=0, response_format={"type": "json_object"},
                messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}])
            res = json.loads(r.choices[0].message.content).get("results", [])
            res = [bool(x) for x in res][:len(chunk)]
            res += [False] * (len(chunk) - len(res))
        except Exception:
            # fail open on cheap keyword check so a model hiccup doesn't drop a live trigger
            kw = ("birthday", "bday", "b-day", "hbd", "יום הולדת", "anniv", "cumple", "день рожд")
            res = [any(k in t.lower() for k in kw) for t in chunk]
        out += res
    return out


if __name__ == "__main__":
    msgs = sys.argv[1:] or ["Happy birthday Megan!!", "lunch at 1?", "It was Artem's birthday 3 days ago",
                            "HBD 🎉", "my mom's cake recipe", "יום הולדת שמח מתיס!"]
    for m, r in zip(msgs, screen(msgs)): print(f"{'YES' if r else 'no ':3} | {m}")
