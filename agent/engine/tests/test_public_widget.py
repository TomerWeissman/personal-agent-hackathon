"""Public mode (EC_WIDGET_PUBLIC=1, everything.dativon.com) with its default page, the landing page ("site"):
unknown hosts refused, the embeddable widget only on our own page, one run at a time, test cards only. No
browser, no store visited. (The old "landing" page mode and its tests were removed on 2026-12-13.)"""

import pytest
from fastapi.testclient import TestClient

from everything_checkout.widget.app import PUBLIC_HOST_KEY, WidgetConfig, create_widget_app
from tests.test_widget_app import BUYER, CARD_RUN, SHOP_URL, TEST, FakeEngine

PUBLIC = "https://everything.dativon.com"
WOO_URL = "https://woo.example-store.com/product/mug/"


@pytest.fixture
def public(tmp_path):
    config = WidgetConfig.from_env(
        {"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PUBLIC_URL": PUBLIC}
    )
    engine = FakeEngine()
    app = create_widget_app(config, engine=engine)
    # As cloudflared on this machine connects: CF-Connecting-IP is trusted only from 127.0.0.1.
    return app, TestClient(app, base_url=PUBLIC, client=("127.0.0.1", 50000)), engine


def _session(client, ip="203.0.113.7") -> dict:
    page = client.get(
        f"/w?k={PUBLIC_HOST_KEY}",
        headers={"Referer": PUBLIC + "/", "Sec-Fetch-Dest": "iframe", "CF-Connecting-IP": ip},
    )
    assert page.status_code == 200, page.text
    token = page.text.split('csrf="', 1)[1].split('"', 1)[0]
    return {"X-EC-CSRF": token, "Origin": PUBLIC, "CF-Connecting-IP": ip}


def _pay(client, headers, number=TEST):
    body = {"url": SHOP_URL, "buyer": BUYER, "card": {"number": number, "expiry": "12/30", "cvc": "123"},
            "shown_total_cents": 2515, "consent": True}  # fmt: skip
    return client.post("/api/pay", json=body, headers=headers)


def test_unknown_host_header_is_refused(public):
    _app, client, _ = public
    assert client.get("/", headers={"Host": "evil.example.net"}).status_code == 403


def test_widget_loads_only_on_our_own_page(public):
    _app, client, _ = public
    ok = client.get(f"/w?k={PUBLIC_HOST_KEY}", headers={"Referer": PUBLIC + "/", "Sec-Fetch-Dest": "iframe"})
    assert ok.status_code == 200 and PUBLIC in ok.headers["content-security-policy"]
    other = client.get(
        f"/w?k={PUBLIC_HOST_KEY}",
        headers={"Referer": "https://evil.example.net/", "Sec-Fetch-Dest": "iframe"},
    )
    assert other.status_code == 403


def test_one_run_at_a_time_across_visitors(public):
    _app, client, _ = public
    first, second = _session(client, "203.0.113.7"), _session(client, "198.51.100.9")
    assert (
        client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=first).status_code == 200
    )
    order = {"url": SHOP_URL, "buyer": BUYER}
    assert (
        client.post("/api/lookup", json={"url": SHOP_URL}, headers=second).status_code == 200
    )  # takes no slot
    assert client.post("/api/cancel", json={}, headers=first).status_code == 200
    assert client.post("/api/prestage", json=order, headers=second).status_code == 200


def test_public_pay_is_a_dry_run_with_test_cards_only(public):
    _app, client, engine = public
    headers = _session(client)
    client.post("/api/lookup", json={"url": SHOP_URL}, headers=headers)
    client.post("/api/prestage", json={"url": SHOP_URL, "buyer": BUYER}, headers=headers)
    refused = _pay(client, headers, number="4111" + "1111" + "1111" + "1111")
    assert refused.status_code == 400 and engine.paid == []
    ok = _pay(client, headers)
    assert ok.status_code == 200 and ok.json()["outcome"]["status"] == "dry_run_ok"
    assert engine.paid == [{"dry_run": True, "test": True, "digits": 16}]
    assert not CARD_RUN.search(refused.text + ok.text)
