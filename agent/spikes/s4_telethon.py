"""Spike S4: fresh Telethon user session (read only) and read one chat.

Login without a TTY: the script requests the code, then waits for Tomer to write it to
~/hack-settings/tg_code.txt (and the 2FA password, if any, to ~/hack-settings/tg_2fa.txt).
Session file lives in ~/hack-settings (never in the repo).
Usage: python s4_telethon.py [chat name to read]
"""
import os, sys, time, asyncio, _env
from pathlib import Path
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError

SETTINGS = Path.home() / "hack-settings"; SETTINGS.mkdir(exist_ok=True)
CODE, PW = SETTINGS / "tg_code.txt", SETTINGS / "tg_2fa.txt"

def _blocked(*a, **k): raise RuntimeError("Never Forget is read only: sending as Tomer is disabled")
for m in ("send_message", "send_file", "forward_messages", "edit_message", "delete_messages", "send_read_acknowledge"):
    setattr(TelegramClient, m, _blocked)

async def wait_file(p, what, timeout=1800):
    print(f"WAITING for {what} in {p} (up to {timeout//60} min)", flush=True)
    t = time.time()
    while time.time() - t < timeout:
        if p.exists() and p.read_text().strip():
            v = p.read_text().strip(); p.unlink(); return v
        await asyncio.sleep(2)
    raise TimeoutError(what)

async def main():
    c = TelegramClient(str(SETTINGS / "never_forget"), int(os.environ["TELEGRAM_API_ID"]), os.environ["TELEGRAM_API_HASH"])
    await c.connect()
    if not await c.is_user_authorized():
        phone = os.environ.get("TELEGRAM_PHONE") or await wait_file(SETTINGS / "tg_phone.txt", "the phone number (+country code)")
        await c.send_code_request(phone)
        code = await wait_file(CODE, "the Telegram login code")
        try:
            await c.sign_in(phone, code)
        except SessionPasswordNeededError:
            await c.sign_in(password=await wait_file(PW, "the 2FA password"))
    me = await c.get_me()
    print("logged in as user id:", me.id)
    dialogs = await c.get_dialogs(limit=30)
    print("dialogs read:", len(dialogs))
    target = sys.argv[1] if len(sys.argv) > 1 else None
    if target:
        d = next((d for d in dialogs if target.lower() in (d.name or "").lower()), None)
        if d:
            n = 0
            async for _ in c.iter_messages(d, limit=200): n += 1
            print(f"read {n} messages from one chat matching '{target}' (content not printed)")
        else:
            print(f"no dialog matching '{target}' in top 30")
    print("S4 PASS")
    await c.disconnect()

asyncio.run(main())
