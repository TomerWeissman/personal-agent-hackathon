"""The demo's side of the buyer hand-off (docs/PRD-buyer-handoff.md R2, R5, R8, R11): one hand-off at a time per
visitor, the live view paused while it is open, region pictures streamed to that visitor only, their clicks
taken in with an id, a sequence number and a rate limit. Builder B's module; Builder A's widget app wires it in:

    desk = HandoffDesk(watch_hub) if handoff_enabled() and public demo else None
    engine.on_handoff = lambda page: desk.on_handoff(page, lease_owner())        # the engine hook
    GET  /api/handoff/stream  -> StreamingResponse(desk.stream(session.token), text/event-stream)
    POST /api/handoff/click   -> desk.click(session.token, body)   (after the app's CSRF/Origin/owner checks)

Never logs a position or a picture (counts only, in engine/handoff.py)."""

import asyncio
import contextlib
import json
import os
import secrets
import time
from collections.abc import AsyncIterator

from everything_checkout.engine import handoff as ho

CLICKS_PER_MINUTE = 60
STREAM_WAIT_S = 30  # how long a stream waits for a hand-off to open before it says "none"


def handoff_enabled(env=os.environ) -> bool:
    """R11: the kill switch. Unset, the engine never gets the hook and nothing changes."""
    return env.get("EC_HANDOFF") == "1"


class Desk:
    def __init__(self, token: str):
        self.token = token
        self.id = secrets.token_urlsafe(9)
        self.inputs: asyncio.Queue = asyncio.Queue(maxsize=ho.MAX_INPUTS)
        self.pictures: asyncio.Queue = asyncio.Queue(maxsize=2)
        self.clicks: list[float] = []
        self.result = ""


class HandoffDesk:
    def __init__(self, watch_hub=None, clock=time.monotonic, factory=ho.Handoff):
        self.watch_hub, self.clock, self.factory = watch_hub, clock, factory
        self.desks: dict[str, Desk] = {}
        self.opened = asyncio.Event()

    async def on_handoff(self, page, token: str) -> str:
        """The engine's hook: a CAPTCHA is in sight on `page` for the visitor `token`. Runs the hand-off to its
        end and returns how it ended ("solved", "took too long", ...). One per visitor (R1)."""
        if not token or token in self.desks:
            return "no hand-off"
        desk = Desk(token)
        self.desks[token] = desk
        if self.watch_hub is not None:  # R2: the full-page view stops while only the region is shown
            with contextlib.suppress(Exception):
                await self.watch_hub.stop(token)
        self.opened.set()
        self.opened = asyncio.Event()

        async def send(seq: int, jpeg: str, area) -> None:
            if desk.pictures.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    desk.pictures.get_nowait()  # newest wins: a slow link skips pictures
            desk.pictures.put_nowait({"id": desk.id, "seq": seq, "jpeg": jpeg,
                                      "w": round(area.width), "h": round(area.height)})  # fmt: skip

        try:
            desk.result = await ho.run(self.factory(page), send, desk.inputs)
        except Exception as error:  # never let the hand-off crash the run; counts are logged by close()
            desk.result = f"failed ({type(error).__name__})"
        finally:
            self.desks.pop(token, None)
            with contextlib.suppress(asyncio.QueueFull):
                desk.pictures.put_nowait({"end": desk.result})
        return desk.result

    def current(self, token: str) -> Desk | None:
        return self.desks.get(token)

    def click(self, token: str, body: dict) -> tuple[int, str]:
        """(HTTP status, answer) for a click from the visitor `token` (R8): their own open hand-off, its id,
        within the rate limit, a well-formed (seq, fx, fy). The click itself is checked again on the page."""
        desk = self.desks.get(token)
        if desk is None:
            return 404, "no hand-off is open"
        if not isinstance(body, dict) or body.get("id") != desk.id:
            return 409, "that hand-off is over"
        now = self.clock()
        desk.clicks = [t for t in desk.clicks if t > now - 60]
        if len(desk.clicks) >= CLICKS_PER_MINUTE:
            return 429, "too many clicks"
        try:
            seq, fx, fy = int(body["seq"]), float(body["fx"]), float(body["fy"])
        except (KeyError, TypeError, ValueError):
            return 400, "bad click"
        if desk.inputs.full():
            return 429, "busy"
        desk.clicks.append(now)
        desk.inputs.put_nowait({"click": [seq, fx, fy]})
        return 202, "queued"

    async def stream(self, token: str) -> AsyncIterator[str]:
        """SSE for the visitor's own hand-off: `picture` events, then one `end`."""
        desk = self.desks.get(token)
        if desk is None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wait_for(token), STREAM_WAIT_S)
            desk = self.desks.get(token)
        if desk is None:
            yield 'event: end\ndata: {"result": "none"}\n\n'
            return
        while True:
            item = await desk.pictures.get()
            if "end" in item:
                yield f"event: end\ndata: {json.dumps({'result': item['end']})}\n\n"
                return
            yield f"event: picture\ndata: {json.dumps(item)}\n\n"

    async def _wait_for(self, token: str) -> None:
        while token not in self.desks:
            await self.opened.wait()
