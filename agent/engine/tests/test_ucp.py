"""Shopify's UCP route (stores/ucp.py), offline: a fake /.well-known/ucp and a fake Checkout MCP (httpx
MockTransport), a fake browser page. No store, no network."""

import asyncio
import contextlib
import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from everything_checkout.engine import runner as runner_mod
from everything_checkout.engine.models import Buyer, Order, Product, Variant
from everything_checkout.stores import ucp
from everything_checkout.stores.base import CannotBuy, StopBeforePayment
from everything_checkout.stores.lookup import Blocked
from everything_checkout.stores.shopify import CART_HOME, Shopify

SHOP = "https://shop.example-store.com"
MANIFEST = {"ucp": {"version": "2026-08-25",
                    "services": {"dev.ucp.shopping": {"transport": "mcp", "endpoint": f"{SHOP}/api/ucp/mcp",
                                                       "version": "2026-08-25"}},
                    "capabilities": {"dev.ucp.shopping.checkout": {"version": "2026-08-25"}}}}  # fmt: skip
CHECKOUT = {"id": "chk_1", "status": "incomplete", "currency": "USD",
            "continue_url": f"{SHOP}/checkouts/cn/abc123",
            "totals": [{"type": "subtotal", "amount": 1500}, {"type": "fulfillment", "amount": 799,
                       "display_text": "Shipping"}, {"type": "tax", "amount": 216}, {"type": "total", "amount": 2515}]}  # fmt: skip
BUYER = Buyer("a@b.co", "Test Buyer", "2175550123", "100 N Main St", "Springfield", "IL", "62701")


@pytest.fixture(autouse=True)
def private_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("EC_LOOKUP_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("EC_UCP", "1")


def _order():
    product = Product(f"{SHOP}/products/mug", "shopify", "Mug", "shop.example-store.com", 1500,
                      variants=[Variant("4242", "Default", 1500, True, {})])  # fmt: skip
    return Order(product, product.variants[0], 2, BUYER)


def fake(manifest=MANIFEST, mcp=None, seen=None):
    seen = seen if seen is not None else []

    def handle(request):
        seen.append((request.method, request.url.path, request.headers, request.content))
        if request.url.path == "/.well-known/ucp":
            return httpx.Response(200, json=manifest) if manifest else httpx.Response(404)
        if request.url.path == "/api/ucp/mcp":
            return mcp(request) if mcp else httpx.Response(200, json={"jsonrpc": "2.0", "id": 1,
                                                                      "result": {"structuredContent": CHECKOUT}})  # fmt: skip
        return httpx.Response(404)

    return lambda: httpx.Client(transport=httpx.MockTransport(handle)), seen


def test_discovery_yes_no_and_cached():
    factory, seen = fake()
    assert ucp.discover(factory(), SHOP) == f"{SHOP}/api/ucp/mcp"
    assert ucp.discover(factory(), SHOP) == f"{SHOP}/api/ucp/mcp"
    assert len(seen) == 1  # one request per store per 24 h
    no_checkout = {"ucp": {"services": MANIFEST["ucp"]["services"], "capabilities": {}}}
    factory, _ = fake(manifest=no_checkout)
    assert ucp.discover(factory(), "https://other.example-store.com") == ""
    factory, _ = fake(manifest=None)
    assert ucp.discover(factory(), "https://third.example-store.com") == ""


def test_create_checkout_reads_the_stores_totals():
    factory, seen = fake()
    mcp = ucp.Mcp(factory(), f"{SHOP}/api/ucp/mcp")
    checkout = mcp.call("create_checkout", ucp.create_arguments(_order(), "4242"))
    prices = ucp.prices_from(checkout)
    assert (prices.subtotal_cents, prices.shipping_cents, prices.tax_cents, prices.total_cents) == (
        1500,
        799,
        216,
        2515,
    )
    assert prices.source == "api"  # never a real order's Pay check (the page's own total is)
    sent = json.loads(seen[-1][3])
    assert sent["method"] == "tools/call" and sent["params"]["name"] == "create_checkout"
    args = sent["params"]["arguments"]
    assert args["meta"]["ucp-agent"]["profile"] == ucp.PROFILE_URL
    item = args["checkout"]["line_items"][0]
    assert item == {"quantity": 2, "item": {"id": "gid://shopify/ProductVariant/4242"}}
    dest = args["checkout"]["fulfillment"]["methods"][0]["destinations"][0]
    assert dest["postal_code"] == "62701" and dest["address_country"] == "US"
    assert "Authorization" not in seen[-1][2] and "signature" not in seen[-1][2]  # anonymous tier


def test_rate_limits_are_429s():
    def http_429(request):
        return httpx.Response(429, headers={"Retry-After": "30"})

    def rpc_limit(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": {"code": -32000,
                              "message": "Rate limit exceeded", "data": "retry after 30 seconds"}})  # fmt: skip

    for answer in (http_429, rpc_limit):
        factory, _ = fake(mcp=answer)
        with pytest.raises(Blocked) as caught:
            ucp.Mcp(factory(), f"{SHOP}/api/ucp/mcp").call("create_checkout", {})
        assert caught.value.status == 429 and caught.value.plain


def test_token_and_signed_tier_headers(tmp_path):
    mcp = ucp.Mcp(None, f"{SHOP}/api/ucp/mcp", token="jwt-from-dev-dashboard", buyer_ip="203.0.113.7")
    headers = mcp.headers(b"{}")
    assert (
        headers["Authorization"] == "Bearer jwt-from-dev-dashboard"
        and headers["Shopify-Buyer-IP"] == "203.0.113.7"
    )
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from everything_checkout.engine.web_bot_auth import Signer

    signer = Signer(Ed25519PrivateKey.generate(), "https://everything.dativon.com")
    signed = ucp.Mcp(None, f"{SHOP}/api/ucp/mcp", signer=signer).headers(b'{"a":1}')
    assert signed["UCP-Agent"] == f'profile="{ucp.PROFILE_URL}"'
    assert signed["Content-Digest"].startswith("sha-256=:") and signed["Signature"].startswith("sig1=:")
    assert (
        '"@method" "@authority" "@path" "ucp-agent" "content-digest" "content-type"'
        in signed["Signature-Input"]
    )


class Run:
    def __init__(self):
        self.shown, self.notes = [], []

    def on_prices(self, prices):
        self.shown.append(prices)

    @contextlib.asynccontextmanager
    async def stage(self, _name):
        yield

    def note(self, text):
        self.notes.append(text)


def test_continue_url_is_opened_in_the_browser_with_the_stores_price_shown_first():
    factory, _ = fake()
    handler = ucp.Ucp()
    handler.client_factory = factory
    opened = []

    class Page:
        async def goto(self, url, **_k):
            opened.append(url)
            raise RuntimeError("stop here")

        def on(self, *_a):
            pass

    class Browser:
        async def new_page(self, **_k):
            return Page()

    run = Run()
    with pytest.raises(RuntimeError, match="stop here"):
        asyncio.run(handler.open_checkout(Browser(), _order(), run, {}))
    assert opened == [CHECKOUT["continue_url"]]
    assert run.shown and run.shown[0].total_cents == 2515  # the store's own full price, before the page loads


def test_no_ucp_checkout_or_a_continue_url_that_isnt_a_checkout_hands_down(monkeypatch):
    factory, _ = fake(manifest={"ucp": {"capabilities": {}}})
    handler = ucp.Ucp()
    handler.client_factory = factory
    with pytest.raises(StopBeforePayment, match="no UCP checkout"):
        asyncio.run(handler._checkout_url(_order(), _order().variant, Run()))

    async def lands_home(self, browser, order, run, recipe):
        raise CannotBuy(CART_HOME)

    monkeypatch.setattr(Shopify, "open_checkout", lands_home)
    with pytest.raises(StopBeforePayment, match="continue_url didn't open a checkout"):
        asyncio.run(ucp.Ucp().open_checkout(None, _order(), Run(), {}))  # the permalink rung goes next


def test_the_ucp_rung_is_first_for_shopify_only_when_on(monkeypatch):
    assert runner_mod.methods_for("shopify", {})[:2] == ["ucp", "shopify"]
    assert "ucp" not in runner_mod.methods_for("woocommerce", {})
    monkeypatch.delenv("EC_UCP")
    assert runner_mod.methods_for("shopify", {})[0] == "shopify"
    with pytest.raises(StopBeforePayment, match="off"):
        asyncio.run(ucp.Ucp()._checkout_url(_order(), _order().variant, Run()))


def test_the_agent_profile_and_where_it_is_served(tmp_path, monkeypatch):
    bin_dir = Path(__file__).parents[1] / "bin"

    def load(name):
        spec = importlib.util.spec_from_file_location(name, bin_dir / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    profile_tool, key_tool = load("ucp_profile"), load("wba_key")
    home = tmp_path / "web-bot-auth"
    key_tool.create(home)
    written = json.loads(profile_tool.write(home).read_text())
    assert written["ucp"]["capabilities"]["dev.ucp.shopping.checkout"] == [{"version": "2026-08-25"}]
    assert written["keys"][0]["kty"] == "OKP" and "d" not in written["keys"][0]
    from tests.test_landing import _site  # served by the landing instance (the old 8899 server is gone)

    monkeypatch.delenv("EC_UCP", raising=False)  # the landing page refuses to start with UCP on
    monkeypatch.delenv("EC_UCP_TOKEN", raising=False)

    client, _ = _site(tmp_path / "site", EC_WELL_KNOWN_DIR=str(home / "public"))
    answer = client.get("/.well-known/ucp")
    assert answer.status_code == 200 and answer.headers["content-type"] == "application/json"
    assert answer.json() == written


def test_shopify_not_reading_our_profile_says_so():
    """Live check, flybyjing.com, 2026-12-12: create_checkout answered 422 "UCP discovery failed" while our agent
    profile wasn't hosted; the run handed down to the cart link (dry run ok)."""

    def refused(request):
        return httpx.Response(422, json={"jsonrpc": "2.0", "id": 1,
                                         "error": {"code": -32000, "message": "UCP discovery failed"}})  # fmt: skip

    factory, _ = fake(mcp=refused)
    with pytest.raises(StopBeforePayment, match="couldn't read our UCP agent profile"):
        ucp.Mcp(factory(), f"{SHOP}/api/ucp/mcp").call("create_checkout", {})
