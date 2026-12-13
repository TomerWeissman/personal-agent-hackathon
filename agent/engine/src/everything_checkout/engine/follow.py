"""The live view follows the engine (Tomer, 2026-12-11): while a visitor watches a run (engine/screencast.py),
the page is scrolled so that what the engine is doing is on screen: the field being filled, the card boxes
while the card is typed, the total and the Place order button when they are read.

- Only scrolls (block: center, instant): never changes what is filled, typed, chosen or pressed.
- Skipped entirely unless a watch is active for that page (`watched`): one set lookup, so a run with no live
  view, and the real-purchase page (which has none), pay nothing for it.
- Never raises: a scroll that fails is ignored; the run goes on as if it hadn't been asked.
"""

import contextlib

SCROLL_JS = "el => el.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'})"
# The order summary's total, and the order button: found by their words, scrolled to, nothing else.
TOTAL_JS = r"""() => {
  const label = /^\s*(?:(?:grand|order|estimated) )?total\b(?!\s*savings)|^\s*amount due\b/i;
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const hits = [...document.querySelectorAll('body *')].filter(el => el.children.length <= 2 && shown(el)
    && label.test((el.innerText || '').trim()) && (el.innerText || '').length < 60);
  const el = hits[hits.length - 1];
  if (el) el.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
  return !!el;
}"""
PAY_BUTTON_JS = r"""() => {
  const order = /^\W*(?:pay(?: now)?|place (?:my |your )?order|complete (?:order|purchase|checkout)|submit (?:my )?order|confirm (?:and pay|(?:my |your )?order|purchase)|purchase|pay \$[\d.,]+)\b/i;
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const el = [...document.querySelectorAll('#checkout-pay-button, button, input[type=submit]')]
    .find(b => shown(b) && order.test((b.getAttribute('aria-label') || b.innerText || b.value || '').trim()));
  if (el) el.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
  return !!el;
}"""

_watched: set[int] = set()


def watch(page) -> None:
    _watched.add(id(page))


def unwatch(page) -> None:
    _watched.discard(id(page))


def watched(page) -> bool:
    return page is not None and id(page) in _watched


def _page_of(target):
    """The top page of a Locator or Frame (None if it can't be told)."""
    with contextlib.suppress(Exception):
        return target.page
    return None


def _is_frame(target) -> bool:
    return type(target).__name__ == "Frame"


async def scroll_into_view(target, frame=None) -> bool:
    """Scroll `target` (an element Locator, or a Frame) to the middle of the view when its page is watched:
    the element inside its own frame first, then each iframe element above it, outermost last. `frame`: the
    frame the target is in, when known (card boxes)."""
    if not watched(_page_of(frame if frame is not None else target)):
        return False
    try:
        if not _is_frame(target):
            await target.evaluate(SCROLL_JS, timeout=1000)
        current = frame if frame is not None else (target if _is_frame(target) else None)
        while current is not None and current.parent_frame is not None:
            element = await current.frame_element()
            await element.evaluate(SCROLL_JS)
            current = current.parent_frame
        return True
    except Exception:
        return False


async def show_total(page) -> bool:
    if not watched(page):
        return False
    with contextlib.suppress(Exception):
        return bool(await page.evaluate(TOTAL_JS))
    return False


async def show_pay_button(page) -> bool:
    if not watched(page):
        return False
    with contextlib.suppress(Exception):
        return bool(await page.evaluate(PAY_BUTTON_JS))
    return False


async def show_marked(frame, selector: str) -> bool:
    """The last element matching `selector` in `frame` (the one-pass filler's marked boxes), when watched."""
    if not watched(_page_of(frame)):
        return False
    with contextlib.suppress(Exception):
        boxes = frame.locator(selector)
        count = await boxes.count()
        if count:
            return await scroll_into_view(boxes.nth(count - 1), frame)
    return False
