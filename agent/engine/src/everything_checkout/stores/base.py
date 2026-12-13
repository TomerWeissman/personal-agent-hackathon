"""What every platform handler gives the engine. Plain code, no LLM. The engine owns the order of stages,
the price rule, the single press and the card; a handler only knows its platform's pages."""

import asyncio
import contextlib
import contextvars
import re
import time
from dataclasses import dataclass, field

from everything_checkout.engine.models import Order, Prices

MONEY = r"\$\s?([\d,]+\.\d\d)"
# Words of a page that took the order (forked from prototype browser.py ORDER_TAKEN).
ORDER_TAKEN = re.compile(
    r"thank you|thanks for your (?:order|purchase)|order (?:is )?(?:confirmed|received|placed|complete)"
    r"|payment (?:successful|received|complete)",
    re.IGNORECASE,
)
ORDER_NUMBER = re.compile(r"(?:order|confirmation)\s*(?:number|no\.?|#)?\s*:?\s*#?\s*([A-Z0-9-]{3,20})", re.I)


class StopBeforePayment(Exception):
    """Anything that goes wrong before a card is typed: safe to fall through to a slower tier."""


class StuckAtCheckout(StopBeforePayment):
    """Stuck on a checkout step, after the cart (a step's Continue didn't move on): the ladder skips the generic
    walk, which can't reach a processor's address frames, and hands over to the old engine's walk."""


class CannotBuy(StopBeforePayment):
    """A dead end no other method can get past (the store doesn't ship here, prices in another currency, a
    bot wall, the store's own error): the ladder stops here instead of handing over. Safe to show as is."""


def money(text: str | None) -> int | None:
    if not text:
        return None
    found = re.search(r"([\d,]+\.\d\d)", text)
    return int(round(float(found.group(1).replace(",", "")) * 100)) if found else None


# Walls (forked from checkout_worker/walls.py): a bot check, block page or queue ends the purchase; the ladder
# stops and the store is backed off. Wall words count only on a short page, in its title or top text.
WALL_TEXT = re.compile(  # walls.py WALL_TEXT, on a short page only (walls.py SHORT_PAGE)
    r"access denied|performing security verification|request\W{1,3}(?:filtered|blocked)"
    r"|verify (?:that )?you are (?:a )?human|are you a robot|checking your browser|you have been blocked"
    r"|unusual traffic|pardon our interruption|you are now in line|queue-it|attention required|bot detection",
    re.IGNORECASE,
)
WALL_TITLE = re.compile(r"^\s*just a moment\b", re.IGNORECASE)  # walls.py WALL_TITLE (Cloudflare)
SHORT_PAGE = 2500
CAPTCHA_ELEMENTS_JS = """() => [...document.querySelectorAll('.g-recaptcha, .h-captcha, .cf-turnstile,
  iframe[title*="captcha" i], iframe[src*="captcha" i], iframe[src*="challenges.cloudflare.com"]')].some(el => {
  const b = el.getBoundingClientRect(); const s = getComputedStyle(el);
  return b.width >= 30 && b.height >= 30 && s.visibility !== 'hidden' && s.display !== 'none' && !/size=invisible/.test(el.src || ''); })"""


# The buyer hand-off (docs/PRD-buyer-handoff.md; the engine sets it for its own pre-stage and pay only, when its
# on_handoff is set): a CAPTCHA in sight goes to the buyer once; solved, the walls are checked again.
HANDOFF_HOOK: contextvars.ContextVar = contextvars.ContextVar("handoff_hook", default=None)


async def check_walls(page, handoff: bool = True) -> None:
    """Raises Blocked on a bot check, block page, queue or a visible CAPTCHA (walls.py WALL_TEXT, WALL_TITLE,
    CAPTCHA_ELEMENTS_JS). Never solves or gets around one; with the buyer hand-off on, a CAPTCHA goes to the
    buyer once, and only "solved" lets the run go on."""
    from everything_checkout.stores.lookup import Blocked

    hook = HANDOFF_HOOK.get() if handoff else None
    if hook is not None:
        from everything_checkout.engine import handoff as handoff_mod

        if await handoff_mod.detect(page) == "captcha":
            if await hook(page) == "solved":
                return await check_walls(page, handoff=False)
            raise Blocked(403, "its page: a CAPTCHA before payment (not solved by the buyer)")

    title, text, captcha = "", "", False
    with contextlib.suppress(Exception):
        title = await page.title()
        text = await page.evaluate("() => document.body ? document.body.innerText : ''")
        captcha = await page.evaluate(CAPTCHA_ELEMENTS_JS)
    found = WALL_TEXT.search(text[:300] + " " + title) if len(text) <= SHORT_PAGE else None
    if WALL_TITLE.search(title) or found:
        raise Blocked(403, f'its page: a block page ("{(found.group(0) if found else title.strip())[:60]}")')
    if captcha:
        raise Blocked(403, "its page: a CAPTCHA before payment")


@dataclass
class Staged:
    """A checkout opened and filled, stopped at payment. The card has not been near it."""

    order: Order
    page: object
    handler: object
    tier: str
    prices: Prices = field(default_factory=Prices)
    fingerprint: str = ""
    notes: list[str] = field(default_factory=list)
    boxes: dict | None = None  # card boxes found (never typed) during pre-stage
    line_items: list[str] = field(default_factory=list)  # the checkout's item names (engine/identity.py)
    staged_at: float = field(default_factory=time.monotonic)  # reused for the same order within REUSE_S


class Handler:
    name = "base"
    tier = "tier2"

    async def open_checkout(self, browser, order: Order, run, recipe: dict) -> Staged:
        raise NotImplementedError

    async def read_prices(self, page) -> Prices:
        raise NotImplementedError

    def final(self, prices: Prices) -> bool:
        """Whether these prices are the store's final ones (platforms refine this, e.g. shipping known)."""
        return prices.complete()

    async def wait_prices(self, page, cap_ms: int = 10000, partial_after_ms: int = 4000) -> Prices:
        """Until the store's own totals are final and stop changing (two equal reads 300 ms apart), never a
        fixed sleep. A total that never becomes final (no shipping line: digital goods) is taken once it has
        held still for `partial_after_ms`."""
        last, stable_since = None, None
        loop = asyncio.get_running_loop()
        end = loop.time() + cap_ms / 1000
        while loop.time() < end:
            prices = Prices()
            try:
                prices = await self.read_prices(page)
            except CannotBuy:
                raise
            except Exception:
                pass
            now = loop.time()
            if prices.complete() and prices == last:
                held = now - stable_since if stable_since is not None else 0
                if (self.final(prices) and held >= 0.3) or held >= partial_after_ms / 1000:
                    return prices
            else:
                stable_since = now if prices.complete() else None
            last = prices
            await asyncio.sleep(0.1)
        return last or Prices()

    async def card_boxes(self, page, store_host: str) -> dict:
        raise NotImplementedError

    async def before_card(self, page) -> bool:
        """Dismiss anything that must be off before the card goes in, with presses allowed (no card in the
        boxes). True when nothing is left that forbids paying."""
        return True

    async def needs_dismiss(self, page) -> bool:
        """Something showed up (after typing) that only a press can turn off."""
        return False

    async def preflight(self, page) -> str:
        """Anything on the page that forbids the press (empty: none). Only reads, or unticks its own boxes."""
        return ""

    async def pay_button_ready(self, page) -> bool:
        raise NotImplementedError

    async def press_order(self, page) -> None:
        raise NotImplementedError

    async def outcome(self, page, cap_ms: int = 90000) -> tuple[str, str]:
        """("placed", order number) / ("unclear", why). Generic: the page's words."""
        return await words_outcome(page, cap_ms)


async def words_outcome(page, cap_ms: int) -> tuple[str, str]:
    loop = asyncio.get_running_loop()
    end = loop.time() + cap_ms / 1000
    while loop.time() < end:
        with contextlib.suppress(Exception):
            text = await page.evaluate("() => document.body ? document.body.innerText.slice(0, 5000) : ''")
            if ORDER_TAKEN.search(text):
                number = ORDER_NUMBER.search(text)
                return "placed", number.group(1) if number else ""
        await asyncio.sleep(0.25)
    return "unclear", "no confirmation appeared after the press"
