"""Parse a (screened) birthday message into a Trigger and resolve the friend to one of Tomer's private chats.

parse(text, chat_title, sender, ...) -> Trigger | None
  * None: not a trigger. Only TODAY or LATE birthdays (0..7 days ago) of a specific friend count; upcoming birthdays,
    relatives of the sender, companies, objects, party logistics and Tomer's own birthday do not.
  * Trigger.chat_id None: a friend name was found but no private chat matches; the bot should ask Tomer which friend.
The model only extracts {person, person_kind, birthday date}; CODE computes days_late and decides (v2 rules from the
trigger-parsing eval, evals/trigger_parsing/parser_v2.py).
Usage: python -m nf.parse "It was Artem's birthday 3 days ago" [--chat "Maya"] [--sender "Maya"] [--private]
"""
import os, re, sys, json, difflib, datetime as dt, unicodedata
from nf.tg_common import Trigger, load_chats, today_pt
from openai import OpenAI

MODEL = os.environ.get("NF_PARSE_MODEL", "gpt-4.1-mini")
LATE_MAX_DAYS = 7
USER = "Tomer"
_client = None

PROMPT = """You extract birthday facts from one Telegram message received by {user}.
Today is {today_long}. Recent calendar (past days, most recent first): {calendar}.
Chat: {chat_type} "{title}". Sender: {sender}. Participants / known friends: {participants}. The user is {user}.

Find the PERSON whose birthday the message is about and WHEN it is.
- person_kind:
  "sender"      = the sender says it is their own birthday ("it's my birthday", "today's my bday", "thanks for the birthday wishes", sarcastic "happy birthday to me").
  "participant" = the sender greets or mentions another person BY NAME or @handle ("Happy birthday Maya", "HBD Noa", "It's Megan's birthday today", "🎂🎉 Artem!!", "@lior_k 🎈"),
                  even if that name is not in the participants list (any first name of a person counts; unusual names too).
  "user"        = the birthday is {user}'s own (a DM saying "Happy birthday!" / "happy birthday bro" to the reader with no other name, "I missed your birthday").
  "other"       = a relative or someone else of the sender (my sister, my mom, bro meaning the sender's brother, Noa's kid), a company or brand, a car, an object, a pet,
                  or no specific person (birthday party logistics or planning threads, "whoever's birthday", gift questions). A party date is NOT a birthday date.
- Greetings count in any language or spelling: Hebrew (יום הולדת שמח, מזל טוב ... עד 120, באיחור = belated, אתמול = yesterday = 1 day ago),
  Russian (С днём рождения, с прошедшим = belated), Spanish (Feliz cumpleaños, atrasado = belated), French (Joyeux anniversaire, anniv, en retard = belated),
  typos ("hapy bday", "Happppy birthdayyy"), abbreviations (HBD, bday), emoji-only (🎂🎉🎈 + a name or @handle).
- Sarcasm does not cancel a real birthday: "happy birthday to me 🙃 locked out" is still the sender's birthday today.
- A self-correction ("oh wait, it's next week, ignore me") means the birthday is NOT today; give the corrected date or null.
- birthday: the actual date of the birthday as YYYY-MM-DD. A weekday word in past tense or with belated wishes ("Thursday got away from me",
  "el martes", "в понедельник", "c'était mercredi") is the MOST RECENT PAST such day from the calendar, never a future one.
  "yesterday" = today minus 1. Future words ("tomorrow", "next Saturday", "turns 30 on Friday") give a future date.
  A plain greeting with no other time words means today. Null if unknown.
- person: the name exactly as one of the participants when it matches (fix typos, other scripts, @handles, nicknames), else as written.
Return JSON: {{"person": str|null, "person_kind": "sender"|"participant"|"user"|"other"|null, "birthday": "YYYY-MM-DD"|null, "reason": "short"}}"""

NOT_A_FRIEND = {"tomer", "me", "you", "mom", "mum", "mother", "dad", "father", "sister", "brother", "bro", "sis", "grandma",
                "grandpa", "aunt", "uncle", "cousin", "wife", "husband", "son", "daughter", "kid", "baby", "boss", "everyone"}


def _oai():
    global _client
    if _client is None: _client = OpenAI()
    return _client


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z ]", "", s).strip()


def resolve_friend(name: str, chats: list[dict] | None = None) -> dict | None:
    """Fuzzy match over Tomer's private chats: full name, first name, @username, prefix, typo (most recent chat wins ties)."""
    chats = load_chats() if chats is None else chats
    raw = (name or "").strip()
    handle = raw.lstrip("@").lower()
    n = _norm(raw.lstrip("@").replace("_", " "))
    if not n and not handle: return None
    first = (n.split() or [""])[0]
    def tier(c):
        full = _norm(c["name"])
        fa = (_norm(c.get("first") or c["name"]).split() or [""])[0]
        u = (c.get("username") or "").lower()
        if u and handle and u == handle: return 0
        if n and n == full: return 0
        if len(n.split()) > 1 and full.startswith(n): return 1
        if first and first == fa: return 2
        if u and first and (u == first or u.split("_")[0] == first): return 3
        if fa and len(first) >= 3 and (fa.startswith(first) or first.startswith(fa)): return 4
        if fa and first and difflib.SequenceMatcher(None, first, fa).ratio() >= 0.8: return 5
        return None
    scored = [(t, c.get("rank", 0), c) for c in chats if (t := tier(c)) is not None]
    if not scored: return None
    scored.sort(key=lambda x: (x[0], x[1]))
    return scored[0][2]


def extract(text: str, chat_title: str, sender: str, is_private: bool = False, today: dt.date | None = None,
            participants: list[str] | None = None) -> dict:
    today = today or today_pt()
    cal = ", ".join(f"{(today - dt.timedelta(i)):%a %b %d}" + (" (today)" if i == 0 else "") for i in range(0, 15))
    parts = participants or ([sender] if sender else [])
    p = PROMPT.format(user=USER, today_long=f"{today:%A %B %d %Y}", calendar=cal,
                      chat_type="dm" if is_private else "group", title=chat_title or "?", sender=sender or "?",
                      participants=", ".join(dict.fromkeys(parts + [USER])))
    r = _oai().chat.completions.create(model=MODEL, temperature=0, response_format={"type": "json_object"},
        messages=[{"role": "system", "content": p}, {"role": "user", "content": f"Message: {text[:1000]}"}])
    return json.loads(r.choices[0].message.content)


def parse(text: str, chat_title: str, sender: str, *, source: str = "real", is_private: bool = False,
          today: dt.date | None = None, chats: list[dict] | None = None,
          participants: list[str] | None = None) -> Trigger | None:
    today = today or today_pt()
    if participants is None and chats is not None and len(chats) <= 50:
        participants = [((c.get("first") or c["name"]).split() or [""])[0] for c in chats]
    try:
        x = extract(text, chat_title, sender, is_private, today, participants)
    except Exception:
        return None
    kind, person = x.get("person_kind"), (x.get("person") or "").strip()
    if kind == "sender": person = sender or person
    if kind not in ("sender", "participant") or not person: return None
    try:
        bd = dt.date.fromisoformat(x["birthday"]) if x.get("birthday") else None
    except ValueError:
        bd = None
    if bd is None: return None
    late = (today - bd).days
    if not (0 <= late <= LATE_MAX_DAYS): return None          # upcoming or too old: not a trigger
    hit = resolve_friend(person, chats)
    if not hit and _norm(person.lstrip("@")) in NOT_A_FRIEND: return None
    friend = ((hit.get("first") or hit["name"]).split() or [person])[0] if hit else person.lstrip("@").split()[0].capitalize()
    return Trigger(friend_name=friend, source=source, text=text, birthday=bd, days_late=late,
                   chat_id=hit["id"] if hit else None)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(); ap.add_argument("text", nargs="*"); ap.add_argument("--chat", default="Minerva SF (demo)")
    ap.add_argument("--sender", default="Maya"); ap.add_argument("--private", action="store_true")
    a = ap.parse_args()
    for t in a.text or ["Happy birthday Megan!!", "It was Artem's birthday 3 days ago", "It's Mathis's birthday today",
                        "It's Zorblax's birthday today", "HBD 🎉", "my sister's birthday is today", "Megan turns 30 tomorrow"]:
        tr = parse(t, a.chat, a.sender, is_private=a.private)
        print(f"{t!r} -> " + (f"{tr.friend_name} | bday {tr.birthday} | late {tr.days_late} | chat_id {'set' if tr.chat_id else None}" if tr else "None"))
