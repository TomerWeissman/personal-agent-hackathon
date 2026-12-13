# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/preorder.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Whether the item is a pre-order in the store's own words, so the phone can say it ships later (Tomer,
2026-12-02). Only two places name the item itself: its title and the button that adds it. The rest of a
product page also talks about other items ("Pre-order now" in a related block, a shipping policy), so it
isn't read."""

import contextlib
import re

from playwright.sync_api import Page

PREORDER = re.compile(r"\bpre[- ]?order\b", re.IGNORECASE)
# The whole button, or with its price: "Pre-Order Now" (jugssports.com), "PRE-ORDER NOW FOR $169"
# (weargustin.com). Never "Pre-order policy".
PREORDER_BUTTON = re.compile(
    r"^\W*pre[- ]?order(?: (?:it|this|one))?(?: (?:now|today))?(?:\W*$|\W*\$| for\b)", re.IGNORECASE
)
TITLE_MS = 2000


def says_preorder(names: list[str]) -> bool:
    return any(PREORDER_BUTTON.search(name) for name in names)


def preorder_title(page: Page) -> bool:
    """The page's first heading that shows, which on a product page is the item's name."""
    with contextlib.suppress(Exception):
        title = page.locator("h1:visible").first
        return bool(PREORDER.search(title.inner_text(timeout=TITLE_MS))) if title.count() else False
    return False
