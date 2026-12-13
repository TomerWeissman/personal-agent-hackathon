"""Fake-friend bots (Maya, Noa, Daniel, Lior; Sam absent while TG_BOT_SAM is empty) stage birthday triggers.

stage(kind, friend, text=None) -> dict   kind: dm_today | group_today | dm_late3 | free_dm | free_group
  dm_today:    a random bot DMs Tomer   "It's {friend}'s birthday today"
  group_today: a random bot posts in the demo group "Happy birthday {friend}!!", then 1-2 other bots reply "HBD"
  dm_late3:    a random bot DMs Tomer   "It was {friend}'s birthday 3 days ago"
  free_dm / free_group: `text` as is
Bots can only DM Tomer (he tapped Start) and post in the demo group. Group id: TG_DEMO_GROUP_ID or
~/hack-settings/tg_group.json (written by nf.tg_common / the listener from Telethon).
Usage: python -m nf.friends dm_today Megan  |  python -m nf.friends free_dm "" --text "[test] hi"
"""
import sys, random, asyncio
from nf.tg_common import bot_tokens, tomer_chat_id, demo_group_id
from telegram import Bot

LINES = {"dm_today": "It's {friend}'s birthday today",
         "group_today": "Happy birthday {friend}!!",
         "dm_late3": "It was {friend}'s birthday 3 days ago"}
HBD = ["HBD 🎉", "HBD!! 🥳", "hbd 🎂", "Happy birthday!! 🎈"]


async def astage(kind: str, friend: str = "", text: str | None = None, sender: str | None = None) -> dict:
    bots = bot_tokens()
    if not bots: raise RuntimeError("no fake-friend bot tokens set")
    names = list(bots); random.shuffle(names)
    if sender and sender in bots:  # a chosen fake friend sends first
        names.remove(sender); names.insert(0, sender)
    first = names[0]
    msg = text if kind.startswith("free") else LINES[kind].format(friend=friend)
    if not msg: raise ValueError("empty message")
    in_group = kind in ("group_today", "free_group")
    chat = demo_group_id() if in_group else tomer_chat_id()
    if chat is None: raise RuntimeError("demo group id unknown: run `python -m nf.tg_common` once (listener stopped)")
    sent = []
    async with Bot(bots[first]) as b:
        m = await b.send_message(chat, msg); sent.append((first, msg))
    if kind == "group_today":
        for n in names[1:1 + random.randint(1, 2)]:
            await asyncio.sleep(random.uniform(1.5, 3.5))
            line = random.choice(HBD)
            async with Bot(bots[n]) as b:
                await b.send_message(chat, line, reply_to_message_id=m.message_id); sent.append((n, line))
    return {"kind": kind, "chat": "group" if in_group else "dm", "sent": sent}


def stage(kind: str, friend: str = "", text: str | None = None, sender: str | None = None) -> dict:
    return asyncio.run(astage(kind, friend, text, sender))


if __name__ == "__main__":
    a = sys.argv[1:]; text = None
    if "--text" in a:
        i = a.index("--text"); text = a[i + 1]; del a[i:i + 2]
    print(stage(a[0], a[1] if len(a) > 1 else "", text))
