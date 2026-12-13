# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/shop_optin.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Shopify checkout's "Save my information for a faster checkout": with it on, paying creates a Shop account
for the buyer ("By paying, you agree to create a Shop account"). Seen at polyvinylrecords.com, 2026-11-10.
Before the phone is asked it is turned off with its own controls only: its save box, or a safe "Not now"
(whole name, type="button" or a link outside any form, next to the opt-in's words). After the card is in, only
its save box: no button at all. If it stays on, the payment stops before the press.
"""

import contextlib
import logging
import re

from everything_checkout.legacy.agent_pay.browser import PAY_WORDS, CheckoutError, NothingTyped, _clear, still_filled
from playwright.sync_api import Frame, Page

log = logging.getLogger(__name__)
# The words that say paying would create an account.
SHOP_OPT_IN = re.compile(r"agree to create a shop account|save my information for a faster checkout", re.I)
CREATES_ACCOUNT = re.compile(r"agree to create a shop account", re.I)
NOT_NOW = re.compile(r"^\s*not now\s*$", re.I)
UNTICK_SHOP_SAVE_JS = r"""() => {
  const SAVE = /save my information for a faster checkout/i;
  let unticked = 0;
  for (const box of document.querySelectorAll('input[type=checkbox], [role=checkbox], [role=switch]')) {
    const ticked = box.tagName === 'INPUT' ? box.checked : box.getAttribute('aria-checked') === 'true';
    const label = (box.labels && box.labels[0] && box.labels[0].innerText) || box.getAttribute('aria-label')
      || (box.closest('label') || {}).innerText || '';
    // Only a control that can't send the form: a checkbox input, or a role element that isn't a button
    // unless it's <button type="button"> (a bare <button> in the checkout form is a submit button).
    const safe = box.tagName === 'INPUT' ? box.type === 'checkbox'
      : box.tagName !== 'BUTTON' || (box.getAttribute('type') || '').toLowerCase() === 'button';
    if (ticked && safe && SAVE.test(label)) { box.click(); unticked++; }
  }
  return unticked;
}"""
SETTLE_MS = 750
SHOP_SAVE_STAYED = (
    'Shopify\'s "save my information" stayed on, and paying would create a Shop account for the person, so '
    "the order button wasn't pressed and nothing was charged"
)


class ShopSaveNotSent(NothingTyped):
    """Stopped before any press, with the card boxes emptied: clean, no charge, no store block."""


def _frame_text(frame: Frame) -> str:
    with contextlib.suppress(Exception):
        return str(frame.evaluate("() => document.body ? document.body.innerText : ''") or "")
    return ""


def creates_account(page: Page) -> bool:
    return any(CREATES_ACCOUNT.search(_frame_text(frame)) for frame in page.frames)


# A "Not now" that can only dismiss: a <button type="button"> (never a submit button, which inside the
# checkout form would send the order), or a link outside any form, and close to the opt-in's own words (within
# four parents), so another prompt's "Not now" (Shop Pay sign-in, instalments, a tip) is never pressed.
SAFE_NOT_NOW_JS = r"""el => {
  const button = el.tagName === 'BUTTON';
  if (button && (el.getAttribute('type') || '').toLowerCase() !== 'button') return false;
  if (!button && (el.tagName !== 'A' || el.closest('form'))) return false;
  const words = /agree to create a shop account|save my information for a faster checkout/i;
  let node = el.parentElement;
  for (let up = 0; node && up < 4; up++, node = node.parentElement) {
    if (words.test(node.innerText || '')) return true;
  }
  return false;
}"""


def _press_not_now(frame: Frame) -> bool:
    for role in ("button", "link"):
        with contextlib.suppress(Exception):
            match = frame.get_by_role(role, name=NOT_NOW)
            for index in range(match.count()):
                control = match.nth(index)
                words = f"{control.get_attribute('aria-label') or ''} {control.inner_text() or ''}"
                if not control.is_visible() or PAY_WORDS.search(words):
                    continue
                if control.evaluate(SAFE_NOT_NOW_JS):
                    control.click(timeout=5000)
                    return True
    return False


def turn_off_shop_save(page: Page, may_press: bool = True) -> bool:
    """Turns the opt-in off where it shows: its save box, then (only with `may_press`, so never once the card
    is in) a safe "Not now". True when no frame says paying creates an account any more."""
    for frame in page.frames:
        if not SHOP_OPT_IN.search(_frame_text(frame)):
            continue
        with contextlib.suppress(Exception):
            frame.evaluate(UNTICK_SHOP_SAVE_JS)
        if may_press and CREATES_ACCOUNT.search(_frame_text(frame)):
            _press_not_now(frame)
    page.wait_for_timeout(SETTLE_MS)
    return not creates_account(page)


def clear_shop_save_after_card(page: Page, boxes: dict) -> None:
    """After the card and before the press; like stripe_link.clear_link_save_after_card."""
    if not creates_account(page):
        return
    # The card is in: no button is pressed now (a submit inside the form would send the order). Only its box.
    if turn_off_shop_save(page, may_press=False):
        log.info("turned off Shopify's save-my-information before the order press")
        return
    _clear(list(boxes.values()))
    if still_filled(list(boxes.values())):
        raise CheckoutError(f"{SHOP_SAVE_STAYED}. The card boxes could not be emptied")
    raise ShopSaveNotSent(f"not sent: {SHOP_SAVE_STAYED}. The card boxes were emptied")
