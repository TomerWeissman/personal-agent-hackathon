# Forked verbatim (imports rewritten) from products/agent_card/prototype/src/agent_pay/card_frames.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Which frames may ever receive a card. There is one rule, for Chrome's autofill and for typing alike.

A frame qualifies, along with every frame above it, only if its real origin is on the approved page's own site
or a known payment processor. The address is the origin, except for a blank or srcdoc frame, whose origin is
read from the browser. data: and blob: frames never qualify. Anything else gets no card, however much it looks
like a card form, and the agent is told. A real store using another processor is refused until added here.

"Own site" means the registrable domain, worked out simply rather than from the full public list: the last
two labels, or three for endings like co.uk, and the whole host where each subdomain is a different seller.
"""

import ipaddress
import re
from urllib.parse import urlsplit

from playwright.sync_api import Frame

from everything_checkout.legacy.agent_pay.autofill import real_origin

PROCESSOR_DOMAINS = {
    "adyen.com",
    "adyenpayments.com",
    "authorize.net",
    "basistheory.com",
    "bluesnap.com",
    "braintree-api.com",
    "braintreegateway.com",
    "cardconnect.com",
    "chargebee.com",
    "checkout.com",
    "convergepay.com",
    "cybersource.com",
    "fastspring.com",
    "kape.com",
    "mollie.com",
    "multisafepay.com",
    "nordpayments.com",
    "paddle.com",
    "paypal.com",
    "paypalobjects.com",
    "recurly.com",
    "shopifycs.com",
    "shopifyinc.com",
    "snipcart.com",
    "spreedly.com",
    "squarecdn.com",
    "squareup.com",
    "stripe.com",
    "stripe.network",
    "tokenex.com",
    "verygoodvault.com",
    "wixapps.net",
    "worldpay.com",
}
# Ecwid's own hosted card form, which holds the card boxes itself (Cayan) or Square's card frames. Tomer's OK,
# 2026-11-12 ("add ecwid"), after boqueria.company.site and shopimaginemuseum.company.site were refused with
# their boxes in creditcardform.ecwid.com/credit-card-form/{square,cayan} on a /checkout/payment page. Only
# this host, over https, at that path, and only while the store's own page is on its payment step: no other
# Ecwid host gets anything, and it is never a processor anywhere else.
ECWID_CARD_FORM_HOST = "creditcardform.ecwid.com"
ECWID_CARD_FORM_PATH = "/credit-card-form/"
ECWID_PAYMENT_STEP = re.compile(r"/checkout/payment/?$")
# Two processors' hosted card fields (PRD-0034, Tomer's OK 2026-12-02): exactly these hosts, over https on the
# default port, at the path the stored runs show. Only the frame that holds the boxes gets this; a frame
# inside it gets nothing. BigCommerce: precision-camera.com, multipure.com, beachrc.com, whose records mask
# the segment after /pay/ (12 characters or more). PayTrace: rodeo-labs.com.
HOSTED_CARD_FIELDS = {
    "payments.bigcommerce.com": re.compile(
        r"/pay/[\w-]{12,}/[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/field", re.ASCII
    ),
    "secure.paytrace.com": re.compile(r"/hpf/all"),
}
ADDRESS_ISNT_THE_ORIGIN = {"about:blank", "about:srcdoc"}
SECOND_LEVEL_ENDINGS = {"ac", "co", "com", "edu", "gov", "net", "org"}
SHARED_PLATFORMS = {
    "bigcartel.com",
    "company.site",
    "github.io",
    "gumroad.com",
    "itch.io",
    "lemonsqueezy.com",
    "mybigcommerce.com",
    "myshopify.com",
    "mykajabi.com",
    "netlify.app",
    "onfastspring.com",
    "pages.dev",
    "substack.com",
    "teachable.com",
    "vercel.app",
    "wixsite.com",
}


def _within(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def site_of(host: str) -> str:
    # A trailing dot is the same name ("shop.com." is shop.com); left on, "shop.com." came out as "com.",
    # the same site as any "x.com.".
    host = host.rstrip(".")
    # An IP address is its own site: "127.0.0.1" used to come out as "0.1", the same site as "10.0.0.1".
    if _is_ip(host):
        return host.strip("[]")
    if any(_within(host, platform) for platform in SHARED_PLATFORMS):
        return host
    labels = host.split(".")
    is_country_ending = len(labels[-1]) == 2 and len(labels) > 2 and labels[-2] in SECOND_LEVEL_ENDINGS
    return ".".join(labels[-3:] if is_country_ending else labels[-2:])


def _host(frame: Frame) -> str:
    return urlsplit(frame.url).hostname or ""


def _address(frame: Frame) -> str:
    """The frame's address, or for a blank or srcdoc frame its real origin. Empty if the frame went away while
    it was read: pages (Ecwid's, ad scripts') add and drop blank frames all the time, and "Frame was detached"
    used to end the whole job. A frame that's gone can hold nothing, so it never qualifies."""
    if frame.url not in ADDRESS_ISNT_THE_ORIGIN:
        return frame.url
    try:
        return real_origin(frame)
    except Exception:
        return ""


def _ecwid_card_form(frame: Frame, address: str) -> bool:
    """Ecwid's hosted card form, framed by a store page on its payment step."""
    parts = urlsplit(address)
    if parts.scheme != "https" or parts.hostname != ECWID_CARD_FORM_HOST:
        return False
    page_path = urlsplit(frame.page.main_frame.url).path
    return parts.path.startswith(ECWID_CARD_FORM_PATH) and bool(ECWID_PAYMENT_STEP.search(page_path))


def _hosted_card_field(frame: Frame) -> bool:
    """A card field of HOSTED_CARD_FIELDS. A blank frame's origin has no path, so it never is one."""
    parts = urlsplit(_address(frame))
    path = HOSTED_CARD_FIELDS.get(parts.netloc)  # the whole netloc: no port, no user name
    return parts.scheme == "https" and path is not None and bool(path.fullmatch(parts.path))


def _qualifies(frame: Frame, approved: str) -> bool:
    address = _address(frame)
    host = urlsplit(address).hostname or ""
    # No approved site (a blank page, or a host of only dots) matches nothing: "" would equal another "".
    if not host or not site_of(approved):
        return False
    return (
        site_of(host) == site_of(approved)
        or any(_within(host, name) for name in PROCESSOR_DOMAINS)
        or _ecwid_card_form(frame, address)
    )


def may_hold_card(frame: Frame) -> bool:
    """The page's own address was checked against the approved one before any card goes near it."""
    approved = _host(frame.page.main_frame)
    if frame.parent_frame and not site_of(approved):
        return False
    if frame.parent_frame and _hosted_card_field(frame):
        frame = frame.parent_frame
    while frame.parent_frame:
        if not _qualifies(frame, approved):
            return False
        frame = frame.parent_frame
    return True


def on_the_stores_site(frame: Frame) -> bool:
    host = _host(frame)
    return not frame.parent_frame or (bool(host) and site_of(host) == site_of(_host(frame.page.main_frame)))


def on_a_processor(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    return any(_within(host, name) for name in PROCESSOR_DOMAINS)


def on_a_card_host(url: str) -> bool:
    """A processor's or a hosted card field's host, at any path: for protecting a card (hiding, not reading,
    holding a press), never for typing one."""
    host = (urlsplit(url).hostname or "").rstrip(".")
    return on_a_processor(url) or host in HOSTED_CARD_FIELDS


def refused_host(frame: Frame) -> str:
    """For telling the agent which frame it was."""
    return _host(frame) or "an unnamed frame"
