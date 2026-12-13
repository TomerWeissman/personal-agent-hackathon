"""The live watch view of the PUBLIC DEMO (INBOX 2026-12-11T18:10Z, 18:12Z): the engine's browser on the
store's checkout, streamed to the one visitor whose dry run it is, as small JPEG frames.

How: Chrome DevTools `Page.startScreencast` on the run's own page (format jpeg, quality 50, max 640 px wide),
each frame acknowledged with `Page.screencastFrameAck` (Chrome sends the next only after the ack) and passed on
at most FPS times a second; frames in between are dropped. A frame lives only in memory, in a queue of at most
QUEUE frames for that one watcher, and is never written to disk, logged, or kept after it is sent. The stream
stops when the run ends (`stop()`), when the visitor goes away, or after MAX_SECONDS.

Demo only, by construction:
- `WatchPolicy` must say public demo AND dry-run-only AND real orders off; anything else refuses to start
  (the signed-in real-purchase page and sites that embed the widget never get a watch view; a real card must
  never be on screen). The demo takes the public test card only, so no masking is needed.
- One watch per visitor and at most MAX_GLOBAL at once on the machine (the extra load is a CDP stream on a page
  the run already has open; no extra browser). Each watch is keyed by (run id, visitor id); `get()` hands it
  only to that same visitor.

Integration for the demo app (see HANDOFF.md, "Live watch view"):
    hub = WatchHub(WatchPolicy(public_demo=True, dry_run_only=True, allow_real=False))
    watch = await hub.start(page, run_id, visitor_id)      # when Pay is pressed, on the staged page
    ... GET /api/watch?run=<id>  ->  StreamingResponse(sse(hub.get(run_id, visitor_id)), text/event-stream)
    await hub.stop(run_id)                                  # when the run ends (outcome) or is cancelled
"""

import asyncio
import base64
import contextlib
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from urllib.parse import urlsplit

from everything_checkout.engine import follow

FPS = 5
QUALITY = 50
MAX_WIDTH = 640
MAX_HEIGHT = 480
# Chrome sends the next screencast frame only after the last one is acknowledged, and encodes every frame it
# may send: acked at once, it encoded about 60 a second (up to about 2.4 cores on an animated page, Builder A,
# 2026-12-11). Asking for every 12th frame cut that but left a still page with no frame at all. So: every frame
# (a still page still gets its one frame), and the ACK is paced: a frame is acknowledged only once the visitor's
# newest frame has been sent and at least ACK_GAP_S has passed since the last ack, which caps encoding at about
# 1 / ACK_GAP_S frames a second; a visitor who isn't reading stops the encoding altogether.
EVERY_NTH_FRAME = 1
ACK_GAP_S = 0.2
QUEUE = 2
MAX_GLOBAL = 2
MAX_SECONDS = 180
END = object()


class WatchRefused(Exception):
    """The watch view may not start here (not the public demo, not dry-run-only, or over a limit)."""


@dataclass(frozen=True)
class WatchPolicy:
    public_demo: bool
    dry_run_only: bool
    allow_real: bool

    def check(self) -> None:
        if not (self.public_demo and self.dry_run_only and not self.allow_real):
            raise WatchRefused("the live view exists only on the public demo, in dry-run-only mode")


class Watch:
    """One visitor's stream of one run's page."""

    def __init__(self, run_id: str, visitor_id: str, fps: int = FPS, clock=time.monotonic):
        self.run_id, self.visitor_id = run_id, visitor_id
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE)
        self.session = None
        self.host = ""
        self.frames_sent = 0
        self.frames_dropped = 0
        self.started = clock()
        self._clock = clock
        self._gap = 1.0 / fps
        self._last = float("-inf")
        self.ended = False
        self.page = None
        self.on_nav = None
        self.acker = None
        self.pending_ack = None
        self.acks = 0
        self.frame_in = asyncio.Event()

    def offer(self, jpeg_b64: str) -> bool:
        """A frame from Chrome: kept only if FPS allows and the visitor's queue has room (else the oldest
        goes). Never stored anywhere else."""
        if self.ended:
            return False
        now = self._clock()
        if now - self._last < self._gap - 1e-6:
            self.frames_dropped += 1
            return False
        self._last = now
        if self.queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self.queue.get_nowait()
                self.frames_dropped += 1
        self.queue.put_nowait(jpeg_b64)
        return True

    def end(self) -> None:
        if self.ended:
            return
        self.ended = True
        while not self.queue.empty():  # frames not yet sent are dropped, not kept
            with contextlib.suppress(asyncio.QueueEmpty):
                self.queue.get_nowait()
        self.queue.put_nowait(END)

    async def frames(self) -> AsyncIterator[str]:
        while True:
            item = await self.queue.get()
            if item is END:
                return
            self.frames_sent += 1
            yield item


class WatchHub:
    def __init__(self, policy: WatchPolicy, max_global: int = MAX_GLOBAL, max_seconds: float = MAX_SECONDS):
        policy.check()  # refuses at construction too, so a non-demo app can't even hold one
        self.policy = policy
        self.max_global = max_global
        self.max_seconds = max_seconds
        self.watches: dict[str, Watch] = {}
        self._timers: dict[str, asyncio.Task] = {}

    def active(self) -> int:
        return sum(1 for w in self.watches.values() if not w.ended)

    async def start(
        self,
        page,
        run_id: str,
        visitor_id: str,
        fps: int = FPS,
        quality: int = QUALITY,
        max_width: int = MAX_WIDTH,
        max_height: int = MAX_HEIGHT,
    ) -> Watch:
        self.policy.check()
        if any(w.visitor_id == visitor_id and not w.ended for w in self.watches.values()):
            raise WatchRefused("one live view per visitor")
        if self.active() >= self.max_global:
            raise WatchRefused("too many live views right now")
        watch = Watch(run_id, visitor_id, fps)
        watch.host = urlsplit(page.url).hostname or ""
        session = await page.context.new_cdp_session(page)
        watch.session = session

        async def on_frame(event: dict) -> None:
            watch.offer(event.get("data", ""))
            watch.pending_ack = event.get("sessionId")
            watch.frame_in.set()

        async def acker() -> None:
            last = 0.0
            loop = asyncio.get_running_loop()
            while not watch.ended:
                await watch.frame_in.wait()
                watch.frame_in.clear()
                while not watch.queue.empty() and not watch.ended:  # until the newest frame was sent
                    await asyncio.sleep(0.02)
                await asyncio.sleep(max(0.0, last + ACK_GAP_S - loop.time()))
                if watch.ended:
                    return
                if (
                    watch.pending_ack is None
                ):  # already acked (two frames woke us once): keep going, never stop
                    continue
                with contextlib.suppress(Exception):
                    await session.send("Page.screencastFrameAck", {"sessionId": watch.pending_ack})
                watch.pending_ack, last = None, loop.time()
                watch.acks += 1

        session.on("Page.screencastFrame", lambda event: asyncio.ensure_future(on_frame(event)))
        watch.acker = asyncio.ensure_future(acker())
        watch.page, watch.on_nav = page, (lambda frame: _track_host(watch, page, frame))
        page.on("framenavigated", watch.on_nav)
        await session.send(
            "Page.startScreencast",
            {"format": "jpeg", "quality": quality, "maxWidth": max_width, "maxHeight": max_height,
             "everyNthFrame": EVERY_NTH_FRAME},
        )  # fmt: skip
        follow.watch(page)  # the engine scrolls what it works on into view while someone watches
        self.watches[run_id] = watch
        self._timers[run_id] = asyncio.ensure_future(self._expire(run_id))
        return watch

    def get(self, run_id: str, visitor_id: str) -> Watch | None:
        """The run's watch, only for the visitor who started it."""
        watch = self.watches.get(run_id)
        if watch is None or watch.visitor_id != visitor_id:
            return None
        return watch

    async def stop(self, run_id: str) -> None:
        watch = self.watches.pop(run_id, None)
        timer = self._timers.pop(run_id, None)
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()
        if watch is None:
            return
        watch.end()
        watch.frame_in.set()
        if watch.acker is not None and watch.acker is not asyncio.current_task():
            watch.acker.cancel()
        if watch.page is not None:
            follow.unwatch(watch.page)
        if watch.page is not None and watch.on_nav is not None:
            with contextlib.suppress(Exception):
                watch.page.remove_listener("framenavigated", watch.on_nav)
        if watch.session is not None:
            with contextlib.suppress(Exception):
                await watch.session.send("Page.stopScreencast")
            with contextlib.suppress(Exception):
                await watch.session.detach()
            watch.session = None

    async def stop_all(self) -> None:
        for run_id in list(self.watches):
            await self.stop(run_id)

    async def _expire(self, run_id: str) -> None:
        await asyncio.sleep(self.max_seconds)
        await self.stop(run_id)


def _track_host(watch: Watch, page, frame) -> None:
    with contextlib.suppress(Exception):
        if frame == page.main_frame:
            watch.host = urlsplit(frame.url).hostname or watch.host


async def sse(watch: Watch | None) -> AsyncIterator[str]:
    """Server-sent events for the demo page: `frame` events with the JPEG (base64) and the store's host, then
    one `end`. Nothing here keeps or logs a frame."""
    if watch is None:
        yield "event: end\ndata: {}\n\n"
        return
    async for jpeg in watch.frames():
        yield f"event: frame\ndata: {json.dumps({'jpeg': jpeg, 'host': watch.host})}\n\n"
    yield "event: end\ndata: {}\n\n"


def is_jpeg(jpeg_b64: str) -> bool:
    """For tests: the frame decodes (in memory) to a JPEG."""
    with contextlib.suppress(Exception):
        return base64.b64decode(jpeg_b64)[:3] == b"\xff\xd8\xff"
    return False
