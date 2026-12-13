# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/stripe_link.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Stripe Link: kept out of the way, never answered.

The checkout email can be the account's real one (#173), which Link may know. When Link opens its code box
(after the email, or at the pay step), only that box's own dismiss control is pressed (Pay without Link, use
another method, Close, Not you?, Cancel), never a code typed and never anything that pays. With no such
control the job stops with a reason the relay sends to the phone (2026-11-12). Pre-ticked "save my info with
Link" boxes are unticked.
"""

import contextlib
import logging
import re
from urllib.parse import urlsplit

from everything_checkout.legacy.agent_pay.browser import PAY_WORDS, CheckoutError, NothingTyped, _clear, still_filled
from playwright.sync_api import ElementHandle, Frame, Locator, Page

log = logging.getLogger(__name__)
LINK_CODE_STOP = "Stripe Link wants a code sent to the buyer; finish on the phone"
CODE_PROMPT = re.compile(
    r"enter (?:the|your) (?:\d-digit |verification )?code|code (?:was )?sent to|confirm it'?s you"
    r"|pay without link",
    re.IGNORECASE,
)
# Most specific first. Matched against the whole accessible name, so "Pay $14" can never be one.
DISMISS = [
    re.compile(rf"^\s*{words}\s*$", re.IGNORECASE)
    for words in (
        r"pay without link",
        r"use (?:a different|another) (?:payment )?method",
        r"(?:close|dismiss)(?: link| dialog| modal)?",
        r"[×✕✖]",
        r"not you\??",
        r"cancel",
    )
]
WITHOUT_LINK = DISMISS[0]
CODE_BOX = 'input[autocomplete="one-time-code"]'
UNTICK_LINK_JS = r"""() => {
  // Link's own wording only, so "Billing same as shipping (see link)" or a terms box is never touched.
  const SAVE = /with link\b|save my (?:info|information|details)|securely save/i;
  let unticked = 0;
  for (const box of document.querySelectorAll('input[type=checkbox], [role=checkbox]')) {
    const ticked = box.tagName === 'INPUT' ? box.checked : box.getAttribute('aria-checked') === 'true';
    const label = (box.labels && box.labels[0] && box.labels[0].innerText) || box.getAttribute('aria-label')
      || (box.closest('label') || {}).innerText || '';
    if (ticked && SAVE.test(label)) { box.click(); unticked++; }
  }
  return unticked;
}"""
POLL_MS = 250
LINK_HOSTS = ("stripe.com", "link.com")


class LinkCodeWanted(CheckoutError):
    """Link wants a code and offers no way out. The text is safe to send to the relay."""


def _on_link_host(frame: Frame) -> bool:
    host = (urlsplit(frame.url).hostname or "").lower()
    return any(host == domain or host.endswith(f".{domain}") for domain in LINK_HOSTS)


def _processor_frames(page: Page) -> list[Frame]:
    """Link lives in Stripe's or link.com's frames; nothing on the store's own page is ever pressed here."""
    return [frame for frame in page.frames if frame is not page.main_frame and _on_link_host(frame)]


def _shows_prompt(frame: Frame) -> bool:
    with contextlib.suppress(Exception):
        for match in (frame.get_by_text(CODE_PROMPT), frame.locator(CODE_BOX)):
            if any(match.nth(index).is_visible() for index in range(match.count())):
                return True
    return False


def prompt_frames(page: Page) -> list[Frame]:
    return [frame for frame in _processor_frames(page) if _shows_prompt(frame)]


def _never_pays(control: Locator) -> bool:
    """Both the label and the visible words, so aria-label "Close" over "Pay $14" is skipped."""
    for words in (control.get_attribute("aria-label") or "", control.inner_text() or ""):
        words = words.strip()
        if PAY_WORDS.search(words) and not WITHOUT_LINK.match(words):
            return False
    return True


def _dismiss_controls(frames: list[Frame]) -> list[Locator]:
    found = []
    for pattern in DISMISS:
        for frame in frames:
            with contextlib.suppress(Exception):
                for role in ("button", "link"):
                    match = frame.get_by_role(role, name=pattern)
                    for index in range(match.count()):
                        control = match.nth(index)
                        if control.is_visible() and _never_pays(control):
                            found.append(control)
    return found


def _gone(page: Page, wait_ms: int) -> bool:
    for _ in range(max(1, wait_ms // POLL_MS)):
        page.wait_for_timeout(POLL_MS)
        if not prompt_frames(page):
            return True
    return False


def untick_link_save(page: Page) -> int:
    unticked = 0
    for frame in _processor_frames(page):
        with contextlib.suppress(Exception):
            unticked += frame.evaluate(UNTICK_LINK_JS)
    return unticked


def close_link_code_box(page: Page, appear_ms: int = 0) -> bool:
    """Waits up to `appear_ms` for Link's code box, then closes it with its own control. True if one was
    closed; raises LinkCodeWanted if it can't be."""
    frames = prompt_frames(page)
    waited = 0
    while not frames and waited < appear_ms:
        page.wait_for_timeout(POLL_MS)
        waited += POLL_MS
        frames = prompt_frames(page)
    if not frames:
        return False
    for control in _dismiss_controls(frames)[:3]:
        with contextlib.suppress(Exception):
            control.click(timeout=5000)
        if _gone(page, 3000):
            return True
    raise LinkCodeWanted(LINK_CODE_STOP)


def keep_link_away(page: Page, appear_ms: int = 0) -> None:
    """Unticks Link's save box and closes its code box with its own control; LinkCodeWanted if it can't."""
    if not _processor_frames(page):
        return
    untick_link_save(page)
    if close_link_code_box(page, appear_ms):
        log.info("closed a Stripe Link code box")


# After the card is in. Link's save box shows up only once a card is complete (pre-ticked when the store
# passed the buyer's email) and then wants a mobile number, so the order fails with "Your phone number is
# incomplete" after the press. Seen on Gumroad, 2026-11-10 (pur_98b9502aec196ef34c5f7d2c).
LINK_SAVE_TICKED_JS = r"""() => {
  const SAVE = /with link\b|save my (?:info|information|details)|securely save/i;
  return [...document.querySelectorAll('input[type=checkbox], [role=checkbox]')].filter(box => {
    const ticked = box.tagName === 'INPUT' ? box.checked : box.getAttribute('aria-checked') === 'true';
    const label = (box.labels && box.labels[0] && box.labels[0].innerText) || box.getAttribute('aria-label')
      || (box.closest('label') || {}).innerText || '';
    return ticked && SAVE.test(label);
  }).length;
}"""
LINK_SAVE_APPEAR_MS = 2500
LINK_SAVE_SETTLE_MS = 750
LINK_SIGNUP_CLOSE_MS = 1500
# Link's sign-up section: its mobile-number box (Stripe names it linkMobilePhone; seen drawn and empty beside
# a ticked linkOptIn on shopgocozy.com's Payment step after Continue, 2026-11-30). Drawn means not collapsed.
LINK_SIGNUP_OPEN_JS = r"""() => [...document.querySelectorAll('input')].some(el => {
  if (!/linkmobilephone/i.test(`${el.name} ${el.id}`)) return false;
  const b = el.getBoundingClientRect();
  return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden';
})"""
LINK_SAVE_NOT_SENT = (
    'not sent: after the card went in, Stripe Link\'s "save my info" box stayed ticked and wants a mobile '
    "number, so the order button wasn't pressed and nothing was charged. The card boxes were emptied. The AI "
    "can send this purchase to the person's phone instead (mode phone_checkout)"
)
LINK_SIGNUP_OPEN = (
    "not sent: after the card went in, Stripe Link still wanted to sign the buyer up (its mobile number box "
    'stayed open after its "save my info" box was unticked), so nothing was pressed and nothing was charged. '
    "The card boxes were emptied. The AI can send this purchase to the person's phone instead (mode "
    "phone_checkout)"
)
LINK_SAVE_NOT_EMPTIED = (
    'Stripe Link\'s "save my info" box stayed ticked after the card went in, and the card boxes could not be '
    "emptied, so the order button wasn't pressed"
)


class LinkSaveNotSent(NothingTyped):
    """Stopped before any press, with the card boxes emptied: a clean failure, no charge, no store block."""


def ticked_link_saves(page: Page) -> int:
    ticked = 0
    for frame in _processor_frames(page):
        with contextlib.suppress(Exception):
            ticked += frame.evaluate(LINK_SAVE_TICKED_JS)
    return ticked


SAVE_WORDS = re.compile(r"with link\b|save my (?:info|information|details)|securely save", re.IGNORECASE)
FOCUS_OUT_JS = "() => { const el = document.activeElement; if (el && el !== document.body) el.blur(); }"


def untick_by_hand(page: Page) -> bool:
    """Unticks Link's save box with a person's click (trusted events), falling back to a script's click.
    True if a person's click unticked every one. A script's click flips the box but not Stripe's own state,
    which draws it ticked again later: on shopgocozy.com (pur_409f8ade920bcaddd419c24c, 2026-11-14, and
    pur_6e344e8d8485bd140df9c38f, 2026-11-30) it stayed unticked through the settle, then came back ticked
    when Squarespace's Continue submitted Stripe's element, which then sent nothing (Link wanted a mobile
    number) and the job ended unclear."""
    by_hand = True
    for frame in _processor_frames(page):
        with contextlib.suppress(Exception):
            ticked = frame.get_by_role("checkbox", name=SAVE_WORDS, checked=True)
            # Pinned first: the locator matches only ticked boxes, so its indexes move as each is unticked.
            boxes = [
                ticked.nth(index).element_handle(timeout=1000) for index in range(min(ticked.count(), 3))
            ]
            for box in boxes:
                way = _untick_with_a_click(box)
                by_hand = by_hand and bool(way)
                log.info(
                    "Stripe Link's save box: %s", f"unticked by a click on its {way}" if way else UNREACHED
                )
    # Whatever a person's click couldn't reach.
    if untick_link_save(page):
        by_hand = False
    return by_hand


UNREACHED = "no click a person could make reached it"
CLICK_MS = 1500


def _untick_with_a_click(box: ElementHandle) -> str:
    """The box, then each of its own labels (wrapped round it or pointing at it with for=), each only by an
    actionability-checked click, stopping as soon as the box is unticked. Never forced, since a forced click
    lands on whatever covers the box, such as a store's own order button drawn over Stripe's frame. Where a
    styled box is drawn over the real input, the input can't take a click but its words' label can. Returns
    what was clicked ("box" or "label"), or "" if none unticked it."""
    targets = [("box", box)]
    with contextlib.suppress(Exception):
        labels = box.evaluate_handle("el => [...(el.labels || [])].slice(0, 2)")
        targets += [("label", item.as_element()) for item in labels.get_properties().values()]
    for name, target in targets:
        if target is None:
            continue
        with contextlib.suppress(Exception):
            target.click(timeout=CLICK_MS)
        with contextlib.suppress(Exception):
            if not box.is_checked():
                return name
    return ""


def _focus_out_of_frames(page: Page) -> None:
    with contextlib.suppress(Exception):
        page.main_frame.evaluate(FOCUS_OUT_JS)


def _signup_open(page: Page) -> bool:
    """Link's own mobile-number box drawn in Stripe's frame: Stripe's state still means to sign the buyer up
    for Link, whatever the save box shows. Polls a while, as the section may take a moment to close."""
    waited = 0
    while True:
        open_now = False
        for frame in _processor_frames(page):
            with contextlib.suppress(Exception):
                open_now = open_now or frame.evaluate(LINK_SIGNUP_OPEN_JS)
        if not open_now or waited >= LINK_SIGNUP_CLOSE_MS:
            return open_now
        page.wait_for_timeout(POLL_MS)
        waited += POLL_MS


def _stop_before_press(boxes: dict, message: str) -> None:
    _clear(list(boxes.values()))
    if still_filled(list(boxes.values())):
        # Not clean: pay() empties the boxes again, and with digits left on the page it says unclear.
        raise CheckoutError(LINK_SAVE_NOT_EMPTIED)
    raise LinkSaveNotSent(message)


def clear_link_save_after_card(page: Page, boxes: dict, appear_ms: int = LINK_SAVE_APPEAR_MS) -> None:
    """Right after the typer typed the card and before the order press: waits briefly for Link's save box,
    unticks it (Link's own wording only, never a terms box), and checks it stayed unticked and that Link's
    sign-up closed with it. If not, the card boxes are emptied and LinkSaveNotSent stops the payment before
    anything is pressed: a press would send nothing (Squarespace's Continue, 2026-11-30) or fail on the
    mobile number (Gumroad, 2026-11-10), and either way end unclear."""
    if not _processor_frames(page):
        return
    waited = 0
    while not ticked_link_saves(page) and waited < appear_ms:
        page.wait_for_timeout(POLL_MS)
        waited += POLL_MS
    if not ticked_link_saves(page):
        return
    by_hand = untick_by_hand(page)
    # The press moves focus out of Stripe's frame, which re-renders the box: it must still be unticked then.
    _focus_out_of_frames(page)
    page.wait_for_timeout(LINK_SAVE_SETTLE_MS)
    if ticked_link_saves(page):
        _stop_before_press(boxes, LINK_SAVE_NOT_SENT)
    # A box unticked only on the page leaves Link's sign-up open in Stripe's state (its mobile box still
    # drawn), and Stripe draws the box ticked again when the press submits its element.
    if _signup_open(page):
        _stop_before_press(boxes, LINK_SIGNUP_OPEN)
    log.info(
        "unticked Stripe Link's save box after the card went in (%s)",
        "by a click" if by_hand else "by a script's click; Link's sign-up closed",
    )
