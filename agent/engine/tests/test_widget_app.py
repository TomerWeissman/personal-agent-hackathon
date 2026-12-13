"""Widget service: who may load it, CSRF and Origin, host keys and kill switches, the Pay gate, fraud limits
through the API, and that nothing a host can see carries card data or the buyer's details. No browser."""

import json
import re
import time

import pytest
from fastapi.testclient import TestClient

from everything_checkout.engine.models import Outcome, Prices, Product, Variant
from everything_checkout.stores.base import Staged
from everything_checkout.widget.app import DEMO_HOST_KEY, WidgetConfig, create_widget_app
from everything_checkout.widget.events import host_event
from everything_checkout.widget.hostkeys import sign_link

WIDGET = "http://127.0.0.1:8893"
HOST = "http://127.0.0.1:8894"
SHOP_URL = "https://shop.example-store.com/products/mug"
TEST = "4242" * 4
BUYER = {"email": "ana@shop.co", "name": "Ana Buyer", "phone": "2175550123", "line1": "100 N Main St",
         "city": "Springfield", "state": "IL", "zip": "62701"}  # fmt: skip
CARD_RUN = re.compile(r"(?:\d[ -]?){12,19}")


class FakeEngine:
    def __init__(self):
        self.product_obj = Product(SHOP_URL, "shopify", "Mug", "shop.example-store.com", 1500,
                                   variants=[Variant("11", "Default", 1500, True, {})])  # fmt: skip
        self.staged = None
        self.paid = []
        self.history = []

    async def lookup(self, url, unlimited=False):
        return self.product_obj

    def product(self, url):
        return self.product_obj if url == SHOP_URL else None

    def request_prestage(self, order):
        self.staged = Staged(order=order, page=None, handler=None, tier="tier1",
                             prices=Prices(1500, 799, 216, 2515), fingerprint=order.fingerprint())  # fmt: skip

    async def pay(self, order, source, dry_run=True, shown_total_cents=None, confirmed_total_cents=None):
        card = await source.get_card(order.item_cents, "USD")
        self.paid.append({"dry_run": dry_run, "test": source.is_test_card(), "digits": card.length("number")})
        source.wipe()
        return Outcome("dry_run_ok", "Dry run: stopped right before Place order", shown_total_cents)

    async def cancel(self):
        self.staged = None

    def subscribe(self):
        raise AssertionError("not used in these tests")

    async def close(self):
        pass


@pytest.fixture
def widget(tmp_path):
    config = WidgetConfig.from_env({"EC_WIDGET_DATA_DIR": str(tmp_path)})
    engine = FakeEngine()
    app = create_widget_app(config, engine=engine)
    return app, TestClient(app, base_url=WIDGET), engine


def _open(client, key=DEMO_HOST_KEY, referer=HOST + "/", dest="iframe"):
    headers = {"Referer": referer} if referer else {}
    if dest:
        headers["Sec-Fetch-Dest"] = dest
    return client.get(f"/w?k={key}", headers=headers)


def _session(client) -> dict:
    page = _open(client)
    assert page.status_code == 200, page.text
    token = page.text.split('csrf="', 1)[1].split('"', 1)[0]
    return {"X-EC-CSRF": token, "Origin": WIDGET}


# ---- loading the widget (R5) --------------------------------------------------------------------------------
def test_widget_only_inside_an_allowed_iframe(widget):
    _app, client, _ = widget
    ok = _open(client)
    assert ok.status_code == 200
    csp = ok.headers["content-security-policy"]
    assert "frame-ancestors http://127.0.0.1:8894 http://localhost:8894;" in csp
    assert _open(client, dest=None).status_code == 403  # opened as a normal page
    assert _open(client, dest="document").status_code == 403
    assert _open(client, referer="https://evil.example.net/").status_code == 403
    assert _open(client, referer=None).status_code == 403
    assert _open(client, key="hk_unknown_key").status_code == 403


def test_disabled_key_stops_the_next_request(widget):
    app, client, _ = widget
    headers = _session(client)
    app.state.keys.set(DEMO_HOST_KEY, enabled=False)
    assert client.post("/api/lookup", json={"url": SHOP_URL}, headers=headers).status_code == 403
    assert _open(client).status_code == 403


def test_signed_buy_links(widget):
    app, client, _ = widget
    host = app.state.keys.get(DEMO_HOST_KEY)
    expires = int(time.time()) + 600
    sig = sign_link(host, SHOP_URL, expires)
    ok = client.get("/buy", params={"k": DEMO_HOST_KEY, "u": SHOP_URL, "exp": expires, "sig": sig})
    assert ok.status_code == 200 and "frame-ancestors 'none'" in ok.headers["content-security-policy"]
    bad = client.get("/buy", params={"k": DEMO_HOST_KEY, "u": SHOP_URL, "exp": expires, "sig": "0" * 64})
    assert bad.status_code == 403
    old = int(time.time()) - 1
    assert client.get("/buy", params={"k": DEMO_HOST_KEY, "u": SHOP_URL, "exp": old,
                                      "sig": sign_link(host, SHOP_URL, old)}).status_code == 403  # fmt: skip
    inside = "https://127.0.0.1/products/x"
    signed_inside = sign_link(host, inside, expires)
    assert client.get("/buy", params={"k": DEMO_HOST_KEY, "u": inside, "exp": expires,
                                      "sig": signed_inside}).status_code == 403  # fmt: skip


# ---- CSRF and Origin (R7) -------------------------------------------------------------------------------------
def test_posts_need_our_origin_and_a_session(widget):
    _app, client, _ = widget
    headers = _session(client)
    assert client.post("/api/lookup", json={"url": SHOP_URL}, headers=headers).status_code == 200
    assert client.post("/api/lookup", json={"url": SHOP_URL},
                       headers={**headers, "Origin": HOST}).status_code == 403  # the host page itself  # fmt: skip
    assert client.post("/api/lookup", json={"url": SHOP_URL},
                       headers={"X-EC-CSRF": headers["X-EC-CSRF"]}).status_code == 403  # no Origin  # fmt: skip
    assert client.post("/api/lookup", json={"url": SHOP_URL},
                       headers={"Origin": WIDGET, "X-EC-CSRF": "guess"}).status_code == 403  # fmt: skip


def test_lookup_refuses_inside_urls(widget):
    _app, client, _ = widget
    headers = _session(client)
    assert (
        client.post("/api/lookup", json={"url": "https://127.0.0.1/products/x"}, headers=headers).status_code
        == 400
    )


# ---- pay (R4, R8, R10): no vault, the card box posts the test card with the order ----------------------------
def _pay(client, headers, number=TEST, **extra):
    body = {
        "url": SHOP_URL,
        "buyer": BUYER,
        "card": {"number": number, "expiry": "12/30", "cvc": "123"},
        "shown_total_cents": 2515,
        "consent": True,
        **extra,
    }
    return client.post("/api/pay", json=body, headers=headers)


def test_pay_needs_full_price_and_consent_and_is_always_a_dry_run(widget):
    _app, client, engine = widget
    headers = _session(client)
    client.post("/api/lookup", json={"url": SHOP_URL}, headers=headers)
    before = _pay(client, headers)
    assert before.status_code == 400 and "full price" in before.text  # nothing staged yet
    client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
    assert _pay(client, headers, consent=False).status_code == 400
    assert _pay(client, headers, shown_total_cents=2000).status_code == 400
    ok = _pay(client, headers, dry_run=False)  # a visitor can't turn dry run off
    assert ok.status_code == 200, ok.text
    outcome = ok.json()["outcome"]
    assert outcome["status"] == "dry_run_ok" and outcome["total_cents"] == 2515
    assert engine.paid == [{"dry_run": True, "test": True, "digits": 16}]
    assert TEST not in ok.text
    import sqlite3

    rows = (
        sqlite3.connect(_app.state.data_dir / "consents.sqlite3")
        .execute("SELECT host_key, store, total_cents FROM consents")
        .fetchall()
    )
    assert rows == [(DEMO_HOST_KEY, "shop.example-store.com", 2515)]


def test_only_test_cards_reach_the_engine(widget):
    _app, client, engine = widget
    headers = _session(client)
    client.post("/api/lookup", json={"url": SHOP_URL}, headers=headers)
    client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
    real_looking = "4111" + "1111" + "1111" + "1111"  # passes Luhn, but not a processor test card
    answer = _pay(client, headers, number=real_looking)
    assert answer.status_code == 400 and "only test cards" in answer.text
    assert real_looking not in answer.text and engine.paid == []
    assert client.post("/api/pay", json={"url": SHOP_URL, "card": "4242"}, headers=headers).status_code == 400
    assert not hasattr(_app.state, "vault")
    assert client.post("/vault/tokenize", json={}, headers=headers).status_code in (404, 405)


def test_the_card_never_reaches_logs(widget, caplog):
    _app, client, _ = widget
    headers = _session(client)
    client.post("/api/lookup", json={"url": SHOP_URL}, headers=headers)
    client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
    with caplog.at_level("DEBUG"):
        _pay(client, headers)
        _pay(client, headers, number="4111" + "1111" + "1111" + "1111")
    assert not CARD_RUN.search(caplog.text), caplog.text


def test_card_testing_through_the_api_is_blocked(widget):
    _app, client, _ = widget
    headers = _session(client)
    client.post("/api/lookup", json={"url": SHOP_URL}, headers=headers)
    client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
    cards = ["4242" * 4, "5555" + "5555" + "5555" + "4444", "3782" + "8224" + "6310" + "005"]
    answers = [_pay(client, headers, number).status_code for number in cards]
    assert answers[:2] == [200, 200] and answers[2] == 400  # the third different card is refused


# ---- what hosts see (R3) ----------------------------------------------------------------------------------------
ENGINE_EVENTS = [
    {"type": "product", "product": {"name": "Mug", "store": "shop.com", "price_cents": 1500, "currency": "USD",
                                    "url": SHOP_URL, "variants": [{"id": "11"}]}},
    {"type": "prices", "run": "r1", "prices": {"subtotal_cents": 1500, "shipping_cents": 799, "tax_cents": 216,
                                               "total_cents": 2515, "currency": "USD"}, "link_ms": 6100},
    {"type": "stage", "name": "type card", "status": "done", "ms": 850, "run": "r2"},
    {"type": "stage", "name": "type card", "status": "start"},
    {"type": "note", "text": f"card boxes missed (number: {TEST}), again; buyer {BUYER['line1']}"},
    {"type": "phase", "phase": "paying", "dry_run": True},
    {"type": "ready", "run": "r1", "link_ms": 8000},
    {"type": "outcome", "status": "failed", "message": f"Nothing was pressed: {TEST} {BUYER['email']}",
     "total_cents": 2515, "order_number": TEST, "pressed": False},
    {"type": "error", "where": "prestage", "message": f"the checkout didn't keep: {BUYER['line1']}"},
]  # fmt: skip


def test_host_events_carry_no_card_or_buyer_data():
    seen = [host_event(event) for event in ENGINE_EVENTS]
    text = json.dumps([event for event in seen if event])
    assert not CARD_RUN.search(text), text
    for private in (BUYER["line1"], BUYER["email"], BUYER["name"], BUYER["phone"], SHOP_URL, "r1", "r2"):
        assert private not in text
    kinds = [event["type"] for event in seen if event]
    assert kinds == ["price", "full_price", "stage", "ready_to_pay", "outcome", "error"]
    assert seen[4] is None and seen[5] is None  # notes and phases never reach a host


def test_embedded_widget_never_confirms_a_moved_total_by_itself(widget):
    """Only the buyer's Yes to the exact "Total is $X. Pay?" they were shown counts as confirmed on the
    embeddable widget; the demo page's automatic go-on (dry run) never applies here."""
    _app, client, engine = widget
    seen = []

    async def pay(order, source, dry_run=True, shown_total_cents=None, confirmed_total_cents=None):
        seen.append(confirmed_total_cents)
        source.wipe()
        if confirmed_total_cents == 2640:
            return Outcome("dry_run_ok", "Dry run: stopped right before Place order", 2640)
        return Outcome("asked", "Total is $26.40. Pay?", 2640)

    engine.pay = pay
    headers = _session(client)
    client.post("/api/lookup", json={"url": SHOP_URL}, headers=headers)
    client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
    first = _pay(client, headers, confirmed_total_cents=2640)  # a confirm nobody was asked for: dropped
    assert first.json()["outcome"]["status"] == "asked"
    wrong = _pay(client, headers, confirmed_total_cents=9999)  # not the total that was asked: dropped
    assert wrong.json()["outcome"]["status"] == "asked"
    yes = _pay(client, headers, confirmed_total_cents=2640)  # Yes to the exact total just asked
    assert yes.json()["outcome"]["status"] == "dry_run_ok"
    assert seen == [None, None, 2640]


def test_widget_js_can_be_loaded_by_other_sites(widget):
    """The embeddable widget.js is a cross-origin script: the guard's Cross-Origin-Resource-Policy same-origin
    default made browsers refuse it (net::ERR_BLOCKED_BY_RESPONSE.NotSameOrigin; test_widget_js_path timed out)."""
    _app, client, _ = widget
    answer = client.get("/widget.js")
    assert answer.headers["cross-origin-resource-policy"] == "cross-origin"
    assert answer.headers["access-control-allow-origin"] == "*"
