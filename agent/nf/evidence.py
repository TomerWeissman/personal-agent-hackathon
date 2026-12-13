"""Evidence: read one friend's chat (last 12 months, read only) and extract gift signals.

Every returned quote must appear verbatim in the cited message (checked in code).
Outputs go to ~/hack-settings/evidence/ (private, never in the repo).
Usage: python -m nf.evidence "Atai" "Artem" ...
"""
import os, sys, json, asyncio, datetime as dt
from pathlib import Path
from dotenv import load_dotenv
load_dotenv(Path.home() / "hack" / ".env")
from telethon import TelegramClient
from openai import OpenAI

SETTINGS = Path.home() / "hack-settings"
OUT = SETTINGS / "evidence"
MODEL = os.environ.get("NF_EVIDENCE_MODEL", "gpt-4.1")

for _m in ("send_message", "send_file", "forward_messages", "edit_message", "delete_messages", "send_read_acknowledge"):
    setattr(TelegramClient, _m, lambda *a, **k: (_ for _ in ()).throw(RuntimeError("read only")))

PROMPT = """You help pick a birthday gift for {friend}. Below is Tomer's private chat with {friend} from the last 12 months.
Each line: [msg_id] date | sender: text.
Find 3 to 5 messages that best reveal what {friend} likes, wants, needs, or is into (hobbies, things they said they want,
things they lack or broke, places, brands). Prefer {friend}'s own words. Skip anything sensitive (health, money troubles,
relationships, politics) or that would embarrass them on a projector.
Return JSON: {{"signals":[{{"msg_id":int,"quote":"exact verbatim substring of that message, max 160 chars","kind":"likes|wants|needs","gift_angle":"short gift idea direction"}}]}}
The quote MUST be copied exactly, character for character, from that one message."""

async def pull(client, dialogs, name, days=365):
    d = next((d for d in dialogs if d.is_user and name.lower() in (d.name or "").lower()), None)
    if not d: return None, []
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    msgs = []
    async for m in client.iter_messages(d, limit=5000):
        if m.date < since: break
        if m.message: msgs.append(m)
    msgs.reverse()
    return d, msgs

def extract(friend, msgs):
    by_id = {m.id: m for m in msgs}
    lines = [f"[{m.id}] {m.date:%Y-%m-%d} | {'Tomer' if m.out else friend}: {m.message.replace(chr(10), ' ')[:500]}" for m in msgs]
    r = OpenAI().chat.completions.create(model=MODEL, response_format={"type": "json_object"}, temperature=0,
        messages=[{"role": "system", "content": PROMPT.format(friend=friend)}, {"role": "user", "content": "\n".join(lines)}])
    out = []
    for s in json.loads(r.choices[0].message.content).get("signals", []):
        m = by_id.get(s.get("msg_id"))
        ok = bool(m and s.get("quote") and s["quote"] in m.message)
        out.append({**s, "verified": ok, "date": f"{m.date:%Y-%m-%d}" if m else None,
                    "sender": ("Tomer" if m.out else friend) if m else None})
    return out

async def main(names):
    c = TelegramClient(str(SETTINGS / "never_forget"), int(os.environ["TELEGRAM_API_ID"]), os.environ["TELEGRAM_API_HASH"])
    await c.connect()
    dialogs = await c.get_dialogs(limit=None)
    for name in names:
        d, msgs = await pull(c, dialogs, name)
        if not d: print(f"{name}: no chat"); continue
        sig = extract(d.name.split()[0], msgs)
        (OUT / f"{name.lower()}.json").write_text(json.dumps({"friend": d.name, "chat_id": d.id, "n_msgs": len(msgs), "signals": sig}, indent=1, ensure_ascii=False))
        good = [s for s in sig if s["verified"]]
        print(f"{name}: {len(msgs)} msgs, {len(good)}/{len(sig)} signals verified verbatim")
    await c.disconnect()

if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or ["Atai", "Artem", "Megan", "Mathis"]))
