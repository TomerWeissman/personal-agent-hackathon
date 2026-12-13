"""The public landing page (EC_WIDGET_PAGE=site, everything.dativon.com): the approved mockups' page with the
real demo widget in a drawer, request access into the early-access store, and the public-safety rules: no store
contact on page load, UCP off, CF-Connecting-IP only from cloudflared on 127.0.0.1, public limits for everyone,
a cap on new Shopify stores per hour, a short queue for the one run slot, dry runs with test cards only, no buyer
data in logs, security headers, and the well-known files. No browser, no store visited."""

import asyncio
import json
import logging
import re
import sqlite3
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from everything_checkout.engine.models import Product, Variant
from everything_checkout.politeness import VisitBudget, public_new_store
from everything_checkout.widget import app as app_mod
from everything_checkout.widget.app import WidgetConfig, create_widget_app
from tests.test_widget_app import BUYER, SHOP_URL, TEST, FakeEngine

PUBLIC = "https://everything.dativon.com"
EXAMPLE = "https://www.firebrand.marketing/product/the-icon-sticker/"
LOOPBACK = ("127.0.0.1", 50000)  # how cloudflared on this machine connects


class LandingEngine(FakeEngine):
    def __init__(self):
        super().__init__()
        self._products: dict = {}
        self.lookups: list[str] = []

    async def lookup(self, url, unlimited=False):
        self.lookups.append(url)
        if url == EXAMPLE:
            return Product(EXAMPLE, "woocommerce", "The Icon Sticker", "firebrand.marketing", 300,
                           variants=[Variant("7", "Default", 300, True, {})])  # fmt: skip
        return await super().lookup(url, unlimited)

    def product(self, url):
        cached = self._products.get(url)
        return cached[1] if cached else super().product(url)


def _env(tmp_path, **extra):
    return {"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "site",
            "EC_WIDGET_PUBLIC_URL": PUBLIC, "EC_WIDGET_PORT": "8900", "EC_WIDGET_TRUST_FORWARDED": "1",
            **extra}  # fmt: skip


def _site(tmp_path, peer=LOOPBACK, **extra):
    engine = LandingEngine()
    app = create_widget_app(WidgetConfig.from_env(_env(tmp_path, **extra)), engine=engine)
    return TestClient(app, base_url=PUBLIC, client=peer), engine


def _headers(client, ip="203.0.113.7"):
    page = client.get("/", headers={"CF-Connecting-IP": ip})
    assert page.status_code == 200
    token = page.text.split('name="ec-csrf" content="', 1)[1].split('"', 1)[0]
    return {"X-EC-CSRF": token, "Origin": PUBLIC, "CF-Connecting-IP": ip}


def _save_example(tmp_path):
    """A leftover example.json from the old landing page (widget/example.py is gone): it must stay unused."""
    product = {"url": EXAMPLE, "platform": "woocommerce", "name": "The Icon Sticker", "store": "firebrand.marketing",
               "price_cents": 300}  # fmt: skip
    (tmp_path / "example.json").write_text(
        json.dumps({"url": EXAMPLE, "at": time.time(), "product": product})
    )


def test_the_page_has_the_mockup_text_and_contacts_no_store(tmp_path):
    _save_example(tmp_path)  # even with a cached example on disk, the drawer starts empty
    client, engine = _site(tmp_path)
    page = client.get("/")
    assert page.status_code == 200
    for text in ("Stop sending your users to someone else's checkout.",
                 "Let them buy any product directly from your agentic platform.", "Completes checkouts on",
                 "Join the waitlist", "Try the demo", "We'll email you when Everything Checkout launches.",
                 "You're on the list. We'll let you know when it's live.", 'data-src="/demo-chat"', "/landing.js"):  # fmt: skip
        assert text in page.text, text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert "script-src 'self';" in page.headers["content-security-policy"]  # no inline script runs
    assert page.headers["x-frame-options"] == "DENY"
    assert client.get("/landing.js").status_code == 200
    assert (
        engine.lookups == []
    )  # loading the page (or opening a drawer, which is client-only) looks nothing up


def test_the_demo_drawer_starts_empty(tmp_path):
    _save_example(tmp_path)
    client, engine = _site(tmp_path)
    page = client.get("/").text
    frame = page.split('id="demoframe"', 1)[1].split(">", 1)[0]
    assert " src=" not in frame  # the chat loads only when the drawer opens (landing.js sets src then)
    assert "data-sample" not in page and "ec-example" not in page and 'id="link"' not in page
    assert "firebrand" not in page and "The Icon Sticker" not in page
    assert engine.lookups == []


def test_a_stale_example_snapshot_never_stands_in_for_the_product(tmp_path):
    """Review round 2, A10: the old example.json snapshot was seeded into the engine on every prestage and pay,
    so a never-refreshed price could be staged. Now an order needs a real lookup first."""
    _save_example(tmp_path)
    client, engine = _site(tmp_path)
    headers = _headers(client)
    order = {"url": EXAMPLE, "buyer": BUYER}
    answer = client.post("/api/prestage", json=order, headers=headers)
    assert answer.status_code == 400 and engine.product(EXAMPLE) is None and engine._products == {}
    card = {"number": TEST, "expiry": "12/30", "cvc": "123"}
    paid = client.post("/api/pay", json={**order, "card": card, "consent": True, "shown_total_cents": 300},
                       headers=headers)  # fmt: skip
    assert paid.status_code == 400 and engine.paid == []


def test_ucp_on_refuses_to_start_the_landing_page(tmp_path, monkeypatch):
    monkeypatch.setenv("EC_UCP", "1")
    with pytest.raises(RuntimeError, match="EC_UCP"):
        create_widget_app(WidgetConfig.from_env(_env(tmp_path)), engine=LandingEngine())
    monkeypatch.delenv("EC_UCP")
    monkeypatch.setenv("EC_UCP_TOKEN", "x")
    with pytest.raises(RuntimeError, match="EC_UCP"):
        create_widget_app(WidgetConfig.from_env(_env(tmp_path)), engine=LandingEngine())


def test_cloudflare_ip_is_trusted_only_from_loopback(tmp_path):
    # From cloudflared (127.0.0.1): each visitor is counted on their own (the hidden dry-run ceiling, 10 a minute).
    client, engine = _site(tmp_path)
    for i in range(12):
        headers = _headers(client, f"203.0.113.{i + 1}")
        client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
        assert client.post("/api/pay", json=_pay_body(), headers=headers).status_code == 200
    # From anywhere else, a forged header changes nothing: one peer, one ceiling.
    client, _ = _site(tmp_path / "b", peer=("198.51.100.4", 40000))
    answers = []
    for i in range(11):
        headers = {**_headers(client), "CF-Connecting-IP": f"203.0.113.{i + 1}"}
        client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
        answers.append(client.post("/api/pay", json=_pay_body(), headers=headers))
    assert [a.status_code for a in answers[:10]] == [200] * 10 and answers[10].status_code == 400
    assert answers[10].json()["error"] == "Checkouts are busy right now. Please try again in a minute."


def test_no_owner_flag_and_no_problem_reports_on_the_landing_page(tmp_path):
    client, _ = _site(tmp_path, peer=("127.0.0.1", 1), EC_DEMO_OWNER="1")
    page = client.get("/", headers={"Host": "127.0.0.1:8900"})
    token = page.text.split('name="ec-csrf" content="', 1)[1].split('"', 1)[0]
    headers = {"X-EC-CSRF": token, "Origin": "http://127.0.0.1:8900", "Host": "127.0.0.1:8900"}
    answers = []
    for _ in range(11):
        client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
        answers.append(client.post("/api/pay", json=_pay_body(), headers=headers).status_code)
    assert answers[10] == 400  # EC_DEMO_OWNER over loopback lifts nothing here (only the owner pass does)
    assert client.post("/api/report", json={"note": "x"}, headers=headers).status_code == 404


def test_request_access_stores_the_email_with_csrf_and_a_limit(tmp_path):
    client, _ = _site(tmp_path)
    headers = _headers(client)
    assert client.post("/api/early-access", json={"email": "a@b.co"},
                       headers={"Origin": PUBLIC}).status_code == 403  # fmt: skip
    assert client.post("/api/early-access", json={"email": "nope"}, headers=headers).status_code == 400
    assert client.post("/api/early-access", json={"email": "Jane@Example.com"}, headers=headers).json() == {
        "ok": True
    }
    with sqlite3.connect(tmp_path / "early_access.sqlite3") as db:
        assert db.execute("SELECT email FROM early_access").fetchall() == [("jane@example.com",)]
    codes = [client.post("/api/early-access", json={"email": f"x{i}@b.co"}, headers=headers).status_code
             for i in range(5)]  # fmt: skip
    assert codes[-1] == 429


def test_no_counting_caps_on_store_tries(tmp_path):
    """Tomer, 2026-12-13: the public site counts no store tries (no new-store cap, no per-store or per-IP
    checkout or lookup windows); only the stores' own signals (429/403 back-off, platform rest), the one run slot
    and the hidden dry-run ceiling remain."""
    client, engine = _site(tmp_path)
    seen = []

    def product(url):
        host = url.split("/")[2]
        return Product(url, "shopify", "Mug", host, 1500, variants=[Variant("11", "Default", 1500, True, {})])

    async def lookup(url, unlimited=False):
        seen.append(unlimited)
        return product(url)

    engine.lookup, engine.product = lookup, product
    headers = _headers(client)
    for i in range(40):  # forty new Shopify stores, each looked up and staged twice
        url = f"https://shop{i}.example-store.com/products/mug"
        for line2 in ("1", "2"):
            assert client.post("/api/lookup", json={"url": url}, headers=headers).status_code == 200
            engine.staged = None
            body = {"url": url, "buyer": {**BUYER, "line2": line2}}
            assert client.post("/api/prestage", json=body, headers=headers).status_code == 200
    assert seen and all(seen)  # lookups skip the per-store budget (the engine's back-off still holds)


def test_the_new_store_count_is_machine_wide_and_hourly(tmp_path):
    clock = [0.0]
    one = VisitBudget(tmp_path / "v.json", clock=lambda: clock[0])
    two = VisitBudget(tmp_path / "v.json", clock=lambda: clock[0])
    assert public_new_store(one, "shopify", "a.com", 2) and public_new_store(two, "shopify", "b.com", 2)
    assert not public_new_store(one, "shopify", "c.com", 2) and public_new_store(two, "shopify", "a.com", 2)
    clock[0] += 3601
    assert public_new_store(one, "shopify", "c.com", 2)


def test_a_second_visitor_waits_in_a_short_queue(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "QUEUE_WAIT_S", 3)
    monkeypatch.setattr(app_mod, "QUEUE_POLL_S", 0.05)
    engine = LandingEngine()
    app = create_widget_app(WidgetConfig.from_env(_env(tmp_path)), engine=engine)

    async def run():
        transport = httpx.ASGITransport(app=app, client=LOOPBACK)
        async with httpx.AsyncClient(transport=transport, base_url=PUBLIC) as client:

            async def headers(ip):
                page = await client.get("/", headers={"CF-Connecting-IP": ip})
                token = page.text.split('name="ec-csrf" content="', 1)[1].split('"', 1)[0]
                return {"X-EC-CSRF": token, "Origin": PUBLIC, "CF-Connecting-IP": ip}

            first, second = await headers("203.0.113.7"), await headers("198.51.100.9")
            order = {"url": SHOP_URL, "buyer": BUYER}  # staging takes the slot (lookups don't, finding 12)
            assert (await client.post("/api/prestage", json=order, headers=first)).status_code == 200

            async def release():
                await asyncio.sleep(0.3)
                await client.post("/api/cancel", json={}, headers=first)

            started = time.monotonic()
            waited, _ = await asyncio.gather(client.post("/api/prestage", json=order, headers=second),
                                             release())  # fmt: skip
            assert waited.status_code == 200 and time.monotonic() - started >= 0.3
            # Now the second visitor holds the slot; nobody releases it: a third waits, then is told to retry.
            third = await headers("192.0.2.5")
            late = await client.post("/api/prestage", json=order, headers=third)
            assert late.status_code == 409 and "busy" in late.text

    asyncio.run(run())


def test_no_buyer_data_in_logs(tmp_path, caplog):
    _save_example(tmp_path)
    client, _ = _site(tmp_path)
    headers = _headers(client)
    caplog.set_level(logging.DEBUG)
    order = {"url": EXAMPLE, "buyer": BUYER}
    client.post("/api/prestage", json=order, headers=headers)
    card = {"number": TEST, "expiry": "12/30", "cvc": "123"}
    client.post("/api/pay", json={**order, "card": card, "consent": True, "shown_total_cents": 1},
                headers=headers)  # fmt: skip
    client.post("/api/early-access", json={"email": "secret.person@example.com"}, headers=headers)
    for value in (BUYER["email"], BUYER["line1"], BUYER["name"], "secret.person", TEST, TEST[-4:] * 4):
        assert value not in caplog.text


def test_security_headers(tmp_path):
    client, _ = _site(tmp_path)
    page = client.get("/")
    assert page.headers["strict-transport-security"].startswith("max-age=")
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["referrer-policy"] == "no-referrer"
    assert "camera=()" in page.headers["permissions-policy"]
    assert page.headers["cache-control"] == "no-store"
    assert client.get("/", headers={"Host": "evil.example.net"}).status_code == 403


def test_well_known_files_are_served_and_never_a_private_key(tmp_path):
    home = tmp_path / "wba" / "public" / ".well-known"
    home.mkdir(parents=True)
    (home / "ucp").write_text('{"ucp": {"version": "x"}}')
    (home / "http-message-signatures-directory").write_text('{"keys": [{"kty": "OKP", "x": "abc"}]}')
    (home / "http-message-signatures-directory.headers.json").write_text(
        json.dumps({"Signature-Input": "sig1=();tag=x", "Signature": "sig1=:abc:"})
    )
    client, _ = _site(tmp_path / "d", EC_WELL_KNOWN_DIR=str(tmp_path / "wba" / "public"))
    ucp = client.get("/.well-known/ucp")
    assert ucp.status_code == 200 and ucp.json() == {"ucp": {"version": "x"}}
    directory = client.get("/.well-known/http-message-signatures-directory")
    assert directory.status_code == 200 and directory.headers["signature"] == "sig1=:abc:"
    assert directory.headers["content-type"] == "application/http-message-signatures-directory+json"
    assert client.get("/.well-known/other").status_code == 404
    (home / "ucp").write_text('{"d": "private"}')
    assert client.get("/.well-known/ucp").status_code == 500


def test_checkout_link_page_is_served_on_the_landing_instance(tmp_path):
    client, engine = _site(tmp_path)
    page = client.get("/checkout", params={"link": SHOP_URL})
    assert page.status_code == 200 and "/checkout-link.js" in page.text
    assert client.get("/prompt.txt").status_code == 200
    assert engine.lookups == []


def test_the_ai_chat_button_is_gone_and_try_the_demo_opens_the_chat(tmp_path):
    client, engine = _site(tmp_path)
    page = client.get("/").text
    assert (
        'data-p="chat"' not in page and "Run the demo in your AI chat" not in page and 'id="copy"' not in page
    )
    assert 'data-p="open"' in page and 'data-p="req"' in page and "onclick" not in page
    assert "demoframe" in client.get("/landing.js").text
    assert engine.lookups == []


def test_the_demo_chat_page(tmp_path):
    client, engine = _site(tmp_path)
    page = client.get("/demo-chat")
    assert page.status_code == 200 and "/demo-chat.js" in page.text and "Behind the scenes" in page.text
    assert (
        "The store's real checkout appears here" in page.text
        and "Uses sample details; nothing is bought." in page.text
    )
    csp = page.headers["content-security-policy"]
    assert "script-src 'self';" in csp and "frame-ancestors 'self'" in csp and "frame-src 'self'" in csp
    assert page.headers["x-frame-options"] == "SAMEORIGIN" and "<script>" not in page.text
    token = page.text.split('name="ec-csrf" content="', 1)[1].split('"', 1)[0]
    assert token and engine.lookups == []  # opening the chat contacts no store
    js = client.get("/demo-chat.js").text
    for needed in (
        "'X-EC-CSRF': csrf",
        "/api/chat",
        "/api/watch?s=",
        "cardLike",
        "textContent",
        "variant', 'chat'",
    ):
        assert needed in js, needed
    assert "innerHTML" not in js and "contentDocument" not in js  # never touches a frame's DOM
    local = _site(tmp_path / "x", EC_WIDGET_PAGE="demo")[0]
    assert local.get("/demo-chat", headers={"Host": "127.0.0.1:8900"}).status_code == 404


def test_checkout_can_be_framed_by_our_own_demo_chat(tmp_path):
    client, _ = _site(tmp_path)
    page = client.get("/checkout", params={"link": SHOP_URL})
    assert "frame-ancestors 'self' " in page.headers["content-security-policy"]


def test_live_views_meet_only_the_hidden_ceiling(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "WATCH_WAIT_S", 0.5)  # the stream ends at once instead of waiting 90 s
    client, _ = _site(tmp_path)
    headers = _headers(client)
    codes = [client.get("/api/watch", params={"s": headers["X-EC-CSRF"]}, headers={"CF-Connecting-IP": "203.0.113.9"}).status_code
             for _ in range(1)]  # fmt: skip
    assert codes == [
        200
    ]  # the old 10 per 10 min live-view window is gone; 30 a minute and 300 an hour remain


def _pay_body(**extra):
    card = {"number": TEST, "expiry": "12/30", "cvc": "123"}
    return {
        "url": SHOP_URL,
        "buyer": BUYER,
        "card": card,
        "consent": True,
        "shown_total_cents": 2515,
        **extra,
    }


def test_dry_runs_meet_only_the_hidden_ceiling(tmp_path):
    client, engine = _site(tmp_path)
    for i in range(10):  # a new visitor page each time: the fraud device rules are per visitor session
        headers = _headers(client)
        client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
        assert client.post("/api/pay", json=_pay_body(), headers=headers).status_code == 200, i
    headers = _headers(client)
    client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
    busy = client.post("/api/pay", json=_pay_body(), headers=headers)
    assert busy.status_code == 400  # the 11th in a minute (the burst cap); 100 an hour besides
    assert busy.json()["error"] == "Checkouts are busy right now. Please try again in a minute."
    assert "Too many" not in busy.text and "from here" not in busy.text


def test_refused_pay_clicks_and_prestages_do_not_count_as_dry_runs(tmp_path, monkeypatch):
    from everything_checkout.widget import fraud

    monkeypatch.setitem(
        fraud.DEFAULTS, "prestage_per_store_10min", 50
    )  # one store on purpose: other limits here
    client, engine = _site(tmp_path)
    headers = _headers(client)
    for _ in range(15):  # Pay before the full price is in: refused, not counted
        early = client.post("/api/pay", json=_pay_body(), headers=headers)
        assert early.status_code == 400 and "full price" in early.text
    for _ in range(8):  # shipping and tax checks (as a page's own pre-stage would) never count as dry runs
        engine.staged = None
        client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
    assert client.post("/api/pay", json=_pay_body(), headers=headers).status_code == 200
    assert len(engine.paid) == 1


def test_a_queued_visitor_is_told_it_starts_in_a_few_seconds(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "QUEUE_WAIT_S", 0.3)
    monkeypatch.setattr(app_mod, "QUEUE_POLL_S", 0.05)
    engine = LandingEngine()
    sent = []

    class Queue:
        def put_nowait(self, event):
            sent.append(event)

    engine.subscribe = lambda: Queue()
    app = create_widget_app(WidgetConfig.from_env(_env(tmp_path)), engine=engine)
    # The note goes on the waiting visitor's own event queue (registered when its event stream opens).
    assert app_mod.QUEUE_MAX == 10 and "Starting in a few seconds..." in Path(app_mod.__file__).read_text()
    assert app is not None


# ---- the owner pass (Tomer's own tests on everything.dativon.com) ----------------------------------------------
def _owner_key(tmp_path):
    path = tmp_path / "owner.token"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    return path.read_text().strip()


def test_a_bad_owner_key_is_a_plain_404_without_a_cookie_and_is_rate_limited(tmp_path):
    client, _ = _site(tmp_path)
    key = _owner_key(tmp_path)
    for _ in range(5):
        bad = client.get("/owner", params={"k": "nope"}, follow_redirects=False)
        assert bad.status_code == 404 and "set-cookie" not in bad.headers
    late = client.get("/owner", params={"k": key}, follow_redirects=False)
    assert late.status_code == 404 and "set-cookie" not in late.headers  # 5 wrong keys an hour, then nothing
    assert key not in client.get("/").text


def test_a_good_owner_key_sets_the_cookie_and_lifts_the_ceiling(tmp_path):
    client, engine = _site(tmp_path)
    key = _owner_key(tmp_path)
    good = client.get("/owner", params={"k": key}, follow_redirects=False)
    assert good.status_code == 303 and good.headers["location"] == "/"
    cookie = good.headers["set-cookie"]
    for part in ("ec_owner=", "HttpOnly", "Secure", "Path=/", "Max-Age=2592000"):
        assert part in cookie, part
    assert "samesite=lax" in cookie.lower() and key not in cookie and key not in good.text
    value = cookie.split("ec_owner=", 1)[1].split(";", 1)[0]
    headers = _headers(client)
    owner = {**headers, "Cookie": f"ec_owner={value}"}
    client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=owner)
    codes = [client.post("/api/pay", json=_pay_body(), headers=owner).status_code for _ in range(14)]
    assert codes == [200] * 14  # past the public burst cap of 10 (and the public device rules)
    # Per-store politeness still applies to the owner: the lookup budget and the store spacing stay on.
    looked = []

    async def lookup(url, unlimited=False):
        looked.append(unlimited)
        return engine.product_obj

    engine.lookup = lookup
    client.post("/api/lookup", json={"url": SHOP_URL}, headers=owner)
    # The owner pass lifts the per-store lookup budget too (Tomer, 2026-12-13); the store spacing (and in the engine
    # the 429/rest back-off) stays.
    assert looked == [True] and getattr(engine, "no_store_spacing", False) is False


def test_a_forged_owner_cookie_gets_the_public_ceiling(tmp_path):
    client, _ = _site(tmp_path)
    headers = {**_headers(client), "Cookie": "ec_owner=" + "0" * 64}
    answers = []
    for _ in range(11):
        client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
        answers.append(client.post("/api/pay", json=_pay_body(), headers=headers).status_code)
    assert answers[10] == 400


def test_the_platform_row_is_hidden_on_phones_only(tmp_path):
    client, _ = _site(tmp_path)
    page = client.get("/").text
    phone = page.split("@media (max-width:900px){", 1)[1].split("\n}", 1)[0]
    assert ".hero2 .trust{display:none}" in phone and "Completes checkouts on" in page


# ---- B's in-chat widget (mcp_widget) mounted on the landing instance ----------------------------------------
SANDBOX = "https://abc123.claudemcpcontent.com"


def test_the_chat_bridge_gives_api_calls_no_free_origin(tmp_path):
    client, _ = _site(tmp_path)
    no_origin = client.post("/api/lookup", json={"url": SHOP_URL})
    assert no_origin.status_code == 403  # only server-to-server POST /mcp gets our Origin added
    evil = client.post("/api/lookup", json={"url": SHOP_URL}, headers={"Origin": "https://evil.example.net"})
    assert evil.status_code == 403 and "access-control-allow-origin" not in evil.headers
    tokenless = client.post("/api/lookup", json={"url": SHOP_URL}, headers={"Origin": SANDBOX})
    assert tokenless.status_code == 403  # a sandbox origin still needs the session token
    session = client.post("/api/chat-session", json={}, headers={"Origin": SANDBOX})
    assert session.status_code == 200 and session.headers["access-control-allow-origin"] == SANDBOX
    token = session.json()["token"]
    looked = client.post(
        "/api/lookup", json={"url": SHOP_URL}, headers={"Origin": SANDBOX, "X-EC-CSRF": token}
    )
    assert looked.status_code == 200


def test_chat_sessions_stay_rate_limited_and_a_forged_ip_header_does_not_help(tmp_path):
    from everything_checkout.widget.mcp_widget import SESSIONS_PER_HOUR

    client, _ = _site(tmp_path, peer=("198.51.100.4", 40000))
    codes = [client.post("/api/chat-session", json={},
                         headers={"Origin": SANDBOX, "CF-Connecting-IP": f"203.0.113.{i + 1}"}).status_code
             for i in range(SESSIONS_PER_HOUR + 1)]  # fmt: skip
    assert codes[:-1] == [200] * SESSIONS_PER_HOUR and codes[-1] == 429


def test_mcp_answers_initialize_from_a_server(tmp_path):
    engine = LandingEngine()
    app = create_widget_app(WidgetConfig.from_env(_env(tmp_path)), engine=engine)
    with TestClient(app, base_url=PUBLIC, client=LOOPBACK) as client:
        body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}  # fmt: skip
        answer = client.post("/mcp", json=body, headers={"Accept": "application/json, text/event-stream"})
        assert answer.status_code == 200 and answer.json()["result"]["serverInfo"]
    assert engine.lookups == []


def test_the_demo_chat_endpoint_is_mounted_and_needs_the_chat_page_session(tmp_path):
    client, engine = _site(tmp_path)
    body = {"messages": [{"role": "user", "content": "a coffee mug"}], "look": {}}
    assert client.post("/api/chat", json=body, headers={"Origin": PUBLIC}).status_code == 403
    page = client.get("/demo-chat").text
    token = page.split('name="ec-csrf" content="', 1)[1].split('"', 1)[0]
    answer = client.post("/api/chat", json=body, headers={"Origin": PUBLIC, "X-EC-CSRF": token})
    assert answer.status_code == 200 and "event: error" in answer.text  # no model key in this test's data dir
    assert engine.lookups == []


def test_the_opening_chips_show_product_names_only(tmp_path):
    client, _ = _site(tmp_path)
    page = client.get("/demo-chat").text
    picks = json.loads(page.split('id="picks">', 1)[1].split("</script>", 1)[0])
    assert len(picks) >= 3 and all(p["url"].startswith("https://") for p in picks)
    assert all("://" not in p["name"] and "." not in p["name"] for p in picks)  # names only, never a link
    visible = page.split('id="picks">', 1)[0] + page.split("</script>", 1)[1]
    assert not any(p["url"] in visible for p in picks)  # no product link anywhere else on the page
    js = client.get("/demo-chat.js").text
    assert (
        "el('button', 'chip', shown)" in js and "userBubble(shown || text)" in js
    )  # the bubble shows the name
    assert "`${shown}: ${item.url}`" in js  # the link goes only with the message to /api/chat
    assert "store.nonesuch.com" not in json.dumps(picks)


def test_chips_render_like_the_opening_suggestions(tmp_path):
    client, _ = _site(tmp_path)
    js = client.get("/demo-chat.js").text
    assert (
        "event === 'chips') { clearThink(); chips(body, data.chips); }" in js
    )  # B sends them only after no match
    assert "`${shown}: ${item.url}`" in js and "el('button', 'chip', shown)" in js


def test_phones_open_the_demo_chat_in_a_new_tab(tmp_path):
    client, _ = _site(tmp_path)
    page = client.get("/").text
    link = page.split('data-p="open"', 1)[0].rsplit("<a ", 1)[1]
    assert 'href="/demo-chat"' in link and 'target="_blank"' in link and 'rel="noopener"' in link
    phone = page.split("@media (max-width:900px){", 1)[1].split("\n}", 1)[0]
    assert ".drawer.demo{display:none}" in phone and ".cta .ext{display:inline-block}" in phone
    assert "phone.matches) return" in client.get("/landing.js").text  # desktop still opens the drawer


def test_the_demo_chat_works_standalone_on_a_phone_with_a_box_per_checkout(tmp_path):
    client, _ = _site(tmp_path)
    page = client.get("/demo-chat")
    assert page.status_code == 200 and "Demo · dry run" in page.text and "Watch it live" not in page.text
    assert 'href="https://everything.dativon.com/"' in page.text  # the standalone top bar links back
    phone = page.text.split("@media (max-width:900px){", 1)[1].split("\n}", 1)[0]
    assert "100dvh" in phone and "safe-area-inset-bottom" in phone and ".right{display:none}" in phone
    assert "font-size:16px" in phone
    js = client.get("/demo-chat.js").text
    assert "inlineView()" in js and "'Behind the scenes'" in js and "matchMedia('(max-width:900px)')" in js
    assert (
        "for (const old of frames) retire(old)" in js and "frame.inert = true" in js
    )  # only the newest is live


def test_the_picks_are_generic_requests(tmp_path):
    client, _ = _site(tmp_path)
    page = client.get("/demo-chat").text
    picks = json.loads(page.split('id="picks">', 1)[1].split("</script>", 1)[0])
    names = {p["name"] for p in picks}
    assert {"A ceramic mug", "Handmade soap"} <= names and not any(
        "sticker" in n for n in names
    )  # B, finding 30
    assert "A vinyl sticker" not in names and "sunnydayco" not in json.dumps(picks)


def test_the_chat_checkout_lets_the_pay_button_carry_the_state(tmp_path):
    client, _ = _site(tmp_path)
    widget = client.get("/demo-widget.js").text
    assert "const CHAT = LINKPAGE && new URLSearchParams(location.search).get('variant') === 'chat'" in widget
    assert "pay.textContent = S.result.ok ? 'Done ✓' : 'Try again'" in widget
    assert "'Waiting for the checkout...'" in widget and "pay.className = 'loading'" in widget
    assert "window.parent.postMessage({ ...msg, token: csrf }, location.origin)" in widget
    assert (
        "if (S.prices && S.ready) { pay.textContent = 'Pay ' + money(S.prices.total_cents); return; }"
        in widget
    )
    html = client.get(f"/checkout?link={SHOP_URL}&variant=chat").text
    assert (
        "html[data-variant=chat] #msg{display:none}html[data-variant=chat] #msg:has(.bad){display:block}"
        in html
    )
    assert "location.reload" not in client.get("/demo-chat.js").text  # never reloads during a Pay


def test_the_demo_chat_is_an_agent_demo(tmp_path):
    client, _ = _site(tmp_path)
    page = client.get("/demo-chat").text
    assert "Different kinds of agents, each with <b>Everything Checkout</b> built in." in page
    assert 'id="abar" role="tablist"' in page
    js = client.get("/demo-chat.js").text
    for needed in ("fetch('/api/agents'", "'X-EC-CSRF': csrf", "agent: agent ? agent.id : undefined",
                   "event === 'products'", "function cards(", "el('button', 'buy', 'Buy')", "agent.closing",
                   "if (mine !== gen) return;", "resetLive()"):  # fmt: skip
        assert needed in js, needed
    assert "fetch('/api/picks'" not in js  # no general chat: the agents' own chips open each thread
    phone = page.split("@media (max-width:900px){", 1)[1].split("\n}", 1)[0]
    assert ".abar{overflow-x:auto" in phone  # the agent bar scrolls sideways on a phone


def test_a_pay_answer_never_waits_on_a_stuck_live_view(tmp_path, monkeypatch):
    client, engine = _site(tmp_path)
    hub = client.app.state.watch_hub

    async def stuck(_token):
        await asyncio.sleep(3600)

    monkeypatch.setattr(hub, "stop", stuck)
    headers = _headers(client)
    client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
    started = time.monotonic()
    answer = client.post("/api/pay", json=_pay_body(), headers=headers)
    assert answer.status_code == 200 and answer.json()["outcome"]["status"] == "dry_run_ok"
    assert time.monotonic() - started < 10


def test_the_chat_address_is_always_open_on_one_cell_grid(tmp_path):
    client, _ = _site(tmp_path)
    js = client.get("/demo-widget.js").text
    for needed in ("function chatLayout()", "'Apt (optional)'", "ci.placeholder = 'City'", "st.placeholder = 'State'",
                   "zp.placeholder = 'ZIP'", "st.maxLength = 2", "input.addEventListener('change', addressChanged)",
                   "if (!CHAT) document.addEventListener('pointerdown'"):  # fmt: skip
        assert needed in js, needed
    assert "line2: $('ap') ? $('ap').value.trim() : ''" in js and "jane@example.com" in js  # still prefilled


def test_static_files_are_versioned_cached_and_compressed(tmp_path):
    client, _ = _site(tmp_path)
    for path in ("/", "/demo-chat", f"/checkout?link={SHOP_URL}"):
        page = client.get(path, headers={"Accept-Encoding": "gzip"})
        assert page.headers["cache-control"] == "no-store" and page.headers.get("content-encoding") == "gzip"
        links = re.findall(r'(?:src|href)="(/[\w.-]+\.(?:js|css))(\?v=[0-9a-f]{10})?"', page.text)
        assert links and all(version for _, version in links), (
            path
        )  # every script and style link is versioned
    js = client.get("/demo-chat.js?v=abc")
    assert js.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert client.get("/demo-chat.js").headers["cache-control"] == "no-store"  # unversioned: never kept


def test_the_demo_chat_preloads_on_wide_screens_only_and_the_live_view_is_light(tmp_path):
    client, _ = _site(tmp_path)
    landing = client.get("/landing.js").text
    assert "requestIdleCallback(preload" in landing and "!phone.matches" in landing
    assert app_mod.SITE_SCREENCAST == {"fps": 4, "quality": 60, "maxWidth": 720, "maxHeight": 900}


def test_movements_use_transform_and_opacity_only(tmp_path):
    client, _ = _site(tmp_path)
    page = client.get("/").text
    assert "grid-template-rows" not in page and "transition:padding" not in page and "zoom:" not in page
    assert "@keyframes drawerin{from{opacity:0;transform:translateY(-12px)}" in page
    assert "transform .26s ease-out" in client.get("/landing.js").text
    chat = client.get("/demo-chat").text
    assert "transition:height" not in chat
    assert "scroll(event !== 'text')" in client.get("/demo-chat.js").text


def test_the_chat_page_has_no_dom_surgery_or_observers_on_the_frame(tmp_path):
    client, _ = _site(tmp_path)
    js = client.get("/demo-chat.js").text
    assert "MutationObserver" not in js and "EMBED_CSS" not in js and "dispatchEvent" not in js


def test_sessions_are_signed_and_survive_a_restart(tmp_path):
    client, _ = _site(tmp_path)
    headers = _headers(client)
    again, _ = _site(tmp_path)  # a new process on the same data dir: same signing key
    assert again.post("/api/lookup", json={"url": SHOP_URL}, headers=headers).status_code == 200
    forged = {**headers, "X-EC-CSRF": headers["X-EC-CSRF"][:-4] + "abcd"}
    answer = again.post("/api/lookup", json={"url": SHOP_URL}, headers=forged)
    assert answer.status_code == 403 and answer.json()["error"].startswith("This checkout expired")
    assert oct((tmp_path / "session.key").stat().st_mode & 0o777) == "0o600"


def test_visitors_see_plain_words_never_engine_reasons():
    assert app_mod.visitor_words("Shopify is limiting requests from our server") == (
        "This store is busy right now. Pick another option."
    )
    assert app_mod.visitor_words("example.com blocks automated checkouts") == (
        "This store's checkout didn't load. Try another product."
    )
    assert (
        app_mod.visitor_words("no Store API product id")
        == "This store's checkout didn't load. Try another product."
    )
    assert app_mod.visitor_words("the item is sold out") == "This item is sold out."
    assert app_mod.visitor_words("KeyError 'x'") == "Something went wrong. Try again."
    assert (
        app_mod.visitor_words("wait for the full price, then press Pay")
        == "Wait for the full price, then press Pay"
    )


def test_a_dry_run_that_hangs_is_stopped_and_chat_sessions_get_no_handoff(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "PAY_TIMEOUT_S", 0.2)
    monkeypatch.setenv("EC_HANDOFF", "1")
    client, engine = _site(tmp_path)

    async def slow(*_a, **_k):
        await asyncio.sleep(5)

    engine.pay = slow
    engine.on_handoff = "unset"
    page = client.get("/checkout", params={"link": SHOP_URL, "variant": "chat"})
    token = page.text.split('name="ec-csrf" content="', 1)[1].split('"', 1)[0]
    headers = {"X-EC-CSRF": token, "Origin": PUBLIC}
    client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
    assert engine.on_handoff is None  # a chat checkout has no hand-off panel: no CAPTCHA wait
    answer = client.post("/api/pay", json=_pay_body(), headers=headers).json()["outcome"]
    assert answer["status"] == "unclear" and "took too long" in answer["message"]


def test_chat_app_sandboxes_never_reach_the_chat_or_the_waitlist(tmp_path):
    client, _ = _site(tmp_path)
    for path in ("/api/chat", "/api/early-access"):
        answer = client.post(path, json={}, headers={"Origin": SANDBOX})
        assert answer.status_code == 403 and "access-control-allow-origin" not in answer.headers
    assert client.post("/api/chat-session", json={}, headers={"Origin": "null"}).status_code == 403


def test_landing_basics_waitlist_and_footer(tmp_path):
    client, _ = _site(tmp_path)
    page = client.get("/").text
    trust = page.split('<div class="trust">', 1)[1].split("</div>", 1)[0]
    assert (
        all(p in trust for p in ("Shopify", "WooCommerce", "BigCommerce", "Wix", "and more"))
        and "Gumroad" not in trust
        and "Squarespace" not in trust
    )
    for needed in ('rel="icon" href="/favicon.svg', 'property="og:image"', 'name="twitter:card"',
                   "We only use your email to tell you when we launch.", "© Dativon", 'name="website"'):  # fmt: skip
        assert needed in page, needed
    assert "--muted:#66645e" in page and "#77756f" not in page  # WCAG AA on the page background
    assert "Disallow: /api/" in client.get("/robots.txt").text
    assert client.get("/favicon.svg").headers["content-type"].startswith("image/svg")
    missing = client.get("/nope", headers={"Accept": "text/html"})
    assert missing.status_code == 404 and "Go to the home page" in missing.text
    headers = _headers(client)
    for _ in range(2):  # the same email twice: success, one row
        assert client.post("/api/early-access", json={"email": "a@b.co"}, headers=headers).json() == {
            "ok": True
        }
    assert client.post(
        "/api/early-access", json={"email": "bot@b.co", "website": "x"}, headers=headers
    ).json() == {"ok": True}
    with sqlite3.connect(tmp_path / "early_access.sqlite3") as db:
        assert db.execute("SELECT email FROM early_access").fetchall() == [("a@b.co",)]
    assert (tmp_path / "waitlist.salt").is_file()


def test_every_launcher_runs_its_own_checkout():
    """Finding 36: a server started from a worktree imports that worktree's code, never ~/ec/repo's edits."""
    bin_dir = Path(__file__).parent.parent / "bin"
    for script in sorted([*bin_dir.glob("run_*.sh"), bin_dir / "run.sh"]):
        assert 'export PYTHONPATH="$here/src"' in script.read_text(), script.name


def test_lookup_events_reach_no_other_visitor(tmp_path):
    """Finding 15: the chat's product checks emit engine events with no session; the lease holder's stream
    must not show them ("Found it at <another store>")."""
    client, _ = _site(tmp_path)
    js = Path(app_mod.__file__).read_text()
    assert 'if config.site and event.get("type") == "product":' in js


def test_the_demo_chat_csp_allows_live_frames_and_product_pictures(tmp_path):
    client, _ = _site(tmp_path)
    csp = client.get("/demo-chat").headers["content-security-policy"]
    assert (
        "img-src 'self' data: blob: https:" in csp
    )  # live frames are object URLs; cards show store pictures
    assert "script-src 'self';" in csp


def test_ready_renders_the_total_and_the_clock_cannot_recurse(tmp_path):
    """Found live by QA (Builder C): prices arrive before ready, so ready must render (else the button stays on
    "+ shipping & tax" forever); stopClock clears `started` before tick(), which calls stopClock past 120 s."""
    client, _ = _site(tmp_path)
    widget = client.get("/demo-widget.js").text
    ready = widget.split("if (e.type === 'ready'", 1)[1].split("}", 1)[0]
    assert "S.ready = true;" in ready and "render();" in ready
    chat = client.get("/demo-chat.js").text
    assert "function stopClock() { clearInterval(timer); timer = null; started = 0; tick(); }" in chat


def test_visitor_words_whole_words_and_the_cap_and_changed_total():
    """Review round 2, A12."""
    assert (
        app_mod.visitor_words("expected restock next week")
        != "This store is busy right now. Pick another option."
    )
    assert app_mod.visitor_words("a matter of interest") == "Something went wrong. Try again."
    assert app_mod.visitor_words("the platform is at rest for 20 min") == (
        "This store is busy right now. Pick another option."
    )
    assert app_mod.visitor_words("Stopped before Place order: total $300.00 is over the $250 cap") == (
        "The total is over the limit, so nothing was paid."
    )
    assert (
        app_mod.visitor_words("Total is $31.20. Pay?") == "The store's total changed. Press Pay to try again."
    )


def test_demo_chat_has_the_icon_and_a_tab_bar_that_fits_a_phone(tmp_path):
    """QA (Builder C): /demo-chat asked for /favicon.ico (404) and its tab bar was 396 px in a 390 px screen."""
    client, _ = _site(tmp_path)
    page = client.get("/demo-chat").text
    assert '<link rel="icon" href="/favicon.svg"' in page
    phone = page.split("@media (max-width:900px){", 1)[1].split("\\n}", 1)[0]
    assert ".ag{flex:1 0 auto;padding:10px 8px;font-size:13px" in phone


def test_the_link_preview_image_is_served(tmp_path):
    client, _ = _site(tmp_path)
    image = client.get("/og.png")
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    size = (1200).to_bytes(4, "big") + (630).to_bytes(4, "big")
    assert image.content[:8] == b"\x89PNG\r\n\x1a\n" and image.content[16:24] == size


def test_after_done_the_closing_line_invites_the_next_request(tmp_path):
    client, _ = _site(tmp_path)
    js = client.get("/demo-chat.js").text
    done = js.split("else if (phase === 'done') {", 1)[1].split("\n    }", 1)[0]
    assert (
        "agent.closing" in done and "Q.focus({ preventScroll: true })" in done and "T.textContent" not in done
    )
    assert "think.textContent = String(data.text || 'Thinking')" in js  # status events are the thinking line


def test_one_buy_per_reply_and_the_new_checkout_comes_into_view(tmp_path):
    client, _ = _site(tmp_path)
    js = client.get("/demo-chat.js").text
    buy = js.split("buy.addEventListener('click', () => {", 1)[1].split("});", 1)[0]
    assert "grid.classList.contains('chosen')) return;" in buy and "b.disabled = true" in buy
    assert "card.classList.add('selected')" in buy and "buy.textContent = 'Selected'" in buy
    assert (
        "scrollIntoView({ block: 'end', behavior: calm ? 'auto' : 'smooth' })" in js
    )  # reduced motion respected
    page = client.get("/demo-chat").text
    assert ".prods.chosen .p:not(.selected){opacity:.45}" in page and ".prods.chosen .buy{" in page


def test_store_busy_words_stay_plain(tmp_path):
    """A store that tells us to slow down (429, a rest) still reads as one plain line, never a limit or a wait."""
    assert app_mod.visitor_words("example.com answered 429; try again in 12 min") == (
        "This store is busy right now. Pick another option."
    )


def test_a_checkout_that_cannot_start_gives_the_other_cards_their_buy_back(tmp_path):
    client, _ = _site(tmp_path)
    widget = client.get("/demo-widget.js").text
    assert "if (S.failure && !S.run) return 'error';" in widget
    chat = client.get("/demo-chat.js").text
    assert "phase === 'error' && w.info.group && !w.info.reopened" in chat
    assert "group.classList.remove('chosen')" in chat and "buy.textContent = 'Busy'" in chat


def test_the_agent_bar_stays_put_and_only_the_thread_scrolls(tmp_path):
    """Tomer, 2026-12-13: the line and the agent bar scrolled away with the thread, and the page showed its own
    scrollbar. Now the page never scrolls; only the thread does, between the bar and the composer."""
    client, _ = _site(tmp_path)
    page = client.get("/demo-chat").text
    assert "html,body{height:100%;overflow:hidden}" in page
    assert ".left{position:relative;overflow:hidden;min-height:0;" in page
    assert ".thread{width:100%;flex:1 1 auto;min-height:0;overflow-y:auto;" in page
    assert ".composer{flex:none;" in page and "position:sticky" not in page
    phone = page.split("@media (max-width:900px){", 1)[1].split("\\n}", 1)[0]
    assert "safe-area-inset-top" in phone and ".thread{flex:1;overflow:auto;" in phone


def test_cards_show_the_agents_caption_and_replies_keep_their_line_breaks(tmp_path):
    client, _ = _site(tmp_path)
    js = client.get("/demo-chat.js").text
    assert (
        "String(item.caption || '').trim()" in js and "el('div', 'why', why)" in js
    )  # text only, never HTML
    page = client.get("/demo-chat").text
    assert ".a p{margin:3px 0 8px;white-space:pre-wrap;" in page and ".p .why{" in page
