# Forked verbatim (imports rewritten) from products/agent_card/prototype/src/agent_pay/store_pages.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""What a store's own checkout page says about the order after the press, read by the store's own markers.

Lemon Squeezy only so far. Its checkout (an Inertia/Vue app, read from its public bundle on 2026-12-01) stays
at /checkout/cart/<id> through the whole payment and draws the outcome in place, each part with a `dusk`
attribute (Laravel Dusk's test hooks, shipped in production):

- `checkout-success`: "Thanks for your order!" (or the seller's own confirmation title). Drawn only after
  Stripe's answer was succeeded or requires_capture and the order was submitted.
- `checkout-failed`: "This is embarrassing 😬 / Something went wrong trying to fulfill your order: <reason>".
  Drawn when fulfilling failed, which is after the payment went through, so the card may have been charged.
- `stripe-error`: the words of Stripe's refusal ("Your card was declined.") or Lemon Squeezy's own fixed
  ones: "Payment failed. Please try another payment method." when Stripe's answer was
  requires_payment_method, "Something went wrong. Please try again." for anything else.
- `checkout-form-submit`: the "Pay $X" button. Lemon Squeezy disables it while busy, and "busy" includes
  having submitted the order, so it is enabled again after a refusal only if no order went to the store.

Only words a person sees are read, never a box's value.
"""

import contextlib
import re

from playwright.sync_api import Frame, Page

LS_PAY = '[dusk="checkout-form-submit"]'
LS_SUCCESS = '[dusk="checkout-success"]'
LS_FAILED = '[dusk="checkout-failed"]'
LS_ERROR = '[dusk="stripe-error"]'
# Lemon Squeezy's own words for Stripe's requires_payment_method: the card was refused, nothing charged.
LS_PAYMENT_FAILED = "Payment failed. Please try another payment method."
WORDS_CAP = 200


def _shown_words(frames: list[Frame], selector: str) -> str | None:
    """The visible words of the first element matching `selector` in any frame, whitespace collapsed."""
    for frame in frames:
        with contextlib.suppress(Exception):
            match = frame.locator(selector)
            for index in range(min(match.count(), 3)):
                element = match.nth(index)
                if element.is_visible():
                    return " ".join(element.inner_text(timeout=1000).split())[:WORDS_CAP]
    return None


def order_done(page: Page) -> str | None:
    """The store's own words that it took the order, or None."""
    return _shown_words(page.frames, LS_SUCCESS)


def order_failed_after_payment(page: Page) -> str | None:
    """The store's own words that the order failed after the payment went to it, or None."""
    return _shown_words(page.frames, LS_FAILED)


def refusal_words(page: Page) -> str | None:
    """The store's own box for a refused payment, its words, or None."""
    return _shown_words(page.frames, LS_ERROR)


def pay_button_enabled(page: Page) -> bool:
    """Lemon Squeezy's Pay button drawn and enabled again. False if it can't be read."""
    with contextlib.suppress(Exception):
        button = page.main_frame.locator(LS_PAY).first
        return button.is_visible() and button.is_enabled()
    return False


def says_payment_failed(words: str) -> bool:
    return bool(re.fullmatch(re.escape(LS_PAYMENT_FAILED), words.strip()))
