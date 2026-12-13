"""The widget service (PRD-widget): widget.js for hosts, the hosted widget page, the card box, and the engine
API behind them. 127.0.0.1 only, dry runs only, test cards only. No vault on the path (Tomer, 2026-12-11): the
card box posts the test card with the order straight to /api/pay, where it lives in a bytearray and is wiped.

Dry runs only by construction: the engine is built with real orders off (allow_real False), every pay call
passes dry_run=True, and /api/pay refuses any card that is not a processor test card before anything else.
Public mode (EC_WIDGET_PUBLIC=1, everything.dativon.com): the demo host page at /, Shopify only (others are
"coming soon"), one run at a time across all visitors (a lease), per-IP limits, early-access form.

Who may do what:
- GET /w (widget page) only inside an iframe (Sec-Fetch-Dest) on a page whose origin the host key allows
  (Referer), and the response sends frame-ancestors with exactly those origins. Each load gets a session.
- GET /buy (link-out for chats) only with a valid, unexpired HMAC signature by the host's secret.
- Every POST: the session token in X-EC-CSRF (not a cookie: cookies in third-party frames are unreliable) and
  Origin equal to our own origin. Sessions remember their host key, so kill switches apply on each request.
- Events stream to a session only for the work that session started, filtered by events.host_event.
"""

import asyncio
import base64
import contextlib
import hmac
import inspect
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from html import escape as html_escape
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from everything_checkout.config import LOCAL_HOSTS, Config
from everything_checkout.engine import screencast
from everything_checkout.engine.browser import WarmBrowser
from everything_checkout.engine.models import Outcome
from everything_checkout.engine.runner import Busy, Engine, Refused, order_from, prices_dict
from everything_checkout.guard.early_access import EarlyAccess, Invalid
from everything_checkout.guard.http import guarded_client
from everything_checkout.guard.limits import Window
from everything_checkout.guard.netguard import Unsafe, check_url
from everything_checkout.guard.proxy import GuardProxy
from everything_checkout.payment import TypedCardSource
from everything_checkout.safety import install_log_scrubber, scrub
from everything_checkout.stores import ucp
from everything_checkout.widget import demo_chat, demo_pool, link_page, mcp_widget
from everything_checkout.widget import fraud as fraud_mod
from everything_checkout.widget.events import host_event
from everything_checkout.widget.handoff_desk import HandoffDesk, handoff_enabled
from everything_checkout.widget.hostkeys import HostKeys, KeyRefused, check_link, normalize_origin
from everything_checkout.widget.runlog import RunLog

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
WEB_STATIC = Path(__file__).parent.parent / "web" / "static"
HEADER = "x-ec-csrf"
MAX_BODY = 16_384
SESSION_TTL_S = 3600
DEMO_HOST_KEY = "hk_demo_local"
PUBLIC_HOST_KEY = "hk_public_demo"
PUBLIC_PLATFORMS = {"shopify"}  # others show "coming soon" until they pass the reliability gate
COMING_SOON = "Exact checkout for this kind of store is coming soon. Shopify stores work today."
TEST_CARDS_ONLY = "This demo takes only test cards (the 4242 one). Nothing is ever charged."
DEMO_SAMPLE_URL = "https://baronfig.com/products/confidant-hardcover-notebook"
ANOTHER_RUN = "Another run is in progress. Please try again in a few seconds."
WATCH_STALE_S = 5  # a run that ended this long before the live view was opened is an earlier run
WATCH_WAIT_S = 90  # how long /api/watch waits for the visitor's dry run to start
LIMIT_WORDS = {"lookup": "product lookups", "prestage": "shipping and tax checks", "pay": "dry runs",
               "early": "early-access requests", "watch": "live views"}  # fmt: skip
LIMIT_SPAN = {"lookup": "10 minutes", "prestage": "10 minutes", "pay": "10 minutes", "early": "an hour",
              "watch": "10 minutes"}  # fmt: skip
OWNER_FRAUD = {"card_per_day": 300, "device_per_day": 300, "host_per_day": 500, "device_cards_to_block": 10,
               "prestage_per_device_10min": 60, "prestage_per_host_10min": 400,
               "prestage_per_store_10min": 200}  # fmt: skip
LIVE_SCREENCAST = {"format": "jpeg", "quality": 75, "maxWidth": 1280, "maxHeight": 900, "everyNthFrame": 1}
# The landing page's live views are small panels (about 600 px on desktop, 360 px on a phone): lighter frames.
SITE_SCREENCAST = {"fps": 4, "quality": 60, "maxWidth": 720, "maxHeight": 900}
STATIC_CACHE = "public, max-age=31536000, immutable"  # a static file asked for with ?v=<its content hash>
STAGE_WAIT_S = (
    30  # how long a Pay waits for the staging of its own order to finish (all waits < 100 s, Cloudflare)
)
SHUTDOWN_S = 2  # seconds open streams get on SIGTERM before they are cancelled
ENGINE_CLOSE_S = 8  # then the engine and its browser get this long to close
LEASE_S = 180  # one run at a time across the demo; a visitor's lease lapses after this long idle
PAY_TIMEOUT_S = 45  # a dry run that hasn't ended by then is stopped and reported as unclear (finding 11)
MAX_SESSIONS = 5000  # live sessions kept in memory (tokens are signed, so a dropped one is rebuilt)
# The public landing page (EC_WIDGET_PAGE=site, everything.dativon.com; Tomer's mockups 2026-12-13): the demo
# widget in a drawer, public limits only, a short queue for the one run slot, a cap on new Shopify stores per hour.
SITE_LEASE_S = 30  # an idle visitor's slot passes on sooner on the public page
QUEUE_MAX = 10  # visitors that may wait for the run slot at once (they wait: "Starting in a few seconds...")
QUEUE_WAIT_S = (
    60  # how long one of them waits before "try again" (with STAGE_WAIT_S, under Cloudflare's 100 s)
)
# No counting caps on store tries on the landing page (Tomer, 2026-12-13): lookups and checkouts are limited only
# by what stores tell us (the engine's 429/403 back-off and the Shopify platform rest) and by the one run slot.
# What stays is a hidden abuse ceiling per IP on dry runs, and on live views.
SITE_CEILING = {"pay": ((10, 60), (100, 3600)), "watch": ((30, 60), (300, 3600))}
STORE_BUSY = "This store is busy right now. Pick another option."  # a store at its checkout limit, said plainly (never a limit or a wait)
SITE_BUSY = "Checkouts are busy right now. Please try again in a minute."
QUEUE_POLL_S = 0.5
QUEUE_FULL = "The demo is busy with other visitors right now. Please try again in a minute."
# The landing page: everyone types the same 4242 test card on the same host key, so the default whole-card and
# whole-host limits (3 runs and 3 failures per card per day, 50 runs per host) would stop the demo for everyone.
# Card limits apply per visitor there (the card fingerprint is keyed with the IP), the daily run counts sit at the
# abuse-ceiling level (no user-facing limits, Tomer 2026-12-13), and the host totals are raised (dry runs only,
# nothing is ever charged). The rules themselves stay: the card-testing block (3 different cards from one
# device in an hour) and the pause after repeated failures.
SITE_FRAUD = {"host_per_day": 5000, "host_cents_per_day": 10**10, "card_per_day": 100, "device_per_day": 100}
OWNER_COOKIE = "ec_owner"  # the landing page's owner pass (Tomer's own tests on everything.dativon.com)
OWNER_COOKIE_S = 30 * 24 * 3600
WELL_KNOWN_TYPES = {"ucp": "application/json",
                    "http-message-signatures-directory": "application/http-message-signatures-directory+json"}  # fmt: skip


@dataclass(frozen=True)
class WidgetConfig:
    host: str
    port: int
    data_dir: Path
    public_url: str
    headless: bool
    public: bool = False  # the public widget demo (everything.dativon.com): host page at /, strict limits
    trust_forwarded: bool = False  # visitor IP from CF-Connecting-IP (cloudflared sets it)
    owner: bool = False  # EC_DEMO_OWNER=1: Tomer's own tests over the loopback tunnel get generous limits
    page: str = "site"  # what / serves in public mode: "site" (the landing page) or "demo" (the owner's demo)
    sample_url: str = ""  # the demo widget's example product link
    well_known_dir: Path | None = (
        None  # site: serves /.well-known/ucp and the Web Bot Auth key directory from here
    )

    @classmethod
    def from_env(cls, env: dict | None = None) -> "WidgetConfig":
        env = dict(os.environ if env is None else env)
        port = int(env.get("EC_WIDGET_PORT", "8893"))
        return cls(
            host=env.get("EC_WIDGET_HOST", "127.0.0.1"),
            port=port,
            data_dir=Path(env.get("EC_WIDGET_DATA_DIR") or Path.home() / "ec" / "widget-data").expanduser(),
            public_url=env.get("EC_WIDGET_PUBLIC_URL", f"http://127.0.0.1:{port}").rstrip("/"),
            headless=env.get("EC_HEADLESS", "1") != "0",
            public=env.get("EC_WIDGET_PUBLIC", "0") == "1",
            trust_forwarded=env.get("EC_WIDGET_TRUST_FORWARDED", env.get("EC_WIDGET_PUBLIC", "0")) == "1",
            page=env.get("EC_WIDGET_PAGE", "site"),
            owner=env.get("EC_DEMO_OWNER", "0") == "1",
            sample_url=env.get("EC_DEMO_SAMPLE_URL", DEMO_SAMPLE_URL),
            well_known_dir=Path(env["EC_WELL_KNOWN_DIR"]).expanduser()
            if env.get("EC_WELL_KNOWN_DIR")
            else None,
        )

    @property
    def demo_like(self) -> bool:
        """The demo widget runs here: the local demo page or the public landing page's demo drawer."""
        return self.public and self.page in ("demo", "site")

    @property
    def site(self) -> bool:
        return self.public and self.page == "site"

    @property
    def origin(self) -> str:
        return normalize_origin(self.public_url)

    @property
    def local_origins(self) -> set[str]:
        return {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"}

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.data_dir / "browser", self.data_dir / "recipes"):
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o700)


@dataclass
class Session:
    token: str
    host_key: str
    host_origin: str  # "" for /buy link-out pages (no parent to tell)
    ip: str
    created: float
    asked_cents: int | None = None  # the last "Total is $X. Pay?" this session's buyer was shown
    demo_like: bool = False  # a /checkout link page session (Builder B's link_page): the demo's rules apply

    @property
    def device(self) -> str:
        return f"{self.ip}|{self.token[-12:]}"  # the signed tail differs per session


def outcome_kind(status: str) -> str:
    return {"dry_run_ok": fraud_mod.SUCCESS, "placed": fraud_mod.SUCCESS, "failed": fraud_mod.FAILED,
            "unclear": fraud_mod.UNCLEAR}.get(status, "")  # fmt: skip


def create_widget_app(config: WidgetConfig | None = None, engine: Engine | None = None) -> FastAPI:
    config = config or WidgetConfig.from_env()
    if config.site and ucp.enabled():
        # UCP builds its own HTTP client outside the SSRF guard: never on the public page.
        raise RuntimeError("EC_UCP must be off on the public landing page")
    config.ensure_dirs()
    keys = HostKeys(config.data_dir / "hosts.json")
    try:
        keys.get(DEMO_HOST_KEY)
    except KeyRefused:
        keys.add("Local demo host", ["http://127.0.0.1:8894", "http://localhost:8894"], key=DEMO_HOST_KEY)
    if config.public:  # the public page embeds the widget from our own origin (and locally from 127.0.0.1)
        origins = sorted({config.origin} | config.local_origins)
        try:
            keys.get(PUBLIC_HOST_KEY)
            keys.set(PUBLIC_HOST_KEY, origins=origins)
        except KeyRefused:
            keys.add("Public widget demo", origins, key=PUBLIC_HOST_KEY)
    card_key = secrets.token_bytes(32)  # keyed card fingerprints for per-card limits, this process only
    # The waitlist; its salt stays on disk so repeat visitors hash the same (finding 31).
    early = EarlyAccess(
        config.data_dir / "early_access.sqlite3", owner_secret(config.data_dir / "waitlist.salt").decode()
    )
    ip_limits = {
        "lookup": Window(20, 600),
        "prestage": Window(12 if config.demo_like else 6, 600),
        "prestage_demo": Window(12, 600),  # demo: option and qty changes restage
        "pay": Window(4, 600),
        "early": Window(5, 3600),
        "report": Window(20, 3600),
        "watch": Window(10, 600),
    }
    # Owner test mode (Tomer, 2026-12-11): only with EC_DEMO_OWNER=1 AND a loopback request with no Cloudflare
    # header and a local Host. Public visitors keep the limits above. Per-store politeness is unchanged.
    owner_limits = {
        "lookup": Window(100, 600),
        "prestage": Window(60, 600),
        "prestage_demo": Window(60, 600),
        "pay": Window(30, 600),
        "early": Window(20, 3600),
        "report": Window(200, 3600),
        "watch": Window(100, 600),
    }
    # The live watch view (Builder B's engine/screencast.py): the demo page only. WatchHub refuses to exist
    # unless it is the public demo, dry-run-only, real orders off.
    watch_hub = (
        screencast.WatchHub(screencast.WatchPolicy(public_demo=True, dry_run_only=True, allow_real=False))
        if config.demo_like
        else None
    )
    consents_db = config.data_dir / "consents.sqlite3"
    with sqlite3.connect(consents_db) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS consents (at INTEGER, host_key TEXT, store TEXT, total_cents INTEGER)"
        )
    consents_db.chmod(0o600)

    def record_consent(host_key: str, store: str, total_cents: int) -> None:
        """R8: what the buyer agreed to. No buyer data: time, host, store, total."""
        with sqlite3.connect(consents_db) as db:
            db.execute(
                "INSERT INTO consents VALUES (?, ?, ?, ?)", (int(time.time()), host_key, store, total_cents)
            )

    fraud = fraud_mod.Fraud()
    session_key = owner_secret(config.data_dir / "session.key")  # signs session tokens; mode 600, made once
    sessions: dict[str, Session] = {}
    lease = {"token": "", "ip": "", "until": 0.0}
    waiting: list[
        str
    ] = []  # the landing page's queue for the one run slot (session tokens, first come first)
    owner_pass = owner_secret(config.data_dir / "owner.token") if config.site else b""
    owner_tries = Window(5, 3600)  # wrong owner keys per IP per hour
    state: dict = {"engine": engine, "proxy": None, "owner": "", "lease": lease, "frames": {}}
    runlog = RunLog(config.data_dir / "runs.jsonl")
    runlog.frames_seen = lambda: state["frames"].get(state["owner"], False)

    async def get_engine() -> Engine:
        if state["engine"] is None:
            proxy = GuardProxy()
            await proxy.start()
            state["proxy"] = proxy
            engine_config = Config.from_env(
                {
                    "EC_DATA_DIR": str(config.data_dir),
                    "EC_ALLOW_REAL": "0",
                    "EC_HEADLESS": "1" if config.headless else "0",
                }
            )  # real orders off by construction
            browser = WarmBrowser(config.data_dir / "browser", config.headless, proxy=proxy.url)
            built = Engine(engine_config, browser=browser, debounce_s=0.3)
            built.lookup_client = lambda: guarded_client(proxy.url)
            built.lookup_limit = 3  # visitors: up to 3 lookups per store per 10 min (cached on disk besides)
            if watch_hub is not None:
                browser.page_listener = on_engine_page  # the demo's live view follows the engine's pages
            state["engine"] = built
        return state["engine"]

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        if state.get("runlog_task") is not None:
            state["runlog_task"].cancel()
        # Each step bounded, so a stuck page or browser can't hold the process (Tomer had to SIGKILL it).
        if watch_hub is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(watch_hub.stop_all(), 3)
        if state["engine"] is not None:
            try:
                await asyncio.wait_for(state["engine"].close(), ENGINE_CLOSE_S)
            except Exception:
                # Stuck closing (a page mid-run): stop Playwright itself, which ends its Chromium too.
                log.warning("engine didn't close in %s s; stopping its browser driver", ENGINE_CLOSE_S)
                with contextlib.suppress(Exception):
                    playwright = getattr(getattr(state["engine"], "browser", None), "_pw", None)
                    if playwright is not None:
                        await asyncio.wait_for(playwright.stop(), 3)
        if state["proxy"] is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(state["proxy"].close(), 3)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.keys, app.state.fraud, app.state.sessions = keys, fraud, sessions
    app.state.ip_limits, app.state.early, app.state.lease = ip_limits, early, lease
    app.state.watch_hub = watch_hub
    # The buyer hand-off (Builder B, docs/PRD-buyer-handoff.md): the demo page only, behind EC_HANDOFF=1.
    handoff_desk = HandoffDesk(watch_hub) if handoff_enabled() and config.demo_like else None
    app.state.handoff_desk = handoff_desk
    app.state.data_dir = config.data_dir

    def client_ip(request: Request) -> str:
        """CF-Connecting-IP only from cloudflared on this machine (peer 127.0.0.1); from anyone else it could be
        forged to dodge the per-IP limits."""
        peer = request.client.host if request.client else "unknown"
        forwarded = request.headers.get("cf-connecting-ip")
        if config.trust_forwarded and forwarded and peer == "127.0.0.1":
            return forwarded.strip()[:64]
        return peer

    def owner_cookie() -> str:
        """The owner pass cookie: an HMAC of "owner" under the secret, so the cookie never carries the secret."""
        return hmac.new(owner_pass, b"owner", "sha256").hexdigest()

    def is_owner(request: Request) -> bool:
        if config.site:  # the landing page: only with a valid owner pass cookie (GET /owner?k=...)
            sent = request.cookies.get(OWNER_COOKIE, "")
            return bool(owner_pass and sent) and hmac.compare_digest(sent.encode(), owner_cookie().encode())
        if not config.owner or request.headers.get("cf-connecting-ip"):
            return False
        host = (urlsplit("//" + (request.headers.get("host") or "")).hostname or "").lower()
        peer = request.client.host if request.client else ""
        return host in LOCAL_HOSTS and peer in ("127.0.0.1", "::1")

    ceilings = {kind: [Window(n, span) for n, span in spans] for kind, spans in SITE_CEILING.items()}

    def limited(kind: str, request: Request, session: "Session | None" = None) -> None:
        if config.site and kind in ("lookup", "prestage", "prestage_demo"):
            return  # the landing page counts no store tries (Tomer, 2026-12-13): only the stores' own signals limit
        if config.site and kind in ceilings:
            # The landing page: no per-IP windows a person would notice, only the hidden abuse ceiling (the owner
            # pass lifts even that). The real protections are the run lease and queue, the 429/403 back-off and
            # platform rest, and the fraud card and device rules.
            if is_owner(request):
                return
            key = client_ip(request)
            if not all(window.allow(key) for window in ceilings[kind]):
                raise fraud_mod.LimitHit(SITE_BUSY)
            return
        if kind == "prestage" and session is not None and session.demo_like and not config.demo_like:
            kind = "prestage_demo"  # a /checkout session restages on option and qty changes, like the demo
        window = (owner_limits if is_owner(request) else ip_limits)[kind]
        kind = kind.removesuffix("_demo")  # its words in the message
        key = client_ip(request)
        if not window.allow(key):
            wait = fraud_mod.wait_words(window.retry_after(key))
            raise fraud_mod.LimitHit(
                f"Too many {LIMIT_WORDS[kind]} in {LIMIT_SPAN[kind]} from here; try again in {wait}"
            )

    def fraud_limits(request: Request, host_limits: dict | None) -> dict:
        if is_owner(request):
            return {**(host_limits or {}), **OWNER_FRAUD}
        if config.site:  # every visitor shares the one test card and the one host: see SITE_FRAUD
            return {**(host_limits or {}), **SITE_FRAUD}
        return host_limits or {}

    def engine_active() -> bool:
        """A checkout is being built or a dry run is going: nobody else may take the slot over."""
        engine = state["engine"]
        if engine is None:
            return False
        staging = getattr(engine, "_staging", None)
        pay_lock = getattr(engine, "_pay_lock", None)
        return bool(
            (staging is not None and not staging.done()) or (pay_lock is not None and pay_lock.locked())
        )

    tasks: set = set()

    def keep(task):
        """Background tasks are kept until they finish (an untracked task can be collected mid-run)."""
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return task

    def take_lease(session: "Session") -> None:
        """One run at a time across the demo (the engine has one checkout slot), keyed by session. Another
        session never takes over a checkout that is being built or paid (Tomer, 2026-12-11: two runs from the
        same tunnel IP took each other over); it is told to try again. An idle checkout passes to another
        session from the same visitor (a reloaded page) at once, and to another visitor once it lapses."""
        now = time.time()
        other = lease["token"] and lease["token"] != session.token
        if other and engine_active():
            raise Busy(ANOTHER_RUN)
        if other and lease["until"] > now and lease["ip"] != session.ip:
            raise Busy("The demo is helping another visitor right now. Please try again in a minute.")
        if (
            other and watch_hub is not None
        ):  # the previous owner's live view ends with their slot (finding 13)
            keep(asyncio.ensure_future(watch_hub.stop(lease["token"])))
        lease.update(
            token=session.token, ip=session.ip, until=now + (SITE_LEASE_S if config.site else LEASE_S)
        )
        state["owner"] = session.token

    async def acquire_lease(session: "Session", request: Request | None = None) -> None:
        """The landing page: a visitor who finds the slot taken waits in a short queue (QUEUE_MAX visitors, first
        come first, at most QUEUE_WAIT_S each) instead of being turned away at once. Elsewhere: take_lease."""
        if not config.site:
            take_lease(session)
            return
        deadline = time.monotonic() + QUEUE_WAIT_S
        queued = False
        try:
            while True:
                if not queued or waiting[0] == session.token:
                    try:
                        take_lease(session)
                        return
                    except Busy:
                        pass
                if not queued:
                    if len(waiting) >= QUEUE_MAX:
                        raise Busy(QUEUE_FULL)
                    waiting.append(session.token)
                    queued = True
                    notice(session.token, {"type": "queued", "message": "Starting in a few seconds..."})
                if time.monotonic() > deadline:
                    raise Busy(QUEUE_FULL)
                if request is not None and await request.is_disconnected():
                    raise Busy(QUEUE_FULL)  # the visitor left: their place goes to the next one
                await asyncio.sleep(QUEUE_POLL_S)
        finally:
            if queued:
                waiting.remove(session.token)

    notices: dict[str, list[asyncio.Queue]] = {}  # each session's open event streams, for notes to it only

    def notice(token: str, event: dict) -> None:
        for queue in notices.get(token, []):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)

    def release_lease(session: "Session") -> None:
        if lease["token"] == session.token:
            lease["until"] = 0.0

    async def settled_stage(engine, fingerprint: str) -> None:
        """The price shows a moment before the engine has finished staging (it still finds the card boxes): a Pay
        pressed right then waits for that same staging to finish instead of being refused (one-click demo Pay,
        2026-12-11). Only the staging of this very order is waited for, at most STAGE_WAIT_S."""
        staging = getattr(engine, "_staging", None)
        staged = getattr(engine, "staged", None)
        if staged is not None and staged.fingerprint == fingerprint:
            return
        if staging is None or staging.done() or getattr(engine, "_staging_fp", "") != fingerprint:
            return
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.shield(staging), STAGE_WAIT_S)

    def confirmed_total(session: "Session", data: dict) -> int | None:
        """A confirmed total goes to the engine only (a) on the demo page (dry run, test card: it goes on with a
        moved total by itself), or (b) on the embeddable widget when it is exactly the total this session's
        buyer was just asked about ("Total is $X. Pay?" then Yes), and only once. Anything else is dropped, so a
        moved total goes back to the buyer as a question."""
        confirmed = data.get("confirmed_total_cents")
        if not isinstance(confirmed, int) or isinstance(confirmed, bool):
            return None
        if config.demo_like or session.demo_like:
            return confirmed
        asked, session.asked_cents = session.asked_cents, None
        return confirmed if asked is not None and confirmed == asked else None

    def platform_open(product, session: "Session | None" = None) -> bool:
        """The demo page runs every kind of store the engine's ladder handles (Tomer, 2026-12-11); the public
        landing page keeps Shopify only until the others pass the reliability gate."""
        if session is not None and session.demo_like:
            return True  # a /checkout link page session: every platform, like the demo
        return not config.public or config.demo_like or product.platform in PUBLIC_PLATFORMS

    def gate_platform(product, session: "Session | None" = None) -> None:
        if not platform_open(product, session):
            raise Refused(COMING_SOON)

    def sign(payload: str) -> str:
        return hmac.new(session_key, payload.encode(), "sha256").hexdigest()[:32]

    def new_session(host_key: str, host_origin: str, request: Request, demo_like: bool = False) -> Session:
        """Sessions are signed tokens (finding 14): a restart keeps every open page working. The table only
        caches them, bounded, oldest first out (and their notes, live-view marks and frame flags with them)."""
        now = time.time()
        body = (
            base64.urlsafe_b64encode(
                json.dumps(
                    [host_key, host_origin, int(now), int(demo_like), secrets.token_urlsafe(9)],
                    separators=(",", ":"),
                ).encode()
            )
            .decode()
            .rstrip("=")
        )
        session = Session(f"{body}.{sign(body)}", host_key, host_origin, client_ip(request), now)
        session.demo_like = demo_like
        remember_session(session)
        return session

    def remember_session(session: Session) -> None:
        sessions[session.token] = session
        while len(sessions) > MAX_SESSIONS:
            old = next(iter(sessions))
            sessions.pop(old, None)
            for table in (notices, watch_over, state["frames"]):
                table.pop(old, None)

    def session_by_token(sent: str, request: Request | None = None) -> Session | None:
        session = sessions.get(sent)
        if session is None and "." in sent:
            body, _, mac = sent.rpartition(".")
            if hmac.compare_digest(mac.encode(), sign(body).encode()):
                with contextlib.suppress(ValueError, TypeError):
                    host_key, host_origin, created, demo_like, _nonce = json.loads(
                        base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
                    )
                    ip = client_ip(request) if request is not None else ""
                    session = Session(sent, str(host_key), str(host_origin), ip, float(created))
                    session.demo_like = bool(demo_like)
                    remember_session(session)
        if session is None or session.created < time.time() - SESSION_TTL_S:
            return None
        return session

    def session_for(request: Request) -> Session:
        sent = request.headers.get(HEADER) or request.query_params.get("s") or ""
        session = session_by_token(sent, request) if sent else None
        if session is None:
            raise KeyRefused("This checkout expired. Reload the page to start again.")
        keys.get(session.host_key)  # a disabled key stops working on the next request
        return session

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = (urlsplit("//" + (request.headers.get("host") or "")).hostname or "").lower()
        if host not in LOCAL_HOSTS | {(urlsplit(config.public_url).hostname or "").lower()}:
            return JSONResponse({"error": "unknown host"}, status_code=403)
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if normalize_origin(origin) not in {config.origin} | config.local_origins:
                return JSONResponse({"error": "cross-site request refused"}, status_code=403)
        try:
            response = await call_next(request)
        except Exception as error:
            log.warning("request failed: %s", type(error).__name__)
            response = JSONResponse({"error": "something went wrong"}, status_code=500)
        versioned = request.url.path.endswith((".js", ".css")) and request.query_params.get("v")
        if versioned and response.status_code == 200:
            response.headers["Cache-Control"] = STATIC_CACHE  # the page links it with its content hash
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), usb=()")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        if config.public_url.startswith("https://") and host == (urlsplit(config.public_url).hostname or ""):
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    def page_csp(frame_ancestors: str) -> str:
        return (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            f"connect-src 'self'; frame-src 'self'; frame-ancestors {frame_ancestors}; base-uri 'none'; "
            "form-action 'none'; object-src 'none'"
        )

    def widget_html(session: Session, product_url: str) -> str:
        html = static_text(STATIC / "w.html")
        origins = json.dumps([session.host_origin] if session.host_origin else [])
        return (
            html.replace("{{CSRF}}", session.token)
            .replace("{{HOST_ORIGINS}}", origins.replace('"', "&quot;"))
            .replace("{{PRODUCT_URL}}", product_url.replace('"', "&quot;").replace("<", "&lt;"))
        )

    @app.get("/widget.js")
    async def widget_js() -> Response:
        # Loaded by other sites' pages: Cross-Origin-Resource-Policy must say so, or the guard's same-origin default
        # makes browsers refuse the script (net::ERR_BLOCKED_BY_RESPONSE.NotSameOrigin, since 2026-12-13).
        return Response(static_text(STATIC / "widget.js"), media_type="text/javascript",
                        headers={"Cache-Control": "public, max-age=300", "Access-Control-Allow-Origin": "*",
                                 "Cross-Origin-Resource-Policy": "cross-origin"})  # fmt: skip

    @app.get("/checkout.js")
    async def component() -> Response:
        return Response(static_text(WEB_STATIC / "checkout.js"), media_type="text/javascript")

    @app.get("/w-page.js")
    async def widget_page_js() -> Response:
        return Response(static_text(STATIC / "w-page.js"), media_type="text/javascript")

    @app.get("/card.js")
    async def card_js() -> Response:
        return Response(static_text(STATIC / "card.js"), media_type="text/javascript")

    @app.get("/w")
    async def widget_page(request: Request, k: str = "", u: str = "") -> Response:
        try:
            host = keys.get(k)
        except KeyRefused as error:
            return HTMLResponse(f"<p>{error}</p>", status_code=403)
        if request.headers.get("sec-fetch-dest") != "iframe":
            return HTMLResponse(
                "<p>This checkout only opens inside the site that embeds it.</p>", status_code=403
            )
        referer_origin = normalize_origin(
            "{0.scheme}://{0.netloc}".format(urlsplit(request.headers.get("referer") or ""))
        )
        if not host.allows(referer_origin):
            return HTMLResponse("<p>This site may not embed this checkout.</p>", status_code=403)
        if u:
            try:
                u = check_url(u)
            except Unsafe:
                u = ""
        session = new_session(host.key, referer_origin, request)
        response = HTMLResponse(widget_html(session, u))
        response.headers["Content-Security-Policy"] = page_csp(" ".join(host.origins))
        return response

    @app.get("/buy")
    async def buy_link(request: Request, k: str = "", u: str = "", exp: str = "", sig: str = "") -> Response:
        try:
            host = keys.get(k)
            check_link(host, u, exp, sig)
            u = check_url(u)
        except (KeyRefused, Unsafe) as error:
            return HTMLResponse(f"<p>{error}</p>", status_code=403)
        session = new_session(host.key, "", request)
        response = HTMLResponse(widget_html(session, u))
        response.headers["Content-Security-Policy"] = page_csp("'none'")
        return response

    @app.get("/card")
    async def card_box(s: str = "") -> Response:
        session = session_by_token(s)
        if session is None:
            return HTMLResponse("<p>expired</p>", status_code=403)
        response = HTMLResponse(static_text(STATIC / "card.html").replace("{{CSRF}}", s))
        # frame-ancestors covers every ancestor: the widget page (self) and the host page above it.
        response.headers["Content-Security-Policy"] = page_csp(
            " ".join(["'self'", session.host_origin]).strip()
        )
        return response

    async def body(request: Request) -> dict:
        raw = await request.body()
        if len(raw) > MAX_BODY:
            raise Refused("request too large")
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            raise Refused("bad request") from None
        finally:
            del raw
        if not isinstance(data, dict):
            raise Refused("bad request")
        return data

    @app.post("/api/lookup")
    async def lookup(request: Request) -> JSONResponse:
        session = session_for(request)
        data = await body(request)
        try:
            url = check_url(str(data.get("url", "")))
        except Unsafe as error:
            raise Refused(str(error)) from None
        limited("lookup", request)
        engine = await get_engine()
        # (No new-store cap here: it counts only checkout visits, at prestage. A lookup is one cached request under
        # the per-store lookup budget and the 429/rest back-off; coordinator, 2026-12-13.)
        if not config.site:  # the landing page's lookups take no slot (finding 12); other pages keep it
            await acquire_lease(session, request)
        if watch_hub is not None:
            await watch_hub.stop(session.token)  # a new link: the live view starts again with the new store
        # No per-store lookup budget on the landing page (only the 429/403 back-off and the platform rest hold);
        # the owner's own tests elsewhere skip it too.
        product = await engine.lookup(url, unlimited=config.site or is_owner(request))
        supported = platform_open(product, session)
        return JSONResponse(
            {"product": product.to_page() | {"supported": supported}, "lookup_ms": product.lookup_ms}
        )

    @app.post("/api/prestage")
    async def prestage(request: Request) -> JSONResponse:
        session = session_for(request)
        engine = await get_engine()
        data = await body(request)
        order = order_from(engine, data)
        gate_platform(order.product, session)
        store = (urlsplit(order.product.url).hostname or "").lower()
        # The landing page counts no checkouts (no per-store, per-device or per-IP windows): one run at a time and
        # the stores' own signals (429/403 back-off, platform rest) are the limits there (Tomer, 2026-12-13).
        if not config.site and not (
            engine.staged is not None and engine.staged.fingerprint == order.fingerprint()
        ):
            limited("prestage", request, session)
            fraud.check_prestage(
                session.device,
                session.host_key,
                store,
                fraud_limits(request, keys.get(session.host_key).limits),
            )
        await acquire_lease(session, request)
        engine.no_store_spacing = (
            is_owner(request) and not config.site
        )  # the owner's own tests never wait on per-store spacing
        log_runs(engine, order)
        wire_handoff(engine, session)
        engine.request_prestage(order)
        staged = engine.staged
        if staged is not None and staged.fingerprint == order.fingerprint() and staged.prices.complete():
            # Already staged (the same order again, e.g. "Run again" after an "asked" stop): no new prices
            # event comes, so the price is in the answer.
            return JSONResponse({"ok": True, "prices": prices_dict(staged.prices)})
        return JSONResponse({"ok": True})

    @app.post("/api/pay")
    async def pay(request: Request) -> JSONResponse:
        """No vault (Tomer, 2026-12-11 17:20Z): the card box posts the card here; it becomes bytearrays at once
        (TypedCardSource), only processor test cards are accepted, and it is wiped when the dry run ends."""
        session = session_for(request)
        host = keys.get(session.host_key)
        data = await body(request)
        card = data.pop("card", None)
        card = card if isinstance(card, dict) else {}
        source = TypedCardSource(
            str(card.get("number", "")), str(card.get("expiry", "")), str(card.get("cvc", ""))
        )
        card.clear()
        try:
            if not source.valid():
                raise Refused("the card details look incomplete")
            if not source.is_test_card():
                raise Refused(TEST_CARDS_ONLY)  # by construction, before anything else happens
            engine = await get_engine()
            order = order_from(engine, data)
            gate_platform(order.product, session)
            shown = data.get("shown_total_cents")
            # R8: Pay only after the full price is shown and the buyer saw the consent line.
            if data.get("consent") is not True:
                raise Refused("please confirm the store, the total and the terms first")
            await settled_stage(engine, order.fingerprint())
            staged = engine.staged
            why = (
                "nothing staged"
                if staged is None
                else "another order is staged"
                if staged.fingerprint != order.fingerprint()
                else "no shown total"
                if not isinstance(shown, int)
                else "the staged total differs from the shown one"
                if staged.prices.total_cents != shown
                else ""
            )
            if why:
                log.warning("pay refused before typing: %s", why)  # no buyer data, only which check failed
                raise Refused("wait for the full price, then press Pay")
            limited("pay", request)  # only a dry run that really starts counts (not a refused or early click)
            fingerprint = source.fingerprint(card_key)
            if config.site:  # the test card is shared by every visitor: its limits apply per visitor (IP)
                fingerprint = hmac.new(
                    card_key, f"{fingerprint}|{client_ip(request)}".encode(), "sha256"
                ).hexdigest()
            await asyncio.to_thread(record_consent, host.key, order.product.store, shown)
            fraud.check_purchase(
                fingerprint, session.device, host.key, shown, fraud_limits(request, host.limits)
            )
            await acquire_lease(session, request)
            log_runs(engine, order)
            wire_handoff(engine, session)
            try:
                await start_watch(engine, session)
                try:
                    outcome = await asyncio.wait_for(
                        engine.pay(
                            order,
                            source,
                            dry_run=True,
                            shown_total_cents=shown,
                            confirmed_total_cents=confirmed_total(session, data),
                        ),
                        PAY_TIMEOUT_S,
                    )  # dry runs only
                except TimeoutError:
                    log.warning("dry run stopped after %s s", PAY_TIMEOUT_S)
                    outcome = Outcome(
                        "unclear", "The store took too long, so the dry run was stopped.", shown
                    )
                session.asked_cents = outcome.total_cents if outcome.status == "asked" else None
            finally:
                release_lease(session)
                if watch_hub is not None:
                    # Bounded: the dry run's answer never waits on the live view closing.
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(watch_hub.stop(session.token), 3)
            kind = outcome_kind(outcome.status)
            if kind:
                fraud.record(
                    kind,
                    fingerprint,
                    session.device,
                    host.key,
                    outcome.total_cents or 0,
                    fraud_limits(request, host.limits),
                )
        except fraud_mod.LimitHit as error:
            raise Refused(str(error)) from None
        finally:
            source.wipe()
            if watch_hub is not None:
                watch_over[session.token] = (
                    time.monotonic()
                )  # however pay ended, a waiting view stops waiting
        message = scrub(outcome.message)[:200]
        if config.public and outcome.status not in ("dry_run_ok", "asked"):
            log.info("dry run ended %s: %s", outcome.status, message)
            message = visitor_words(message)
        return JSONResponse(
            {"outcome": host_event({"type": "outcome", **outcome.__dict__}) | {"message": message}}
        )

    @app.post("/api/cancel")
    async def cancel(request: Request) -> JSONResponse:
        session = session_for(request)
        if state["owner"] == session.token and state["engine"] is not None:
            await state["engine"].cancel()
        release_lease(session)
        return JSONResponse({"ok": True})

    # When a session's run last ended (or got no live view): a stream opened around then ends at once instead of
    # waiting; an older mark is from an earlier run and is ignored.
    watch_over: dict[str, float] = {}

    async def watch_page(page, token: str, why: str) -> None:
        """Demo page only: stream this page to the visitor whose session owns the run (one view per visitor; a
        newer page of the same run replaces the older one)."""
        if watch_hub is None or not token:
            return
        current = watch_hub.get(token, token)
        if current is not None and current.page is page and not current.ended:
            return
        if current is not None:
            await watch_hub.stop(token)
        try:
            with contextlib.suppress(Exception):
                await page.bring_to_front()  # a background tab may not paint, so no frames would come
            # Sharper than the module's defaults (Tomer, 2026-12-11: 640 px at quality 50 was blurry).
            sizes = SITE_SCREENCAST if config.site else {"fps": 5, **LIVE_SCREENCAST}
            await watch_hub.start(
                page,
                token,
                token,
                fps=sizes["fps"],
                quality=sizes["quality"],
                max_width=sizes["maxWidth"],
                max_height=sizes["maxHeight"],
            )
            log.info("live view started (%s)", why)
        except Exception as error:  # the live view is extra: the run goes on without it
            log.warning("live view not started: %s", scrub(f"{type(error).__name__}: {error}")[:200])

    def on_engine_page(page) -> None:
        """Tomer, 2026-12-11: the live view shows the store from the moment the engine opens it (the shipping
        and tax fetch), not only from Pay. Called by the warm browser for every page it opens."""
        token = state["owner"]
        if watch_hub is not None and token:
            keep(asyncio.ensure_future(watch_page(page, token, "engine opened the store")))

    async def start_watch(engine, session: "Session") -> None:
        """At Pay: keep streaming the staged checkout (already watched since pre-stage, or started now)."""
        if watch_hub is None:
            return
        staged = getattr(engine, "staged", None)
        page = getattr(staged, "page", None)
        if page is None:
            log.warning("live view not started: no staged checkout page at pay time")
            return
        await watch_page(page, session.token, "pay")

    @app.get("/api/watch")
    async def watch(request: Request) -> StreamingResponse:
        """The visitor's own live view, opened when a product link is entered. Streams every page the engine
        opens for this visitor's run (the store's checkout while shipping and tax load, then Pay), until the dry
        run ends or nothing comes for WATCH_WAIT_S."""
        session = session_for(request)
        if watch_hub is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        limited("watch", request)
        opened = time.monotonic()

        async def stream():
            sent = 0
            idle_since = time.monotonic()
            done: set[int] = set()  # watches already streamed to their end
            while not await request.is_disconnected():
                current = watch_hub.get(session.token, session.token)
                if current is not None and id(current) not in done and not current.ended:
                    done.add(id(current))
                    async for jpeg in current.frames():
                        sent += 1
                        state["frames"][session.token] = True
                        yield f"event: frame\ndata: {json.dumps({'jpeg': jpeg, 'host': current.host})}\n\n"
                    idle_since = time.monotonic()
                    continue  # the next page of the same run, if any
                if watch_over.get(session.token, 0) > opened - WATCH_STALE_S:  # the dry run ended
                    watch_over.pop(session.token, None)
                    yield "event: end\ndata: {}\n\n" if sent else "event: unavailable\ndata: {}\n\n"
                    return
                waited = time.monotonic() - idle_since
                if waited > WATCH_WAIT_S:
                    break
                if int(waited * 4) % 40 == 0:
                    yield ": waiting\n\n"  # a keep-alive every 10 s
                await asyncio.sleep(0.25)
            yield "event: end\ndata: {}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/watch.js")
    async def watch_js() -> Response:
        return Response(static_text(WEB_STATIC / "watch.js"), media_type="text/javascript")

    @app.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
        session = session_for(request)
        engine = await get_engine()

        async def stream():
            queue = (
                engine.subscribe()
            )  # inside the stream: a request that never streams leaves nothing behind
            notices.setdefault(session.token, []).append(queue)
            try:
                yield ": connected\n\n"
                while not await request.is_disconnected():
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=15)
                    except TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    if event.get("type") == "queued":
                        yield f"data: {json.dumps(event)}\n\n"  # only ever put on this session's own queue
                        continue
                    if state["owner"] != session.token:
                        continue  # another buyer's checkout: never shown here
                    if config.site and event.get("type") == "product":
                        continue  # a lookup carries no session (the chat's product checks): shown to no one
                    yield f"data: {scrub(json.dumps({**event, 'host': host_event(event)}))}\n\n"
            finally:
                mine = notices.get(session.token, [])
                if queue in mine:
                    mine.remove(queue)
                if not mine:
                    notices.pop(session.token, None)
                engine.unsubscribe(queue)

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/", response_class=HTMLResponse)
    async def public_page(request: Request) -> Response:
        """The public page (everything.dativon.com): the landing page ("site"), or the owner's demo page ("demo").
        Only in public mode."""
        if not config.public:
            return HTMLResponse("<p>not found</p>", status_code=404)
        if config.page == "demo":
            return demo_page(request)
        return site_page(request)

    def demo_page(request: Request) -> Response:
        """The demo widget (Tomer's mockup, ~/ec/mockups/widget-demo.html): our own page, so it gets a session
        like /w does and talks to the same endpoints (CSRF, limits, lease, test cards only, dry runs only)."""
        session = new_session(PUBLIC_HOST_KEY, config.origin, request)
        sample = html_escape(config.sample_url, quote=True)
        html = static_text(STATIC / "demo-widget.html")
        html = html.replace("{{REPORT_HIDDEN}}", "" if is_owner(request) else "hidden")
        html = html.replace("{{HANDOFF}}", "1" if handoff_desk is not None else "0")
        response = HTMLResponse(html.replace("{{CSRF}}", session.token).replace("{{SAMPLE}}", sample))
        response.headers["Content-Security-Policy"] = page_csp("'none'").replace(
            "img-src 'self' data:", "img-src 'self' data: https:"
        )  # the store's own product picture
        response.headers["X-Frame-Options"] = "DENY"
        return response

    def site_page(request: Request) -> Response:
        """The landing page (Tomer's mockups ~/ec/mockups/landing-desktop.html and landing-phone.html): hero,
        request access, and the demo widget in a drawer. Nothing here contacts a store: the demo drawer starts
        empty (Tomer, 2026-12-13: no example product, no prefilled link), and runs start only when the visitor
        pastes a link, picks a random store or presses Pay."""
        session = new_session(PUBLIC_HOST_KEY, config.origin, request)
        html = static_text(STATIC / "landing.html")
        html = html.replace("{{HANDOFF}}", "1" if handoff_desk is not None else "0")
        html = html.replace("{{CSRF}}", session.token)
        response = HTMLResponse(versioned(html))
        response.headers["Content-Security-Policy"] = page_csp("'none'").replace(
            "img-src 'self' data:", "img-src 'self' data: https:"
        )  # the store's own product picture
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.get("/owner")
    async def owner_login(request: Request, k: str = "") -> Response:
        """The owner pass: the right key sets the owner cookie (30 days) and goes to /; anything else is a plain
        404 with no cookie, and at most 5 wrong keys per IP per hour are even compared."""
        not_found = JSONResponse({"error": "not found"}, status_code=404)
        ip = client_ip(request)
        if not owner_pass or owner_tries.retry_after(ip):
            return not_found
        if not (k and hmac.compare_digest(k.encode(), owner_pass)):
            owner_tries.allow(ip)
            return not_found
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(OWNER_COOKIE, owner_cookie(), max_age=OWNER_COOKIE_S, httponly=True, secure=True,
                            samesite="lax", path="/")  # fmt: skip
        return response

    @app.get("/demo-chat")
    async def demo_chat_page(request: Request) -> Response:
        """The landing page's demo (Tomer's mockup 2026-12-13): a chat (Builder B's /api/chat) that shows the real
        widget inline (/checkout in a same-origin frame) and the live view of the running widget. Framed only by
        our own landing page."""
        if not config.site:
            return HTMLResponse("<p>not found</p>", status_code=404)
        session = new_session(PUBLIC_HOST_KEY, config.origin, request)
        html = static_text(STATIC / "demo-chat.html").replace("{{CSRF}}", session.token)
        html = html.replace("{{PICKS}}", demo_chat_picks())
        response = HTMLResponse(versioned(html))
        # Live frames are object URLs (blob:), product cards show the stores' own pictures (https:).
        response.headers["Content-Security-Policy"] = page_csp("'self'").replace(
            "img-src 'self' data:", "img-src 'self' data: blob: https:"
        )
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        return response

    @app.get("/demo-chat.js")
    async def demo_chat_js() -> Response:
        if not config.site:
            return Response("", status_code=404)
        return Response(static_text(STATIC / "demo-chat.js"), media_type="text/javascript")

    @app.get("/landing.js")
    async def landing_js() -> Response:
        if not config.site:
            return Response("", status_code=404)
        return Response(static_text(STATIC / "landing.js"), media_type="text/javascript")

    @app.get("/.well-known/{name}")
    async def well_known(name: str) -> Response:
        """The landing instance also serves our UCP agent profile and the Web Bot Auth key directory (the files
        bin/ucp_profile.py and bin/wba_key.py write), so one Cloudflare route covers everything."""
        if config.well_known_dir is None or name not in WELL_KNOWN_TYPES:
            return Response("not found\n", status_code=404, media_type="text/plain")
        base = config.well_known_dir / ".well-known" / name
        try:
            content = base.read_bytes()
        except OSError:
            return Response("not found\n", status_code=404, media_type="text/plain")
        if b'"d"' in content:  # never a private key
            return Response("refused\n", status_code=500, media_type="text/plain")
        headers = {"Cache-Control": "public, max-age=86400", "Access-Control-Allow-Origin": "*",
                   "Cross-Origin-Resource-Policy": "cross-origin"}  # fmt: skip
        if name == "http-message-signatures-directory":
            try:
                signed = json.loads((base.parent / (name + ".headers.json")).read_text())
                headers |= {"Signature-Input": signed["Signature-Input"], "Signature": signed["Signature"]}
            except (OSError, ValueError, KeyError):
                return Response("not found\n", status_code=404, media_type="text/plain")
        return Response(content, media_type=WELL_KNOWN_TYPES[name], headers=headers)

    def link_session(request: Request) -> str:
        """Builder B's /checkout link page (chat demo): a demo-like session (every platform, the dry run's
        auto-confirm, the demo's restage window); still dry runs, test cards, public limits and the Shopify cap."""
        return new_session(PUBLIC_HOST_KEY, config.origin, request, demo_like=True).token

    if config.public:
        link_page.mount(app, make_session=link_session, page_csp=page_csp, finish=versioned)
        mcp_widget.mount(app, make_session=link_session, public_origin=config.origin)
        if config.site:  # the landing page's demo chat (Builder B's /api/chat), for the /demo-chat page

            def chat_session_ok(request: Request) -> bool:
                try:
                    session_for(request)  # X-EC-CSRF: a live session from the /demo-chat page
                    return True
                except KeyRefused:
                    return False

            async def chat_lookup(url: str, owner: bool = False):
                """The chat's product check (store APIs and the page only, no browser), through the engine's cache and
                its 429/403 back-off and platform rest. No counting caps (Tomer, 2026-12-13)."""
                engine = await get_engine()
                return await engine.lookup(
                    url, browser=False, quiet=True, unlimited=True
                )  # back-off still holds

            extra = (
                {"owner_ok": is_owner} if "owner_ok" in inspect.signature(demo_chat.mount).parameters else {}
            )
            demo_chat.mount(
                app, config.data_dir, config.origin, session_ok=chat_session_ok, lookup=chat_lookup, **extra
            )

    @app.get("/demo-widget.js")
    async def demo_widget_js() -> Response:
        return Response(static_text(STATIC / "demo-widget.js"), media_type="text/javascript")

    @app.post("/api/random")
    async def random_product(request: Request) -> JSONResponse:
        """Demo page only: a product link from stores that pass on the new engine (widget/demo_pool.py)."""
        session_for(request)  # a page session (CSRF) is required
        if not config.demo_like:
            return JSONResponse({"error": "not found"}, status_code=404)
        limited("lookup", request)
        engine = await get_engine()
        url = demo_pool.pick(engine, state.get("random_last", ""))
        if not url:
            return JSONResponse({"error": "No sample store is free right now; try again in a minute"}, 409)
        state["random_last"] = demo_pool.domain(url)
        return JSONResponse({"url": url})

    @app.get("/handoff.js")
    async def handoff_js() -> Response:
        if handoff_desk is None:
            return Response("", status_code=404)
        return Response(static_text(WEB_STATIC / "handoff.js"), media_type="text/javascript")

    @app.get("/robots.txt")
    async def robots() -> Response:
        return Response("User-agent: *\nAllow: /$\nDisallow: /api/\nDisallow: /checkout\nDisallow: /demo-chat\n",
                        media_type="text/plain", headers={"Cache-Control": "public, max-age=86400"})  # fmt: skip

    @app.get("/favicon.svg")
    async def favicon() -> Response:
        return Response(static_text(STATIC / "favicon.svg"), media_type="image/svg+xml",
                        headers={"Cache-Control": "public, max-age=86400"})  # fmt: skip

    @app.get("/og.png")
    async def og_image() -> Response:
        path = STATIC / "og.png"
        if not path.is_file():
            return Response("", status_code=404)
        return Response(
            path.read_bytes(), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"}
        )

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        """Smoke check: up, which mode, dry runs only. Starts nothing and visits no store."""
        return JSONResponse({"ok": True, "public": config.public, "dry_run_only": True})

    def wire_handoff(engine, session: "Session | None" = None) -> None:
        """The CAPTCHA hand-off only for pages that can show it (the demo page); a chat or link session has no
        hand-off panel, so the run stops with a plain reason instead of waiting minutes (finding 11)."""
        if handoff_desk is None or not hasattr(engine, "on_handoff"):
            return
        if session is not None and session.demo_like:
            engine.on_handoff = None
        else:
            engine.on_handoff = lambda page: handoff_desk.on_handoff(page, lease["token"])

    def log_runs(engine, order) -> None:
        """Demo page only: every run's end goes to runs.jsonl (widget/runlog.py), from the engine's own events."""
        if not config.demo_like:
            return
        buyer = order.buyer
        secrets = [
            v
            for v in (buyer.email, buyer.name, buyer.line1, buyer.line2, buyer.city, buyer.zip, buyer.phone)
            if v
        ]
        state["frames"][state["owner"]] = False
        runlog.begin(order.product.store, order.product.platform, order.product.url, secrets)
        if state.get("runlog_task") is None:
            try:
                queue = engine.subscribe()
            except Exception:  # an engine without events (tests): no log
                return

            async def follow():
                while True:
                    event = await queue.get()
                    with contextlib.suppress(Exception):
                        runlog.feed(event)

            state["runlog_task"] = asyncio.ensure_future(follow())

    @app.get("/api/handoff/stream")
    async def handoff_stream(request: Request) -> Response:
        """The visitor's own hand-off pictures (demo page, EC_HANDOFF=1 only)."""
        session = session_for(request)
        if handoff_desk is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        return StreamingResponse(handoff_desk.stream(session.token), media_type="text/event-stream")

    @app.post("/api/handoff/click")
    async def handoff_click(request: Request) -> JSONResponse:
        """One click on the hand-off picture: session CSRF (header), Origin (the guard), the visitor's own run."""
        session = session_for(request)
        if handoff_desk is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        if lease["token"] != session.token:
            return JSONResponse({"error": "no hand-off is open"}, status_code=404)
        status, answer = handoff_desk.click(session.token, await body(request))
        return JSONResponse({"answer": answer}, status_code=status)

    @app.post("/api/report")
    async def report(request: Request) -> JSONResponse:
        """ "Report a problem" (local owner demo only): the note, the visitor's latest run id and its store, to
        reports.jsonl. Session CSRF, owner mode only, limited per visitor."""
        session = session_for(request)
        if config.page != "demo" or not is_owner(request):
            return JSONResponse({"error": "not found"}, status_code=404)
        limited("report", request)
        data = await body(request)
        note = " ".join(str(data.get("note", "")).split())[:500]
        if not note:
            raise Refused("write what went wrong first")
        mine = state["owner"] == session.token
        line = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "run": getattr(runlog, "last_run", "") if mine else "",
                "store": runlog.context.get("store", "") if mine else "",
                "note": scrub(note)}  # fmt: skip
        runlog.write(config.data_dir / "reports.jsonl", line)
        return JSONResponse({"ok": True})

    @app.post("/api/early-access")
    async def early_access(request: Request) -> JSONResponse:
        if not config.public:
            return JSONResponse({"error": "not found"}, status_code=404)
        try:  # the page's own session is the CSRF token
            session_for(request)
        except KeyRefused:
            return JSONResponse({"error": "please reload the page"}, status_code=403)
        limited("early", request)
        data = await body(request)
        if str(data.get("website", "")).strip():  # the hidden field only bots fill in: answered, never stored
            return JSONResponse({"ok": True})
        try:
            early.add(
                data.get("email", ""), data.get("company", ""), data.get("embed_in", ""), client_ip(request)
            )
        except Invalid as error:
            return JSONResponse({"error": str(error)}, status_code=400)
        return JSONResponse({"ok": True})

    app.state.on_engine_page = on_engine_page
    # Compression for pages and static files (event streams are left alone by GZipMiddleware).
    app.add_middleware(GZipMiddleware, minimum_size=1000)

    @app.exception_handler(StarletteHTTPException)
    async def not_found(request: Request, error: StarletteHTTPException) -> Response:
        """A small branded page for people who land on a wrong address (finding 35); JSON for API calls."""
        if error.status_code == 404 and config.site and "text/html" in request.headers.get("accept", ""):
            page = ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
                    'content="width=device-width,initial-scale=1"><title>Not found · Dativon</title>'
                    '<link rel="icon" href="/favicon.svg"><style>body{margin:0;font:16px/1.5 -apple-system,system-ui,'
                    'sans-serif;background:#faf9f6;color:#141414;display:grid;place-content:center;min-height:100vh;'
                    'text-align:center;padding:16px}a{color:#141414}</style></head><body><p><b>Dativon</b></p>'
                    '<p>This page doesn\'t exist.</p><p><a href="/">Go to the home page</a></p></body></html>')  # fmt: skip
            return HTMLResponse(page, status_code=404)
        return JSONResponse({"error": "not found" if error.status_code == 404 else "request refused"},
                            status_code=error.status_code)  # fmt: skip

    @app.exception_handler(Refused)
    async def refused(_request: Request, error: Refused) -> JSONResponse:
        text = scrub(error)
        if config.public:
            log.info("refused: %s", text[:200])
            text = visitor_words(text)
        return JSONResponse({"error": text}, status_code=400)

    @app.exception_handler(KeyRefused)
    async def key_refused(_request: Request, error: KeyRefused) -> JSONResponse:
        return JSONResponse({"error": str(error)}, status_code=403)

    @app.exception_handler(fraud_mod.LimitHit)
    async def limit_hit(_request: Request, error: fraud_mod.LimitHit) -> JSONResponse:
        return JSONResponse({"error": str(error)}, status_code=429)

    @app.exception_handler(Busy)
    async def busy(_request: Request, error: Busy) -> JSONResponse:
        return JSONResponse({"error": str(error)}, status_code=409)

    return app


def demo_chat_picks() -> str:
    """The demo chat's opening suggestions (widget/demo_chat_picks.json), as JSON safe inside a script tag: names to
    show, and checked https links that go only with the message."""
    picks = []
    with contextlib.suppress(OSError, ValueError, TypeError):
        for pick in json.loads((Path(__file__).parent / "demo_chat_picks.json").read_text())["picks"]:
            name, url = " ".join(str(pick["name"]).split())[:60], str(pick["url"])
            if name and "://" not in name and urlsplit(url).scheme == "https":
                picks.append({"name": name, "url": url, "group": str(pick.get("group") or name)[:30]})
    return json.dumps(picks).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


STATIC_DIRS = (Path(__file__).parent / "static", Path(__file__).parent.parent / "web" / "static")


_STATIC_CACHE: dict[Path, tuple[float, str, str]] = {}


def static_text(path: Path) -> str:
    """A static file's text, read again only when it changes on disk (wt-landing serves files live)."""
    return _static(path)[1]


def _static(path: Path) -> tuple[float, str, str]:
    import hashlib

    mtime = path.stat().st_mtime
    cached = _STATIC_CACHE.get(path)
    if cached is None or cached[0] != mtime:
        text = path.read_text()
        cached = (mtime, text, hashlib.sha256(text.encode()).hexdigest()[:10])
        _STATIC_CACHE[path] = cached
    return cached


def versioned(html: str) -> str:
    """Script and style links on our pages get ?v=<the file's content hash>, so browsers keep them for a year and
    a new file is a new URL."""
    import re

    def tag(match: re.Match) -> str:
        name = match.group(2)
        for folder in STATIC_DIRS:
            path = folder / name
            if path.is_file():
                return f'{match.group(1)}"/{name}?v={_static(path)[2]}"'
        return match.group(0)

    return re.sub(r'((?:src|href)=)"/([\w.-]+\.(?:js|css))"', tag, html)


# Words a visitor may see as they are: our own instructions and limits. Anything else (a store's or the engine's
# reason) becomes one of four plain lines that never name a platform (finding 27).
OWN_WORDS = re.compile(
    r"dry run|test card|busy right now|expired|wait for the full price|choose |email and full address|quantity|"
    r"look the product up first|another (run|visitor)|tried a lot|card details|confirm the store|"
    r"doesn't look like a product link|too large|bad request|coming soon|try another|pausing new stores",
    re.IGNORECASE,
)


def visitor_words(text: str) -> str:
    text = str(text or "").strip()
    if OWN_WORDS.search(text):
        return text[:1].upper() + text[1:]
    low = text.lower()
    if re.search(r"sold out|out of stock|unavailable|isn't available", low):
        return "This item is sold out."
    if re.search(r"over the \$250 cap|over the \$[\d,.]+ you allowed", low):
        return "The total is over the limit, so nothing was paid."
    if re.search(r"total is \$[\d,.]+\. pay\?|total changed|total is now", low):
        return "The store's total changed. Press Pay to try again."
    # Whole words only (review round 2, A12): "rest" must not match "restock" or "interest".
    if re.search(r"\b(?:429|limit(?:ed|ing)?|busy|slow down|rest(?:ing)?|too many|try again in)\b", low):
        return "This store is busy right now. Pick another option."
    if re.search(
        r"block|403|captcha|wall|checkout|load|not found|page|button|product id|store api|lookup", low
    ):
        return "This store's checkout didn't load. Try another product."
    return "Something went wrong. Try again."


def owner_secret(path: Path) -> bytes:
    """The owner pass key: 32 random bytes, urlsafe, in a 600 file, made on first start. Never logged."""
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as out:
            out.write(secrets.token_urlsafe(32))
    path.chmod(0o600)
    return path.read_text().strip().encode()


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    install_log_scrubber()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    config = WidgetConfig.from_env()
    if config.host not in LOCAL_HOSTS:
        raise SystemExit("EC_WIDGET_HOST must be 127.0.0.1 (no public go-live without Tomer's go)")
    # Open event and live-view streams never end on their own: on SIGTERM, wait at most SHUTDOWN_S for them,
    # then cancel them, and the lifespan closes the live views, the engine and its browser.
    uvicorn.run(
        create_widget_app(config),
        host=config.host,
        port=config.port,
        access_log=False,
        timeout_graceful_shutdown=SHUTDOWN_S,
    )


if __name__ == "__main__":
    main()
