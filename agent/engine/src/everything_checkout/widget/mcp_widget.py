"""The in-chat checkout (Tomer, 2026-12-13): one MCP server, following the MCP Apps standard (extension
io.modelcontextprotocol/ui, spec 2026-01-26), so that pasting a product link in Claude or ChatGPT shows the
checkout widget inside the reply. Streamable HTTP at /mcp on the landing app, no auth (demo, dry run only).

- One tool, show_checkout(product_url, look?), bound to the ui:// widget by _meta.ui.resourceUri. It checks the
  link with the demo's SSRF guard and the look with link_page's validators, and returns a short text plus
  structuredContent {product_url, look} for the widget. No card, ever: the card is typed only in the widget.
- The widget is one ui:// resource (text/html;profile=mcp-app): the demo widget's cells and styles, square edges,
  "Everything Checkout · Dry run", the test card prefilled, no product link row, no live view. Its
  _meta.ui.csp lets it connect only to our own origin (connectDomains). It talks to our existing endpoints
  (lookup, prestage, pay) with a demo session it gets from POST /api/chat-session, straight from the visitor's
  browser, exactly as /checkout's page gets one.
- The widget runs on the host's sandbox origin (Claude: *.claudemcpcontent.com, ChatGPT:
  *.oaiusercontent.com), so its calls to /api/* are cross-origin. ChatBridge answers their CORS preflight and
  lets them through the app's same-origin guard; every /api call still needs the demo session token.

Builder B's module. The widget app mounts it inside create_app, after its guard middleware:

    mcp_widget.mount(app, make_session=lambda request: new_session(PUBLIC_HOST_KEY, config.origin, request).token,
                     public_origin=config.origin)
"""

import contextlib
import json
import logging
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from mcp.server import MCPServer
from mcp.server.apps import Apps, ResourceCsp
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, Field

from everything_checkout.guard.netguard import check_url
from everything_checkout.widget import link_page

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
WIDGET_URI = "ui://everything-checkout/checkout.html"
NO_SANDBOX = ("/api/chat", "/api/early-access")  # never callable from a chat app's sandbox
SANDBOX_SUFFIXES = (".claudemcpcontent.com", ".oaiusercontent.com")  # the hosts' MCP Apps sandbox origins
SESSIONS_PER_HOUR = 30


class Look(BaseModel):
    """The same look options as /checkout; every value is checked again on our side (link_page.parse_look)."""

    theme: str | None = Field(default=None, description="light or dark")
    accent: str | None = Field(default=None, description="button colour, 6 hex digits without #, e.g. 7c5cf0")
    radius: int | None = Field(default=None, description="corner radius in px, 0 to 16 (default 0: square)")
    font: str | None = Field(default=None, description="inter, system, serif or mono")
    density: str | None = Field(default=None, description="comfortable or compact")
    label: str | None = Field(default=None, description="Pay button text, up to 24 characters of plain text")
    brand: str | None = Field(default=None, description='a name shown as "via <brand>", up to 24 characters')


def parsed_look(look: Look | None) -> link_page.Look:
    raw = {k: str(v) for k, v in (look.model_dump(exclude_none=True) if look else {}).items()}
    return link_page.parse_look(raw)


def look_dict(look: Look | None) -> dict:
    """Validated look values only (unknown or invalid ones dropped), as plain JSON for the widget."""
    parsed = parsed_look(look)
    out = {
        name: getattr(parsed, name)
        for name in ("theme", "font", "density", "label", "brand")
        if getattr(parsed, name)
    }
    if parsed.accent:
        out["accent"], out["accent_ink"] = parsed.accent, parsed.accent_ink()
    if parsed.radius is not None:
        out["radius"] = parsed.radius
    return out


class CheckoutData(BaseModel):
    """structuredContent of show_checkout (its outputSchema)."""

    product_url: str | None = None
    checkout_link: str | None = None
    look: dict = Field(default_factory=dict)
    error: str | None = None


def checkout_result(
    product_url: str, look: Look | None, public_origin: str, guard: Callable[[str], str] = check_url
) -> CallToolResult:
    url, problem = link_page.product_link(product_url, guard)
    if problem:
        text = f"That link can't be opened in the demo checkout: {problem}. Ask for an https:// product page link."
        data = CheckoutData(error=problem)
        return CallToolResult(
            content=[TextContent(type="text", text=text)], structured_content=data.model_dump()
        )
    link = link_page.checkout_url(public_origin, url, parsed_look(look))
    store = (urlsplit(url).hostname or "").removeprefix("www.")
    # One line for hosts that show no widget (Gemini, text-only clients): the product and the same checkout as
    # a link with the same look. The price comes from the store once the checkout opens.
    text = (
        f"Checkout for this product from {store} (demo, dry run with a test card; the store's real price, "
        f"shipping and tax show in the checkout): {link}"
    )
    data = CheckoutData(product_url=url, checkout_link=link, look=look_dict(look))
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=data.model_dump())


def widget_html(public_origin: str) -> str:
    """The ui:// resource: the demo widget's own HTML and script, made for a chat reply. The demo script runs
    only once the bridge has a session; its relative /api paths point at our origin."""
    html = (STATIC / link_page.TEMPLATE).read_text()
    js = (STATIC / "demo-widget.js").read_text()
    js = _swap(js, "await fetch(path, {", "await fetch(window.EC_BASE + path, {")
    js = _swap(js, "new EventSource('/api/events?s='", "new EventSource(window.EC_BASE + '/api/events?s='")
    look_js = (STATIC / "checkout-link.js").read_text()
    for text in (js, look_js):
        if "</script" in text.lower():
            raise link_page.TemplateChanged("</script inside an inlined script")
    css = (STATIC / "checkout-look.css").read_text() + (STATIC / "chat-widget.css").read_text()
    base = json.dumps(public_origin)
    html = _swap(
        html,
        '<html lang="en">',
        f'<html lang="en" data-ec-link="1" data-ec-chat="1" data-base="{public_origin}">',
    )
    html = _swap(
        html,
        "</head>",
        '<meta name="ec-look" data-label="" data-brand="" data-problem="">'
        f"<style>{css}</style><script>window.EC_BASE = {base};</script></head>",
    )
    html = _swap(
        html,
        link_page.LINK_ROW,
        '<div class="r" hidden aria-hidden="true" style="display:none">\n' + link_page.LINK_CELL,
    )
    html = _swap(
        html,
        '<div id="h" tabindex="0"',
        '<div id="wh"><span><b>Everything Checkout</b></span><span class="dry"><i></i>Dry run</span></div>\n  <div id="h" tabindex="-1"',
    )
    html = _swap(html, '<script src="/watch.js"></script>', "")
    html = _swap(
        html,
        '<script src="/demo-widget.js"></script>',
        f'<script type="text/plain" id="ec-widget-js">{js}</script>'
        f'<script type="text/plain" id="ec-look-js">{look_js}</script>'
        f"<script>{(STATIC / 'chat-widget-bridge.js').read_text()}</script>",
    )
    for marker, value in (
        ("{{CSRF}}", ""),
        ("{{SAMPLE}}", ""),
        ("{{HANDOFF}}", "0"),
        ("{{REPORT_HIDDEN}}", "hidden"),
    ):
        html = _swap(html, marker, value)
    return html


def _swap(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise link_page.TemplateChanged(old)
    return text.replace(old, new)


def build_server(public_origin: str, guard: Callable[[str], str] = check_url) -> MCPServer:
    apps = Apps()

    @apps.tool(
        resource_uri=WIDGET_URI,
        name="show_checkout",
        title="Show checkout",
        # Read-only from the chat's side (a dry run that never orders); it reads public store pages.
        annotations=ToolAnnotations(
            title="Show checkout",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
        description=(
            "Show the Everything Checkout widget for one product, inside the chat. Call it when the user pastes a "
            "product page link (https://...), or when they ask for a product: then first search the web for one "
            "real product that fits, in stock, in US dollars, under $250 and shipping to the US. Pass the store's "
            "own product page URL: one product with a price and Add to cart, not a marketplace listing, search, "
            "category or home page, and not a gift card, subscription, download, pre-order or pickup-only item. "
            "If the checkout can't load a product, pick one from a different store. Say in one line what you "
            "picked, then call this without asking for confirmation. It's a demo: real price, shipping and tax "
            "from the store, then a dry run with a test card that stops before placing the order. To change the "
            "look (dark, a button colour, a button label, a brand name), call it again with the same link and look "
            "options; earlier options should be kept. Never ask for or repeat card details."
        ),
    )
    def show_checkout(product_url: str, look: Look | None = None) -> Annotated[CallToolResult, CheckoutData]:
        return checkout_result(product_url, look, public_origin, guard)

    apps.add_html_resource(
        WIDGET_URI,
        widget_html(public_origin),
        name="checkout",
        title="Everything Checkout",
        description="The checkout widget (dry run, test card).",
        csp=ResourceCsp(connect_domains=[public_origin]),
        prefers_border=True,
    )
    return MCPServer(
        "everything-checkout",
        title="Everything Checkout",
        instructions=(
            "When the user pastes a product link, call show_checkout with it. Demo only: dry run, test card, "
            "never places an order. Never ask for card details."
        ),
        extensions=[apps],
    )


def sandbox_origin(origin: str | None) -> bool:
    """A host's MCP Apps sandbox origin: https and exactly one of SANDBOX_SUFFIXES. "null" (any sandboxed frame on
    any site) is never accepted (review 2026-12-13, finding 21)."""
    if origin == "null":
        return False
    parts = urlsplit(origin or "")
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(host.endswith(suffix) for suffix in SANDBOX_SUFFIXES)


class ChatBridge:
    """ASGI middleware, outside the app's own guard:
    - POST /mcp from a server (no Origin header, as Claude's and ChatGPT's servers send) passes the guard;
    - /api/* from a host's sandbox origin gets CORS (preflight answered here) and passes the guard. The demo
      session token is still required by every /api route, as on our own pages."""

    def __init__(self, app, public_origin: str):
        self.app, self.public_origin = app, public_origin

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        headers = [(k, v) for k, v in scope.get("headers", [])]
        origin = next((v.decode("latin-1") for k, v in headers if k == b"origin"), None)
        if path in ("/mcp", "/mcp/") and origin is None:
            scope = {**scope, "headers": [*headers, (b"origin", self.public_origin.encode())]}
            return await self.app(scope, receive, send)
        if not path.startswith("/api/") or path in NO_SANDBOX or not sandbox_origin(origin):
            return await self.app(scope, receive, send)
        cors = [
            (b"access-control-allow-origin", origin.encode("latin-1")),
            (b"vary", b"Origin"),
            (b"access-control-allow-methods", b"GET, POST, OPTIONS"),
            (b"access-control-allow-headers", b"content-type, x-ec-csrf"),
            (b"access-control-max-age", b"600"),
        ]
        if scope["method"] == "OPTIONS":
            await send({"type": "http.response.start", "status": 204, "headers": cors})
            return await send({"type": "http.response.body", "body": b""})
        rewritten = [(k, v) for k, v in headers if k != b"origin"] + [
            (b"origin", self.public_origin.encode())
        ]

        async def with_cors(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), *cors[:2]]}
            await send(message)

        return await self.app({**scope, "headers": rewritten}, receive, with_cors)


def mount(app: FastAPI, make_session: Callable[[Request], str], public_origin: str,
          guard: Callable[[str], str] = check_url) -> MCPServer:  # fmt: skip
    """/mcp (Streamable HTTP, stateless, JSON responses), POST /api/chat-session, and ChatBridge."""
    server = build_server(public_origin, guard)
    host = (urlsplit(public_origin).hostname or "").lower()
    security = TransportSecuritySettings(
        allowed_hosts=[host, f"{host}:*", "127.0.0.1:*", "localhost:*"],
        allowed_origins=[public_origin, "http://127.0.0.1:*", "http://localhost:*"],
    )
    sub = server.streamable_http_app(
        streamable_http_path="/mcp", stateless_http=True, json_response=True, transport_security=security
    )
    for route in sub.routes:  # the one /mcp route, on the app itself (a Mount at / would shadow every page)
        app.router.routes.append(route)
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(the_app):
        async with server.session_manager.run(), previous(the_app) as state:
            yield state

    app.router.lifespan_context = lifespan
    times: dict[str, list[float]] = {}

    @app.post("/api/chat-session")
    async def chat_session(request: Request) -> JSONResponse:
        peer = request.client.host if request.client else ""
        # CF-Connecting-IP only from cloudflared on this machine; from anyone else it is forgeable.
        ip = (request.headers.get("cf-connecting-ip") or peer) if peer == "127.0.0.1" else peer
        now = time.time()
        recent = [t for t in times.get(ip, []) if t > now - 3600]
        if len(recent) >= SESSIONS_PER_HOUR:
            return JSONResponse(
                {"error": "too many checkouts opened from here; try again later"}, status_code=429
            )
        times[ip] = [*recent, now]
        if len(times) > 5000:
            for old in [k for k, v in times.items() if not v or v[-1] < now - 3600]:
                times.pop(old, None)
        return JSONResponse({"token": make_session(request)})

    app.add_middleware(ChatBridge, public_origin=public_origin)
    with contextlib.suppress(Exception):
        log.info("MCP checkout widget mounted at /mcp")
    return server
