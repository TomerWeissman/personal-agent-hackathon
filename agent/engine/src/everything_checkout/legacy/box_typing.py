# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/box_typing.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Typing a value into a store's text box so that it ends up there exactly once.

A store's script can take a value set all at once into its own state and draw it back a moment later
(Shopify's phone box: "+1 4155550142" reappeared while keys were being typed after it, giving
"+1 4155550142141555550142" and "Enter a valid phone number"). So a value is read back only after the page
had a moment, keys are typed only into a box that is really empty, and a value that didn't stick is
cleared rather than left half-typed.
"""

import logging
import re
from collections.abc import Callable

from playwright.sync_api import Locator

log = logging.getLogger(__name__)
# How long a store's script gets to redraw a box after a value was set (React state, input masks).
SETTLE_MS = 250


def read_settled(box: Locator) -> str:
    box.page.wait_for_timeout(SETTLE_MS)
    return box.input_value()


def is_empty(value: str, prefix_ok: bool = False) -> bool:
    """Nothing in it; for a phone box, a dial-code prefix such as "+1 " or "+972" alone counts as empty."""
    if not prefix_ok:
        return not value.strip()
    return len(re.sub(r"\D", "", value)) <= 3 and not re.search(r"[^\d\s+()-]", value)


def clear(box: Locator, prefix_ok: bool = False) -> bool:
    """Emptied at once, then, if the store put its text back, by select-all and Delete, as a person would."""
    box.fill("", timeout=5000)
    if is_empty(read_settled(box), prefix_ok):
        return True
    box.focus(timeout=5000)
    box.press("ControlOrMeta+a")
    box.press("Delete")
    return is_empty(read_settled(box), prefix_ok)


def type_in(box: Locator, text: str, matches: Callable[[str, str], bool], prefix_ok: bool = False) -> bool:
    """True if `text` is in the box once the page settled. Set at once first; if that didn't stick, typed
    key by key, but only into an empty box. A value that didn't stick either way is cleared."""
    box.fill(text, timeout=10000)
    if matches(read_settled(box), text):
        return True
    if not clear(box, prefix_ok):
        log.warning("a box kept its earlier text, so nothing was typed after it")
        return False
    box.press("End")
    box.press_sequentially(text, delay=30, timeout=20000)
    if matches(read_settled(box), text):
        return True
    clear(box, prefix_ok)
    return False
