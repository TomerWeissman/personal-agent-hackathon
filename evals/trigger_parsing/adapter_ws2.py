"""Adapter: score WS2's live parser (agent/nf/parse.py) on the eval set.

nf.parse.parse(text, chat_title, sender, is_private, today, chats) -> Trigger | None.
We pass today = the dataset's fixed date and a fake chat list built from the case's participants, so no private
data and no Telegram session are touched. Usage: run.py --parser adapter_ws2 --tag ws2
"""
import datetime as dt
from nf.parse import parse as nf_parse

ALIASES = {"Lior": "lior_k"}


def parse(text: str, chat: dict):
    people = [p for p in chat["participants"] if p != chat.get("user", "Tomer")]
    chats = [{"id": i + 1, "name": p, "first": p, "username": ALIASES.get(p, p.lower()), "rank": i} for i, p in enumerate(people)]
    return nf_parse(text, chat["title"], chat["sender"], source="eval", is_private=chat["type"] == "dm",
                    today=dt.date.fromisoformat(chat["date"]), chats=chats)
