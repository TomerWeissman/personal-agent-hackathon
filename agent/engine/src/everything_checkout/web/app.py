"""The page and its JSON API: one client of the engine, nothing more.

- Listens on 127.0.0.1 only (refuses to start on anything else). Reach it from a laptop through an SSH tunnel.
- Every request must carry a local Host (stops DNS rebinding); every POST needs the page's CSRF token in the
  X-EC-CSRF header and, when the browser sends one, a local Origin.
- Card fields arrive only on POST /api/pay. The body is parsed by hand (no model validation that could echo
  input back), turned into the bytearray Card at once, and wiped when the purchase ends. Errors are scrubbed.
- One purchase at a time (the engine's lock; a second Pay gets 409).
"""

import asyncio
import contextlib
import hmac
import json
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse

from everything_checkout.config import LOCAL_HOSTS, Config
from everything_checkout.engine.runner import Busy, Engine, Refused, complete_order, order_from
from everything_checkout.payment import TypedCardSource
from everything_checkout.safety import install_log_scrubber, scrub

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
CSRF_HEADER = "x-ec-csrf"
MAX_BODY = 16_384


def host_is_local(value: str | None) -> bool:
    """`127.0.0.1:8890`, `localhost`, `[::1]:8890` -> True. Anything else (or nothing) -> False."""
    if not value:
        return False
    host = urlsplit("//" + value).hostname or ""
    return host.lower() in LOCAL_HOSTS


def origin_is_local(origin: str | None) -> bool:
    """No Origin header (same-origin GET-like requests, tools) is fine; a present one must be local."""
    if origin is None:
        return True
    return host_is_local(urlsplit(origin).netloc)


def csrf_ok(sent: str | None, token: str) -> bool:
    return bool(sent) and hmac.compare_digest(sent.encode(), token.encode())


def cents_or_none(value) -> int | None:
    if value is None or value == "":
        return None
    number = int(value)
    if number < 0:
        raise ValueError("negative amount")
    return number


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


def create_app(config: Config | None = None, engine: Engine | None = None) -> FastAPI:
    config = config or Config.from_env()
    token = secrets.token_urlsafe(32)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        if app.state.engine is not None:
            with contextlib.suppress(Exception):
                await app.state.engine.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.csrf = token
    app.state.config = config
    app.state.engine = engine

    def get_engine() -> Engine:
        if app.state.engine is None:
            config.ensure_dirs()
            app.state.engine = Engine(config, debounce_s=0.3)  # the page itself waits ~1 s after typing
        return app.state.engine

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if not host_is_local(request.headers.get("host")):
            return JSONResponse({"error": "local only"}, status_code=403)
        if request.method not in ("GET", "HEAD"):
            if not origin_is_local(request.headers.get("origin")):
                return JSONResponse({"error": "cross-site request refused"}, status_code=403)
            if not csrf_ok(request.headers.get(CSRF_HEADER), token):
                return JSONResponse({"error": "missing or wrong CSRF token"}, status_code=403)
        try:
            response = await call_next(request)
        except Exception as error:  # never let a traceback (which could hold request data) reach the page
            log.warning("request failed: %s", scrub(type(error).__name__))
            return JSONResponse({"error": "internal error"}, status_code=500)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        html = (STATIC / "index.html").read_text()
        html = html.replace("{{CSRF}}", token).replace("{{ALLOW_REAL}}", "1" if config.allow_real else "0")
        return HTMLResponse(html)

    @app.get("/checkout.js")
    async def component() -> Response:
        return Response((STATIC / "checkout.js").read_text(), media_type="text/javascript")

    @app.post("/api/lookup")
    async def lookup(request: Request) -> JSONResponse:
        data = await read_json(request)
        engine = get_engine()
        product = await engine.lookup(str(data.get("url", ""))[:2000])
        # Overlap: with the address and email already complete, the checkout opens the moment the price is in
        # (the cart link uses the variant id from this same lookup), without waiting for a typing pause.
        staging = False
        if order := complete_order(engine, data):
            engine.request_prestage(order, wait_s=0)
            staging = True
        return JSONResponse(
            {"product": product.to_page(), "lookup_ms": product.lookup_ms, "staging": staging}
        )

    @app.post("/api/prestage")
    async def prestage(request: Request) -> JSONResponse:
        engine = get_engine()
        order = order_from(engine, await read_json(request))
        engine.request_prestage(order)
        return JSONResponse({"ok": True, "fingerprint": order.fingerprint(), "item_cents": order.item_cents})

    @app.post("/api/pay")
    async def pay(request: Request) -> JSONResponse:
        engine = get_engine()
        data = await read_json(request)
        card = data.pop("card", None) or {}
        source = None
        try:
            source = TypedCardSource(
                str(card.get("number", "")), str(card.get("expiry", "")), str(card.get("cvc", "")), ""
            )
            card.clear()
            order = order_from(engine, data)
            dry_run = True  # this page only ever runs dry runs; the request body can't turn that off (review 2, A11)
            try:
                shown = cents_or_none(data.get("shown_total_cents"))
                confirmed = cents_or_none(data.get("confirmed_total_cents"))
            except (TypeError, ValueError):
                raise Refused("bad amount") from None
            outcome = await engine.pay(order, source, dry_run, shown, confirmed)
        finally:
            card.clear()
            if source is not None:
                source.wipe()
        return JSONResponse({"outcome": outcome.__dict__})

    @app.post("/api/cancel")
    async def cancel() -> JSONResponse:
        await get_engine().cancel()
        return JSONResponse({"ok": True})

    @app.get("/api/history")
    async def history() -> JSONResponse:
        return JSONResponse({"runs": get_engine().history})

    @app.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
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
    async def refused(_request: Request, error: Refused) -> JSONResponse:
        return JSONResponse({"error": scrub(error)}, status_code=400)

    @app.exception_handler(Busy)
    async def busy(_request: Request, error: Busy) -> JSONResponse:
        return JSONResponse({"error": str(error)}, status_code=409)

    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    install_log_scrubber()
    config = Config.from_env()
    if config.host not in LOCAL_HOSTS:
        raise SystemExit(f"EC_HOST must be local (127.0.0.1); got {config.host!r}. Use an SSH tunnel.")
    config.ensure_dirs()
    if re.search(r"pw:api|pw:protocol", os.environ.get("DEBUG", "")):
        raise SystemExit("DEBUG=pw:* would log typed values; unset it")
    uvicorn.run(create_app(config), host=config.host, port=config.port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
