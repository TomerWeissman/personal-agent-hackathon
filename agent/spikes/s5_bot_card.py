"""Spike S5: agent bot sends one gift option card (photo + caption + inline buttons) to Tomer.

Tomer must have tapped Start on the agent bot. Chat id comes from TG_TOMER_CHAT_ID,
else from the latest /start in getUpdates.
"""
import os, json, time, asyncio, _env
from pathlib import Path
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup

async def main():
    bot = Bot(os.environ["TG_BOT_AGENT"])
    me = await bot.get_me(); print("bot:", me.username)
    chat_id = os.environ.get("TG_TOMER_CHAT_ID")
    saved = Path.home() / "hack-settings" / "tg_chat.json"
    if not chat_id and saved.exists():
        chat_id = json.loads(saved.read_text()).get("tomer_chat_id")
    if not chat_id:
        print("WAITING for Tomer to message the agent bot (send /start or hi), up to 30 min", flush=True)
        offset, t0 = None, time.time()
        while not chat_id and time.time() - t0 < 1800:
            ups = await bot.get_updates(offset=offset, timeout=25)
            for u in ups:
                offset = u.update_id + 1
                if u.effective_chat and u.effective_chat.type == "private":
                    chat_id = u.effective_chat.id
        if not chat_id: print("timed out"); return
        saved.write_text(json.dumps({"tomer_chat_id": chat_id}))
        print("saved Tomer's chat id to ~/hack-settings/tg_chat.json")
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("Buy this", callback_data="buy:spike"),
                                InlineKeyboardButton("View in store", url="https://example.com")]])
    await bot.send_photo(chat_id, photo="https://picsum.photos/seed/neverforget/600/400",
        caption="🎁 Spike card · Option 1 of 3\nCeramic pour-over set · $34 · example store\n"
                "“I keep burning my coffee” (Mar 4)\nBudget $40 · cap $75",
        reply_markup=kb)
    print("S5 PASS: card sent to Tomer's private chat with the agent bot")

asyncio.run(main())
