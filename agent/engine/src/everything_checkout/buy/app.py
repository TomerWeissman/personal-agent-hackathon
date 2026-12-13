"""The signed-in real-purchase page (docs/PRD-real-purchase-page.md). Routes:

  GET  /buy                        sign-in page, or the purchase page for a signed-in approved email
  POST /buy/signin                 email -> "check your email" (same page for every email, R2)
  GET  /buy/auth?token=            confirm page ("Sign in as ...?"), uses nothing up (R3)
  POST /buy/auth                   redeems the link, sets the session cookie
  GET  /buy/auth/google[/callback] Continue with Google (R7)
  POST /buy/signout
  /buy/api/lookup, prestage, pay (dry run), pay-real, cancel, events, history, last   (session on all, R10)

Ported route shapes from the Checkout API (release/dec10-speed, products/checkout_api/src/checkout_api/site/
new_flow.py `signin`, the `/auth` route, `safe_next`, `GOOGLE_G`; site/routes.py `check_csrf`). Binds 127.0.0.1
(open question 3 is not approved: reached only through Tomer's SSH tunnel).
"""

import asyncio
import contextlib
import dataclasses
import html
import inspect
import json
import logging
import secrets
import shutil
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

from everything_checkout.buy import handoff as buy_handoff
from everything_checkout.buy import oauth, real
from everything_checkout.buy.accounts import Accounts, SignInError, same
from everything_checkout.buy.emailer import NoSender, senders
from everything_checkout.buy.ratelimit import Limiter, client_ip
from everything_checkout.buy.settings import Settings
from everything_checkout.buy.store import Store
from everything_checkout.safety import scrub

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
HANDOFF_JS = Path(__file__).parent.parent / "web" / "static" / "handoff.js"
SESSION_COOKIE = "__Host-ec_buy"
PRE_COOKIE = "__Host-ec_buy_pre"
NEXT_COOKIE = "__Host-ec_buy_next"
CSRF_HEADER = "x-ec-csrf"
MAX_BODY = 16_384
IDLE_CLOSE_S = 600
EARLY_WAIT_S = 90
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https: data:;"
    " connect-src 'self'; frame-ancestors 'none'; form-action 'self' https://accounts.google.com; base-uri 'none'",
    "X-Frame-Options": "DENY",
    "Strict-Transport-Security": "max-age=31536000",
    # same-origin: never a referrer to another site (R3's aim), while our own form posts keep their Origin.
    # The sign-in link's confirm page still gets no-referrer (its address holds the token).
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}
GOOGLE_G = (  # Google's "G" as Google publishes it for sign-in buttons (new_flow.py GOOGLE_G)
    '<svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">'
    '<path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/>'
    '<path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/>'
    '<path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/>'
    '<path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/>'
    "</svg>"
)
esc = html.escape


class Refused(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def safe_next(path: str) -> str:
    """A page of ours under /buy/ to return to after signing in, or "" (never another site). new_flow.py."""
    path = (path or "").strip()
    if path.startswith("/buy/") and "//" not in path and "\\" not in path and len(path) < 200:
        return path
    return ""


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
        f'content="width=device-width,initial-scale=1"><title>{esc(title)}</title>'
        f'<link rel="stylesheet" href="/buy/static/buy.css"></head><body><main class="card">{body}</main>'
        f"</body></html>"
    )
    return HTMLResponse(doc, status_code=status)


def create_app(
    settings: Settings | None = None,
    engine=None,
    http: httpx.Client | None = None,
    link_sender=None,
    notice_sender=None,
) -> FastAPI:
    settings = settings or Settings.load()
    store = Store(settings.db_path)
    accounts = Accounts(store)
    limiter = Limiter({"signin_ip": (10, 3600), "auth_ip": (30, 3600)})
    send_link, send_notice = senders(settings.env, settings.local, http)
    send_link, send_notice = link_sender or send_link, notice_sender or send_notice
    http = http or httpx.Client(timeout=15.0)
    prices = real.Prices()
    # The buyer hand-off (docs/PRD-buyer-handoff.md R12): wired only when buy.env says EC_BUY_HANDOFF=1 at start,
    # and each hand-off checks the switch again.
    handoff = (
        buy_handoff.BuyHandoff(settings.handoff_switch_on) if buy_handoff.enabled(settings.env) else None
    )
    state = {
        "engine": engine,
        "paying_real": False,
        "consumer": None,
        "idler": None,
        "last_used": time.monotonic(),
    }

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        for task in (state["consumer"], state["idler"]):
            if task is not None:
                task.cancel()
        if state["engine"] is not None:
            with contextlib.suppress(Exception):
                await state["engine"].close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.store, app.state.accounts, app.state.settings, app.state.prices = (
        store,
        accounts,
        settings,
        prices,
    )
    app.state.handoff = handoff

    def get_engine():
        if state["engine"] is None:
            from everything_checkout.config import Config
            from everything_checkout.engine.runner import Engine

            # Its own profile and data (R22): never the local page's, the demo's or the widget's. Real orders
            # stay off in this engine's config except inside a gated real Pay (see pay_real).
            config = Config(host="127.0.0.1", port=settings.port, data_dir=settings.engine_dir,
                            browser_dir=settings.browser_dir, headless=True, allow_real=False)  # fmt: skip
            config.ensure_dirs()
            state["engine"] = Engine(
                config, debounce_s=0.3, legacy=False
            )  # no old walk, no DevTools port (A4)
        engine = state["engine"]
        if handoff is not None and handoff.engine is not engine:
            handoff.attach(engine)
        if state["consumer"] is None:
            queue = engine.subscribe()

            async def consume():
                while True:
                    event = await queue.get()
                    prices.on_event(event)
                    if handoff is not None:
                        handoff.on_event(event)

            state["consumer"] = asyncio.ensure_future(consume())
            state["idler"] = asyncio.ensure_future(close_when_idle())
        return engine

    async def close_when_idle() -> None:
        """R23: the page's browser closes 10 minutes after the last request (it counts toward the machine's
        2-browser cap only while Tomer uses the page)."""
        while True:
            await asyncio.sleep(60)
            engine = state["engine"]
            if engine is None or state["paying_real"]:
                continue
            idle = time.monotonic() - state["last_used"] > IDLE_CLOSE_S
            if idle and getattr(getattr(engine, "browser", None), "running", False):
                with contextlib.suppress(Exception):
                    await engine.close()

    # --- the guard: host, origin, session, CSRF, headers (R10, R11, R12, R13) ---

    def host_ok(request: Request) -> bool:
        host = urlsplit("//" + (request.headers.get("host") or "")).hostname or ""
        return host in ("127.0.0.1", "localhost", urlsplit(settings.public_url).hostname)

    def origin_ok(request: Request) -> bool:
        """A POST from this page: its Origin is one of our hosts; or, where the browser withholds the Origin
        ("null" or absent: a page served with Referrer-Policy no-referrer, like the sign-in link's confirm
        page), the browser's own Sec-Fetch-Site says "same-origin". Anything else is refused. The form's own
        CSRF or pre-session token is checked on top, in each route."""
        origin = request.headers.get("origin")
        if origin not in (None, "null"):
            return host_ok_value(urlsplit(origin).netloc)
        return request.headers.get("sec-fetch-site") == "same-origin"

    def host_ok_value(netloc: str) -> bool:
        host = urlsplit("//" + netloc).hostname or ""
        return host in ("127.0.0.1", "localhost", urlsplit(settings.public_url).hostname)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if not host_ok(request):
            return JSONResponse({"error": "wrong host"}, status_code=403)
        if request.method not in ("GET", "HEAD") and not origin_ok(request):
            return JSONResponse({"error": "cross-site request refused"}, status_code=403)
        if path.startswith("/buy/api/"):
            session = accounts.session(request.cookies.get(SESSION_COOKIE))
            if session is None:
                return JSONResponse({"error": "sign in first"}, status_code=401)
            if request.method != "GET":
                if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
                    return JSONResponse({"error": "JSON only"}, status_code=415)
                if not same(request.headers.get(CSRF_HEADER), session.csrf):
                    return JSONResponse({"error": "missing or wrong CSRF token"}, status_code=403)
            # R13: a real Pay is decided before the body (and the card in it) is read.
            if path == "/buy/api/pay-real" and (
                why := real.refusal_before_body(settings, store, session.email)
            ):
                store.log_order(session.email, "", None, "refused", reason=why)
                return JSONResponse({"error": why}, status_code=403)
            request.state.session = session
            state["last_used"] = time.monotonic()
        try:
            response = await call_next(request)
        except Exception as error:  # never a traceback (it could hold request data) to the page or the log
            log.warning("request failed: %s", scrub(type(error).__name__))
            response = JSONResponse({"error": "internal error"}, status_code=500)
        for name, value in HEADERS.items():
            if name == "Referrer-Policy" and name in response.headers:
                continue  # a stricter one a route set (the confirm page's no-referrer) stays
            response.headers[name] = value
        return response

    async def read_json(request: Request) -> dict:
        body = await request.body()
        if len(body) > MAX_BODY:
            raise Refused("request too large")
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            raise Refused("bad JSON") from None
        finally:
            del body
        if not isinstance(data, dict):
            raise Refused("bad JSON")
        return data

    # --- sign-in pages ---

    def pre_token(request: Request) -> str:
        return request.cookies.get(PRE_COOKIE) or secrets.token_urlsafe(24)

    def with_pre(response: Response, token: str) -> Response:
        response.set_cookie(
            PRE_COOKIE, token, max_age=3600, httponly=True, secure=True, samesite="strict", path="/"
        )
        return response

    def signin_page(pre: str, message: str = "", status: int = 200) -> Response:
        google = ""
        if oauth.configured(settings.env):
            google = (f'<a class="gbtn" href="/buy/auth/google">{GOOGLE_G}<span>Continue with Google</span></a>'
                      '<p class="or">or</p>')  # fmt: skip
        note = f'<p class="note">{esc(message)}</p>' if message else ""
        body = (
            '<h1>Everything Checkout</h1><p class="sub">Real purchases. Approved accounts only.</p>'
            f"{note}{google}"
            '<form method="post" action="/buy/signin">'
            f'<input type="hidden" name="pre" value="{esc(pre)}">'
            '<label for="email">Email</label><input id="email" name="email" type="email" autocomplete="email" required>'
            '<button type="submit">Email me a sign-in link</button></form>'
        )
        return with_pre(page("Sign in", body, status), pre)

    async def form(request: Request) -> dict:
        body = await request.body()
        if len(body) > 4096:
            raise Refused("request too large")
        from urllib.parse import parse_qs

        return {k: v[0] for k, v in parse_qs(body.decode(errors="ignore")).items()}

    def pre_ok(request: Request, sent: str) -> bool:
        return same(request.cookies.get(PRE_COOKIE), sent)

    @app.get("/buy")
    async def home(request: Request):
        session = accounts.session(request.cookies.get(SESSION_COOKIE))
        if session is None:
            return signin_page(pre_token(request))
        markup = (STATIC / "buy.html").read_text()
        markup = markup.replace("{{CSRF}}", esc(session.csrf)).replace("{{EMAIL}}", esc(session.email))
        markup = markup.replace("{{HANDOFF}}", "1" if handoff is not None else "0")
        return HTMLResponse(markup)

    @app.get("/buy/static/{name}")
    async def static(name: str):
        kinds = {"buy.css": "text/css", "buy.js": "text/javascript"}
        if name == "handoff.js" and handoff is not None:  # the demo's panel script, shared as is
            return Response(HANDOFF_JS.read_text(), media_type="text/javascript")
        if name not in kinds:
            return Response(status_code=404)
        return Response((STATIC / name).read_text(), media_type=kinds[name])

    @app.post("/buy/signin")
    async def signin(request: Request):
        data = await form(request)
        pre = pre_token(request)
        if not pre_ok(request, data.get("pre", "")):
            return signin_page(pre, "Your sign-in form expired. Try again.", 403)
        if not limiter.allow(client_ip(request), "signin_ip"):
            return signin_page(pre, "Too many sign-in requests from your network. Try again in an hour.", 429)
        email = data.get("email", "")
        try:
            token = accounts.request_link(email)
        except SignInError as error:
            return signin_page(pre, str(error), error.status)
        if token is not None:
            link = f"{link_base(request)}/buy/auth?token={quote(token, safe='')}"
            nxt = safe_next(data.get("next", ""))
            if nxt:
                link += f"&next={quote(nxt, safe='/')}"
            asyncio.ensure_future(_send_link(email.strip().lower(), link))
        body = ("<h1>Check your email</h1><p>If this email may sign in here, a link is on its way. It works once, "
                "for 15 minutes.</p>")  # fmt: skip
        return with_pre(page("Check your email", body), pre)

    def link_base(request: Request) -> str:
        """Where the sign-in link points. Local console mode: the host the visitor opened the page on, when it
        is localhost or 127.0.0.1 on this page's port (a tunnel's localhost and 127.0.0.1 hold separate cookies,
        so a link to the other one signs nobody in). Otherwise, and always in public mode: EC_BUY_PUBLIC_URL."""
        if settings.local:
            parts = urlsplit("//" + (request.headers.get("host") or ""))
            if parts.hostname in ("localhost", "127.0.0.1") and parts.port in (None, settings.port):
                return f"http://{parts.hostname}:{settings.port}"
        return settings.public_url

    async def _send_link(email: str, link: str) -> None:
        try:
            await asyncio.get_running_loop().run_in_executor(None, send_link, email, link)
        except NoSender:
            log.warning("sign-in email not sent: no sender configured")
        except Exception as error:
            log.warning("sign-in email not sent: %s", type(error).__name__)

    def no_cache(response: Response) -> Response:
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/buy/auth")
    async def confirm(request: Request, token: str = "", next: str = ""):  # noqa: A002
        email = accounts.link_email(token)
        pre = pre_token(request)
        if email is None:
            return no_cache(
                signin_page(pre, "That sign-in link has expired or was already used. Get a new one.", 400)
            )
        body = (
            f"<h1>Sign in</h1><p>Sign in as <b>{esc(email)}</b>?</p>"
            '<form method="post" action="/buy/auth">'
            f'<input type="hidden" name="token" value="{esc(token)}">'
            f'<input type="hidden" name="next" value="{esc(safe_next(next))}">'
            f'<input type="hidden" name="pre" value="{esc(pre)}">'
            '<button type="submit">Sign in</button></form>'
        )
        return no_cache(with_pre(page("Sign in", body), pre))

    def signed_in(target: str, session_token: str) -> Response:
        answer = RedirectResponse(target, status_code=303)
        answer.set_cookie(SESSION_COOKIE, session_token, max_age=12 * 3600, httponly=True, secure=True,
                          samesite="strict", path="/")  # fmt: skip
        answer.delete_cookie(NEXT_COOKIE, path="/")
        return answer

    @app.post("/buy/auth")
    async def redeem(request: Request):
        data = await form(request)
        pre = pre_token(request)
        if not limiter.allow(client_ip(request), "auth_ip"):
            return no_cache(signin_page(pre, "Too many tries from your network. Try again in an hour.", 429))
        if not pre_ok(request, data.get("pre", "")):
            return no_cache(signin_page(pre, "Your sign-in form expired. Open the link again.", 403))
        try:
            session_token = accounts.redeem(data.get("token", ""))
        except SignInError as error:
            return no_cache(signin_page(pre, str(error), error.status))
        return no_cache(signed_in(safe_next(data.get("next", "")) or "/buy", session_token))

    @app.get("/buy/auth/google")
    async def google_begin(request: Request):
        if not oauth.configured(settings.env):
            return signin_page(pre_token(request), "Google sign-in isn't set up here. Use your email.", 404)
        url, cookie = oauth.begin(settings.env, settings.public_url)
        answer = RedirectResponse(url, status_code=303)
        answer.set_cookie(
            oauth.STATE_COOKIE, cookie, max_age=600, httponly=True, secure=True, samesite="lax", path="/"
        )
        return answer

    @app.get(oauth.CALLBACK)
    async def google_finish(request: Request):
        query = request.query_params
        pre = pre_token(request)
        if not oauth.configured(settings.env):
            return signin_page(pre, "Google sign-in isn't set up here.", 404)
        try:
            email = oauth.finish(settings.env, settings.public_url, request.cookies.get(oauth.STATE_COOKIE, ""),
                                 query.get("state", ""), query.get("code", ""), http)  # fmt: skip
            session_token = accounts.start_session(email)
        except (oauth.OAuthError, SignInError) as error:
            return signin_page(pre, str(error), 400)
        answer = signed_in(safe_next(request.cookies.get(NEXT_COOKIE, "")) or "/buy", session_token)
        answer.delete_cookie(oauth.STATE_COOKIE, path="/")
        return answer

    @app.post("/buy/signout")
    async def signout(request: Request):
        data = await form(request)
        session = accounts.session(request.cookies.get(SESSION_COOKIE))
        if session is not None and same(data.get("csrf", ""), session.csrf):
            accounts.sign_out(request.cookies.get(SESSION_COOKIE))
        answer = RedirectResponse("/buy", status_code=303)
        answer.delete_cookie(SESSION_COOKIE, path="/")
        return answer

    # --- the purchase API (a session on every route, checked in the guard) ---

    def order_of(engine, data: dict):
        from everything_checkout.engine.runner import Refused as EngineRefused
        from everything_checkout.engine.runner import order_from

        try:
            return order_from(engine, data)
        except EngineRefused as error:
            raise Refused(str(error)) from None

    @app.post("/buy/api/lookup")
    async def lookup(request: Request):
        from everything_checkout.engine.runner import Refused as EngineRefused

        data = await read_json(request)
        try:
            product = await get_engine().lookup(str(data.get("url", ""))[:2000])
        except EngineRefused as error:
            raise Refused(str(error)) from None
        return JSONResponse({"product": product.to_page()})

    @app.post("/buy/api/prestage")
    async def prestage(request: Request):
        if state["paying_real"]:  # a new checkout would drop the page being paid on (review round 2, A1)
            raise Refused("a real purchase is running; try again when it ends", 409)
        engine = get_engine()
        order = order_of(engine, await read_json(request))
        prices.requested = order.fingerprint()
        if handoff is not None:
            handoff.claim(request.state.session.csrf, order)
        engine.request_prestage(order)
        return JSONResponse({"ok": True, "fingerprint": order.fingerprint(), "item_cents": order.item_cents})

    def card_source(card: dict):
        from everything_checkout.payment import TypedCardSource

        return TypedCardSource(
            str(card.get("number", "")), str(card.get("expiry", "")), str(card.get("cvc", "")), ""
        )

    def amounts(data: dict) -> tuple[int | None, int | None]:
        try:
            shown = data.get("shown_total_cents")
            confirmed = data.get("confirmed_total_cents")
            return (
                None if shown in (None, "") else int(shown),
                None if confirmed in (None, "") else int(confirmed),
            )
        except (TypeError, ValueError):
            raise Refused("bad amount") from None

    @app.post("/buy/api/pay")
    async def pay_dry(request: Request):
        """Dry run: the test card only (the engine refuses any other), stops before Place order."""
        from everything_checkout.engine.runner import Busy
        from everything_checkout.engine.runner import Refused as EngineRefused

        engine = get_engine()
        data = await read_json(request)
        card = data.pop("card", None) or {}
        source = None
        try:
            source = card_source(card)
            card.clear()
            order = order_of(engine, data)
            shown, confirmed = amounts(data)
            if handoff is not None:
                handoff.pay_started(request.state.session.csrf, order)
            outcome = await engine.pay(order, source, True, shown, confirmed)
        except (EngineRefused, Busy) as error:
            raise Refused(str(error), 409 if isinstance(error, Busy) else 400) from None
        finally:
            if handoff is not None:
                handoff.pay_ended()
            card.clear()
            if source is not None:
                source.wipe()
        if outcome.status == "asked":
            prices.asked[order.fingerprint()] = outcome.total_cents
        return JSONResponse({"outcome": dataclasses.asdict(outcome)})

    @app.post("/buy/api/pay-real")
    async def pay_real(request: Request):
        """A REAL order. The guard already checked the session, CSRF, Origin, the kill switch and the lock
        before this body was read (R13). Here: the server's own totals (R15), the day's limits (R16), one real
        purchase on the machine (R17), Cancel ignored until the outcome (R18), the log (R14), the notice (R28)."""
        from everything_checkout.engine.runner import Busy
        from everything_checkout.engine.runner import Refused as EngineRefused

        session = request.state.session
        engine = get_engine()
        data = await read_json(request)
        card = data.pop("card", None) or {}
        source = None
        lock = real.MachineLock(settings.lock_file)
        order_id = None
        caller_left = False
        try:
            source = card_source(card)
            card.clear()
            order = order_of(engine, data)
            fingerprint = order.fingerprint()
            shown, confirmed = amounts(data)
            early = data.get("early") is True and shown is None and confirmed is None
            if early:
                # Tomer, 2026-12-11: "if you clicked early, it just commits the full payment". Pay pressed before
                # any full price was shown: wait for the store's full price, then pay that total (cap, day limits
                # and USD still apply below; no "Pay?" stop).
                if why := await prices.wait_full(fingerprint, EARLY_WAIT_S):
                    store.log_order(session.email, order.product.store, None, "refused", reason=why)
                    raise Refused(why)
                shown = prices.staged[fingerprint]["total"]
            elif why := prices.check(fingerprint, shown, confirmed):
                store.log_order(session.email, order.product.store, shown, "refused", reason=why)
                raise Refused(why)
            total = confirmed if confirmed is not None else shown
            if why := real.budget_refusal(store, session.email, total):
                store.log_order(session.email, order.product.store, total, "refused", reason=why)
                raise Refused(why, 403)
            if not settings.real_switch_on():  # read again right before (R20)
                raise Refused("real orders are off on this page", 403)
            if not lock.acquire():
                raise Refused("another real purchase is running on this machine", 409)
            order_id = store.log_order(session.email, order.product.store, total, "started")
            if handoff is not None:
                handoff.pay_started(session.csrf, order)
            state["paying_real"] = True
            if confirmed is not None:
                prices.use_confirmation(fingerprint)
            # The engine's own switch is on only for this one call, under the machine lock.
            base = engine.config
            engine.config = dataclasses.replace(base, allow_real=True)
            try:
                extra = {}
                if early and "pay_up_to_cents" in inspect.signature(engine.pay).parameters:
                    # The engine hook asked of Builder A: pay whatever full price the checkout shows at Pay, up to
                    # this, without asking (the store can recalculate between pre-stage and Pay).
                    extra["pay_up_to_cents"] = min(real.ORDER_CAP_CENTS, real.day_room(store, session.email))
                task = asyncio.ensure_future(engine.pay(order, source, False, shown, confirmed, **extra))
                # A dropped connection doesn't stop it mid-press (R18), and the bookkeeping waits for it too:
                # the card, the machine lock, the hand-off and the order row are released only when the
                # purchase itself has ended (review round 2, A2). The cancellation is re-raised afterwards.
                while True:
                    try:
                        outcome = await asyncio.shield(task)
                        break
                    except asyncio.CancelledError:
                        caller_left = True
                        if task.done():
                            outcome = task.result()
                            break
            finally:
                engine.config = dataclasses.replace(base, allow_real=False)
        except (EngineRefused, Busy) as error:
            if order_id is not None:
                store.update_order(order_id, None, "refused", "", scrub(error))
            raise Refused(scrub(error), 409 if isinstance(error, Busy) else 400) from None
        finally:
            if handoff is not None:
                handoff.pay_ended()
            card.clear()
            if source is not None:
                source.wipe()
            state["paying_real"] = False
            lock.release()
        status = outcome.status
        store.update_order(
            order_id, outcome.total_cents, status, outcome.order_number or "", scrub(outcome.message)
        )
        if status == "asked":
            prices.asked[fingerprint] = outcome.total_cents
        if status in ("placed", "unclear"):
            note = (f"{order.product.store}: ${(outcome.total_cents or 0) / 100:.2f}, "
                    + (f"order {outcome.order_number}" if status == "placed" else f"unclear: {scrub(outcome.message)}"))  # fmt: skip
            with contextlib.suppress(Exception):
                await asyncio.get_running_loop().run_in_executor(
                    None, send_notice, session.email, f"Real purchase {status}", note
                )
        real.lock_if_due(store, session.email)
        if status in ("placed", "unclear", "failed"):
            await forget_browser()
        if caller_left:
            raise asyncio.CancelledError  # recorded and notified above; the request itself was cancelled
        return JSONResponse({"outcome": dataclasses.asdict(outcome)})

    async def forget_browser() -> None:
        """R22: after a real purchase the browser closes (it restarts on the next request) and its cache and
        session storage go."""
        engine = state["engine"]
        if engine is not None:
            with contextlib.suppress(Exception):
                await engine.close()
        for part in ("Default/Cache", "Default/Code Cache", "Default/Session Storage", "Default/Local Storage",
                     "Default/Web Data", "Default/Web Data-journal"):  # fmt: skip
            target = settings.browser_dir / part
            with contextlib.suppress(OSError):
                shutil.rmtree(target) if target.is_dir() else target.unlink()

    @app.post("/buy/api/cancel")
    async def cancel(request: Request):
        if state["paying_real"]:
            return JSONResponse(
                {"error": "a real purchase is in progress; it can't be stopped now"}, status_code=409
            )
        await get_engine().cancel()
        return JSONResponse({"ok": True})

    # --- the buyer hand-off (docs/PRD-buyer-handoff.md R12; off unless EC_BUY_HANDOFF=1) ---
    # Session, CSRF (on the POST) and Origin are checked in the guard; the desk takes only the session's own
    # hand-off (its id, a sequence number, 60 clicks a minute).

    @app.get("/buy/api/handoff/stream")
    async def handoff_stream(request: Request):
        if handoff is None:
            return JSONResponse({"error": "not here"}, status_code=404)
        return StreamingResponse(
            handoff.desk.stream(request.state.session.csrf), media_type="text/event-stream"
        )

    @app.post("/buy/api/handoff/click")
    async def handoff_click(request: Request):
        if handoff is None:
            return JSONResponse({"error": "not here"}, status_code=404)
        status, answer = handoff.desk.click(request.state.session.csrf, await read_json(request))
        return JSONResponse({"answer": answer}, status_code=status)

    @app.get("/buy/api/store-link")
    async def store_link(request: Request):
        """The store's own checkout link after a sign-in wall or an unsolved CAPTCHA, before any card (never
        after Place order)."""
        found = handoff.link(request.state.session.csrf) if handoff is not None else None
        return JSONResponse({"link": found})

    @app.get("/buy/api/last")
    async def last(request: Request):
        """The last real order's outcome (shown again after a reload or a dropped connection, R18)."""
        row = store.last_order(request.state.session.email)
        keep = ("at", "store", "total_cents", "outcome", "order_number", "reason")
        return JSONResponse({"last": {k: row[k] for k in keep} if row else None})

    @app.get("/buy/api/history")
    async def history(request: Request):
        return JSONResponse({"runs": get_engine().history})

    @app.get("/buy/api/events")
    async def events(request: Request):
        engine = get_engine()
        queue = engine.subscribe()

        async def stream():
            try:
                yield ": connected\n\n"
                while not await request.is_disconnected():
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=15)
                    except TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    yield f"data: {scrub(json.dumps(event))}\n\n"
            finally:
                engine.unsubscribe(queue)

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.exception_handler(Refused)
    async def refused(_request: Request, error: Refused):
        return JSONResponse({"error": scrub(error)}, status_code=error.status)

    return app


def main() -> None:
    import os
    import re

    import uvicorn

    from everything_checkout.safety import install_log_scrubber

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    install_log_scrubber()
    if re.search(r"pw:api|pw:protocol", os.environ.get("DEBUG", "")):
        raise SystemExit("DEBUG=pw:* would log typed values; unset it")
    settings = Settings.load()
    if settings.env_file.exists() is False:
        log.info("no env file at %s yet: email links go to this console (local only)", settings.env_file)
    uvicorn.run(
        create_app(settings), host="127.0.0.1", port=settings.port, log_level="info", access_log=False
    )


if __name__ == "__main__":
    main()
