"""WS2 shared helpers: env, types fallback, the ONE read-only Telethon client, cached chat lists.

Only WS2 code opens the Telethon session. A file lock makes sure only one client is open at a time
(a second concurrent client can get the session logged out).
"""
import os, json, fcntl, contextlib, datetime as dt
from pathlib import Path
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv(Path.home() / "hack" / ".env")
SETTINGS = Path.home() / "hack-settings"
SESSION = SETTINGS / "never_forget"
LOCK = SETTINGS / "never_forget.lock"
CHATS_CACHE = SETTINGS / "private_chats.json"   # [{id, name, first, username, rank}], users only, no bots
GROUP_CACHE = SETTINGS / "tg_group.json"        # {"chat_id": int, "title": str}
TOMER_CHAT = SETTINGS / "tg_chat.json"          # {"tomer_chat_id": int}
DEMO_GROUP_TITLE = os.environ.get("NF_DEMO_GROUP", "Minerva SF (demo)")

# ---- shared types: use nf.types (WS3) when present, else local copies matching INTERFACES.md ----
try:
    from nf.types import Trigger, Evidence, Option, Receipt  # noqa: F401
except Exception:  # pragma: no cover - fallback until WS3 lands
    from datetime import date

    @dataclass
    class Trigger:
        friend_name: str
        source: str            # "dm" | "group" | "real" | "panel"
        text: str
        birthday: date
        days_late: int
        chat_id: int | None

    @dataclass
    class Evidence:
        quote: str
        date: str
        sender: str
        kind: str
        msg_id: int
        gift_angle: str

    @dataclass
    class Option:
        title: str
        price: float
        currency: str
        store: str
        url: str
        image: str
        evidence: Evidence
        notte_session_id: str | None = None

    @dataclass
    class Receipt:
        option: Option
        total: float
        shipping: float
        tax: float
        status: str
        proof: dict


def tomer_chat_id() -> int:
    v = os.environ.get("TG_TOMER_CHAT_ID")
    if v: return int(v)
    return int(json.loads(TOMER_CHAT.read_text())["tomer_chat_id"])


def bot_tokens() -> dict:
    """Fake-friend bots that have a token. Empty tokens (e.g. TG_BOT_SAM) are treated as absent."""
    out = {}
    for n in ("MAYA", "NOA", "DANIEL", "LIOR", "SAM"):
        t = os.environ.get(f"TG_BOT_{n}", "").strip()
        if t: out[n.capitalize()] = t
    return out


def _blocked(*a, **k):
    raise RuntimeError("Never Forget is read only: sending as Tomer is disabled")


def make_client():
    """Telethon client with every send/modify method patched to raise."""
    from telethon import TelegramClient
    for m in ("send_message", "send_file", "forward_messages", "edit_message", "delete_messages",
              "send_read_acknowledge", "pin_message", "unpin_message", "send_reaction"):
        if hasattr(TelegramClient, m):
            setattr(TelegramClient, m, _blocked)
    return TelegramClient(str(SESSION), int(os.environ["TELEGRAM_API_ID"]), os.environ["TELEGRAM_API_HASH"])


@contextlib.asynccontextmanager
async def open_client():
    """async with open_client() as c: ...  (exclusive, read only, always disconnected after)."""
    LOCK.touch(exist_ok=True)
    fh = open(LOCK, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        raise RuntimeError("Telethon session is already open in another process (listener running?)")
    c = make_client()
    try:
        await c.connect()
        if not await c.is_user_authorized():
            raise RuntimeError("Telethon session not authorized; rerun spikes/s4_telethon.py login")
        yield c
    finally:
        await c.disconnect()
        fcntl.flock(fh, fcntl.LOCK_UN); fh.close()


async def refresh_caches(client) -> list[dict]:
    """Cache Tomer's private chats with real users (for name resolution) and the demo group id."""
    chats, rank = [], 0
    async for d in client.iter_dialogs(limit=None):
        e = d.entity
        if d.is_user and not getattr(e, "bot", False) and not getattr(e, "is_self", False) and not getattr(e, "deleted", False):
            chats.append({"id": d.id, "name": d.name or "", "first": (getattr(e, "first_name", "") or "").strip(),
                          "last": (getattr(e, "last_name", "") or "").strip(),
                          "username": getattr(e, "username", None), "rank": rank})
            rank += 1
        elif (d.is_group) and (d.name or "").strip() == DEMO_GROUP_TITLE:
            GROUP_CACHE.write_text(json.dumps({"chat_id": d.id, "title": d.name}))
    CHATS_CACHE.write_text(json.dumps(chats, ensure_ascii=False))
    return chats


def load_chats() -> list[dict]:
    return json.loads(CHATS_CACHE.read_text()) if CHATS_CACHE.exists() else []


def demo_group_id() -> int | None:
    v = os.environ.get("TG_DEMO_GROUP_ID")
    if v: return int(v)
    return json.loads(GROUP_CACHE.read_text())["chat_id"] if GROUP_CACHE.exists() else None


def today_pt() -> dt.date:
    from zoneinfo import ZoneInfo
    return dt.datetime.now(ZoneInfo("America/Los_Angeles")).date()


if __name__ == "__main__":  # python -m nf.tg_common  -> refresh caches (prints counts only)
    import asyncio

    async def _m():
        async with open_client() as c:
            chats = await refresh_caches(c)
        print(f"cached {len(chats)} private chats; demo group id cached: {demo_group_id() is not None}")
    asyncio.run(_m())
