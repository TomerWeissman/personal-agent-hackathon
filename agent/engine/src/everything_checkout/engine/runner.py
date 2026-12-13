"""The engine: a small internal API with no UI. Every client (the page today, a widget later) uses only this.

    await engine.lookup(url)               product and item price, no browser
    engine.request_prestage(order)         debounced: build the cart, open the prefilled checkout, stop at
                                           payment, find the card boxes; never types a card
    await engine.pay(order, source, ...)   type the card, verify the total, price rule, Place order once
    await engine.cancel()                  drop whatever is staged
    engine.subscribe() / unsubscribe(q)    status events (stages with timings, prices, outcome)

Rules kept here, not in the store handlers: one purchase at a time; Place order is pressed at most once and
never retried; anything unclear after the press is reported as unclear; a dry run stops right before the
press; the card is wiped in `finally`; every error text is scrubbed before it leaves the engine.
Politeness: a store that answered 403/429 is left alone for a while (recipe back-off), and checkouts on one
store are opened at least `store_gap_s` apart.
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from everything_checkout import politeness
from everything_checkout.engine import follow, identity, web_bot_auth
from everything_checkout.engine.browser import WarmBrowser
from everything_checkout.engine.card import CardBoxesNotFound, clear_card, type_card
from everything_checkout.engine.legacy_walk import LegacyHandler
from everything_checkout.engine.models import Buyer, Order, Outcome, Prices, Product, Variant
from everything_checkout.engine.timing import Run
from everything_checkout.politeness import VisitBudget
from everything_checkout.recipes import Recipes
from everything_checkout.safety import ASK, HARD_CAP_CENTS, STOP, plain, price_decision, scrub
from everything_checkout.stores import lookup as lookup_mod
from everything_checkout.stores import options as options_mod
from everything_checkout.stores import ucp as ucp_mod
from everything_checkout.stores.base import (
    HANDOFF_HOOK,
    CannotBuy,
    Staged,
    StopBeforePayment,
    StuckAtCheckout,
)
from everything_checkout.stores.hosted import Hosted, is_hosted
from everything_checkout.stores.magento import Magento
from everything_checkout.stores.shopify import Shopify, browser_product
from everything_checkout.stores.squarespace import Squarespace
from everything_checkout.stores.ucp import Ucp
from everything_checkout.stores.woocommerce import WooCommerce

log = logging.getLogger(__name__)
BACK_OFF_S = 900
LOOKUP_CACHE_S = 600
DRIVER_LOOKUP_CACHE_S = (
    3600  # test drivers (EC_VISIT_PACING=1): an hour, shared by every process on the machine
)
LOOKUP_WAIT_S = (
    30  # past the per-store lookup budget: wait this long at most (shown), else refuse with the wait
)


def _cancelling() -> bool:
    """The current task itself is being cancelled (not just something it awaited)."""
    task = asyncio.current_task()
    return bool(task is not None and task.cancelling())


REUSE_S = 600  # a staged checkout serves the same order again for this long


class Busy(Exception):
    """A purchase is already running."""


class Refused(Exception):
    """The request breaks a rule (no real card in a dry run, real orders off, unsupported store)."""


def dollars(cents: int | None) -> str:
    return "?" if cents is None else f"${cents / 100:,.2f}"


# The method ladder (Tomer, 2026-12-11 02:23Z): per store, the fastest method first, then the fast generic
# walk, then the old engine's own walk inside the same purchase. Handing over happens only during pre-stage,
# before any card is typed. The method that worked is saved in the store's recipe and tried first next time.
METHODS: dict = {
    "shopify": Shopify,
    "woocommerce": WooCommerce,
    "squarespace": Squarespace,
    "magento": Magento,
    "legacy": LegacyHandler,
    "hosted": Hosted,
    "ucp": Ucp,
}
FAST_PATH = {
    "shopify": ["shopify"],
    "woocommerce": ["woocommerce"],
    "squarespace": ["squarespace"],
    "magento": ["magento"],
    "hosted": ["hosted"],
}
# Builder B's walkers: plain imports, so a broken module fails loudly at start instead of vanishing from the ladder.
from everything_checkout.stores.bigcommerce import BigCommerce  # noqa: E402
from everything_checkout.stores.ecwid import Ecwid  # noqa: E402
from everything_checkout.stores.generic import Generic  # noqa: E402
from everything_checkout.stores.wix import Wix  # noqa: E402

METHODS["generic"] = Generic  # the fast generic walk (rung b)
METHODS["bigcommerce"] = BigCommerce
FAST_PATH["bigcommerce"] = ["bigcommerce"]
METHODS["wix"] = Wix  # raises GenericStuck / CannotBuy before any card
FAST_PATH["wix"] = ["wix"]
METHODS["ecwid"] = Ecwid  # the store's own storefront API, then the walk
FAST_PATH["ecwid"] = ["ecwid"]


def methods_for(platform: str, recipe: dict) -> list[str]:
    fast = list(FAST_PATH.get(platform, []))
    if platform == "shopify" and ucp_mod.enabled():
        fast.insert(0, "ucp")  # Shopify's UCP checkout first (EC_UCP=1 or a token), then the permalink rung
    ladder = [m for m in [*fast, "generic", "legacy"] if m in METHODS]
    if recipe.get("method") in ladder:  # start where this store worked last time
        ladder.remove(recipe["method"])
        ladder.insert(0, recipe["method"])
    return ladder


# Why a no-browser lookup failed, in words (rotation 2026-12-13: dayerskwahsorg2.mybigcommerce.com only said "the
# checkout couldn't go on", because the reason was built from an empty text). Message patterns first, then the
# error's kind; the exception itself goes to the log, never to people.
LOOKUP_FAILURES = (
    (re.compile(r"CERTIFICATE_VERIFY_FAILED|certificate|SSL|TLS", re.I), "the store's site has a broken secure connection (its certificate)"),
    (re.compile(r"Name or service not known|nodename nor servname|getaddrinfo|No address associated|NXDOMAIN", re.I),
     "the store's address doesn't exist any more (the site may be gone)"),
    (re.compile(r"Connection refused", re.I), "the store's site refused the connection"),
    (re.compile(r"redirect", re.I), "the store's page keeps redirecting (a redirect loop)"),
)  # fmt: skip
LOOKUP_KINDS = {
    "ConnectTimeout": "the store's site didn't answer in time", "ReadTimeout": "the store's site didn't answer in time",
    "WriteTimeout": "the store's site didn't answer in time", "PoolTimeout": "the store's site didn't answer in time",
    "TimeoutException": "the store's site didn't answer in time", "TimeoutError": "the store's site didn't answer in time",
    "ConnectError": "the store's site couldn't be reached", "RemoteProtocolError": "the store's site closed the connection",
    "TooManyRedirects": "the store's page keeps redirecting (a redirect loop)",
    "JSONDecodeError": "the store's product data couldn't be read", "DecodingError": "the store's page couldn't be read",
}  # fmt: skip


def lookup_failure(error: BaseException) -> str:
    text = str(error)
    for pattern, words in LOOKUP_FAILURES:
        if pattern.search(text):
            return words
    for kind in type(error).__mro__:
        if kind.__name__ in LOOKUP_KINDS:
            return LOOKUP_KINDS[kind.__name__]
    return "the store's product page couldn't be read"


def progress(why: str) -> float:
    """How far a stuck rung got, from its reason: the product page, the cart, the checkout steps (by number), the
    payment step. 0 when the reason says nothing about where."""
    text = (why or "").lower()
    if re.search(r"couldn'?t find its way|wasn'?t reached|didn'?t reach", text):
        return 0.5  # names the payment step only as where it never got
    if re.search(r"pay(?:ment)? step|card (?:boxes|fields|frames)|\btotal\b|order button", text):
        return 5.0
    if step := re.search(r"checkout step (\d+)", text):
        return 3.0 + min(int(step.group(1)), 9) / 10
    if re.search(r"\bcheckout\b|deliver|shipping", text):
        return 3.0
    if re.search(r"\bcart\b|to checkout", text):
        return 2.0
    if re.search(r"product page|add to cart|options? to choose|add button|no price|sold out", text):
        return 1.0
    return 0.0


def forced_stuck() -> set[str]:
    """EC_FORCE_STUCK=shopify,generic makes those rungs give up at once: for testing the handover only."""
    return {m.strip() for m in os.environ.get("EC_FORCE_STUCK", "").split(",") if m.strip()}


def stuck_reason(error: Exception) -> str:
    text = scrub(str(error)).strip().splitlines()[0][:160] if str(error).strip() else ""
    return plain(text, error)[:160]  # never an exception's class name (shown to people)


def prices_dict(prices: Prices) -> dict:
    return {
        "subtotal_cents": prices.subtotal_cents,
        "shipping_cents": prices.shipping_cents,
        "tax_cents": prices.tax_cents,
        "total_cents": prices.total_cents,
        "currency": prices.currency,
    }


class Engine:
    def __init__(
        self,
        config,
        browser=None,
        recipes=None,
        debounce_s: float = 1.0,
        store_gap_s: float = 10.0,
        legacy: bool = True,
    ):
        self.config = config
        # The old engine's walk (rung c) as a fallback. Off for the real-purchase page: its browser then has no
        # DevTools port, and a real card never goes through the old walk (review round 2, A4).
        self.legacy = legacy
        # Web Bot Auth (milestone 6): off unless EC_WEB_BOT_AUTH_KEY_FILE and EC_WEB_BOT_AUTH_AGENT are set.
        self.signer = web_bot_auth.signer_from_env()
        self.browser = browser or WarmBrowser(
            config.browser_dir, config.headless, signer=self.signer, devtools=legacy
        )
        self.recipes = recipes or Recipes(config.data_dir / "recipes")
        self.debounce_s = debounce_s
        self.store_gap_s = store_gap_s
        # Optional: makes the httpx client for lookups (the widget passes the guard proxy's client). With Web
        # Bot Auth on, the no-browser lookups are signed too (never toward a payment host).
        self.lookup_client = None
        if self.signer is not None:
            self.lookup_client = self._signed_client
        self.staged: Staged | None = None
        self._staging: asyncio.Task | None = None
        self._staging_fp = ""
        self._pay_lock = asyncio.Lock()
        self._stage_lock = asyncio.Lock()
        self._products: dict[str, tuple[float, Product]] = {}
        self._link_t0: dict[str, float] = {}
        self._last_visit: dict[str, float] = {}
        self._queues: set[asyncio.Queue] = set()
        self.budget = VisitBudget()
        # Test drivers keep lookup answers for an hour in one cache all their processes share (Shopify answered 429
        # to darla and sightglasscoffee after a day of tests, 2026-12-11); people's pages keep 10 minutes.
        self.lookup_cache_s = DRIVER_LOOKUP_CACHE_S if self.budget.pacing else LOOKUP_CACHE_S
        self.lookup_cache_dir = (
            Path(os.environ.get("EC_LOOKUP_CACHE_DIR") or Path.home() / "ec" / "lookup-cache")
            if self.budget.pacing
            else None
        )
        self.lookup_limit = 1  # lookups per store per 10 min (test drivers); the widget service raises it
        self.no_store_spacing = False
        self.on_handoff = None  # the buyer hand-off (demo, EC_HANDOFF=1): async (page) -> "solved" | ...  # the owner's own tests: no wait between visits to the store they chose
        self.history: list[dict] = []
        self._line_items: list[str] = []  # the last checkout's item names, for the run's outcome

    # ---- events -------------------------------------------------------------------------------------------
    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._queues.discard(queue)

    def emit(self, event: dict) -> None:
        for queue in list(self._queues):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)

    def _since_link(self, url: str) -> int | None:
        t0 = self._link_t0.get(url)
        return None if t0 is None else int((time.perf_counter() - t0) * 1000)

    # ---- lookup -------------------------------------------------------------------------------------------
    async def lookup(
        self, url: str, unlimited: bool = False, browser: bool = True, quiet: bool = False
    ) -> Product:
        """Item price with no browser. Cached a few minutes (in memory and on disk, so it survives a restart) so
        repeated pastes cost the store nothing. `unlimited`: the owner's own tests (widget owner mode): no
        per-store lookup budget (it is one request); the back-off after a 403/429 still holds. `browser=False`
        (Builder B's demo chat gate): store APIs and the page only, never the browser; whatever would need it is
        refused instead, and a 429 still backs the store off. `quiet` (the chat gate too): no pacing waits and no
        events to the page's lease holder; a lookup the budget would delay is refused instead."""
        url = url.strip()
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise Refused("that doesn't look like a product link")
        self._link_t0[url] = time.perf_counter()
        cached = self._products.get(url) or self._disk_cached(url)
        if cached and time.time() - cached[0] < self.lookup_cache_s:
            self._products[url] = cached
            return cached[1]
        domain = parts.hostname.lower()
        if self.recipes.blocked(domain):
            raise Refused(self._slow_down(domain))
        recipe = self.recipes.get(domain)
        self._platform_at_rest(lookup_mod.guess_platform(url, recipe))
        # The machine-wide politeness budget (politeness.py): one lookup request per store per 10 min outside
        # the cache, and, for test drivers (EC_VISIT_PACING=1), one new store per 30 s across all processes.
        if not unlimited:
            allowed, left = self.budget.lookup_allowed(domain, self.lookup_limit)
            if (
                not allowed and left <= LOOKUP_WAIT_S and not quiet
            ):  # a short wait, shown, instead of a refusal
                self.emit({"type": "pacing", "seconds": left})
                await asyncio.sleep(left)
            elif not allowed:
                raise Refused(f"{domain} was looked up a few minutes ago; try again in {left // 60 + 1} min")
        await self.budget.pace_new_store(domain)
        self.budget.record_lookup(domain)
        # A 429 never makes a store browser-only (2026-12-13: three stores stayed "needs a browser" for good);
        # only a 403 or a wall does, and an old 429-era mark is ignored once its back-off is over.
        sticky = recipe.get("lookup_method") == "browser" and "429" not in str(recipe.get("blocked_why", ""))
        browser_first = sticky or (recipe.get("platform") == "shopify" and "/products/" not in parts.path)
        no_browser = Refused("this store's page can't be read without a browser")
        try:
            if browser_first:
                if not browser:
                    raise no_browser
                product = await self._browser_lookup(url)
            else:
                try:
                    product = await asyncio.to_thread(self._lookup_sync, url, recipe)
                except lookup_mod.LeadsElsewhere:
                    raise
                except lookup_mod.ReadInBrowser:
                    # The catalog answered without the item, or a Shopify page had no variant ids
                    # (lindsayletters.com): read in the warm browser, from inside the store's own page; still
                    # no price there (Lemon Squeezy's buy links, 2026-12-11): the price comes from the checkout.
                    if not browser:
                        raise no_browser from None
                    product = await self._browser_or_unpriced(url)
                except lookup_mod.NotFound:
                    # No price without a browser (script-drawn stores: Ecwid, Square Online, Gumroad, Lemon
                    # Squeezy, Stripe links): read the page in the browser, and if it still shows no price,
                    # the ladder's walk finds it on the checkout (old engine: these stores were walked).
                    if not browser:
                        raise Refused("the page shows no price without a browser") from None
                    product = await self._browser_or_unpriced(url)
        except lookup_mod.Blocked as error:
            if not browser:
                if error.status == 429:
                    self._back_off(domain, error, url)
                raise Refused(f"{domain} refused the lookup") from None
            product = await self._browser_after_block(url, domain, error)
        except lookup_mod.NotFound as error:
            raise Refused(str(error)) from None
        except Refused:
            raise
        except Exception as error:  # network, bad JSON: say so plainly, and log the real cause
            log.info("lookup %s failed: %s: %s", domain, type(error).__name__, scrub(str(error))[:200])
            raise Refused(f"lookup failed: {lookup_failure(error)}") from None
        if is_hosted(url):
            product.platform = "hosted"  # the page is the checkout: the hosted fast path first
        elif lookup_mod.ECWID_HOST.search(domain):
            # An Instant Site (*.company.site) read in the browser looks "generic" (its HTML carries no Ecwid
            # marker): oliviassoaps.company.site skipped the Ecwid rung on 2026-12-13. The host decides.
            product.platform = "ecwid"
        self.recipes.update(domain, platform=product.platform, lookup=product.lookup)
        self._products[url] = (time.time(), product)
        self._disk_store(url, product)
        self.emit({"type": "product", "product": product.to_page(), "lookup_ms": product.lookup_ms})
        return product

    def _signed_client(self) -> httpx.Client:
        signer = self.signer
        return httpx.Client(
            headers=lookup_mod.HEADERS,
            follow_redirects=True,
            timeout=8,
            event_hooks={"request": [lambda request: web_bot_auth.sign_httpx_request(signer, request)]},
        )

    def _lookup_sync(self, url: str, recipe: dict) -> Product:
        if self.lookup_client is None:
            return lookup_mod.lookup(url, recipe)
        client = self.lookup_client()
        try:
            return lookup_mod.lookup(url, recipe, client)
        finally:
            client.close()

    async def _browser_or_unpriced(self, url: str) -> Product:
        try:
            return await self._browser_lookup(url)
        except lookup_mod.LeadsElsewhere:
            raise
        except lookup_mod.NotFound as error:
            return lookup_mod.unpriced(url, getattr(error, "title", ""))

    async def _browser_lookup(self, url: str) -> Product:
        if not self.browser.running:
            await self.browser.start()
        started = time.perf_counter()
        product = await browser_product(self.browser, url)
        product.lookup_ms = int((time.perf_counter() - started) * 1000)
        return product

    def _slow_down(self, domain: str) -> str:
        """The plain message while a store's back-off lasts: a 429 asked us to slow down; a 403 or a wall
        blocks automated checkouts (Tomer, 2026-12-11)."""
        recipe = self.recipes.get(domain)
        left = max(60, int(recipe.get("blocked_until", 0) - time.time()))
        wait = f"try again in {(left + 59) // 60} min"
        if "429" in str(recipe.get("blocked_why", "")):
            return f"This store asked us to slow down; {wait}"
        return f"{domain} blocks automated checkouts from our server; {wait}"

    async def _browser_after_block(self, url: str, domain: str, error) -> Product:
        """A 403 on the no-browser lookup gets ONE try in the real warm browser, at once (Tomer, 2026-12-11:
        crateandbarrel.com was blocked for 15 min after a plain request's 403); only if the browser is refused
        too does the store back off. A 429 backs off at once, with no browser try. At most one browser try per
        store per back-off window; the store's lookups go browser-first from then on."""
        recipe = self.recipes.get(domain)
        tried = recipe.get("browser_try_at", 0) > time.time() - BACK_OFF_S
        if error.status == 429 or tried or not getattr(error, "plain", False):
            self._back_off(domain, error, url)  # a 429, a browser's own refusal, or the one try already used
        self.recipes.update(domain, lookup_method="browser", browser_try_at=int(time.time()))
        try:
            return await self._browser_lookup(url)
        except lookup_mod.Blocked as again:
            self._back_off(domain, again, url)
        except lookup_mod.LeadsElsewhere as elsewhere:
            raise Refused(str(elsewhere)) from None
        except lookup_mod.NotFound as missing:
            return lookup_mod.unpriced(url, getattr(missing, "title", ""))
        except Exception as failed:
            log.info(
                "browser lookup %s failed: %s: %s", domain, type(failed).__name__, scrub(str(failed))[:200]
            )
            raise Refused(f"lookup failed: {lookup_failure(failed)}") from None
        raise AssertionError("unreachable")

    def _platform_at_rest(self, platform: str) -> None:
        """A platform at rest machine-wide (two of its stores answered 429 within 10 minutes: IP-level
        limiting) is asked nothing, for any of its stores."""
        if left := politeness.platform_rest_left(self.budget, platform):
            raise Refused(
                f"{platform.capitalize()} is limiting requests from our server; try again in {(left + 59) // 60} min"
            )

    def _note_rate_limit(self, domain: str, error, url: str = "") -> None:
        if getattr(error, "status", None) != 429:
            return
        recipe = self.recipes.get(domain)
        platform = recipe.get("platform") or (lookup_mod.guess_platform(url, recipe) if url else "")
        if politeness.record_rate_limit(self.budget, platform, domain):
            log.warning(
                "%s: two stores answered 429 within %d min; all %s stores rest %d min (IP-level limiting)",
                platform, politeness.PLATFORM_WINDOW_S // 60, platform, politeness.PLATFORM_REST_S // 60,
            )  # fmt: skip

    def _back_off(self, domain: str, error, url: str = "") -> None:
        self._note_rate_limit(domain, error, url)
        self.recipes.back_off(domain, BACK_OFF_S, str(error))
        if getattr(error, "status", None) != 429:  # a 429 means "slower", not "needs a browser"
            self.recipes.update(domain, lookup_method="browser")
        raise Refused(self._slow_down(domain))

    def _cache_file(self, url: str):
        import hashlib

        folder = self.lookup_cache_dir or self.config.data_dir / "lookup-cache"
        return folder / (hashlib.sha256(url.encode()).hexdigest()[:32] + ".json")

    def _disk_cached(self, url: str) -> tuple[float, Product] | None:
        """A lookup result kept on disk (product data only: name, prices, options, picture; nothing about any
        buyer), so a restart doesn't cost the store another request."""
        with contextlib.suppress(Exception):
            data = json.loads(self._cache_file(url).read_text())
            if data.get("url") == url and time.time() - data["at"] < self.lookup_cache_s:
                fields = {k: v for k, v in data["product"].items() if k in Product.__dataclass_fields__}
                fields["variants"] = [Variant(**v) for v in fields.get("variants") or []]
                return data["at"], Product(**fields)
        return None

    def _disk_store(self, url: str, product: Product) -> None:
        with contextlib.suppress(Exception):
            path = self._cache_file(url)
            path.parent.mkdir(parents=True, exist_ok=True)
            fields = {k: v for k, v in product.to_page().items() if k in Product.__dataclass_fields__}
            path.write_text(json.dumps({"url": url, "at": time.time(), "product": fields}))

    def product(self, url: str) -> Product | None:
        cached = self._products.get(url.strip())
        return cached[1] if cached else None

    # ---- pre-stage ----------------------------------------------------------------------------------------
    def request_prestage(self, order: Order, wait_s: float | None = None) -> None:
        """Debounced: a newer request within `debounce_s` replaces this one. Same order as staged: nothing.
        `wait_s=0` starts at once (the lookup already had a complete address: nothing left to type)."""
        fp = order.fingerprint()
        if self._reusable(fp):
            return
        if self._pay_lock.locked():
            # A new checkout would drop the page being paid on (and clear its cookies): never during a purchase.
            raise Busy("a purchase is running; try again when it ends")
        if self._staging is not None and not self._staging.done():
            if self._staging_fp == fp:
                return
            self._staging.cancel()
        self._staging_fp = fp
        wait = self.debounce_s if wait_s is None else wait_s
        self._staging = asyncio.create_task(self._prestage(order, wait))

    async def _prestage(self, order: Order, wait_s: float = 0.0) -> Staged | None:
        if wait_s:
            await asyncio.sleep(wait_s)
        async with self._stage_lock:
            return await self._prestage_locked(order)

    async def _prestage_locked(self, order: Order) -> Staged | None:
        hook = HANDOFF_HOOK.set(self.on_handoff)  # the buyer hand-off at the walls check (None: off)
        try:
            return await self._prestage_inner(order)
        finally:
            HANDOFF_HOOK.reset(hook)

    async def _prestage_inner(self, order: Order) -> Staged | None:
        fp = order.fingerprint()
        if self._reusable(fp):
            return self.staged
        await self._drop()
        product = order.product
        domain = (urlsplit(product.url).hostname or "").lower()
        run = Run("prestage", self.emit)
        self.emit({"type": "phase", "phase": "staging", "run": run.id})
        page = None
        try:
            if self.recipes.blocked(domain):
                raise StopBeforePayment(self._slow_down(domain))
            if left := politeness.platform_rest_left(self.budget, product.platform):
                raise StopBeforePayment(
                    f"{product.platform.capitalize()} is limiting requests from our server; "
                    f"try again in {(left + 59) // 60} min"
                )
            platform = (
                "ecwid" if lookup_mod.ECWID_HOST.search(domain) else product.platform
            )  # cached lookups too
            methods = methods_for(platform, self.recipes.get(domain))
            if not self.legacy:
                methods = [m for m in methods if m != "legacy"]
            gap = self._last_visit.get(domain, 0) + self.store_gap_s - time.monotonic()
            if gap > 0 and not self.no_store_spacing:
                run.note(f"waiting {gap:.1f} s so the store isn't asked too often")
                await asyncio.sleep(gap)
            pacing = lambda seconds: self.emit({"type": "pacing", "run": run.id, "seconds": seconds})  # noqa: E731
            if waited := await self.budget.pace_checkout(domain, on_wait=pacing):
                run.note(f"waited {waited:.0f} s: stores are spaced out on this machine")
            if not self.browser.running:
                async with run.stage("start browser"):
                    await self.browser.start()
            self._last_visit[domain] = time.monotonic()
            # A handler may know the full price before its checkout page loads (Woo's Store API): shown at once.
            run.on_prices = lambda prices: self.emit(
                {"type": "prices", "run": run.id, "prices": prices_dict(prices), "item_cents": order.item_cents,
                 "link_ms": self._since_link(product.url), "at_ms": run.ms(), "early": True,
                 "fingerprint": order.fingerprint()}
            )  # fmt: skip
            skip: set[str] = set()
            furthest, furthest_method = "", ""
            walk = order.first_choice()  # the link chose no option: the first in-stock one, for every rung
            if walk is not order and walk.options:
                run.note(
                    "chose the first in-stock option: "
                    + ", ".join(f"{k}: {v}" for k, v in walk.options.items())
                )
            for index, method in enumerate(methods):
                if method in skip:
                    continue
                started = run.ms()
                try:
                    staged = await self._try_method(method, walk, run, domain)
                except lookup_mod.Blocked as error:
                    # A plain request's 403 inside a rung (no browser): the next rung, in the real browser,
                    # once. A browser's 403 or wall, or any 429: the store is left alone, never another method.
                    if not (
                        getattr(error, "plain", False) and error.status == 403 and index + 1 < len(methods)
                    ):
                        raise
                    with contextlib.suppress(Exception):
                        await self.browser.forget_session()
                    run.note(f"{method}: a plain request got 403; trying {methods[index + 1]} in the browser")
                    continue
                except asyncio.CancelledError:
                    raise
                except CannotBuy as error:
                    with contextlib.suppress(Exception):
                        await self.browser.forget_session()
                    self.recipes.update(domain, last_failure=f"{method}: {str(error)[:160]}")
                    raise StopBeforePayment(str(error)) from None  # a dead end: no other method gets past it
                except Exception as error:
                    why = stuck_reason(error)
                    with contextlib.suppress(Exception):
                        await self.browser.forget_session()  # its pages and cart go; no card was ever typed
                    if progress(why) > progress(furthest):
                        furthest, furthest_method = why, method
                    if index + 1 == len(methods):
                        self.recipes.update(domain, last_failure=f"{method}: {why}"[:200])
                        if (
                            0 < progress(why) < progress(furthest)
                        ):  # an unexplained last reason stays as it is
                            # A later rung starting over stopped earlier (legacy's "options to choose" after the
                            # Squarespace rung reached checkout step 3, 2026-12-13): the furthest stop is the real one.
                            run.note(f"{method} stopped earlier ({why}); reporting {furthest_method}'s stop")
                            raise StopBeforePayment(furthest) from None
                        raise StopBeforePayment(why) from None
                    if isinstance(error, StuckAtCheckout) and "legacy" in methods[index + 1 :]:
                        # Stuck on a checkout step after the cart: the generic walk can't reach a processor's
                        # frames (relicblade.com: 91 s there for nothing); the old engine's walk goes next.
                        skip.update(m for m in methods[index + 1 :] if m != "legacy")
                    after = next((m for m in methods[index + 1 :] if m not in skip), "legacy")
                    run.note(f"{method} got stuck ({why}); handing over to {after}")
                    log.info("ladder %s: %s stuck (%s), handing over to %s", domain, method, why, after)
                    self.recipes.count_fallback(domain, method, why)
                    continue
                page = staged.page
                staged.fingerprint = fp
                self.staged = staged
                self.emit(
                    {"type": "ready", "run": run.id, "link_ms": self._since_link(product.url), "at_ms": run.ms(),
                     "method": method}
                )  # fmt: skip
                facts = {}
                with contextlib.suppress(Exception):  # what the walk learned (stores/generic.py)
                    facts = (
                        {"generic": staged.handler.recipe_facts()}
                        if hasattr(staged.handler, "recipe_facts")
                        else {}
                    )
                self.recipes.update(
                    domain, method=method, method_ms=run.ms() - started, tier=staged.tier, **facts
                )
                self._remember(run, f"staged by {method}")
                return staged
        except asyncio.CancelledError:
            self._remember(run, "replaced")
            if self.staged is None and page is not None:
                with contextlib.suppress(Exception):
                    await page.close()
            raise
        except lookup_mod.Blocked as error:
            self._note_rate_limit(domain, error)
            self.recipes.back_off(domain, BACK_OFF_S, str(error))
            await self._fail_stage(run, self._slow_down(domain))
        except (StopBeforePayment, CardBoxesNotFound) as error:
            await self._fail_stage(run, scrub(error))
        except Exception as error:
            log.warning("pre-stage failed: %s", scrub(f"{type(error).__name__}: {error}")[:300])
            await self._fail_stage(run, f"the checkout couldn't be opened: {plain('', error)}")
        return None

    async def _try_method(self, method: str, order: Order, run: Run, domain: str) -> Staged:
        """One rung: open the checkout, read the full price, find the card boxes (never typed). Raises when
        stuck; the ladder then hands over. Only ever before a card is typed."""
        if method in forced_stuck():
            raise StopBeforePayment(f"forced stuck for a test (EC_FORCE_STUCK={method})")
        handler = METHODS[method]()
        # Which code runs this rung (2026-12-13: a re-check had to prove the gate ran the new rungs): its module
        # file and the shared options step's version marker, in the run log.
        log.info(
            "rung %s: %s (%s)", method, sys.modules[type(handler).__module__].__file__, options_mod.VERSION
        )
        if method == "ucp":
            handler.signer = self.signer  # the signed tier when Web Bot Auth is configured
        run.set_tier(method)
        no_handoff = (
            HANDOFF_HOOK.set(None) if method == "legacy" else None
        )  # not on the old walk (this version)
        try:
            staged = await handler.open_checkout(self.browser, order, run, self.recipes.get(domain))
        finally:
            if no_handoff is not None:
                HANDOFF_HOOK.reset(no_handoff)
        # Every rung, the old engine's walk included: the checkout must hold the link's own item, option and
        # quantity before its price is shown (the old engine once carted a home-page product).
        staged.line_items, problem = await identity.read_line_items(staged.page, order)
        if problem:
            with contextlib.suppress(Exception):
                await staged.page.close()
            raise CannotBuy(problem)
        self.emit(
            {"type": "prices", "run": run.id, "prices": prices_dict(staged.prices), "item_cents": order.item_cents,
             "link_ms": self._since_link(order.product.url), "at_ms": run.ms(), "method": method,
             "line_items": staged.line_items, "fingerprint": order.fingerprint()}
        )  # fmt: skip
        await follow.show_total(staged.page)  # live view only: the shipping and total area once it settled
        async with run.stage("card fields ready"):
            staged.boxes = await handler.card_boxes(staged.page, domain)
        if not await handler.before_card(staged.page):
            run.note("an opt-in that would create an account stayed on; Pay will stop before Place order")
        return staged

    async def _fail_stage(self, run: Run, why: str) -> None:
        why = plain(why)
        log.info("pre-stage stopped: %s", why[:200])
        self.emit({"type": "error", "run": run.id, "where": "prestage", "message": why})
        self._remember(run, "failed: " + why)
        await self._drop()

    def _remember(self, run: Run, result: str) -> None:
        self.history.append({**run.summary(), "result": result, "at": int(time.time())})
        del self.history[:-50]

    async def _drop(self) -> None:
        """The staged checkout goes, and with it every cookie and storage of the store (HTTP cache stays)."""
        staged, self.staged = self.staged, None
        if staged is not None:
            with contextlib.suppress(Exception):
                await staged.page.close()
        await self.browser.forget_session()

    async def _staged_for(self, order: Order) -> Staged | None:
        fp = order.fingerprint()
        if self._reusable(fp):
            return self.staged
        if self._staging is not None and not self._staging.done() and self._staging_fp == fp:
            try:
                return await self._staging
            except asyncio.CancelledError:
                if _cancelling():
                    raise  # the pay itself is being stopped (a time limit): never start a fresh checkout
                # the staging alone was cancelled (replaced by a newer one): stage this order again below
        if self._staging is not None and not self._staging.done():
            self._staging.cancel()
        self._staging_fp = fp
        self._staging = asyncio.create_task(self._prestage(order))
        return await self._staging

    # ---- pay ----------------------------------------------------------------------------------------------
    async def pay(
        self,
        order: Order,
        source,
        dry_run: bool = True,
        shown_total_cents: int | None = None,
        confirmed_total_cents: int | None = None,
        pay_up_to_cents: int | None = None,
    ) -> Outcome:
        """Type the card, check the total, Place order once (or, in a dry run, stop right before it).
        `pay_up_to_cents`: the real-purchase page's early press only (safety.price_decision); never set by an
        automatic path."""
        if self._pay_lock.locked():
            source.wipe()
            raise Busy("a purchase is already running")
        async with self._pay_lock:
            try:
                if not source.valid():
                    raise Refused("the card details look incomplete")
                if dry_run and not source.is_test_card():
                    raise Refused("a dry run takes only a processor test card (the 4242 one)")
                if not dry_run and not self.config.allow_real:
                    raise Refused("real orders are off on this machine (EC_ALLOW_REAL is not 1)")
                self._line_items = []
                outcome = await self._pay(
                    order, source, dry_run, shown_total_cents, confirmed_total_cents, pay_up_to_cents
                )
                outcome.line_items = list(self._line_items)
            except Refused as error:
                outcome = Outcome("stopped", str(error))
            except asyncio.CancelledError:
                self.emit(
                    {
                        "type": "outcome",
                        "status": "stopped",
                        "message": "the run was stopped",
                        "total_cents": None,
                    }
                )
                raise
            finally:
                source.wipe()
            outcome.message = plain(outcome.message)  # never an exception's class name
            self.emit({"type": "outcome", **outcome.__dict__})
            return outcome

    async def _pay(self, order, source, dry_run, shown, confirmed, pay_up_to=None) -> Outcome:
        run = Run("pay", self.emit)
        self.emit({"type": "phase", "phase": "paying", "run": run.id, "dry_run": dry_run})
        async with run.stage("checkout ready"):
            staged = await self._staged_for(order)
        if staged is None:
            self._remember(run, "stopped: no checkout")
            return Outcome("stopped", "the checkout couldn't be opened, so nothing was typed or paid")
        handler, page = staged.handler, staged.page
        known = staged.prices.total_cents
        if known is not None and known > HARD_CAP_CENTS:
            # Never type a card for a total that is already over the cap.
            return self._end(
                run, Outcome("stopped", f"Stopped: total {dollars(known)} is over the $250 cap", known)
            )
        # Read again right before typing: the checkout still holds the link's item, option and quantity.
        async with run.stage("check line items"):
            staged.line_items, problem = await identity.read_line_items(page, order)
        self._line_items = list(staged.line_items)
        if problem:
            return self._end(run, Outcome("stopped", problem, known))
        # The buyer hand-off, before typing only (never during or after): a CAPTCHA in sight goes to the buyer
        # once; anything but "solved" stops as before. Not on the old engine's walk in this version.
        if self.on_handoff is not None and staged.tier != "legacy":
            from everything_checkout.engine import handoff as handoff_mod

            with contextlib.suppress(Exception):
                if await handoff_mod.detect(page) == "captcha":
                    async with run.stage("buyer hand-off"):
                        result = await self.on_handoff(page)
                    if result != "solved":
                        return self._end(
                            run,
                            Outcome("stopped", f"a CAPTCHA before payment wasn't solved ({result})", known),
                        )
        card = None
        typed = False  # a card went into the boxes: it is cleared again on every way out unless Place order was pressed
        pressed = False
        outcome: Outcome | None = None

        def done(result: Outcome) -> Outcome:  # recorded in finally, after the card is out of the boxes
            nonlocal outcome
            outcome = result
            return result

        try:
            host = (urlsplit(order.product.url).hostname or "").lower()
            # Found again right before typing: the store may have rebuilt its card frames since pre-stage.
            async with run.stage("card fields ready"):
                staged.boxes = await handler.card_boxes(page, host)
            card = await source.get_card(order.item_cents, order.product.currency)
            typed = True
            async with run.stage("type card"):
                missed = await type_card(staged.boxes, card, order.buyer.name)
                if missed:
                    run.note(
                        "card boxes missed (" + "; ".join(f"{k}: {v}" for k, v in missed.items()) + "), again"
                    )
                    await clear_card(staged.boxes)
                    staged.boxes = await handler.card_boxes(page, host)
                    missed = await type_card(staged.boxes, card, order.buyer.name)
            if not missed and await handler.needs_dismiss(page):
                # Shown only once the card was in (Shop's "Remember me"). Its only off switch is a button, and
                # no button is pressed while a card is in the boxes: empty them, dismiss, type again.
                async with run.stage("card out, dismiss opt-in, card in again"):
                    await clear_card(staged.boxes)
                    still = await handler.needs_dismiss(page)
                    run.note(
                        "opt-in showed after the card; "
                        + ("still shown" if still else "gone")
                        + " with it out"
                    )
                    if await handler.before_card(page):
                        staged.boxes = await handler.card_boxes(page, host)
                        missed = await type_card(staged.boxes, card, order.buyer.name)
                    else:
                        run.note("the opt-in stayed on after its safe dismiss")
            if missed:
                detail = "; ".join(f"{k}: {v}" for k, v in missed.items())
                outcome = Outcome("stopped", scrub(f"the card boxes didn't take ({detail})", card.secrets()))
                return done(outcome)
            async with run.stage("store recalculates, read total"):
                prices = await handler.wait_prices(page, cap_ms=8000)
            await follow.show_total(page)  # live view only
            total = prices.total_cents
            if not dry_run and getattr(prices, "source", "page") != "page":
                # Hard rule: a real order is verified only by the total on the checkout page it is placed on
                # (fees, coupons or rounding there can differ from a cart API's total). Unreadable: stop.
                run.note("the checkout page's own total couldn't be read (only the store's cart API total)")
                total = None
            self.emit(
                {
                    "type": "prices",
                    "run": run.id,
                    "prices": prices_dict(prices),
                    "item_cents": order.item_cents,
                    "fingerprint": order.fingerprint(),
                }
            )
            decision = (
                STOP
                if total is None
                else price_decision(
                    order.item_cents,
                    total,
                    shown,
                    confirmed,
                    price_known=getattr(order.product, "price_known", True),
                    pay_up_to_cents=pay_up_to,
                )
            )
            if decision == STOP:
                if total is None or total <= 0:
                    why = "no total could be read"
                elif pay_up_to is not None and total <= HARD_CAP_CENTS:
                    why = f"total {dollars(total)} is over the {dollars(pay_up_to)} you allowed"
                else:
                    why = f"total {dollars(total)} is over the $250 cap"
                return done(Outcome("stopped", f"Stopped before Place order: {why}", total))
            if decision == ASK:
                return done(Outcome("asked", f"Total is {dollars(total)}. Pay?", total))
            if problem := await handler.preflight(page):
                return done(Outcome("stopped", f"Stopped before Place order: {problem}", total))
            await follow.show_pay_button(page)  # live view only
            async with run.stage("Place order button ready"):
                ready = await handler.pay_button_ready(page)
            if not ready:
                return done(Outcome("stopped", "the Place order button wasn't ready; nothing pressed", total))
            if dry_run:
                message = f"Dry run: everything ready at {dollars(total)}, stopped right before Place order"
                return done(Outcome("dry_run_ok", message, total))
            review = getattr(handler, "review_step", None)
            if review is not None and review():
                # The total on a review page after "Review order" is never read again (runner rule above: a real
                # order is verified by the total on the page it is placed on). Refused, nothing pressed.
                return done(
                    Outcome(
                        "stopped",
                        "Stopped before Place order: this checkout has a review page whose total isn't checked",
                        total,
                    )
                )
            # The one press. Never retried, whatever happens next.
            pressed = True
            async with run.stage("Place order (once)"):
                await handler.press_order(page)
            async with run.stage("confirmation"):
                status, detail = await handler.outcome(page)
            if status == "placed":
                return done(Outcome("placed", "Order placed", total, order_number=detail, pressed=True))
            return done(
                Outcome("unclear", f"Unclear: {detail}. Check the store's email.", total, pressed=True)
            )
        except asyncio.CancelledError:
            # Stopped from outside (the page's time limit, a shutdown): recorded, never retried; the card is
            # cleared below unless Place order was already pressed.
            done(
                Outcome("unclear", "Place order was pressed, then the run was stopped", pressed=True)
                if pressed
                else Outcome("stopped", "the run was stopped before Place order; nothing was pressed")
            )
            raise
        except Exception as error:
            secrets = card.secrets() if card is not None else []
            log.warning("pay failed: %s", scrub(f"{type(error).__name__}: {error}", secrets)[:300])
            text = plain(scrub(str(error), secrets), error)[:300]
            if pressed:
                return done(Outcome("unclear", "Place order was pressed, then: " + text, pressed=True))
            return done(Outcome("failed", "Nothing was pressed: " + text))
        finally:
            # The one place the card leaves the boxes: every way out after typing, except after the press.
            if typed and not pressed and staged.boxes:
                with contextlib.suppress(Exception):
                    await asyncio.shield(clear_card(staged.boxes))
            if card is not None:
                card.wipe()
            if outcome is not None:
                self._end(run, outcome)  # remembered, and the checkout dropped, once the card is out

    def _reusable(self, fp: str) -> bool:
        """The staged checkout serves the same order again (same link, options, quantity and buyer) while it is
        younger than REUSE_S: no second store visit for a reopened product (finding 19)."""
        staged = self.staged
        if staged is None or staged.fingerprint != fp:
            return False
        return time.monotonic() - getattr(staged, "staged_at", 0.0) < REUSE_S

    def _end(self, run: Run, outcome: Outcome) -> Outcome:
        self._remember(run, outcome.status)
        # A dry run leaves the checkout as it found it (the card is cleared, nothing pressed): it stays staged for
        # the same order to run again (finding 19). Anything else ends it. A real order never ends "dry_run_ok".
        if outcome.status not in ("asked", "dry_run_ok"):
            # Kept (not fire-and-forget) and run under the staging lock, so it can never close or clear the NEXT
            # checkout's page or cookies (review 2026-12-13, finding 10).
            self._drop_task = asyncio.get_running_loop().create_task(self._drop_after(self.staged))
        return outcome

    async def _drop_after(self, ended: "Staged | None") -> None:
        async with self._stage_lock:
            if ended is not None and self.staged is ended:
                await self._drop()
            elif ended is not None:  # a newer checkout is staged: close only the ended page, keep its cookies
                with contextlib.suppress(Exception):
                    await ended.page.close()

    # ---- cancel / close -----------------------------------------------------------------------------------
    async def cancel(self) -> None:
        if self._pay_lock.locked():
            return  # never during a purchase: its page and its card stay put (review round 2, A1)
        if self._staging is not None and not self._staging.done():
            self._staging.cancel()
            try:
                await self._staging
            except asyncio.CancelledError:
                if _cancelling():
                    raise
            except Exception:
                pass
        self._staging, self._staging_fp = None, ""
        async with self._stage_lock:
            await self._drop()
        self.emit({"type": "phase", "phase": "idle"})

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self.cancel()
        await self.browser.close()


def complete_order(engine: Engine, data: dict) -> Order | None:
    """The order when the page already sent everything a checkout needs (email, full address, any required
    options); else None. A checkout is never opened before the address and email are complete (the brief)."""
    if not data.get("buyer"):
        return None
    try:
        return order_from(engine, data)
    except Refused:
        return None


def order_from(engine: Engine, data: dict) -> Order:
    """An Order from the page's JSON (no card fields here). Raises Refused."""
    product = engine.product(str(data.get("url", "")))
    if product is None:
        raise Refused("look the product up first")
    chosen = {str(k): str(v) for k, v in (data.get("options") or {}).items() if v}
    variant = None
    if missing := [name for name in product.options if name not in chosen]:
        raise Refused(f"choose {', '.join(missing)} first")
    if product.variants and not any(v.available for v in product.variants):
        raise Refused(
            "this item is sold out at the store"
        )  # not "that option isn't available" (saintbernard)
    if product.variants:
        if product.options:
            variant = product.variant_for(chosen)
        else:
            variant = next((v for v in product.variants if v.available), None)
        if variant is None:
            raise Refused("that option isn't available")
    quantity = int(data.get("quantity") or 1)
    if not 1 <= quantity <= 10:
        raise Refused("quantity must be 1 to 10")
    raw = data.get("buyer") or {}
    buyer = Buyer(**{key: str(raw.get(key) or "").strip()[:120] for key in Buyer.__dataclass_fields__})
    if not buyer.country:
        buyer = Buyer(**{**buyer.__dict__, "country": "US"})
    if not buyer.complete():
        raise Refused("email and full address are needed")
    return Order(product=product, variant=variant, quantity=quantity, buyer=buyer, options=chosen)
