"""Listener: Telethon on Tomer's account, READ ONLY (all send methods raise). Watches incoming messages in private
chats, the demo group and the fake-friend bots -> batched birthday screen -> parse -> on_trigger(trigger).

  from nf.listener import Listener
  Listener(on_trigger).run_forever()          # blocking; on_trigger(trigger) runs in a worker thread, one at a time

While a Listener runs in this process, nf.evidence.evidence(trigger) automatically reuses its Telethon client
(only one client may have the session open).
Skipped: Tomer's own messages, the agent bot's chat, channels, media without text, duplicates of the same friend
within DEDUPE_MIN minutes (the group "HBD" replies).
Usage: python -m nf.listener              # print triggers only
       python -m nf.listener --run        # each trigger runs the full pipeline (nf.run) with the bot
"""
import os, sys, time, asyncio, threading, concurrent.futures as cf
from nf.tg_common import open_client, refresh_caches, demo_group_id, bot_tokens, Trigger
from nf.screen import screen
from nf.parse import parse
from nf.events import emit

BATCH_WINDOW = 1.5   # seconds to collect messages before one screen call
DEDUPE_MIN = 10
ACTIVE = None        # the running Listener in this process (used by nf.evidence)
if __name__ == "__main__":  # run as `python -m nf.listener`: make nf.evidence find this module (and ACTIVE)
    sys.modules.setdefault("nf.listener", sys.modules[__name__])


def _bot_id(token: str) -> int | None:
    try: return int(token.split(":")[0])
    except Exception: return None


class Listener:
    def __init__(self, on_trigger=None):
        self.on_trigger = on_trigger or (lambda t: None)
        self.client = None
        self.loop = None
        self.queue: asyncio.Queue | None = None
        self.recent: dict[str, float] = {}
        self.pool = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="nf-trigger")
        self.agent_bot_id = _bot_id(os.environ.get("TG_BOT_AGENT", ""))
        self.fake_bots = {i: n for n, t in bot_tokens().items() if (i := _bot_id(t))}
        self.group_id = None

    # ---- evidence helper for other threads ----
    def call(self, coro_fn, *a, timeout=300):
        """Run coro_fn(self.client, *a) on the listener loop from another thread."""
        return asyncio.run_coroutine_threadsafe(coro_fn(self.client, *a), self.loop).result(timeout)

    async def _on_message(self, event):
        m = event.message
        if m.out or not (m.message or "").strip(): return
        if event.is_channel and not event.is_group: return
        if event.chat_id == self.agent_bot_id: return
        await self.queue.put(event)

    async def _worker(self):
        while True:
            batch = [await self.queue.get()]
            await asyncio.sleep(BATCH_WINDOW)
            while not self.queue.empty(): batch.append(self.queue.get_nowait())
            texts = [e.message.message for e in batch]
            flags = await asyncio.to_thread(screen, texts)
            emit("log", msg=f"screened {len(batch)} message(s), {sum(flags)} birthday-like")
            for e, hit in zip(batch, flags):
                if hit:
                    try: await self._handle(e)
                    except Exception as ex: emit("error", msg=f"listener parse failed: {type(ex).__name__}: {ex}")

    async def _handle(self, e):
        sender = await e.get_sender(); chat = await e.get_chat()
        sname = (getattr(sender, "first_name", None) or getattr(sender, "title", None) or "?")
        ctitle = getattr(chat, "title", None) or " ".join(x for x in (getattr(chat, "first_name", None), getattr(chat, "last_name", None)) if x) or "?"
        if e.chat_id == self.group_id: source = "group"
        elif e.is_private and e.chat_id in self.fake_bots: source = "dm"
        else: source = "real"
        t = await asyncio.to_thread(parse, e.message.message, ctitle, sname, source=source, is_private=e.is_private)
        if not t: return
        key = t.friend_name.lower(); now = time.time()
        if now - self.recent.get(key, 0) < DEDUPE_MIN * 60:
            emit("log", msg=f"duplicate birthday trigger for {t.friend_name} ignored"); return
        self.recent[key] = now
        emit("trigger", friend=t.friend_name, source=t.source, days_late=t.days_late, text=t.text,
             birthday=str(t.birthday), chat_found=t.chat_id is not None)
        self.pool.submit(self._safe_cb, t)

    def _safe_cb(self, t):
        try: self.on_trigger(t)
        except BaseException as ex: emit("error", msg=f"on_trigger failed: {type(ex).__name__}: {ex}")

    async def run(self):
        global ACTIVE
        from telethon import events
        self.loop = asyncio.get_running_loop(); self.queue = asyncio.Queue()
        async with open_client() as c:
            self.client = c
            chats = await refresh_caches(c)
            self.group_id = demo_group_id()
            c.add_event_handler(self._on_message, events.NewMessage(incoming=True))
            ACTIVE = self
            emit("log", msg=f"listener up: {len(chats)} private chats, demo group {'found' if self.group_id else 'NOT found'}, "
                            f"{len(self.fake_bots)} fake-friend bots; read only")
            try:
                worker = asyncio.create_task(self._worker())
                await c.run_until_disconnected()
            finally:
                ACTIVE = None; worker.cancel()

    def run_forever(self):
        asyncio.run(self.run())


def _pipeline(trigger: Trigger):
    """--run mode: full pipeline with the bot; unknown friend -> ask Tomer first."""
    from nf import bot, run as nfrun
    from nf.parse import resolve_friend
    if trigger.chat_id is None:
        ans = bot.ask_which_friend(trigger.friend_name)
        hit = resolve_friend(ans) if ans else None
        if not hit:
            bot.send_text(f"Okay, skipping {trigger.friend_name}'s birthday."); return
        trigger.friend_name = (hit["first"] or hit["name"]).split()[0]; trigger.chat_id = hit["id"]
    if not bot.ask_buy_gift(trigger.friend_name, trigger.days_late):
        from nf.events import emit
        emit("log", msg=f"Tomer said no to a gift for {trigger.friend_name}"); return
    args = type("A", (), {"bot": True, "pick": 1})()
    nfrun.tracing.init()
    try: nfrun.run(trigger, args)
    finally: nfrun.tracing.flush()


if __name__ == "__main__":
    cb = _pipeline if "--run" in sys.argv else (lambda t: print(f"TRIGGER {t.friend_name} late={t.days_late} src={t.source} chat={'yes' if t.chat_id else 'no'}", flush=True))
    Listener(cb).run_forever()
