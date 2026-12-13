"""The real-purchase page's buyer hand-off (docs/PRD-buyer-handoff.md R12, approved by Tomer 2026-12-12), behind
its own switch: EC_BUY_HANDOFF=1 in buy.env (off by default; read again at every hand-off, so turning it off needs
no restart).

- A CAPTCHA before the card goes to the buyer who asked for the run: pictures of the CAPTCHA's region only, card
  boxes masked, clicks only (engine/handoff.py, through widget/handoff_desk.py with no live view at all).
- Never during or after card typing: the engine calls the hook only before typing (runner.py); on top of that
  this gate refuses once a card was typed for the run or on that page.
- A sign-in wall, or a CAPTCHA that wasn't solved, gets the store's own checkout link, only while no card was
  typed and never after Place order was pressed for that order.

The gate learns what the engine did from its own events (stage "type card", "Place order (once)", the
pre-stage's error, the outcome). It logs nothing itself (counts only, in engine/handoff.py)."""

import re
from collections.abc import Callable
from urllib.parse import urlsplit

from everything_checkout.widget.handoff_desk import HandoffDesk

TYPING_STAGE = "type card"
PRESS_STAGE = "Place order (once)"
SIGN_IN = re.compile(r"sign-?in|needs an account|log ?in", re.I)
CAPTCHA_UNSOLVED = re.compile(r"captcha before payment", re.I)
LINK_NOTE = "Finish on the store's own checkout. Your card isn't in it; you type it there."
KEEP_PAGES = 8


def enabled(env: dict) -> bool:
    return env.get("EC_BUY_HANDOFF") == "1"


def store_link(order) -> str:
    """The store's own checkout for this order, for the buyer's own browser: a Shopify cart permalink with the
    buyer's details prefilled, a hosted checkout's own address, else the product page. Never card data."""
    from everything_checkout.stores import hosted
    from everything_checkout.stores.shopify import prefill_url

    product = order.product
    url = product.url
    if product.platform == "shopify" and order.variant is not None and str(order.variant.id).isdigit():
        parts = urlsplit(url)
        url = prefill_url(f"{parts.scheme}://{parts.netloc}", order.variant.id, order.quantity, order.buyer)
    elif hosted.is_hosted(url):
        url = hosted.checkout_url(url)
    return url if url.startswith("https://") else ""


class BuyHandoff:
    def __init__(self, switch_on: Callable[[], bool], desk: HandoffDesk | None = None, link_for=store_link):
        self.switch_on, self.link_for = switch_on, link_for
        self.desk = desk or HandoffDesk(
            None
        )  # no watch hub: this page has no live view, only region pictures
        self.engine = None
        self.owner = ""  # the session key of whoever last asked for a pre-stage or a Pay
        self.order = None
        self.offer = ""  # "sign-in" | "captcha": why the current order stopped before any card
        self.paying = None  # the order of the latest Pay
        self.card_in = False  # a card was typed in the Pay in progress (the hand-off and the link wait)
        self.typed: set[str] = set()  # order fingerprints a card was ever typed for
        self.pressed: set[str] = set()  # order fingerprints Place order was ever pressed for
        self.typed_pages: list = []

    def attach(self, engine) -> None:
        self.engine = engine
        engine.on_handoff = self.on_handoff

    def claim(self, owner: str, order) -> None:
        """A pre-stage or Pay asked for by session `owner`: the hand-off and the link are theirs now."""
        self.owner, self.order, self.offer = owner, order, ""

    def pay_started(self, owner: str, order) -> None:
        self.claim(owner, order)
        self.paying, self.card_in = order, False

    def pay_ended(self) -> None:
        # `paying` stays until the next Pay: the engine's last events of this one can still be in the queue, and
        # they must count against this order. Its card stays recorded in `typed` and `typed_pages`.
        self.card_in = False

    def on_event(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "stage" and event.get("status") == "start" and self.paying is not None:
            fp = self.paying.fingerprint()
            if event.get("name") == TYPING_STAGE:
                self.card_in = True
                self.typed.add(fp)
                page = getattr(getattr(self.engine, "staged", None), "page", None)
                if page is not None:
                    self.typed_pages = [*self.typed_pages, page][-KEEP_PAGES:]
            elif event.get("name") == PRESS_STAGE:
                self.pressed.add(fp)
        elif self._stopped_before_card(event):
            self.offer = self._why(str(event.get("message") or "")) or self.offer

    @staticmethod
    def _stopped_before_card(event: dict) -> bool:
        if event.get("type") == "error":
            return event.get("where") == "prestage"
        return (
            event.get("type") == "outcome" and event.get("status") == "stopped" and not event.get("pressed")
        )

    @staticmethod
    def _why(message: str) -> str:
        if CAPTCHA_UNSOLVED.search(message):
            return "captcha"
        return "sign-in" if SIGN_IN.search(message) else ""

    async def on_handoff(self, page) -> str:
        """The engine's hook: a CAPTCHA is in sight on `page`, before any card. Anything but "solved" stops the
        run as before."""
        if not self.switch_on():
            return "hand-off is off"
        if self.card_in or any(page is typed for typed in self.typed_pages):
            return "a card was already typed"
        if not self.owner:
            return "no buyer"
        self._emit({"type": "handoff", "state": "open"})
        result = "failed"
        try:
            result = await self.desk.on_handoff(page, self.owner)
            return result
        finally:
            if result != "solved" and not self.card_in:
                self.offer = "captcha"  # the run stops before the card (R6): the store's own link may follow
            self._emit({"type": "handoff", "state": "closed"})

    def _emit(self, event: dict) -> None:
        emit = getattr(self.engine, "emit", None)
        if emit is not None:
            emit(event)

    def link(self, owner: str) -> dict | None:
        """The store's own checkout link for `owner`'s stopped order, or None: only with the switch on, only for
        the buyer whose run it was, only after a sign-in wall or an unsolved CAPTCHA, never once a card was
        typed for that order and never after Place order."""
        order = self.order
        if not self.switch_on() or not owner or owner != self.owner or order is None or not self.offer:
            return None
        if self.card_in or order.fingerprint() in self.typed | self.pressed:
            return None
        url = self.link_for(order)
        if not url:
            return None
        return {"url": url, "why": self.offer, "note": LINK_NOTE}
