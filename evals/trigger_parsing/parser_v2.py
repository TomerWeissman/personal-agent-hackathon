"""v2 trigger parser: fixes from the v1 failure analysis (public split only; held-out not looked at).

Changes vs v1 (each maps to a v1 failure class, see evals/README.md):
  A. Give the model chat context: sender, chat type, participants, who the user is (own-birthday "who").
  B/C. The model only extracts; CODE decides: trigger iff 0 <= days_late <= 7 (upcoming and >7 days are not).
  D/E/F. Prompt lists multilingual greetings, abbreviations (HBD, bday), emoji-only greetings, sarcasm that
     still states a real birthday, and noise (parties, companies, objects, relatives of the sender, the user).
  G. A dated calendar of the last 14 days is in the prompt so weekday words resolve; days_late computed in code.
  H. Name canonicalised to a chat participant (typos, other scripts, @handles) in code + by the model.
parse(text, chat) -> dict(is_trigger, friend, birthday, days_late, reason)
"""
import datetime as dt, difflib
from baseline_v1 import llm

PROMPT = """You extract birthday facts from one Telegram message received by {user}.
Today is {today_long}. Recent calendar: {calendar}.
Chat: {chat_type} "{title}". Sender: {sender}. Participants: {participants}. The user is {user}.

Find the PERSON whose birthday the message is about and WHEN it is.
- person_kind:
  "sender"      = the sender says it is their own birthday ("it's my birthday", "today's my bday", sarcastic "happy birthday to me").
  "participant" = the sender greets or mentions another participant or named friend ("Happy birthday Maya", "HBD Noa", "🎂🎉 Artem!!", "@lior_k 🎈").
  "user"        = the birthday is {user}'s own (a DM saying "Happy birthday!" / "happy birthday bro" to the reader with no other name, "I missed your birthday").
  "other"       = a relative or someone else of the sender (my sister, my mom, Noa's kid), a company, a car, an object, or no specific person (birthday party logistics without a date of birth, "whoever's birthday", gift questions).
- Greetings count in any language or spelling: Hebrew (יום הולדת שמח, מזל טוב ... עד 120, באיחור = belated), Russian (С днём рождения, с прошедшим = belated),
  Spanish (Feliz cumpleaños, atrasado = belated, cumple años el N), French (Joyeux anniversaire, anniv, en retard = belated), typos ("hapy bday", "Happppy birthdayyy"), abbreviations (HBD, bday), emoji-only (🎂🎉🎈 + a name or @handle).
- Sarcasm does not cancel a real birthday: "happy birthday to me 🙃 locked out" is still the sender's birthday today.
- A self-correction ("oh wait, it's next week, ignore me") means the birthday is NOT today; give the corrected date or null.
- birthday: the actual date of the birthday as YYYY-MM-DD, resolved against today and the calendar (yesterday, Thursday, "a week ago",
  "two weeks ago", "tomorrow", "next Saturday", "el 20"). A plain greeting with no other time words means today. Null if unknown.
- person: the name exactly as one of the participants when it matches (fix typos, other scripts, @handles, nicknames), else as written.
Return JSON: {{"person": str|null, "person_kind": "sender"|"participant"|"user"|"other"|null, "birthday": "YYYY-MM-DD"|null, "reason": "short"}}"""


def canon(name, participants):
    if not name:
        return None
    n = name.lstrip("@").split("_")[0].lower()
    for p in participants:
        if p.lower() == n:
            return p
    m = difflib.get_close_matches(n, [p.lower() for p in participants], n=1, cutoff=0.6)
    return next(p for p in participants if p.lower() == m[0]) if m else name


def parse(text: str, chat: dict) -> dict:
    today = dt.date.fromisoformat(chat["date"])
    user = chat.get("user", "Tomer")
    cal = ", ".join(f"{(today - dt.timedelta(i)):%a %b %d}" + (" (today)" if i == 0 else "") for i in range(-7, 15))
    r = llm(PROMPT.format(user=user, today_long=f"{today:%A %B %d %Y}", calendar=cal, chat_type=chat["type"],
                          title=chat.get("title"), sender=chat.get("sender"), participants=", ".join(chat.get("participants", []))),
            f"Message: {text}")
    kind, person = r.get("person_kind"), r.get("person")
    others = [p for p in chat.get("participants", []) if p != user]
    if kind == "sender":
        person = chat.get("sender")
    elif kind == "participant":
        person = canon(person, others)
    bd, late = None, None
    try:
        bd = dt.date.fromisoformat(r["birthday"]) if r.get("birthday") else None
    except ValueError:
        pass
    if bd:
        late = (today - bd).days
    trig = kind in ("sender", "participant") and bool(person) and late is not None and 0 <= late <= 7
    return {"is_trigger": trig, "friend": person if kind in ("sender", "participant") else None,
            "birthday": bd.isoformat() if bd else None, "days_late": late if trig else None,
            "reason": r.get("reason"), "_usage": r.get("_usage")}
