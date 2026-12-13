"""Agent bot (@NeverForgetTomerBot): option cards, taps, "buy him X" overrides, receipts. Only ever talks to Tomer.

This module is the ONLY poller of the agent bot (getUpdates). Updates from anyone but Tomer are ignored.

Sync API used by nf.run:
  send_options_and_wait(options, timeout=900) -> Option   # blocks until a "Buy this" tap
      raises Override(text) when Tomer replies in free text (e.g. "no, actually buy him a Belgium scarf")
      raises TimeoutError if nothing comes in `timeout` seconds
  send_receipt(receipt)                                    # "Paid (test mode)" / held / skipped
  ask_which_friend(name) -> str | None                    # asks Tomer, returns his text answer (or None on timeout)
  send_text(text)
Async versions: a_send_options_and_wait, a_send_receipt, a_ask_which_friend, a_send_text.
Callback style (for a long-running process): await wait_for_reply(on_buy=..., on_override=...).

Test: python -m nf.bot --test      (sends 2 [test] cards, waits for a tap or text, sends a [test] receipt)
"""
import os, io, sys, html, asyncio, secrets
from nf.tg_common import tomer_chat_id, Option, Receipt, Evidence
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from telegram.constants import ParseMode


class Override(Exception):
    """Tomer replied with free text instead of tapping, e.g. 'no, actually buy him X'. .text has his message."""
    def __init__(self, text: str):
        super().__init__(text); self.text = text


def _bot() -> Bot:
    return Bot(os.environ["TG_BOT_AGENT"])


def _e(s) -> str:
    return html.escape(str(s or ""))


def _money(x, cur="USD") -> str:
    try: return f"${float(x):.2f}" if cur in ("USD", "$", None, "") else f"{float(x):.2f} {cur}"
    except Exception: return str(x)


def _date(d: str) -> str:
    import datetime as dt
    try: return dt.date.fromisoformat(str(d)[:10]).strftime("%b %-d, %Y")
    except Exception: return str(d or "")


def card_caption(o: Option, i: int, n: int) -> str:
    ev = o.evidence
    lines = [f"🎁 <b>Option {i} of {n}</b>", f"<b>{_e(o.title)}</b>",
             f"{_money(o.price, o.currency)} · {_e(o.store)}"]
    if ev and ev.quote:
        who = f"{_e(ev.sender)}, " if ev.sender and ev.sender != "Tomer" else ""
        lines.append(f"\n💬 <i>“{_e(ev.quote[:300])}”</i>\n— {who}{_e(_date(ev.date))}")
        if ev.gift_angle: lines.append(f"Why: {_e(ev.gift_angle[:200])}")
    return "\n".join(lines)[:1000]


async def _flush_updates(bot) -> int:
    """Skip anything sent before now so old taps don't count. Returns the next offset."""
    ups = await bot.get_updates(offset=-1, timeout=0)
    return (ups[-1].update_id + 1) if ups else 0


async def _send_card(bot, chat, caption, kb, image):
    if image:
        try:
            return await bot.send_photo(chat, photo=image, caption=caption, parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception:
            try:  # Telegram can't fetch some store CDNs: download and upload the bytes ourselves
                import httpx
                r = httpx.get(image, timeout=10, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"})
                r.raise_for_status()
                return await bot.send_photo(chat, photo=io.BytesIO(r.content), caption=caption,
                                            parse_mode=ParseMode.HTML, reply_markup=kb)
            except Exception:
                pass
    return await bot.send_message(chat, caption, parse_mode=ParseMode.HTML, reply_markup=kb,
                                  disable_web_page_preview=True)


async def a_send_options(options: list[Option], header: str | None = None, bot=None):
    """Send one card per option. Returns (run_tag, offset) for wait_for_reply."""
    bot = bot or _bot(); chat = tomer_chat_id()
    offset = await _flush_updates(bot)
    tag = secrets.token_hex(3)
    if header:
        await bot.send_message(chat, header, parse_mode=ParseMode.HTML)
    for i, o in enumerate(options, 1):
        row = [InlineKeyboardButton("Buy this", callback_data=f"buy:{tag}:{i - 1}")]
        if o.url and o.url.startswith("http"):
            row.append(InlineKeyboardButton("View in store", url=o.url))
        await _send_card(bot, chat, card_caption(o, i, len(options)), InlineKeyboardMarkup([row]), o.image)
    await bot.send_message(chat, "Tap <b>Buy this</b> on one, or reply e.g. <i>“no, actually buy him a scarf”</i>.",
                           parse_mode=ParseMode.HTML)
    return tag, offset


async def wait_for_reply(tag: str | None, offset: int, timeout: float = 900, bot=None, toast: str = "Buying it 🛒", chosen=None):
    """Poll until Tomer taps a card of this run (-> ('buy', index)) or sends text (-> ('text', str))."""
    bot = bot or _bot(); chat = tomer_chat_id()
    loop = asyncio.get_running_loop(); end = loop.time() + timeout
    while loop.time() < end:
        ups = await bot.get_updates(offset=offset, timeout=min(25, max(1, int(end - loop.time()))),
                                    allowed_updates=["message", "callback_query"])
        for u in ups:
            offset = u.update_id + 1
            if u.callback_query:
                q = u.callback_query
                if q.from_user.id != chat: continue
                parts = (q.data or "").split(":")
                if tag and len(parts) == 3 and parts[0] == "buy" and parts[1] == tag:
                    try: await q.answer(toast)
                    except Exception: pass
                    try: await q.edit_message_reply_markup(InlineKeyboardMarkup(
                            [[InlineKeyboardButton(chosen(int(parts[2])) if chosen else "✅ Chosen", callback_data="noop")]]))
                    except Exception: pass
                    await bot.get_updates(offset=offset, timeout=0)  # ack
                    return "buy", int(parts[2])
                try: await q.answer("That card is from an older run")
                except Exception: pass
            elif u.message and u.message.chat.id == chat and u.message.text and not u.message.text.startswith("/"):
                await bot.get_updates(offset=offset, timeout=0)  # ack
                return "text", u.message.text.strip()
    raise TimeoutError("no reply from Tomer")


async def a_send_options_and_wait(options: list[Option], timeout: float = 900, header: str | None = None) -> Option:
    bot = _bot()
    async with bot:
        tag, offset = await a_send_options(options, header, bot)
        kind, val = await wait_for_reply(tag, offset, timeout, bot)
        if kind == "buy":
            o = options[val]
            await bot.send_message(tomer_chat_id(), f"🛒 Got it: <b>{_e(o.title)}</b>. Checking out…", parse_mode=ParseMode.HTML)
            return o
        await bot.send_message(tomer_chat_id(), f"🔎 Okay, searching for: <i>{_e(val)}</i> (same budget and cap).",
                               parse_mode=ParseMode.HTML)
        raise Override(val)


def send_options_and_wait(options: list[Option], timeout: float = 900, header: str | None = None) -> Option:
    return asyncio.run(a_send_options_and_wait(options, timeout, header))


def receipt_text(r: Receipt) -> str:
    o = r.option
    if r.status == "paid_test_mode":
        head = "✅ <b>Paid</b>"
    elif r.status == "held_over_budget":
        head = "✋ <b>Held: over budget</b>. Nothing was bought."
    else:
        head = f"⏭️ <b>Skipped</b> ({_e(r.status)})"
    lines = [head, f"<b>{_e(o.title)}</b> · {_e(o.store)}",
             f"Item {_money(o.price, o.currency)} · shipping {_money(r.shipping, o.currency)} · tax {_money(r.tax, o.currency)}",
             f"<b>Total {_money(r.total, o.currency)}</b>"]
    reason = (r.proof or {}).get("reason") or (r.proof or {}).get("note")
    if reason: lines.append(_e(str(reason)[:300]))
    return "\n".join(lines)


async def a_send_receipt(receipt: Receipt):
    bot = _bot()
    async with bot:
        await bot.send_message(tomer_chat_id(), receipt_text(receipt), parse_mode=ParseMode.HTML,
                               disable_web_page_preview=True)


def send_receipt(receipt: Receipt):
    return asyncio.run(a_send_receipt(receipt))


async def a_send_text(text: str, parse_html: bool = False):
    bot = _bot()
    async with bot:
        await bot.send_message(tomer_chat_id(), text, parse_mode=ParseMode.HTML if parse_html else None)


def send_text(text: str, parse_html: bool = False):
    return asyncio.run(a_send_text(text, parse_html))


async def a_ask_which_friend(name: str, timeout: float = 600) -> str | None:
    bot = _bot()
    async with bot:
        offset = await _flush_updates(bot)
        await bot.send_message(tomer_chat_id(), f"🎂 I saw a birthday for <b>{_e(name)}</b> but can't match them to one of "
                               f"your chats. Who is it? Reply with their name as it appears in Telegram (or 'skip').",
                               parse_mode=ParseMode.HTML)
        try:
            kind, val = await wait_for_reply(None, offset, timeout, bot)
        except TimeoutError:
            return None
        return None if (kind != "text" or val.lower() in ("skip", "no", "none")) else val


def ask_which_friend(name: str, timeout: float = 600) -> str | None:
    return asyncio.run(a_ask_which_friend(name, timeout))


async def a_ask_buy_gift(name: str, days_late: int = 0, timeout: float = 900) -> bool:
    """'X has/had a birthday! Want to buy them a gift?' with Yes / No. True only on Yes (tap or text)."""
    bot = _bot(); chat = tomer_chat_id()
    async with bot:
        offset = await _flush_updates(bot)
        tag = secrets.token_hex(3)
        when = "has a birthday today" if days_late <= 0 else ("had a birthday yesterday" if days_late == 1
                                                              else f"had a birthday {days_late} days ago")
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("Yes 🎁", callback_data=f"buy:{tag}:0"),
                                    InlineKeyboardButton("No", callback_data=f"buy:{tag}:1")]])
        await bot.send_message(chat, f"🎂 <b>{_e(name)}</b> {when}! Want to buy them a gift?",
                               parse_mode=ParseMode.HTML, reply_markup=kb)
        try:
            kind, val = await wait_for_reply(tag, offset, timeout, bot, toast="👍",
                                             chosen=lambda i: "✅ Yes" if i == 0 else "No")
        except TimeoutError:
            return False
        yes = (val == 0) if kind == "buy" else str(val).strip().lower().startswith(("y", "sure", "ok", "yes"))
        await bot.send_message(chat, f"On it: reading your chat with {_e(name)} for gift ideas 🔎" if yes
                               else f"Okay, skipping {_e(name)}'s birthday.", parse_mode=ParseMode.HTML)
        return yes


def ask_buy_gift(name: str, days_late: int = 0, timeout: float = 900) -> bool:
    return asyncio.run(a_ask_buy_gift(name, days_late, timeout))


if __name__ == "__main__" and "--test" in sys.argv:
    ev = Evidence(quote="Join me on my ramen tour!!", date="2026-04-17", sender="Megan", kind="likes", msg_id=0,
                  gift_angle="ramen lover")
    opts = [Option("[test] Ramen bowl set", 29.0, "USD", "test-store", "https://example.com",
                   "https://picsum.photos/seed/nf-ramen/600/400", ev),
            Option("[test] Hiking socks", 18.0, "USD", "test-store", "https://example.com", "", ev)]
    try:
        o = send_options_and_wait(opts, timeout=float(os.environ.get("NF_TEST_TIMEOUT", 300)),
                                  header="[test] Never Forget bot check")
        print("tapped:", o.title)
        send_receipt(Receipt(o, o.price + 5, 5.0, 0.0, "paid_test_mode", {"note": "[test] receipt"}))
    except Override as e:
        print("override text received (length", len(e.text), ")")
    except TimeoutError:
        print("no reply (timeout)")
