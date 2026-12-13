# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/address_check.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""A store's address check drawn as a modal over the checkout once the address went in: Avalara AvaTax's
"Verify Your Billing Address" on Magento (frontiercoop.com, VPS batch 6, 2026-12-02, and a read-only look the
same day). It opened as the card method was chosen and sat over "PLACE ORDER", so the phone check stopped
with "something is covering the pay button". It offers "Suggested Address" / "Original Address" radios when
it has a suggestion, or only "We were unable to validate your address" when it has none, with "Edit Address"
and "Save Address" under both.

The address the buyer gave is kept, never a suggested one (navigator.ADDRESS_AS_TYPED's rule): "Original
Address" is chosen when it is offered, then "Save Address" is pressed. Nothing here can send an order: the
modal holds only the address."""

import contextlib
import logging
import re
from urllib.parse import urlsplit

from everything_checkout.legacy.agent_pay.card_frames import on_the_stores_site
from playwright.sync_api import Page

from everything_checkout.legacy.departures import pressed

log = logging.getLogger(__name__)

AVALARA_MODAL = "aside.modal-popup._show:has(.validateAddressForm)"
ORIGINAL_ADDRESS = "input.originalAddress"
SAVE_ADDRESS = re.compile(r"^\s*save address\s*$", re.IGNORECASE)
CLICK_MS = 5000
# proflowers.com's "Delivery Address Verification" over its delivery step: "Entered Address" and "Verified
# Address (recommended)" radios (name="address"), the second chosen with an empty "Select a Verified Address"
# list, so its CONTINUE TO PAYMENT answered "Please select valid address from dropdown" until the steps ran
# out (autofix repro, 2026-12-08). "Entered Address" is chosen; the walk's CONTINUE then moves on.
ENTERED_ADDRESS_HOSTS = ("proflowers.com",)
ENTERED_ADDRESS = 'input[type="radio"][value="EnteredAddress"]'


def keep_typed_address(page: Page) -> bool:
    """True if an address-check modal was answered (the page then needs reading again)."""
    if _chose_entered_address(page):
        return True
    for frame in page.frames:
        if not on_the_stores_site(frame):
            continue
        with contextlib.suppress(Exception):
            modal = frame.locator(AVALARA_MODAL).first
            if not (modal.count() and modal.is_visible()):
                continue
            _choose_original(page, modal)
            save = modal.get_by_role("button", name=SAVE_ADDRESS).first
            if save.count() and save.is_visible():
                pressed(page)
                save.click(timeout=CLICK_MS)
                log.info("kept the address as typed in the store's address check")
                return True
    return False


def _chose_entered_address(page: Page) -> bool:
    """The "Entered Address" radio of a store in ENTERED_ADDRESS_HOSTS, when shown and not yet chosen."""
    host = urlsplit(page.url).hostname or ""
    if not any(host == name or host.endswith(f".{name}") for name in ENTERED_ADDRESS_HOSTS):
        return False
    with contextlib.suppress(Exception):
        radio = page.main_frame.locator(ENTERED_ADDRESS).first
        if not radio.count() or radio.is_checked():
            return False
        target = radio
        if not radio.is_visible():
            target = page.main_frame.locator(f'label[for="{radio.get_attribute("id")}"]').first
        if not (target.count() and target.is_visible()):
            return False
        pressed(page)
        target.click(timeout=CLICK_MS)
        if radio.is_checked():
            log.info("kept the address as typed in the store's address check")
            return True
    return False


def _choose_original(page: Page, modal) -> None:
    """The "Original Address" radio, by its label when the radio itself is drawn over (a styled radio)."""
    radio = modal.locator(ORIGINAL_ADDRESS).first
    if not radio.count() or radio.is_checked():
        return
    label = modal.locator(f'label[for="{radio.get_attribute("id")}"]').first
    target = radio if radio.is_visible() else label
    if target.count() and target.is_visible():
        pressed(page)
        target.click(timeout=CLICK_MS)
