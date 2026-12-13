"""Spike S5: agent bot sends one gift option card (photo + caption + inline buttons) to Tomer.

Tomer must have tapped Start on the agent bot. Chat id comes from TG_TOMER_CHAT_ID,
else from the latest /start in getUpdates.
"""
import os, asyncio, _env
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup

async def main():
    bot = Bot(os.environ["TG_BOT_AGENT"])
    me = await bot.get_me(); print("bot:", me.username)
    chat_id = os.environ.get("TG_TOMER_CHAT_ID")
    if not chat_id:
        ups = await bot.get_updates(limit=50)
        ids = [u.effective_chat.id for u in ups if u.effective_chat and u.effective_chat.type == "private"]
        if not ids: print("no private chat found: Tomer, tap Start on the agent bot"); return
        chat_id = ids[-1]
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("Buy this", callback_data="buy:spike"),
                                InlineKeyboardButton("View in store", url="https://example.com")]])
    await bot.send_photo(chat_id, photo="https://picsum.photos/seed/neverforget/600/400",
        caption="🎁 Spike card · Option 1 of 3\nCeramic pour-over set · $34 · example store\n"
                "“I keep burning my coffee” (Mar 4)\nBudget $40 · cap $75",
        reply_markup=kb)
    print("S5 PASS: card sent to Tomer's private chat with the agent bot")

asyncio.run(main())
