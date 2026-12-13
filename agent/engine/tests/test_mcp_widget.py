"""The in-chat checkout (widget/mcp_widget.py): the MCP server's tool schema and results, look validation, the
SSRF guard, the ui:// resource (HTML and CSP), the cross-origin bridge, and the card going only into the
/api/pay body. Everything over a TestClient: no host, no store."""

import json
import re
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from everything_checkout.widget import mcp_widget
from everything_checkout.widget.mcp_widget import WIDGET_URI, Look, look_dict, sandbox_origin

ORIGIN = "https://everything.dativon.com"
PRODUCT = "https://shop.example.com/products/sticker"  # never visited
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
           "Host": "everything.dativon.com"}  # fmt: skip


def make_app():
    app = FastAPI()

    @app.middleware("http")
    async def guard(request, call_next):  # the widget app's same-origin rule for every non-GET
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("origin") != ORIGIN:
            from fastapi.responses import JSONResponse

            return JSONResponse({"error": "cross-site request refused"}, status_code=403)
        return await call_next(request)

    @app.post("/api/lookup")
    async def lookup(request: Request):  # stand-in for the real endpoint
        return {"ok": True, "csrf": request.headers.get("x-ec-csrf")}

    mcp_widget.mount(app, make_session=lambda request: "session-token", public_origin=ORIGIN)
    return app


@pytest.fixture
def client():
    with TestClient(make_app(), base_url=ORIGIN) as c:
        yield c


def rpc(client, method, params=None, id_=1, headers=None):
    body = {"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}
    answer = client.post("/mcp", content=json.dumps(body), headers={**HEADERS, **(headers or {})})
    assert answer.status_code == 200, answer.text
    return answer.json()


def init(client):
    return rpc(client, "initialize", {"protocolVersion": "2025-11-25", "clientInfo": {"name": "t", "version": "1"},
               "capabilities": {"extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}}}})  # fmt: skip


def test_initialize_and_tool_schema(client):
    assert init(client)["result"]["serverInfo"]["name"] == "everything-checkout"
    tools = rpc(client, "tools/list", id_=2)["result"]["tools"]
    assert [t["name"] for t in tools] == ["show_checkout"]
    tool = tools[0]
    assert tool["_meta"]["ui"]["resourceUri"] == WIDGET_URI
    assert tool["annotations"]["readOnlyHint"] is True and tool["annotations"]["destructiveHint"] is False
    assert tool["annotations"]["openWorldHint"] is True
    assert set(tool["outputSchema"]["properties"]) == {"product_url", "checkout_link", "look", "error"}
    schema = tool["inputSchema"]
    assert schema["required"] == ["product_url"]
    look = json.dumps(schema)
    for name in ("theme", "accent", "radius", "font", "density", "label", "brand"):
        assert f'"{name}"' in look


def call(client, arguments):
    return rpc(client, "tools/call", {"name": "show_checkout", "arguments": arguments}, id_=3)["result"]


def test_tool_returns_text_and_validated_data(client):
    result = call(client, {"product_url": PRODUCT, "look": {"theme": "dark", "accent": "7C5CF0", "label": "Buy now",
                                                             "font": "comic", "brand": "<b>x</b>", "radius": 99}})  # fmt: skip
    assert result["content"][0]["type"] == "text" and "dry run" in result["content"][0]["text"]
    data = result["structuredContent"]
    assert data["product_url"] == PRODUCT and data["error"] is None
    assert data["look"] == {"theme": "dark", "label": "Buy now", "accent": "7c5cf0", "accent_ink": "#ffffff"}
    # Hosts without a widget (Gemini): one line with the store and the same checkout as a /checkout link.
    link = (
        ORIGIN
        + "/checkout?"
        + urlencode({"link": PRODUCT, "theme": "dark", "accent": "7c5cf0", "label": "Buy now"})
    )
    assert data["checkout_link"] == link
    text = result["content"][0]["text"]
    assert "shop.example.com" in text and text.endswith(link)
    assert "comic" not in text and "<b>" not in text and "99" not in text
    text = json.dumps(result)
    assert "4242" not in text and "card" not in json.dumps(result["structuredContent"]).lower()


@pytest.mark.parametrize("bad", ["http://shop.example.com/p", "https://127.0.0.1/admin", "https://localhost/x",
                                 "javascript:alert(1)", "https://user@shop.example.com/p"])  # fmt: skip
def test_ssrf_guard_refuses_the_link(client, bad):
    result = call(client, {"product_url": bad})
    assert result["structuredContent"]["error"] and result["structuredContent"]["product_url"] is None
    assert result["structuredContent"]["checkout_link"] is None
    assert bad not in json.dumps(result["structuredContent"])


def test_look_validation_reuses_link_page():
    assert look_dict(None) == {}
    assert look_dict(Look(theme="light", radius=0, density="compact")) == {"theme": "light", "density": "compact",
                                                                            "radius": 0}  # fmt: skip
    assert look_dict(Look(accent="#123456", label="https://evil.example", theme="neon")) == {}


def test_widget_resource_html_and_csp(client):
    contents = rpc(client, "resources/read", {"uri": WIDGET_URI}, id_=4)["result"]["contents"]
    assert len(contents) == 1
    item = contents[0]
    assert item["mimeType"] == "text/html;profile=mcp-app"
    assert item["_meta"]["ui"]["csp"] == {"connectDomains": [ORIGIN]}
    html = item["text"]
    assert "Everything Checkout" in html and "Dry run" in html
    assert 'value="4242' in html or "4242 4242 4242 4242" in html  # the test card is prefilled by the widget
    assert "/watch.js" not in html and 'src="http' not in html  # no live view, no outside scripts
    assert re.search(
        r'<div class="r" hidden aria-hidden="true" style="display:none">\s*<div class="c"><label for="link">',
        html,
    )
    assert "window.EC_BASE + path" in html and "window.EC_BASE + '/api/events" in html
    assert "ui/initialize" in html and "ui/notifications/initialized" in html


def test_cross_origin_bridge(client):
    sandbox = "https://abc123.claudemcpcontent.com"
    pre = client.options("/api/lookup", headers={"Origin": sandbox, "Access-Control-Request-Method": "POST"})
    assert pre.status_code == 204 and pre.headers["access-control-allow-origin"] == sandbox
    assert "x-ec-csrf" in pre.headers["access-control-allow-headers"]
    answer = client.post("/api/lookup", json={}, headers={"Origin": sandbox, "X-EC-CSRF": "tok"})
    assert answer.status_code == 200 and answer.headers["access-control-allow-origin"] == sandbox
    evil = client.post("/api/lookup", json={}, headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403 and "access-control-allow-origin" not in evil.headers
    session = client.post("/api/chat-session", json={}, headers={"Origin": sandbox})
    assert session.json() == {"token": "session-token"}


@pytest.mark.parametrize(
    "origin,ok",
    [("https://x.claudemcpcontent.com", True), ("https://a.web-sandbox.oaiusercontent.com", True), ("null", False),
     ("http://x.claudemcpcontent.com", False), ("https://claudemcpcontent.com.evil.com", False), (None, False),
     ("https://evil.example", False)],
)  # fmt: skip
def test_sandbox_origins(origin, ok):
    assert sandbox_origin(origin) is ok


def test_mcp_from_a_browser_page_elsewhere_is_refused(client):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    answer = client.post(
        "/mcp", content=json.dumps(body), headers={**HEADERS, "Origin": "https://evil.example"}
    )
    assert answer.status_code in (403, 421)


def test_the_card_goes_only_in_the_pay_body():
    """In the widget's scripts the card boxes are read only for the /api/pay body (and the test-card check);
    the bridge and the label script never touch them and make no request but /api/chat-session."""
    html = mcp_widget.widget_html(ORIGIN)
    widget_js = re.search(r'<script type="text/plain" id="ec-widget-js">(.*?)</script>', html, re.S).group(1)
    reads = [m.start() for m in re.finditer(r"\$\('(cn|ex|cv)'\)\.value(?!\s*=)", widget_js)]
    sends = [i for i in reads if "post('/api/pay'" in widget_js[max(0, i - 300) : i]]
    checks = [i for i in reads if "TEST.has(" in widget_js[max(0, i - 40) : i + 120]]
    assert len(sends) == 3 and set(reads) == set(sends) | set(checks)
    paths = re.findall(r"post\('([^']+)'", widget_js)
    assert paths and all(p.startswith("/api/") for p in paths)
    bridge = (mcp_widget.STATIC / "chat-widget-bridge.js").read_text()
    code = "\n".join(line for line in bridge.splitlines() if not line.lstrip().startswith("//"))
    assert re.findall(r"fetch\(([^,]+),", code) == ["BASE + '/api/chat-session'"]
    for field in ("'cn'", "'ex'", "'cv'", "#cn", "#ex", "#cv"):
        assert field not in code
    assert "postMessage(message, '*')" in code  # JSON-RPC to the host only: handshake, size, never card data


def test_checkout_link_builder_uses_only_validated_values():
    from everything_checkout.widget import link_page

    look = link_page.parse_look(
        {"theme": "dark", "radius": "0", "fields": "noemail", "label": "<x>", "font": "comic"}
    )
    url = link_page.checkout_url(ORIGIN + "/", PRODUCT, look)
    assert url == ORIGIN + "/checkout?" + urlencode(
        {"link": PRODUCT, "theme": "dark", "radius": "0", "fields": "noemail"}
    )


def test_chatgpt_widget_origin_is_allowed():
    import hashlib

    digest = hashlib.sha256((ORIGIN + "/mcp").encode()).hexdigest()[:32]
    assert sandbox_origin(f"https://mcp-endpoint-{digest}.web-sandbox.oaiusercontent.com")


def test_tool_description_is_neutral():
    """Findings 29: no store sizes, no platform rules, nothing about who blocks automated checkouts."""
    import inspect

    from everything_checkout.widget import mcp_widget

    source = inspect.getsource(mcp_widget)
    start = source.index('"Show the Everything Checkout widget for one product')
    described = source[start : source.index("Never ask for or repeat card details", start)]
    for word in ("Shopify", "WooCommerce", "small or mid-size", "block automated", "Amazon"):
        assert word not in described
