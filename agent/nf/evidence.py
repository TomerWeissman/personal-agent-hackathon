"""Evidence: read ONE friend's chat (last 12 months, read only) and extract gift signals.

evidence(trigger, version="v2") -> list[Evidence]            (opens + closes its own Telethon client)
await aevidence(trigger, client=None, version="v2")           (reuse the listener's client)

v1 (kept for the eval before/after): any sender, any length, verbatim check only.
v2: the friend's own words only, quote >= 4 words, the previous message is shown as context next to each
    candidate, quote must be a verbatim substring of that one message (checked in code), sensitive topics dropped.
Only the chat with trigger.chat_id (or the named friend) is read. Per-run outputs: ~/hack-settings/evidence/.
Usage: python -m nf.evidence [--version v1|v2] Artem Megan ...
"""
import os, sys, json, asyncio, datetime as dt, re
from dataclasses import asdict
from nf.tg_common import SETTINGS, Trigger, Evidence, open_client, load_chats, today_pt
from openai import OpenAI

OUT = SETTINGS / "evidence"; OUT.mkdir(parents=True, exist_ok=True)
MODEL = os.environ.get("NF_EVIDENCE_MODEL", "gpt-4.1")
MAX_MSGS = 4000
MIN_WORDS = 4
MAX_WORDS = 25

PROMPT_V1 = """You help pick a birthday gift for {friend}. Below is Tomer's private chat with {friend} from the last 12 months.
Each line: [msg_id] date | sender: text.
Find 3 to 5 messages that best reveal what {friend} likes, wants, needs, or is into (hobbies, things they said they want,
things they lack or broke, places, brands). Prefer {friend}'s own words. Skip anything sensitive (health, money troubles,
relationships, politics) or that would embarrass them on a projector.
Return JSON: {{"signals":[{{"msg_id":int,"quote":"exact verbatim substring of that message, max 160 chars","kind":"likes|wants|needs","gift_angle":"short gift idea direction"}}]}}
The quote MUST be copied exactly, character for character, from that one message."""

PROMPT_V2 = """You help pick a birthday gift for {friend}. Below is Tomer's private chat with {friend} from the last 12 months.
Each line: [msg_id] date | sender: text. Lines marked ★ are written by {friend}; only those can be cited.
Find 5 to 8 of {friend}'s OWN messages (★) that reveal what {friend} likes, wants, needs or is into: hobbies, things they
said they want or would buy, things they lack, broke or lost, brands, places, foods, activities. Read the message just
before each one to be sure of the meaning (e.g. "yes I'd love that" only counts if the previous message says what "that" is;
then quote {friend}'s line and explain in gift_angle). Strongly prefer quotes that themselves name the liked thing (a product,
food, sport, team, place, hobby), so they make sense on a gift card alone. Prefer concrete, giftable signals; vary them.
Skip pure logistics ("be there in 30", "just landed").
Never use: health, medical, money trouble, relationships/dating, politics, religion, work conflicts, anything that would
embarrass {friend} on a projector, or things Tomer said.
Also write "profile": 3 to 5 sentences on who {friend} is, from the WHOLE chat: interests and hobbies, places they live or
love, what is going on in their life now, running jokes, tastes and brands, things they said they want or lack. Concrete and
specific (names, places, teams, foods), no sensitive topics. It is used to pick a birthday gift that feels made for them.
Return JSON: {{"profile":"...","signals":[{{"msg_id":int,"quote":"exact verbatim substring of that ★ message, 4 to 25 words",
"kind":"likes|wants|needs","gift_angle":"short concrete gift direction"}}]}}
The quote MUST be copied character for character from that one message (keep its spelling, case and punctuation)."""

SENSITIVE = re.compile(r"\b(hospital|doctor|therapy|therapist|depress|anxiety|cancer|pregnan|divorce|breakup|broke up|"
                       r"girlfriend|boyfriend|dating|debt|loan|rent|salary|fired|laid off|election|trump|israel|gaza|religio)\w*", re.I)
_client = None


def _oai():
    global _client
    if _client is None: _client = OpenAI()
    return _client


async def pull(client, chat_id: int | None, name: str | None, days: int = 365):
    """Read only the friend's private chat. Resolve by chat_id first, else by name in the private-chat cache."""
    if chat_id is None and name:
        from nf.parse import resolve_friend
        hit = resolve_friend(name)
        chat_id = hit["id"] if hit else None
    if chat_id is None: return None, []
    ent = await client.get_entity(chat_id)
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    msgs = []
    async for m in client.iter_messages(ent, limit=MAX_MSGS):
        if m.date < since: break
        if m.message: msgs.append(m)
    msgs.reverse()
    return ent, msgs


def _line(m, friend, mark=False):
    who = "Tomer" if m.out else friend
    star = "★ " if (mark and not m.out) else ""
    return f"[{m.id}] {m.date:%Y-%m-%d} | {star}{who}: {m.message.replace(chr(10), ' ')[:500]}"


def extract(friend: str, msgs, version: str = "v2") -> list[dict]:
    """Returns raw signal dicts with verification flags (both kept and rejected, for the eval)."""
    if not msgs: return []
    by_id = {m.id: m for m in msgs}
    prev = {m.id: (msgs[i - 1] if i else None) for i, m in enumerate(msgs)}
    prompt = (PROMPT_V1 if version == "v1" else PROMPT_V2).format(friend=friend)
    lines = [_line(m, friend, mark=(version != "v1")) for m in msgs]
    msgs_llm = [{"role": "system", "content": prompt}, {"role": "user", "content": "\n".join(lines)}]
    out = _check(friend, version, by_id, prev, _ask(msgs_llm))
    if version != "v1" and sum(r["verified"] for r in out) < 3:   # one retry with feedback on the rejected quotes
        bad = [r for r in out if not r["verified"]]
        fb = ("Some quotes were rejected: " + "; ".join(f"[{r.get('msg_id')}] \"{r['quote'][:80]}\" ({r['why']})" for r in bad) +
              ". Return 5 to 8 signals again (you may keep the good ones). Copy each quote character for character from ONE ★ "
              "message, 4 to 25 words; if a message is long, copy a contiguous piece of it.")
        retry = _check(friend, version, by_id, prev, _ask(msgs_llm + [{"role": "user", "content": fb}]))
        seen, merged = set(), []
        for r in [x for x in out if x["verified"]] + retry:
            k = (r.get("msg_id"), r["quote"])
            if k not in seen: seen.add(k); merged.append(r)
        out = merged
    return out


LAST_PROFILE = {"friend": None, "profile": ""}   # profile of the friend read most recently (one run at a time)


def _ask(messages) -> list[dict]:
    r = _oai().chat.completions.create(model=MODEL, response_format={"type": "json_object"}, temperature=0, messages=messages)
    d = json.loads(r.choices[0].message.content)
    if d.get("profile"):
        LAST_PROFILE["profile"] = str(d["profile"])[:1500]
    return d.get("signals", [])


def _check(friend, version, by_id, prev, signals) -> list[dict]:
    out = []
    for s in signals:
        m = by_id.get(s.get("msg_id")); q = (s.get("quote") or "").strip()
        verbatim = bool(m and q and q in m.message)
        rec = {**s, "quote": q, "verbatim": verbatim,
               "date": f"{m.date:%Y-%m-%d}" if m else None,
               "sender": ("Tomer" if m.out else friend) if m else None}
        if version == "v1":
            rec["verified"] = verbatim
        else:
            p = prev.get(m.id) if m else None
            rec["context"] = ({"sender": "Tomer" if p.out else friend, "date": f"{p.date:%Y-%m-%d}", "text": p.message[:300]}
                              if p else None)
            rec["friend_own_words"] = bool(m and not m.out)
            rec["min_words"] = MIN_WORDS <= len(q.split()) <= MAX_WORDS
            rec["not_sensitive"] = not SENSITIVE.search(q)
            rec["giftable"] = s.get("kind") in ("likes", "wants", "needs")
            rec["verified"] = verbatim and rec["friend_own_words"] and rec["min_words"] and rec["not_sensitive"] and rec["giftable"]
            rec["why"] = ", ".join(k for k, ok in (("not verbatim", verbatim), ("not the friend's own words", rec["friend_own_words"]),
                                   (f"must be {MIN_WORDS}-{MAX_WORDS} words", rec["min_words"]), ("sensitive", rec["not_sensitive"]),
                                   ("kind must be likes|wants|needs", rec["giftable"])) if not ok)
        out.append(rec)
    return out


def _to_evidence(recs) -> list[Evidence]:
    return [Evidence(quote=r["quote"], date=r["date"], sender=r["sender"], kind=r.get("kind", "likes"),
                     msg_id=int(r["msg_id"]), gift_angle=r.get("gift_angle", "")) for r in recs if r["verified"]]


async def aevidence(trigger: Trigger, client=None, version: str = "v2", save: bool = True) -> list[Evidence]:
    if client is None:
        async with open_client() as c:
            return await aevidence(trigger, c, version, save)
    ent, msgs = await pull(client, trigger.chat_id, trigger.friend_name)
    if ent is None: return []
    friend = (getattr(ent, "first_name", None) or trigger.friend_name or "Friend").split()[0]
    LAST_PROFILE.update(friend=friend, profile="")
    recs = await asyncio.to_thread(extract, friend, msgs, version)
    if save:
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        (OUT / f"{friend.lower()}.{version}.{stamp}.json").write_text(json.dumps(
            {"friend": friend, "chat_id": ent.id, "version": version, "n_msgs": len(msgs), "profile": LAST_PROFILE["profile"],
             "signals": recs},
            indent=1, ensure_ascii=False))
    return _to_evidence(recs)


def evidence(trigger: Trigger, version: str = "v2") -> list[Evidence]:
    lst = sys.modules.get("nf.listener")
    active = getattr(lst, "ACTIVE", None) if lst else None
    if active is not None and active.client is not None:   # reuse the listener's client (one session at a time)
        return active.call(lambda c: aevidence(trigger, c, version))
    return asyncio.run(aevidence(trigger, None, version))


async def _main(names, version):
    async with open_client() as c:
        for name in names:
            from nf.parse import resolve_friend
            hit = resolve_friend(name)
            if not hit: print(f"{name}: no private chat"); continue
            t = Trigger(friend_name=name, source="panel", text="", birthday=today_pt(), days_late=0, chat_id=hit["id"])
            ev = await aevidence(t, c, version)
            print(f"{name} ({version}): {len(ev)} verified signals")
            for e in ev: print(f"   [{e.date}] {e.kind}: \"{e.quote}\" -> {e.gift_angle}")


if __name__ == "__main__":
    args = sys.argv[1:]; version = "v2"
    if "--version" in args:
        i = args.index("--version"); version = args[i + 1]; del args[i:i + 2]
    asyncio.run(_main(args or ["Artem", "Megan", "Mathis", "Atai"], version))
