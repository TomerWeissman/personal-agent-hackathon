"""Local-only Host, CSRF on every POST, cross-site Origin refused, card never echoed."""

from fastapi.testclient import TestClient

from everything_checkout.config import Config
from everything_checkout.web.app import create_app, host_is_local, origin_is_local

NUMBER = "4242" * 4


class FakeEngine:
    def __init__(self):
        self.history = []

    def product(self, url):
        return None

    async def close(self):
        pass


def _app(tmp_path):
    config = Config.from_env({"EC_DATA_DIR": str(tmp_path)})
    app = create_app(config, engine=FakeEngine())
    return app, TestClient(app, base_url="http://127.0.0.1:8890")


def test_host_helpers():
    assert host_is_local("127.0.0.1:8890") and host_is_local("localhost") and host_is_local("[::1]:1")
    assert not host_is_local("evil.example.com") and not host_is_local("127.0.0.1.evil.com:80")
    assert not host_is_local(None)
    assert origin_is_local(None) and origin_is_local("http://localhost:9000")
    assert not origin_is_local("https://evil.example.com")


def test_page_carries_token(tmp_path):
    app, client = _app(tmp_path)
    page = client.get("/")
    assert page.status_code == 200 and app.state.csrf in page.text
    assert client.get("/checkout.js").status_code == 200


def test_foreign_host_refused(tmp_path):
    _app_, client = _app(tmp_path)
    assert client.get("/", headers={"Host": "evil.example.com"}).status_code == 403


def test_post_needs_csrf(tmp_path):
    app, client = _app(tmp_path)
    assert client.post("/api/cancel").status_code == 403
    assert client.post("/api/cancel", headers={"X-EC-CSRF": "wrong"}).status_code == 403


def test_cross_site_origin_refused(tmp_path):
    app, client = _app(tmp_path)
    headers = {"X-EC-CSRF": app.state.csrf, "Origin": "https://evil.example.com"}
    assert client.post("/api/lookup", json={"url": "x"}, headers=headers).status_code == 403


def test_pay_error_never_echoes_card(tmp_path):
    app, client = _app(tmp_path)
    body = {
        "url": "https://s.example.com/products/x",
        "card": {"number": NUMBER, "expiry": "12/30", "cvc": "123"},
    }
    answer = client.post("/api/pay", json=body, headers={"X-EC-CSRF": app.state.csrf})
    assert answer.status_code == 400 and NUMBER not in answer.text and "look the product up" in answer.text


def test_the_body_cannot_turn_a_dry_run_off(tmp_path):
    """Review round 2, A11: /api/pay took dry_run from the request body."""
    from everything_checkout.engine.models import Outcome, Product, Variant

    calls = []

    class PayingEngine(FakeEngine):
        product_obj = Product("https://s.example.com/products/x", "shopify", "X", "s.example.com", 1300,
                              variants=[Variant("1", "X", 1300, True, {})])  # fmt: skip

        def product(self, url):
            return self.product_obj

        async def pay(self, order, source, dry_run=True, shown=None, confirmed=None):
            calls.append(dry_run)
            source.wipe()
            return Outcome("dry_run_ok", "stopped", 1300)

    config = Config.from_env({"EC_DATA_DIR": str(tmp_path)})
    app = create_app(config, engine=PayingEngine())
    client = TestClient(app, base_url="http://127.0.0.1:8890")
    buyer = {
        "email": "a@b.co",
        "name": "A B",
        "line1": "1 Main St",
        "city": "X",
        "state": "IL",
        "zip": "62701",
    }
    body = {"url": PayingEngine.product_obj.url, "buyer": buyer, "dry_run": False,
            "card": {"number": NUMBER, "expiry": "12/30", "cvc": "123"}}  # fmt: skip
    client.post("/api/pay", json=body, headers={"X-EC-CSRF": app.state.csrf})
    assert calls == [True]
