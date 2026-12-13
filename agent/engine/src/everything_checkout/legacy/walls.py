# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/walls.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Walls: things that end a job, never something to get around (ADR-0015, ADR-0020).

A bot check, CAPTCHA, block page, queue, 403/405/429, or a checkout that needs an account. The worker reports
"failed" with the reason and stops. It never solves a CAPTCHA, never changes how the browser looks, and never
tries another route to the same place. A store's terms or robots.txt aren't walls (ADR-0020).
"""

import contextlib
import re
from contextvars import ContextVar

from everything_checkout.legacy.agent_pay.browser import CheckoutError, check_no_blocker, find_card_box, link_code_box_open
from playwright.sync_api import Page

from everything_checkout.legacy.stripe_link import keep_link_away

WALL_STATUSES = {403, 405, 429}
WALL_TEXT = re.compile(
    # Shift4Shop's firewall answers its checkout with only "INVALID REQUEST - BLOCKED" (nevinswoodcraft.com's
    # checkout_one.asp, VPS runs 2026-12-01, filed as a lost way).
    r"access denied|performing security verification|request\W{1,3}(?:filtered|blocked)"
    r"|verify (?:that )?you are (?:a )?human|are you a robot|checking your browser|you have been blocked"
    r"|unusual traffic"
    r"|pardon our interruption|you are now in line|queue-it|attention required|bot detection"
    # Chinese "access denied" (shopshopslive.com), and a store that turns away VPN and data-centre
    # addresses by sending them to its "No VPNs Allowed" page (littleredgeneralstore.com, 2026-11-12).
    r"|访问被拒绝|no vpns? allowed",
    re.IGNORECASE,
)
# Cloudflare's interstitial is titled "Just a moment..." and draws its Turnstile in a closed shadow root, so
# only its title says what it is (stayathomeeducator.com's checkout, pur_322cae4a283a75af60ee990d,
# 2026-11-30).
# Title only: "just a moment" in a page's own text is ordinary.
WALL_TITLE = re.compile(r"^\s*just a moment\b", re.IGNORECASE)
# A block page is short and says what it is up top: Cloudflare's "you have been blocked" page has about 600
# letters of text, headed "Sorry, you have been blocked". So the wall words count only in the title, a
# heading or the first TOP_TEXT letters, and only on a page of at most SHORT_PAGE letters: a wall word
# further down a store's page (an FAQ's "access denied", a review saying "verify you are human") isn't a
# wall. A small store's whole product page can be short (kristenallredmusic.com's, 1,665 letters).
SHORT_PAGE = 2500
TOP_TEXT = 300
BLOCK_PAGE = 'the store showed a block page ("{words}"), so this store can\'t be used from here'
CAPTCHA_HANDOFF = (
    "CAPTCHA before payment: sent to your phone. The store showed a {kind} before the card step, and the "
    "worker never solves one, so the buyer finishes this store's checkout on their phone. Nothing was paid"
)
CAPTCHA_ELEMENTS_JS = """() => {
  const found = [...document.querySelectorAll(
    '.g-recaptcha, .h-captcha, .cf-turnstile, iframe[title*="captcha" i], iframe[src*="captcha" i], ' +
    'iframe[src*="challenges.cloudflare.com"]')];
  return found.some(el => {
    const box = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return box.width >= 30 && box.height >= 30 && style.visibility !== 'hidden' && style.display !== 'none'
      && !/size=invisible/.test(el.src || '');
  });
}"""
# A password box that only creates an optional account isn't a sign-in wall: Woo's "Create an account?" box,
# left unticked, with its "Create account password" box shown anyway (bsidevinyl.com, 2026-11-10: guest
# checkout allowed, the job ended at a false wall). A forced account (no such tick box) still counts.
# Nor is the site's own sign-in box in its header or menu, on every page: BigCommerce themes keep one in the
# header's account pop-up (draftingsuppliesdew.com) or in an off-canvas mobile menu drawn right of the screen
# (beachrc.com), and the item's page read as a sign-in wall right after "Add to Cart" (VPS batch 2 and a
# read-only look, 2026-12-02). Only a box on the screen, outside the header and menus, counts.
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
# Before the phone is asked, so the relay hands the store's checkout to the buyer's phone (PRD-0030).
CAPTCHA_WALL = CAPTCHA_HANDOFF.format(kind="CAPTCHA")
# The page's first text, its whole text length and its headings, for block_page.
HEADINGS_JS = "[...document.querySelectorAll('h1, h2, h3')].map(h => h.innerText).join('\\n').slice(0, 500)"
PAGE_WORDS_JS = f"""() => {{
  const body = document.body ? document.body.innerText : '';
  return {{text: body.slice(0, 3000), length: body.length, headings: {HEADINGS_JS}}};
}}"""
LOGIN_WALL = "the checkout needs an account sign-in, which the worker can't do, so this store can't be used"


# CAPTCHA assist (PRD-0029), set per job by the runner: a CAPTCHA beside the card boxes is then the buyer's to
# solve after approving, not a wall. Anywhere else it still is.
CAPTCHA_ASSIST: ContextVar[bool] = ContextVar("captcha_assist", default=False)


def captcha_for_the_buyer(page: Page) -> bool:
    with contextlib.suppress(Exception):
        on_pay_step = find_card_box(page.frames, "number") is not None
        return CAPTCHA_ASSIST.get() and on_pay_step and not link_code_box_open(page.frames)
    return False


class Wall(Exception):
    """A hard stop. The text is safe to send to the relay."""


def wall_from_status(status: int | None) -> str | None:
    if status in WALL_STATUSES:
        return f"the store answered {status}, a block, so this store can't be used from here"
    return None


def short_page(length: int) -> bool:
    return length <= SHORT_PAGE


def block_page(title: str, body: str, length: int | None = None, headings: str = "") -> str | None:
    """The wall a page's title and text show, in the worker's fixed words, or None. `length` is the page's
    whole text length when `body` is only its start; `headings` its h1-h3 text."""
    if WALL_TITLE.search(title):
        return BLOCK_PAGE.format(words=title.strip()[:40])
    if not short_page(len(body) if length is None else length):
        return None
    found = WALL_TEXT.search(f"{title}\n{headings[:500]}\n{body[:TOP_TEXT]}")
    return BLOCK_PAGE.format(words=found[0]) if found else None


def _page_words(page: Page) -> tuple[str, str, int, str]:
    with contextlib.suppress(Exception):
        seen = page.evaluate(PAGE_WORDS_JS)
        return page.title(), seen["text"], seen["length"], seen["headings"]
    return "", "", 0, ""


def wall_on_page(page: Page) -> str | None:
    """Looks at the page as it is now. None if there's nothing in the way."""
    found = block_page(*_page_words(page))
    if found:
        return found
    with contextlib.suppress(Exception):
        if page.evaluate(CAPTCHA_ELEMENTS_JS):
            return None if captcha_for_the_buyer(page) else CAPTCHA_WALL
    try:
        check_no_blocker(page)
    except CheckoutError:
        return None if captcha_for_the_buyer(page) else CAPTCHA_WALL
    return None


def needs_login(page: Page) -> bool:
    with contextlib.suppress(Exception):
        return bool(page.evaluate(LOGIN_ONLY_JS))
    return False


def stop_at_walls(page: Page, status: int | None = None) -> None:
    why = wall_from_status(status)
    if not why:
        # Stripe Link's code box isn't a wall: it's closed with its own button, or the job stops for the
        # phone.
        keep_link_away(page)
        why = wall_on_page(page)
    if why:
        raise Wall(why)
