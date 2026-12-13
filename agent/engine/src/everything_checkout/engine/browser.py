"""One warm headless Chromium for the whole process, with a persistent HTTP cache and no reused session.

- Persistent profile dir (EC_BROWSER_DIR) so store assets stay in the HTTP cache across runs. After every
  purchase or dropped pre-stage, cookies and every storage of every origin the run touched are cleared
  (Storage.clearDataForOrigin "all", which leaves the HTTP cache alone), so no session carries over.
- Autofill, saved cards and passwords are off in the profile's preferences (forked from
  products/agent_card/checkout_worker/src/checkout_worker/browser_launch.py NO_FORM_MEMORY).
- Blocking (forked from checkout_worker/fast_walk.py): images, media, fonts and tracker hosts fail at once,
  through the DevTools Fetch domain, not page.route (which turns the HTTP cache off). Payment providers, bot
  checks and the store's own scripts and styles are never blocked.
- No tracing, no HAR, no video, ever. Screenshots only before a card is typed or after the outcome.
Works the same on macOS and Linux (headless, Playwright's own Chromium).
"""

import asyncio
import contextlib
import json
import logging
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

# Chromium flags: forked from products/agent_card/prototype/src/agent_pay/chromium.py FLAGS + worker flags.
FLAGS = [
    "--no-first-run", "--no-default-browser-check", "--use-mock-keychain", "--password-store=basic",
    "--disable-sync", "--no-pings", "--disable-features=AutofillServerCommunication", "--disable-breakpad",
    "--window-size=1280,900", "--hide-scrollbars",
]  # fmt: skip
# With a proxy: no UDP outside it (WebRTC) and no QUIC, so every byte goes through the proxy.
PROXY_FLAGS = ["--force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--disable-quic"]
NO_FORM_MEMORY = {
    "autofill": {"enabled": False, "profile_enabled": False, "credit_card_enabled": False},
    "credentials_enable_service": False,
    "profile": {"password_manager_enabled": False, "exit_type": "Normal", "exited_cleanly": True},
    "session": {"restore_on_startup": 5},
}

NEVER_BLOCK = (
    "stripe.com", "stripe.network", "stripecdn.com", "link.com", "paypal.com", "paypalobjects.com",
    "braintreegateway.com", "braintree-api.com", "squareup.com", "squarecdn.com", "adyen.com", "shop.app",
    "shopifycs.com", "shopifyinc.com", "pay.shopify.com", "authorize.net", "klarna.com", "affirm.com",
    "google.com", "gstatic.com", "recaptcha.net", "hcaptcha.com", "challenges.cloudflare.com",
    "datadome.co", "captcha-delivery.com", "px-cdn.net", "perimeterx.net", "arkoselabs.com", "forter.com",
    "signifyd.com", "riskified.com", "sift.com", "siftscience.com", "cardinalcommerce.com", "checkout.com",
    "cybersource.com", "kount.net", "bolt.com",
)  # fmt: skip
TRACKER_HOSTS = (
    "google-analytics.com", "analytics.google.com", "googletagmanager.com", "doubleclick.net",
    "googleadservices.com", "googlesyndication.com", "connect.facebook.net", "hotjar.com", "clarity.ms",
    "cdn.segment.com", "api.segment.io", "mixpanel.com", "amplitude.com", "fullstory.com",
    "analytics.tiktok.com", "sc-static.net", "ct.pinterest.com", "s.pinimg.com", "bat.bing.com", "criteo.com",
    "criteo.net", "taboola.com", "outbrain.com", "quantserve.com", "scorecardresearch.com", "nr-data.net",
    "js-agent.newrelic.com", "static.klaviyo.com", "a.klaviyo.com", "privy.com", "attn.tv",
    "attentivemobile.com", "widget.intercom.io", "js.intercomcdn.com", "static.zdassets.com",
    "js.driftt.com", "embed.tawk.to", "cdn.livechatinc.com", "client.crisp.chat", "code.tidio.co",
    "gorgias.chat", "js.hs-scripts.com", "js.hs-analytics.net", "snap.licdn.com", "static.ads-twitter.com",
    "s.adroll.com", "static.cloudflareinsights.com", "redditstatic.com", "heapanalytics.com",
    "luckyorange.com", "mouseflow.com", "crazyegg.com", "trustpilot.com", "cdn.rebuyengine.com",
    "omnisnippet1.com", "postscript.io", "wisepops.com", "optimizely.com",
)  # fmt: skip
BLOCKED_TYPES = ("Image", "Media", "Font")


def _host_in(host: str, names: tuple[str, ...]) -> bool:
    return any(host == name or host.endswith("." + name) for name in names)


def refuse(url: str, resource_type: str) -> bool:
    """Whether a request is failed at once (forked from fast_walk.refuse)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host or _host_in(host, NEVER_BLOCK):
        return False
    if resource_type == "Document":
        return False
    return _host_in(host, TRACKER_HOSTS) or resource_type in BLOCKED_TYPES


def _patterns() -> list[dict]:
    patterns = [{"urlPattern": "*", "resourceType": t, "requestStage": "Request"} for t in BLOCKED_TYPES]
    for host in TRACKER_HOSTS:
        patterns.append({"urlPattern": f"*://{host}/*", "requestStage": "Request"})
        patterns.append({"urlPattern": f"*://*.{host}/*", "requestStage": "Request"})
    return patterns


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme in ("http", "https") and parts.netloc else ""


class WarmBrowser:
    def __init__(
        self,
        profile_dir: Path,
        headless: bool = True,
        proxy: str | None = None,
        signer=None,
        devtools: bool = True,
    ):
        self.profile_dir = Path(profile_dir)
        # The loopback DevTools port exists only for the old engine's walk (it drives this browser over CDP). A
        # browser that never runs that walk (the real-purchase page) has no port at all (review round 2, A4).
        self.devtools = devtools
        self.headless = headless
        # Web Bot Auth (engine/web_bot_auth.py): None unless configured; then the store's own requests are
        # signed, never a payment provider's or another third party's.
        self.signer = signer
        # The public demo sends everything through its guard proxy. Playwright's Chromium proxy also removes
        # the implicit loopback bypass ("<-loopback>"), so 127.0.0.1 goes through the proxy too (refused).
        self.proxy = proxy
        self._pw = None
        self.context = None
        self._lock = asyncio.Lock()
        self.touched: set[str] = set()
        self.page_listener = None

    @property
    def running(self) -> bool:
        return self.context is not None

    def _write_prefs(self) -> None:
        default = self.profile_dir / "Default"
        default.mkdir(parents=True, exist_ok=True)
        prefs_file = default / "Preferences"
        prefs: dict = {}
        with contextlib.suppress(Exception):
            prefs = json.loads(prefs_file.read_text())
        for key, value in NO_FORM_MEMORY.items():
            prefs[key] = {**prefs.get(key, {}), **value} if isinstance(value, dict) else value
        prefs_file.write_text(json.dumps(prefs))

    async def start(self) -> None:
        async with self._lock:
            if self.context is not None:
                return
            from playwright.async_api import async_playwright

            self._write_prefs()
            self._pw = await async_playwright().start()
            self.context = await self._pw.chromium.launch_persistent_context(
                str(self.profile_dir),
                channel="chromium",
                headless=self.headless,
                # A loopback DevTools port, so the old engine's walk (sync Playwright, in a worker thread) can drive
                # this same browser as the fallback method; port 0 lets Chromium pick a free one.
                args=FLAGS
                + (PROXY_FLAGS if self.proxy else [])
                + (
                    ["--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0"]
                    if self.devtools
                    else []
                ),
                proxy={"server": self.proxy} if self.proxy else None,
                viewport={"width": 1280, "height": 900},
                locale="en-US",
                timezone_id="America/Chicago",
                accept_downloads=False,
            )
            self.context.set_default_timeout(15000)
            self.context.on("request", lambda request: self._touch(request.url))
            for page in list(self.context.pages):
                await page.close()

    def _touch(self, url: str) -> None:
        origin = origin_of(url)
        if origin:
            self.touched.add(origin)

    def cdp_url(self) -> str:
        """http://127.0.0.1:<port> of this browser's DevTools endpoint (Chromium writes the port it picked)."""
        lines = (self.profile_dir / "DevToolsActivePort").read_text().splitlines()
        return f"http://127.0.0.1:{int(lines[0])}"

    async def new_page(self, block: bool = True):
        await self.start()
        page = await self.context.new_page()
        if self.page_listener is not None:  # the demo's live view (widget/app.py), never anything else
            with contextlib.suppress(Exception):
                self.page_listener(page)
        if block or self.signer is not None:
            await self._block(page, block)
        return page

    async def _block(self, page, block: bool = True) -> None:
        """One DevTools Fetch handler per page: blocked resources fail at once; with a signer, the requests the
        signing policy allows go on with our identity (request_signer.py); everything else goes on untouched.
        Fails open: if this can't start, requests go out unblocked and unsigned."""
        from everything_checkout.engine.web_bot_auth import SigningPolicy, cdp_headers, identified

        with contextlib.suppress(Exception):
            session = await self.context.new_cdp_session(page)
            policy = None
            if self.signer is not None:
                policy = SigningPolicy("")
                tree = await session.send("Page.getFrameTree")
                policy.main_frames.add(tree["frameTree"]["frame"]["id"])

            async def paused(event: dict) -> None:
                with contextlib.suppress(Exception):
                    request_id = event["requestId"]
                    request = event["request"]
                    kind = event.get("resourceType", "")
                    if block and refuse(request["url"], kind):
                        await session.send(
                            "Fetch.failRequest", {"requestId": request_id, "errorReason": "BlockedByClient"}
                        )
                    elif policy is not None and policy.should_sign(
                        request["url"], event.get("frameId", ""), kind
                    ):
                        headers = identified(request.get("headers") or {}, request["url"], self.signer)
                        await session.send(
                            "Fetch.continueRequest",
                            {"requestId": request_id, "headers": cdp_headers(headers)},
                        )
                    else:
                        await session.send("Fetch.continueRequest", {"requestId": request_id})

            session.on("Fetch.requestPaused", lambda event: asyncio.ensure_future(paused(event)))
            patterns = _patterns() if block else []
            if policy is not None:  # every request passes through, so the store's own can be signed
                patterns = [{"urlPattern": "*", "requestStage": "Request"}]
            await session.send("Fetch.enable", {"patterns": patterns})

    async def preconnect(self, origin: str) -> None:
        """TCP+TLS to the store before Pay, without any HTTP request to it."""
        await self.start()
        with contextlib.suppress(Exception):
            page = self.context.pages[0] if self.context.pages else await self.context.new_page()
            await page.evaluate(
                """(origin) => { const l = document.createElement('link'); l.rel = 'preconnect'; l.href = origin;
                   l.crossOrigin = 'anonymous'; document.head.appendChild(l);
                   const d = document.createElement('link'); d.rel = 'dns-prefetch'; d.href = origin;
                   document.head.appendChild(d); }""",
                origin,
            )

    async def forget_session(self) -> None:
        """Cookies and every storage of every origin touched: gone. The HTTP cache stays."""
        if self.context is None:
            return
        for page in list(self.context.pages):
            with contextlib.suppress(Exception):
                await page.close()
        with contextlib.suppress(Exception):
            await self.context.clear_cookies()
        touched, self.touched = self.touched, set()
        with contextlib.suppress(Exception):
            page = await self.context.new_page()
            session = await self.context.new_cdp_session(page)
            for origin in touched:
                with contextlib.suppress(Exception):
                    await session.send(
                        "Storage.clearDataForOrigin", {"origin": origin, "storageTypes": "all"}
                    )
            await session.detach()
            await page.close()  # the blank page used for the clearing

    async def close(self) -> None:
        async with self._lock:
            if self.context is not None:
                with contextlib.suppress(Exception):
                    await self.forget_session()
                with contextlib.suppress(Exception):
                    await self.context.close()
            if self._pw is not None:
                with contextlib.suppress(Exception):
                    await self._pw.stop()
            self.context, self._pw = None, None
