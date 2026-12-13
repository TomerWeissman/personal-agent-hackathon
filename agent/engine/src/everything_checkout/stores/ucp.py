"""Shopify's Universal Commerce Protocol route (Tomer approved, 2026-12-12), a first rung for Shopify stores.

Built from shopify.dev/docs/agents (auth-and-rate-limiting, get-started/profile, carts-and-checkout/checkout-mcp)
and ucp.dev/specification/shopping/checkout (and its MCP binding), read 2026-12-12:
- Discovery: GET https://<store>/.well-known/ucp. ucp.services["dev.ucp.shopping"] (transport "mcp", "endpoint")
  and ucp.capabilities["dev.ucp.shopping.checkout"] say a checkout can be made. One request, cached 24 h on disk,
  counted in the politeness budget.
- Checkout MCP: JSON-RPC 2.0 "tools/call" POSTed to the endpoint (Shopify: https://<shop>/api/ucp/mcp);
  create_checkout with checkout.line_items[{quantity, item.id = gid://shopify/ProductVariant/<id>}],
  checkout.buyer.email and checkout.fulfillment.methods[{type "shipping", destinations[{...}]}];
  arguments.meta["ucp-agent"].profile = our agent profile URL. The answer's result.structuredContent is the
  checkout: totals[] of {type, amount (minor units)} with types subtotal, fulfillment (shipping), tax, total;
  currency; continue_url.
- We never call complete_checkout (it needs Shopify's permission and a token): the continue_url opens in our
  warm browser and the Shopify rung's own steps run there (card typing, the page's own total, price rule,
  wrong-item guard, single press). A continue_url that isn't a card checkout hands down to the permalink rung.
- Auth tiers: anonymous (EC_UCP=1; Shopify says not for production: demo and tests only), signed (RFC 9421 with
  our Web Bot Auth key and the UCP-Agent header; ASSUMPTION: Shopify's signed tier documents ECDSA P-256 with
  Ed25519 optional for the Web Bot Auth variant, so an Ed25519 key is sent as that variant), token (a slot:
  EC_UCP_TOKEN, a Dev Dashboard JWT; Shopify then also wants Shopify-Buyer-IP).
- Rate limits: HTTP 429 (Retry-After) or a JSON-RPC "Rate limit exceeded" error count as a 429 (the store backs
  off, and two stores feed the machine-wide platform rest).

Never logs buyer data (only counts and statuses).
"""

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import os
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from everything_checkout.engine.models import Order, Prices
from everything_checkout.stores.base import CannotBuy, Staged, StopBeforePayment
from everything_checkout.stores.lookup import HEADERS, Blocked
from everything_checkout.stores.shopify import CART_HOME, Shopify

log = logging.getLogger(__name__)

WELL_KNOWN = "/.well-known/ucp"
SHOPPING = "dev.ucp.shopping"
CHECKOUT_CAPABILITY = "dev.ucp.shopping.checkout"
UCP_VERSION = "2026-08-25"
DISCOVERY_CACHE_S = 24 * 3600
PROFILE_URL = os.environ.get("EC_UCP_PROFILE_URL") or "https://everything.dativon.com/.well-known/ucp"  # ours
# Shopify fetches the profile named in every call, anonymous tier included (live check, flybyjing.com,
# 2026-12-12: 422 "UCP discovery failed" while our profile wasn't hosted yet).
PROFILE_UNREACHABLE = "Shopify couldn't read our UCP agent profile ({url}); host it first (docs/ucp-setup.md)"


def enabled(env=os.environ) -> bool:
    """The UCP rung is on only with EC_UCP=1 (anonymous tier: demo and tests), or a token for the token tier."""
    return env.get("EC_UCP") == "1" or bool(env.get("EC_UCP_TOKEN"))


def cache_dir() -> Path:
    return Path(os.environ.get("EC_LOOKUP_CACHE_DIR") or Path.home() / "ec" / "lookup-cache") / "ucp"


def checkout_endpoint(manifest: dict) -> str:
    """The MCP endpoint when the store offers UCP checkout over MCP, else ""."""
    ucp = manifest.get("ucp") if isinstance(manifest, dict) else None
    if not isinstance(ucp, dict) or CHECKOUT_CAPABILITY not in (ucp.get("capabilities") or {}):
        return ""
    service = (ucp.get("services") or {}).get(SHOPPING)
    for entry in service if isinstance(service, list) else [service]:
        if (
            isinstance(entry, dict)
            and entry.get("transport") == "mcp"
            and str(entry.get("endpoint", "")).startswith("https://")
        ):
            return entry["endpoint"]
    return ""


def discover(client: httpx.Client, origin: str, now: float | None = None) -> str:
    """The store's UCP checkout endpoint ("" when none), one request per store per 24 h (disk cache)."""
    now = time.time() if now is None else now
    host = (urlsplit(origin).hostname or "").lower()
    cached = cache_dir() / f"{host}.json"
    with contextlib.suppress(OSError, ValueError, KeyError):
        data = json.loads(cached.read_text())
        if now - data["at"] < DISCOVERY_CACHE_S:
            return data["endpoint"]
    with contextlib.suppress(Exception):  # counted in the machine-wide politeness budget, as any store visit
        from everything_checkout.politeness import VisitBudget

        VisitBudget().record_visit(host)
    answer = client.get(origin.rstrip("/") + WELL_KNOWN)
    if answer.status_code in (403, 429):
        raise Blocked(answer.status_code, WELL_KNOWN, plain=True)
    endpoint = ""
    if answer.status_code == 200:
        with contextlib.suppress(ValueError):
            endpoint = checkout_endpoint(answer.json())
    with contextlib.suppress(OSError):
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_text(json.dumps({"at": now, "endpoint": endpoint}))
    return endpoint


def destination(buyer) -> dict:
    return {"first_name": buyer.first_name, "last_name": buyer.last_name, "street_address": buyer.line1,
            "extended_address": buyer.line2, "address_locality": buyer.city, "address_region": buyer.state,
            "postal_code": buyer.zip, "address_country": buyer.country or "US"}  # fmt: skip


def create_arguments(order: Order, variant_id: str, profile: str = PROFILE_URL) -> dict:
    return {
        "meta": {"ucp-agent": {"profile": profile}, "idempotency-key": str(uuid.uuid4())},
        "checkout": {
            "currency": "USD",
            "line_items": [
                {"quantity": order.quantity, "item": {"id": f"gid://shopify/ProductVariant/{variant_id}"}}
            ],
            "buyer": {"email": order.buyer.email},
            "fulfillment": {"methods": [{"type": "shipping", "destinations": [destination(order.buyer)]}]},
        },
    }


def prices_from(checkout: dict) -> Prices:
    """The store's own totals (minor units): subtotal, fulfillment (shipping), tax, total."""
    found: dict[str, int] = {}
    for entry in checkout.get("totals") or []:
        with contextlib.suppress(TypeError, ValueError, KeyError):
            found.setdefault(str(entry["type"]), int(entry["amount"]))
    return Prices(found.get("subtotal"), found.get("fulfillment"), found.get("tax"), found.get("total"),
                  str(checkout.get("currency") or "USD"), source="api")  # fmt: skip


class Mcp:
    """The store's Checkout MCP, one JSON-RPC call at a time, with the tier's headers."""

    def __init__(self, client: httpx.Client, endpoint: str, signer=None, token: str = "", buyer_ip: str = ""):
        self.client, self.endpoint, self.signer, self.token, self.buyer_ip = (
            client,
            endpoint,
            signer,
            token,
            buyer_ip,
        )

    def headers(self, body: bytes) -> dict[str, str]:
        out = {"Content-Type": "application/json"}
        if self.token:  # the token tier (a slot until Tomer signs up)
            out["Authorization"] = f"Bearer {self.token}"
            if self.buyer_ip:
                out["Shopify-Buyer-IP"] = self.buyer_ip
            return out
        if (
            self.signer is not None
        ):  # the signed tier (RFC 9421 over the request; UCP-Agent names our profile)
            out.update(signed_headers(self.signer, self.endpoint, body))
        return out

    def call(self, tool: str, arguments: dict) -> dict:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": tool, "arguments": arguments}}).encode()  # fmt: skip
        answer = self.client.post(self.endpoint, content=body, headers=self.headers(body))
        if answer.status_code in (403, 429):
            raise Blocked(answer.status_code, f"its UCP {tool}", plain=True)
        try:
            data = answer.json()
        except ValueError:
            raise StopBeforePayment(f"the store's UCP {tool} answered {answer.status_code}") from None
        error = data.get("error") if isinstance(data, dict) else None
        if error:
            if "rate limit" in str(error.get("message", "")).lower():
                raise Blocked(429, f"its UCP {tool}", plain=True)
            words = f"{error.get('message', '')} {error.get('data', '')}"
            if "discovery failed" in words.lower():
                raise StopBeforePayment(PROFILE_UNREACHABLE.format(url=PROFILE_URL))
            raise StopBeforePayment(f"the store's UCP {tool} refused: {str(error.get('message', ''))[:80]}")
        result = (data.get("result") or {}) if isinstance(data, dict) else {}
        content = result.get("structuredContent")
        if not isinstance(content, dict):
            raise StopBeforePayment(f"the store's UCP {tool} gave no checkout")
        return content


def signed_headers(signer, url: str, body: bytes) -> dict[str, str]:
    """UCP's request signature (RFC 9421): @method @authority @path ucp-agent content-digest content-type, keyed
    by our profile's key. Sent as the Web Bot Auth variant (Signature-Agent) with our Ed25519 key."""
    from everything_checkout.engine import web_bot_auth as wba

    digest = f"sha-256=:{base64.b64encode(hashlib.sha256(body).digest()).decode()}:"
    agent = f'profile="{PROFILE_URL}"'
    parts = urlsplit(url)
    created = int(time.time())
    components = ('"@method"', '"@authority"', '"@path"', '"ucp-agent"', '"content-digest"', '"content-type"')
    params = wba.signature_params(components, [("created", created), ("expires", created + wba.LIFETIME_S),
                                               ("keyid", signer.keyid), ("tag", wba.TAG)])  # fmt: skip
    lines = [('"@method"', "POST"), ('"@authority"', wba.authority(url)), ('"@path"', parts.path or "/"),
             ('"ucp-agent"', agent), ('"content-digest"', digest), ('"content-type"', "application/json")]  # fmt: skip
    signature = base64.b64encode(signer.private.sign(wba.signature_base(lines, params))).decode()
    return {"UCP-Agent": agent, "Content-Digest": digest, "Signature-Agent": signer.agent_header,
            "Signature-Input": f"sig1={params}", "Signature": f"sig1=:{signature}:"}  # fmt: skip


class Ucp(Shopify):
    """A Shopify store's UCP checkout: totals from the store, then its continue_url in the warm browser, where the
    Shopify rung's own steps run. Anything unexpected hands down to the permalink rung (before any card)."""

    name = "ucp"
    open_stage = "open the UCP checkout (continue_url)"
    client_factory = None  # tests: a callable returning an httpx.Client
    signer = None

    def _client(self) -> httpx.Client:
        if self.client_factory is not None:
            return self.client_factory()
        return httpx.Client(headers=HEADERS, timeout=10, follow_redirects=False)

    async def _checkout_url(self, order: Order, variant, run) -> str:
        if not enabled():
            raise StopBeforePayment("the UCP route is off (EC_UCP)")
        origin = order.product.origin

        def make() -> tuple[dict, str]:
            client = self._client()
            try:
                endpoint = discover(client, origin)
                if not endpoint:
                    raise StopBeforePayment("the store offers no UCP checkout")
                mcp = Mcp(client, endpoint, self.signer, os.environ.get("EC_UCP_TOKEN", ""))
                return mcp.call("create_checkout", create_arguments(order, variant.id)), endpoint
            finally:
                client.close()

        async with run.stage("UCP checkout (store totals)"):
            checkout, _ = await asyncio.to_thread(make)
        prices = prices_from(checkout)
        self.ucp_prices = prices
        if prices.complete() and run.on_prices:
            run.on_prices(prices)  # the store's own full price, before any page loads
        target = str(checkout.get("continue_url") or "")
        if not target.startswith("https://"):
            raise StopBeforePayment("the UCP checkout gave no continue_url")
        log.info(
            "ucp checkout made (status %s, %d totals)",
            checkout.get("status"),
            len(checkout.get("totals") or []),
        )
        return target

    async def open_checkout(self, browser, order: Order, run, recipe: dict) -> Staged:
        self.ucp_prices = Prices()
        try:
            staged = await super().open_checkout(browser, order, run, recipe)
        except CannotBuy as error:
            if str(error) == CART_HOME:  # the continue_url didn't land on a checkout: the permalink rung next
                raise StopBeforePayment("the UCP continue_url didn't open a checkout") from None
            raise
        api, page = self.ucp_prices.total_cents, staged.prices.total_cents
        if api is not None and page is not None and api != page:
            run.note(f"UCP total {api} and the checkout page's {page} differ; the page's is used")
        return staged
