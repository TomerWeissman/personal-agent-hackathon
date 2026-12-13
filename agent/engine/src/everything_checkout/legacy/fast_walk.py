# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/fast_walk.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Dry runs only: a lighter, quicker walk, turned on per walk thread (`on()`) by the Checkout API;
off, every function here is a no-op and the walk is exactly as before (real orders never turn it on).

1. Blocking (`block(page)`): images, media and fonts, plus requests to analytics, ad-tracker and chat-widget
   hosts, fail at once in the walk's tab, through the DevTools Fetch domain (resource-type and host patterns,
   matched in the browser, so nothing else is held up and the HTTP cache stays on; Playwright's page.route
   would turn the cache off). It never touches payment providers' frames or scripts, bot checks or CAPTCHAs,
   or the store's own scripts and styles: only the hosts in TRACKER_HOSTS are refused, and a request to a
   NEVER_BLOCK host always goes through, whatever its type. Card frames are separate targets, never seen here.
   Images come back for the checkout pages (`images_back(page)`), so the final screenshot shows the order;
   a Shopify cart link turns them back on before it opens (its one-page checkout never asks again), and just
   before the screenshot any picture that still failed is asked for once more (`reload_broken_images`).
2. Settling (`quiet(page)`): instead of up to 3 s of network idle (which trackers keep busy), a short idle
   wait, then the page's DOM staying unchanged for a moment, still capped at 3 s in all.
"""

import contextlib
import threading
from collections.abc import Iterator
from urllib.parse import urlsplit

_state = threading.local()

# Payment providers (their frames, scripts and pictures), wallets, bot checks and CAPTCHAs (their challenge
# pictures included): never refused, whatever the request is. The store's own scripts and styles are never
# refused either, since only images, media, fonts and TRACKER_HOSTS are.
NEVER_BLOCK = (
    "stripe.com",
    "stripe.network",
    "stripecdn.com",
    "link.com",
    "paypal.com",
    "paypalobjects.com",
    "venmo.com",
    "braintreegateway.com",
    "braintree-api.com",
    "squareup.com",
    "squarecdn.com",
    "adyen.com",
    "adyenpayments.com",
    "shop.app",
    "shopifycs.com",
    "pay.shopify.com",
    "authorize.net",
    "klarna.com",
    "klarnaservices.com",
    "afterpay.com",
    "clearpay.co.uk",
    "affirm.com",
    "sezzle.com",
    "amazonpay.com",
    "payments-amazon.com",
    "apple.com",
    "google.com",
    "gstatic.com",
    "recaptcha.net",
    "hcaptcha.com",
    "challenges.cloudflare.com",
    "turnstile.cloudflare.com",
    "datadome.co",
    "captcha-delivery.com",
    "px-cdn.net",
    "px-cloud.net",
    "perimeterx.net",
    "humansecurity.com",
    "arkoselabs.com",
    "funcaptcha.com",
    "geetest.com",
    "sift.com",
    "siftscience.com",
    "forter.com",
    "signifyd.com",
    "riskified.com",
    "kount.net",
    "kount.com",
    "cybersource.com",
    "cardinalcommerce.com",
    "checkout.com",
    "worldpay.com",
    "nmi.com",
    "globalpay.com",
    "boltapp.com",
    "bolt.com",
    "paddle.com",
    "fastspring.com",
    "2checkout.com",
)
# Analytics, ad pixels and chat widgets: refused in a dry run's walk (any request type).
TRACKER_HOSTS = (
    "google-analytics.com",
    "analytics.google.com",
    "googletagmanager.com",
    "doubleclick.net",
    "googleadservices.com",
    "googlesyndication.com",
    "connect.facebook.net",
    "facebook.com/tr",
    "hotjar.com",
    "hotjar.io",
    "clarity.ms",
    "cdn.segment.com",
    "api.segment.io",
    "mixpanel.com",
    "amplitude.com",
    "fullstory.com",
    "analytics.tiktok.com",
    "sc-static.net",
    "tr.snapchat.com",
    "ct.pinterest.com",
    "s.pinimg.com",
    "bat.bing.com",
    "criteo.com",
    "criteo.net",
    "taboola.com",
    "outbrain.com",
    "quantserve.com",
    "scorecardresearch.com",
    "js-agent.newrelic.com",
    "nr-data.net",
    "static.klaviyo.com",
    "a.klaviyo.com",
    "privy.com",
    "justuno.com",
    "attn.tv",
    "attentivemobile.com",
    "widget.intercom.io",
    "js.intercomcdn.com",
    "static.zdassets.com",
    "ekr.zdassets.com",
    "js.driftt.com",
    "embed.tawk.to",
    "cdn.livechatinc.com",
    "client.crisp.chat",
    "code.tidio.co",
    "config.gorgias.chat",
    "gorgias.chat",
    "js.hs-scripts.com",
    "js.hs-analytics.net",
    "js.hs-banner.com",
    "js.usemessages.com",
    "wchat.freshchat.com",
    "static.olark.com",
    "snap.licdn.com",
    "px.ads.linkedin.com",
    "static.ads-twitter.com",
    "analytics.twitter.com",
    "s.adroll.com",
    "d.adroll.com",
    "static.cloudflareinsights.com",
    "redditstatic.com",
    "alb.reddit.com",
    "cdn.heapanalytics.com",
    "heapanalytics.com",
    "luckyorange.com",
    "luckyorange.net",
    "mouseflow.com",
    "crazyegg.com",
    "smartlook.com",
    "inspectlet.com",
    "trustpilot.com",
    "cdn.rebuyengine.com",
    "omnisnippet1.com",
    "omnisrc.com",
    "postscript.io",
    "sdk.postscript.io",
    "wisepops.com",
    "optimizely.com",
)
BLOCKED_TYPES = ("Image", "Media", "Font")
SETTLE_CAP_MS = 3000
IDLE_FIRST_MS = 1000
QUIET_MS = 300

# The DOM's last change, kept by an observer installed once per document; true once it has been still for
# `quiet` ms (and the document is parsed).
QUIET_JS = """(quiet) => {
  if (!window.__dativonQuiet) {
    window.__dativonQuiet = {last: performance.now()};
    try {
      new MutationObserver(() => { window.__dativonQuiet.last = performance.now(); })
        .observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
    } catch (e) {}
    return false;
  }
  return document.readyState !== 'loading' && performance.now() - window.__dativonQuiet.last >= quiet;
}"""


@contextlib.contextmanager
def on() -> Iterator[None]:
    before = getattr(_state, "on", False)
    _state.on = True
    try:
        yield
    finally:
        _state.on = before


def enabled() -> bool:
    return getattr(_state, "on", False)


def _host_in(host: str, path: str, names: tuple[str, ...]) -> bool:
    """`names`: hosts (their subdomains too), or host/path-prefix entries such as facebook.com/tr."""
    for name in names:
        domain, _, prefix = name.partition("/")
        if (host == domain or host.endswith("." + domain)) and (not prefix or path.startswith("/" + prefix)):
            return True
    return False


def refuse(url: str, resource_type: str, store_host: str = "") -> bool:
    """Whether a dry run's walk refuses this request."""
    parts = urlsplit(url)
    host, path = (parts.hostname or "").lower(), parts.path or "/"
    if parts.scheme not in ("http", "https") or not host:
        return False
    if _host_in(host, path, NEVER_BLOCK):
        return False
    if resource_type == "Document":
        return False  # a page or frame is never refused, only what it loads
    return _host_in(host, path, TRACKER_HOSTS) or resource_type in BLOCKED_TYPES


def _patterns(images: bool) -> list[dict]:
    types = [t for t in BLOCKED_TYPES if images or t != "Image"]
    patterns = [{"urlPattern": "*", "resourceType": t, "requestStage": "Request"} for t in types]
    for name in TRACKER_HOSTS:
        host = name.split("/")[0]
        # A loose pre-filter (any port, any longer name): refuse() decides on the exact host.
        patterns.append({"urlPattern": f"*://{host}*", "requestStage": "Request"})
        patterns.append({"urlPattern": f"*://*.{host}*", "requestStage": "Request"})
    return patterns


def block(page) -> None:
    """Starts the blocking in this tab (dry runs only). Never raises: the walk goes on unblocked."""
    if not enabled():
        return
    with contextlib.suppress(Exception):
        session = page.context.new_cdp_session(page)

        def paused(event: dict) -> None:
            with contextlib.suppress(Exception):
                request_id = event["requestId"]
                if refuse(event["request"]["url"], event.get("resourceType", "")):
                    failed = {"requestId": request_id, "errorReason": "BlockedByClient"}
                    session.send("Fetch.failRequest", failed)
                else:
                    session.send("Fetch.continueRequest", {"requestId": request_id})

        session.on("Fetch.requestPaused", paused)
        session.send("Fetch.enable", {"patterns": _patterns(images=True)})
        _state.session = session


def images_back(page) -> None:
    """From the checkout on, images load again (the final screenshot shows the order); the rest stays off."""
    session = getattr(_state, "session", None)
    if not enabled() or session is None:
        return
    with contextlib.suppress(Exception):
        session.send("Fetch.enable", {"patterns": _patterns(images=False)})


# The page's pictures that failed to load (the walk refused images until the checkout, and a one-page checkout
# such as Shopify's never asks again): each is asked for once more, then a short wait for them. Only <img>
# elements' own src/srcset are set again (lazy ones made eager): nothing is clicked, the walk is unchanged.
RELOAD_BROKEN_IMAGES_JS = """async (waitMs) => {
  const broken = Array.from(document.images).filter(
    (img) => img.complete && img.naturalWidth === 0 && (img.getAttribute('src') || img.getAttribute('srcset')));
  if (!broken.length) return 0;
  const settled = broken.map((img) => new Promise((done) => {
    img.addEventListener('load', done, {once: true});
    img.addEventListener('error', done, {once: true});
  }));
  for (const img of broken) {
    if (img.loading === 'lazy') img.loading = 'eager';
    for (const name of ['srcset', 'src']) {
      const value = img.getAttribute(name);
      if (value) img.setAttribute(name, value);
    }
  }
  await Promise.race([Promise.all(settled), new Promise((done) => setTimeout(done, waitMs))]);
  return broken.length;
}"""
IMAGE_RELOAD_WAIT_MS = 2500


def reload_broken_images(page, wait_ms: int = IMAGE_RELOAD_WAIT_MS) -> int:
    """Just before a dry run's screenshot: asks again for the page's pictures that failed, waiting at most
    wait_ms. Returns how many were asked for again. Never raises."""
    with contextlib.suppress(Exception):
        return int(page.evaluate(RELOAD_BROKEN_IMAGES_JS, wait_ms) or 0)
    return 0


def unblock() -> None:
    session = getattr(_state, "session", None)
    _state.session = None
    if session is not None:
        with contextlib.suppress(Exception):
            session.send("Fetch.disable")
        with contextlib.suppress(Exception):
            session.detach()


def quiet(page) -> None:
    """settle()'s network wait in a dry run: a short idle wait, then the DOM still for QUIET_MS (3 s cap)."""
    from everything_checkout.legacy import stage_clock

    with contextlib.suppress(Exception):
        page.wait_for_load_state("networkidle", timeout=IDLE_FIRST_MS)
        return
    with stage_clock.part("idle_wait"), contextlib.suppress(Exception):
        page.wait_for_function(QUIET_JS, arg=QUIET_MS, polling=100, timeout=SETTLE_CAP_MS - IDLE_FIRST_MS)


def still(page, cap_ms: int) -> None:
    """settle()'s fixed pause in a dry run: until the DOM has been still for QUIET_MS, at most cap_ms."""
    with contextlib.suppress(Exception):
        page.wait_for_function(QUIET_JS, arg=QUIET_MS, polling=100, timeout=cap_ms)


def faded(control, cap_ms: int) -> None:
    """A pop-up's fade in a dry run: until its close control is gone, at most cap_ms (the old fixed wait)."""
    with contextlib.suppress(Exception):
        control.wait_for(state="hidden", timeout=cap_ms)
