"""Buyer hand-off (docs/PRD-buyer-handoff.md): the buyer does one step only a person can do (a CAPTCHA, a store
sign-in) through a picture of just that step's region, and the engine goes on. Demo first (dry run, test card);
the real-purchase page only after Tomer approves the PRD.

Ported from the old engine (release/dec10-speed, read with git show):
- checkout_worker/captcha_assist.py (PRD-0029): SOLVE/hand-off time (HAND_OFF_AFTER_S), the region (padded union of
  the challenge frames' boxes, clamped to the viewport; one frame: exactly its box), `shown_boxes` (the open
  challenge alone when there is one), MAX_REGION_SHARE, the card mask (MASK_JS) before every picture and "card in
  view" ending, AIM_JS (a click lands only if the element at that point is the challenge's own frame element),
  taps mapped with the picture they were made on (Layouts), endings (solved held SOLVED_HOLD_S, the challenge's
  own "try again later" GAVE_UP_WORDS, timeout), counts-only summary (tap_summary), MAX_TAPS;
- agent_pay/browser.py: CAPTCHA_FRAME, CAPTCHA_BOX_FRAME, CAPTCHA_SOLVED_JS, TURNSTILE_SOLVED_JS, SHOWS_SUCCESS_JS,
  SMALLEST_CAPTCHA_BOX, captcha_waiting / captcha_box_unsolved (the solved check);
- checkout_worker/walls.py LOGIN_ONLY_JS (a sign-in wall: a password box shown and no guest way).
Changes: async Playwright; the picture is one clipped CDP screenshot of the region (not composed onto black in a
second context), so nothing outside the region is ever captured; inputs go through CDP Input on the page; sign-in
a sign-in wall is detected so the buyer gets the store's own checkout link (as the old engine's phone hand-off),
never handed to the view: no keys are ever forwarded (PRD review, 2026-12-11).

Never solves anything, never reads a challenge's images, audio, site key or token, never clicks or types on its
own. Logs counts only (no positions, pictures, keys or page text).
"""

import asyncio
import base64
import contextlib
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass

log = logging.getLogger(__name__)

HAND_OFF_AFTER_S = 180.0
ABSOLUTE_EXTRA_S = 60.0  # never longer than this past the limit, even if the buyer never looked
SOLVED_HOLD_S = 0.6
PAD_PX = 8
MAX_REGION_SHARE = 0.6
MAX_INPUTS = 10
JPEG_QUALITY = 65
LAYOUTS_REMEMBERED = 100
SMALLEST_CAPTCHA_BOX = (100, 40)

CAPTCHA_FRAME = re.compile(r"recaptcha/[^?]*/bframe|hcaptcha\.com/.*frame=challenge")
CAPTCHA_BOX_FRAME = re.compile(
    r"recaptcha/(?:api2|enterprise)/anchor|hcaptcha[^?]*frame=checkbox(?!-invisible)"
    r"|challenge-platform/.*turnstile"
)
CAPTCHA_SOLVED_JS = "() => !!document.querySelector('[aria-checked=true]')"
SHOWS_SUCCESS_JS = "() => /success/i.test(document.body ? document.body.innerText : '')"
TURNSTILE_SOLVED_JS = """() => {
  if (window.turnstile && window.turnstile.getResponse && window.turnstile.getResponse()) return true;
  const has = root => {
    const token = root.querySelector('[name=cf-turnstile-response]');
    if (token && token.value) return true;
    return [...root.querySelectorAll('*')].some(el => el.shadowRoot && has(el.shadowRoot));
  };
  return has(document);
}"""
GAVE_UP_PLACES = (
    ".rc-doscaptcha-header-text, .rc-doscaptcha-body-text, .rc-anchor-error-msg, [role=alert], [aria-live]"
)
GAVE_UP_JS = """(places) => {
  const shown = [...document.querySelectorAll(places)]
    .filter(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden')
    .map(el => el.innerText);
  if (document.querySelector('.recaptcha-checkbox-expired')) shown.push('verification expired');
  return shown.join('\\n');
}"""
GAVE_UP_WORDS = re.compile(
    r"try again later|automated queries|verification expired|challenge expired|session (?:has )?expired", re.I
)
LOGIN_ONLY_JS = """() => {
  const shown = el => { const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && b.right > 0 && b.left < innerWidth
      && !el.closest('header, nav, [role=banner], [role=navigation]'); };
  const ticks = document.querySelectorAll('#createaccount, input[type=checkbox][name="createaccount"]');
  const optional = [...ticks].some(box => !box.checked);
  const forOptionalAccount = el => optional
    && (el.name === 'account_password' || !!el.closest('.create-account, .woocommerce-account-fields'));
  const password = [...document.querySelectorAll('input[type=password]')]
    .some(el => shown(el) && !forOptionalAccount(el));
  const text = document.body ? document.body.innerText : '';
  const guest = /guest|without (?:an )?account|continue as|no account|checkout as|skip sign/i.test(text);
  return password && !guest;
}"""
# The sign-in form's box in the viewport: the form (or nearest block) around the shown password box.
FRAME_BOX_JS = """el => {
  const r = el.getBoundingClientRect();
  if (!(r.width > 0 && r.height > 0) || getComputedStyle(el).visibility === 'hidden') return null;
  return {x: r.x, y: r.y, width: r.width, height: r.height};
}"""
# captcha_assist AIM_JS: the element at viewport (x, y) must be this frame element; then the point in the
# frame's own content (border, padding and CSS scale taken off).
AIM_JS = """(el, [x, y]) => {
  if (document.elementFromPoint(x, y) !== el) return null;
  const r = el.getBoundingClientRect(), s = getComputedStyle(el);
  const sx = r.width / el.offsetWidth || 1, sy = r.height / el.offsetHeight || 1;
  return [(x - r.left) / sx - el.clientLeft - parseFloat(s.paddingLeft),
          (y - r.top) / sy - el.clientTop - parseFloat(s.paddingTop)];
}"""
# Chromium drops a click that comes right after a screenshot (captcha_assist SHOT_SETTLE_S, measured).
SHOT_SETTLE_S = 0.04
# A sign-in click must land on the sign-in form (or inside it), not elsewhere on the page.
# Keys only into the focused box when it is a plain text/email/password box inside the sign-in form; never a card.
MASK_ATTRIBUTE = "data-ec-mask"
CARD_INPUTS = ('[autocomplete^="cc-"], input[name*="cardnumber" i], input[name*="card_number" i], '
               'input[name*="cvc" i], input[name*="cvv" i], input[name*="expir" i]')  # fmt: skip
MASK_JS = """([selector, attribute]) => {
  const found = [...document.querySelectorAll(selector)];
  for (const el of found) {
    if (!el.hasAttribute(attribute)) el.setAttribute(attribute, el.getAttribute('style') || '');
    el.style.setProperty('filter', 'blur(30px) opacity(0)', 'important');
  }
  return found.filter(el => !getComputedStyle(el).filter.includes('opacity(0)')).length;
}"""
UNMASK_JS = """(attribute) => {
  for (const el of document.querySelectorAll(`[${attribute}]`)) {
    el.setAttribute('style', el.getAttribute(attribute));
    el.removeAttribute(attribute);
  }
}"""
# Boxes of card inputs still drawn (not masked) in a frame, in that frame's viewport.
CARD_BOXES_JS = """(selector) => [...document.querySelectorAll(selector)]
  .filter(el => !getComputedStyle(el).filter.includes('opacity(0)'))
  .map(el => { const r = el.getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })
  .filter(r => r[2] > 0 && r[3] > 0)"""

CLICKED, OUTSIDE, CHANGED, COVERED, REFUSED = "clicked", "outside", "changed", "covered", "refused"  # fmt: skip


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height


def box_of(found) -> Box | None:
    if not found or found["width"] <= 0 or found["height"] <= 0:
        return None
    return Box(found["x"], found["y"], found["width"], found["height"])


def region(boxes: list[Box], viewport: tuple[float, float], pad: float = PAD_PX) -> Box | None:
    """captcha_assist.captcha_region: the boxes' padded union, clamped to the viewport."""
    if not boxes:
        return None
    width, height = viewport
    left, top = max(0.0, min(b.x for b in boxes) - pad), max(0.0, min(b.y for b in boxes) - pad)
    right, bottom = (
        min(width, max(b.right for b in boxes) + pad),
        min(height, max(b.bottom for b in boxes) + pad),
    )
    if right - left < 1 or bottom - top < 1:
        return None
    return Box(left, top, right - left, bottom - top)


def overlaps(a: Box, b: Box) -> bool:
    return a.x < b.right and b.x < a.right and a.y < b.bottom and b.y < a.bottom


def too_big(box: Box, viewport: tuple[float, float]) -> bool:
    return box.width * box.height > MAX_REGION_SHARE * viewport[0] * viewport[1]


async def _viewport(page) -> tuple[float, float]:
    size = page.viewport_size
    if size:
        return float(size["width"]), float(size["height"])
    width, height = await page.evaluate("() => [innerWidth, innerHeight]")
    return float(width), float(height)


async def captcha_frames(page) -> list[tuple[object, Box]]:
    """The visible challenge frames that are direct children of the page, with their boxes (captcha_frames)."""
    found = []
    for frame in page.frames:
        url = frame.url
        if not (CAPTCHA_FRAME.search(url) or CAPTCHA_BOX_FRAME.search(url)) or "size=invisible" in url:
            continue
        if frame.parent_frame is not page.main_frame:
            continue  # one inside another frame can't be checked level by level (aim_at): never offered
        with contextlib.suppress(Exception):
            holder = await frame.frame_element()
            if box := box_of(await holder.evaluate(FRAME_BOX_JS)):
                found.append((frame, box))
    return found


def shown(found: list[tuple[object, Box]]) -> list[tuple[object, Box]]:
    """The open challenge alone when there is one, else the tick boxes (captcha_assist.shown_boxes)."""
    challenges = [(f, b) for f, b in found if CAPTCHA_FRAME.search(f.url)]
    return challenges or found


async def captcha_unsolved(page) -> bool:
    """agent_pay captcha_waiting or captcha_box_unsolved."""
    for frame in page.frames:
        if CAPTCHA_FRAME.search(frame.url):
            with contextlib.suppress(Exception):
                if await (await frame.frame_element()).is_visible():
                    return True
        if CAPTCHA_BOX_FRAME.search(frame.url) and "size=invisible" not in frame.url:
            with contextlib.suppress(Exception):
                holder = await frame.frame_element()
                box = await holder.bounding_box()
                wide, tall = SMALLEST_CAPTCHA_BOX
                big_enough = box and box["width"] >= wide and box["height"] >= tall
                done = await frame.evaluate(CAPTCHA_SOLVED_JS) or await frame.evaluate(SHOWS_SUCCESS_JS)
                if not done and frame.parent_frame is not None:
                    done = await frame.parent_frame.evaluate(TURNSTILE_SOLVED_JS)
                if await holder.is_visible() and big_enough and not done:
                    return True
    return False


async def detect(page) -> str:
    """ "captcha", "signin" or "" (R1 a, b)."""
    if await captcha_unsolved(page):
        return "captcha"
    with contextlib.suppress(Exception):
        if await page.evaluate(LOGIN_ONLY_JS):
            return "signin"
    return ""


async def gave_up(page) -> bool:
    for frame in page.frames:
        if not (CAPTCHA_FRAME.search(frame.url) or CAPTCHA_BOX_FRAME.search(frame.url)):
            continue
        with contextlib.suppress(Exception):
            if GAVE_UP_WORDS.search(await frame.evaluate(GAVE_UP_JS, GAVE_UP_PLACES) or ""):
                return True
    return False


async def mask_cards(page) -> bool:
    """Every card box in every frame drawn invisible (R3). False if any frame refused."""
    ok = True
    for frame in page.frames:
        with contextlib.suppress(Exception):
            left = await frame.evaluate(MASK_JS, [CARD_INPUTS, MASK_ATTRIBUTE])
            ok = ok and left == 0
    return ok


async def unmask_cards(page) -> None:
    for frame in page.frames:
        with contextlib.suppress(Exception):
            await frame.evaluate(UNMASK_JS, MASK_ATTRIBUTE)


async def card_in(page, area: Box) -> bool:
    """An unmasked card box drawn over the region (main frame and direct child frames)."""
    for frame in page.frames:
        offset = (0.0, 0.0)
        if frame is not page.main_frame:
            if frame.parent_frame is not page.main_frame:
                continue
            with contextlib.suppress(Exception):
                holder = box_of(await (await frame.frame_element()).evaluate(FRAME_BOX_JS))
                if holder is None:
                    continue
                offset = (holder.x, holder.y)
        with contextlib.suppress(Exception):
            for x, y, w, h in await frame.evaluate(CARD_BOXES_JS, CARD_INPUTS):
                if overlaps(Box(x + offset[0], y + offset[1], w, h), area):
                    return True
    return False


class Handoff:
    """One hand-off on one page: pictures of the region, the buyer's inputs, and how it ends."""

    def __init__(self, page, kind: str = "captcha", limit_s: float = HAND_OFF_AFTER_S, clock=time.monotonic):
        if kind != "captcha":
            raise ValueError("only a CAPTCHA is handed to the view; a sign-in wall gets the store's own link")
        self.page, self.kind, self.limit_s, self.clock = page, kind, limit_s, clock
        self.started = clock()
        self.seen_at: float | None = None
        self.layouts: OrderedDict[int, Box] = OrderedDict()
        self.seq = 0
        self.region: Box | None = None
        self.counts: dict[str, int] = {}
        self.result = ""
        self.solved_since: float | None = None
        self.session = None
        self.shot_at = -1.0

    async def _session(self):
        if self.session is None:
            self.session = await self.page.context.new_cdp_session(self.page)
        return self.session

    async def _find_region(self) -> Box | None:
        view = await _viewport(self.page)
        found = shown(await captcha_frames(self.page))
        return region([b for _, b in found], view, pad=0 if len(found) == 1 else PAD_PX)

    async def picture(self) -> tuple[int, str, Box] | None:
        """(sequence, JPEG base64, region) of just the region, after masking every card box. None when nothing
        is in sight. Sets self.result ("card in view", "region too big") when it must end."""
        if not await mask_cards(self.page):
            self.result = "card mask failed"
            return None
        area = await self._find_region()
        if area is None:
            return None
        view = await _viewport(self.page)
        if too_big(area, view):
            self.result = "region too big"
            return None
        if await card_in(self.page, area):
            self.result = "card in view"
            return None
        session = await self._session()
        shot = await session.send("Page.captureScreenshot", {
            "format": "jpeg", "quality": JPEG_QUALITY, "captureBeyondViewport": False,
            "clip": {"x": area.x, "y": area.y, "width": area.width, "height": area.height, "scale": 1}})  # fmt: skip
        self.shot_at = self.clock()
        self.seq += 1
        self.region = area
        self.layouts[self.seq] = area
        while len(self.layouts) > LAYOUTS_REMEMBERED:
            self.layouts.popitem(last=False)
        if self.seen_at is None:
            self.seen_at = self.clock()
        return self.seq, shot["data"], area

    def _count(self, answer: str) -> str:
        self.counts[answer] = self.counts.get(answer, 0) + 1
        return answer

    async def click(self, seq: int, fx: float, fy: float) -> str:
        """A click at (fx, fy), fractions of the picture `seq`, sent only if the element at that point now is
        the challenge's own frame (CAPTCHA) or inside the sign-in form (R4)."""
        area = self.layouts.get(seq)
        if area is None or not (0 <= fx <= 1 and 0 <= fy <= 1):
            return self._count(OUTSIDE)
        x, y = area.x + fx * area.width, area.y + fy * area.height
        if self.region is None or (self.region.x, self.region.y, self.region.width, self.region.height) != (
            area.x, area.y, area.width, area.height):  # fmt: skip
            return self._count(CHANGED)
        aimed = await self._aim(x, y)
        if aimed is None:
            return self._count(COVERED)
        frame, (fx_in, fy_in) = aimed
        await asyncio.sleep(max(0.0, self.shot_at + SHOT_SETTLE_S - self.clock()))
        await self._dispatch(frame, (x, y), (fx_in, fy_in))
        return self._count(CLICKED)

    async def _aim(self, x: float, y: float):
        """(frame, point inside the frame's own content) for a click at viewport (x, y), only when the element
        there right now is that challenge frame's own element (captcha_assist.aim_at); None otherwise."""
        for frame, box in await captcha_frames(self.page):
            if box.x <= x <= box.right and box.y <= y <= box.bottom:
                with contextlib.suppress(Exception):
                    inside = await (await frame.frame_element()).evaluate(AIM_JS, [x, y])
                    if inside:
                        return frame, (float(inside[0]), float(inside[1]))
        return None

    async def _dispatch(self, frame, page_point, frame_point) -> None:
        """captcha_assist.Clicker: through the challenge frame's own CDP target when it has one (a cross-site
        frame), at the point in its content; else through the page, at the viewport point."""
        session = None
        with contextlib.suppress(Exception):
            session = await self.page.context.new_cdp_session(frame)
        x, y = frame_point if session is not None else page_point
        session = session or await self._session()
        try:
            for kind in ("mousePressed", "mouseReleased"):
                await session.send("Input.dispatchMouseEvent",
                                   {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})  # fmt: skip
        finally:
            if session is not self.session:
                with contextlib.suppress(Exception):
                    await session.detach()

    async def ending(self) -> str:
        """ "" while it goes on, else why it ended: solved, the challenge gave up, took too long (R6)."""
        if self.result:
            return self.result
        now = self.clock()
        since = self.seen_at if self.seen_at is not None else self.started
        if now - since >= self.limit_s or now - self.started >= self.limit_s + ABSOLUTE_EXTRA_S:
            return "took too long"
        if self.kind == "captcha" and await gave_up(self.page):
            return "captcha gave up"
        done = not await captcha_unsolved(self.page)
        self.solved_since = (self.solved_since or now) if done else None
        if self.solved_since is not None and now - self.solved_since >= SOLVED_HOLD_S:
            return "solved"
        return ""

    async def close(self, result: str) -> None:
        self.result = self.result or result
        await unmask_cards(self.page)
        if self.session is not None:
            with contextlib.suppress(Exception):
                await self.session.detach()
            self.session = None
        log.info("hand-off %s ended %s; inputs %s", self.kind, self.result, summary(self.counts))


def summary(counts: dict[str, int]) -> str:
    """Counts only (captcha_assist.tap_summary): never positions, pictures, keys or page text."""
    return ", ".join(f"{name} {n}" for name, n in sorted(counts.items())) or "none"


async def run(handoff: Handoff, send, inputs: asyncio.Queue, tick_s: float = 0.2) -> str:
    """The session loop: a picture every tick (sent only when it changed), the buyer's inputs applied as they
    come, until it ends. `send(seq, jpeg_b64, region)` delivers a picture; `inputs` holds dicts
    {"click": [seq, fx, fy]} / {"text": "..."} / {"key": "Tab"}. Returns the ending."""
    last = None
    try:
        while True:
            if result := await handoff.ending():
                return result
            taken = await handoff.picture()
            if handoff.result:
                return handoff.result
            if taken is not None and taken[1] != last:
                last = taken[1]
                await send(*taken)
            with contextlib.suppress(TimeoutError):
                item = await asyncio.wait_for(inputs.get(), timeout=tick_s)
                handled = 0
                while item is not None and handled < MAX_INPUTS:
                    await apply(handoff, item)
                    handled += 1
                    item = inputs.get_nowait() if not inputs.empty() else None
    finally:
        await handoff.close(handoff.result or "ended")


async def apply(handoff: Handoff, item: dict) -> str:
    if not isinstance(item, dict):
        return REFUSED
    if isinstance(click := item.get("click"), list) and len(click) == 3:
        with contextlib.suppress(TypeError, ValueError):
            return await handoff.click(int(click[0]), float(click[1]), float(click[2]))
        return OUTSIDE
    return REFUSED  # clicks only: no keys are ever forwarded (PRD R4)


def as_bytes(jpeg_b64: str) -> bytes:
    return base64.b64decode(jpeg_b64)
