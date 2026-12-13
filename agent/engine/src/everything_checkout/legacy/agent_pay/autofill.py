# Forked verbatim (imports rewritten) from products/agent_card/prototype/src/agent_pay/autofill.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Asks Chrome to fill the card itself, through the debugging protocol's Autofill.trigger.

Chrome recognises card forms that no list of names does, and it fires real key and input events. Measured on
local pages, Chrome for Testing 156: one trigger fills its frame and any frame of the same origin, but a frame
of another origin needs its own trigger. It also fills boxes hidden by opacity or placed off-screen. And it
returns success when it filled nothing, so only what changed on the page counts.

It's triggered only on a box this program already recognises, in a frame card_frames allows. Triggering on
any box to see what happens would give the card to whatever Chrome reads as a card form, such as a loyalty
card box on a shipping step or a form hidden in a third-party frame.
"""

import contextlib
import secrets
from collections.abc import Iterable

from playwright.sync_api import Frame, Page

# The protocol wants a node id, and Playwright doesn't expose one. The mark is there only for a moment, and
# its name is new each time, because a frame that knew it could plant it on its own box and take the trigger.
FIND_MARKED_JS = """(() => {
  const seek = root => {
    const hit = root.querySelector('[%s]');
    if (hit) return hit;
    for (const el of root.querySelectorAll('*')) {
      const inner = el.shadowRoot && seek(el.shadowRoot);
      if (inner) return inner;
    }
    return null;
  };
  return seek(document);
})()"""
BOXES = "input:not([type=hidden]):not([type=checkbox]):not([type=radio]), select"
# Lengths only: a card's digits must never come back out of the page.
READ_BOXES_JS = """els => els.map(e => [
  e.tagName, e.value.length, e.value.replace(/\\D/g, '').length, e.tagName === 'SELECT' ? e.selectedIndex : -1
])"""


def chrome_card(name: str, number: str, month: str, year: str, code: str) -> dict:
    return {"number": number, "name": name, "expiryMonth": month, "expiryYear": year, "cvc": code}


def _targets(page: Page) -> list[tuple]:
    """(session, frame id) for every frame. A cross-origin frame has a session of its own."""
    sessions = [page.context.new_cdp_session(page)]
    for frame in page.frames:
        # Raises for a frame that shares its parent's process, which the parent's session already covers.
        with contextlib.suppress(Exception):
            sessions.append(page.context.new_cdp_session(frame))
    targets, seen = [], set()
    for session in sessions:
        trees = [session.send("Page.getFrameTree")["frameTree"]]
        while trees:
            tree = trees.pop()
            if tree["frame"]["id"] not in seen:
                seen.add(tree["frame"]["id"])
                targets.append((session, tree["frame"]["id"]))
            trees += tree.get("childFrames", [])
    return targets


def _trigger_on_marked(session, frame_id: str, card: dict, mark: str) -> bool:
    world = session.send("Page.createIsolatedWorld", {"frameId": frame_id, "worldName": "agent-pay"})
    found = session.send(
        "Runtime.evaluate", {"expression": FIND_MARKED_JS % mark, "contextId": world["executionContextId"]}
    )
    node = found["result"].get("objectId")
    if not node:
        return False
    backend_id = session.send("DOM.describeNode", {"objectId": node})["node"]["backendNodeId"]
    session.send("Autofill.trigger", {"fieldId": backend_id, "frameId": frame_id, "card": card})
    return True


def _trigger(targets: list[tuple], box, card: dict) -> None:
    mark = f"data-{secrets.token_hex(12)}"
    box.evaluate(f"el => el.setAttribute('{mark}', '')")
    try:
        for session, frame_id in targets:
            # A frame gone or a Chrome without this command just means typing does the work.
            with contextlib.suppress(Exception):
                if _trigger_on_marked(session, frame_id, card, mark):
                    return
    finally:
        with contextlib.suppress(Exception):
            box.evaluate(f"el => el.removeAttribute('{mark}')")


def _read(frames: Iterable[Frame]) -> dict[Frame, list]:
    found = {}
    for frame in frames:
        with contextlib.suppress(Exception):
            found[frame] = frame.locator(BOXES).evaluate_all(READ_BOXES_JS)
    return found


def _changed_boxes(before: dict[Frame, list], after: dict[Frame, list]) -> list:
    changed = []
    for frame, boxes in after.items():
        old = before.get(frame, [])
        for index, box in enumerate(boxes):
            if index >= len(old) or old[index] != box:
                # A handle if possible, as removing other boxes from the page would shift an index.
                box_ref = frame.locator(BOXES).nth(index)
                with contextlib.suppress(Exception):
                    box_ref = box_ref.element_handle(timeout=1000)
                changed.append(box_ref)
    return changed


def real_origin(frame: Frame) -> str:
    """The origin of a blank or srcdoc frame, which its address doesn't show: a stranger can make one and
    write into it. Read in a world of our own, as a page can overwrite window.origin. Empty if unreadable."""
    mark = f"data-{secrets.token_hex(12)}"
    frame.evaluate("mark => document.documentElement.setAttribute(mark, '')", mark)
    expression = f"document.documentElement.hasAttribute('{mark}') ? self.origin : ''"
    try:
        for session, frame_id in _targets(frame.page):
            with contextlib.suppress(Exception):
                world = session.send(
                    "Page.createIsolatedWorld", {"frameId": frame_id, "worldName": "agent-pay"}
                )
                found = session.send(
                    "Runtime.evaluate",
                    {
                        "expression": expression,
                        "contextId": world["executionContextId"],
                        "returnByValue": True,
                    },
                )
                if found["result"].get("value"):
                    return found["result"]["value"]
    finally:
        frame.evaluate("mark => document.documentElement.removeAttribute(mark)", mark)
    return ""


def fill_with_chrome(page: Page, recognised: list, card: dict, filled: list) -> None:
    """Every box Chrome changed joins `filled`, so it gets cleared later, hidden ones too. Never raises."""
    before = _read(page.frames)
    # Counted before they're filled: the page can act on them and be gone before anything could be read back.
    filled += recognised
    # A failure here only means typing does the work. Its text is never read, as it could quote the card.
    with contextlib.suppress(Exception):
        targets = _targets(page)
        for box in recognised:
            _trigger(targets, box, card)
    filled += _changed_boxes(before, _read(page.frames))
