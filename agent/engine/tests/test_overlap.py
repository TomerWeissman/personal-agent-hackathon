"""Overlap: the checkout opens the moment the price is in when the address and email are already complete
(variant id from the same lookup); never before they are complete, never without required options."""

from fastapi.testclient import TestClient

from everything_checkout.config import Config
from everything_checkout.engine.models import Product, Variant
from everything_checkout.web.app import create_app

URL = "https://s.example-store.com/products/mug"
BUYER = {"email": "a@b.co", "name": "Test Buyer", "phone": "2175550123", "line1": "100 N Main St",
         "city": "Springfield", "state": "IL", "zip": "62701"}  # fmt: skip


class Engine:
    history: list = []

    def __init__(self, options=None):
        variants = [
            Variant("701", "S", 1095, True, {"Size": "S"}),
            Variant("702", "M", 1095, True, {"Size": "M"}),
        ]
        self.item = Product(
            URL,
            "shopify",
            "Mug",
            "s",
            1095,
            options=options or {},
            variants=variants[:1] if not options else variants,
        )
        self.started = []

    async def lookup(self, url):
        return self.item

    def product(self, url):
        return self.item if url == URL else None

    def request_prestage(self, order, wait_s=None):
        self.started.append((order.variant.id if order.variant else "", wait_s))

    async def close(self):
        pass


def _post(tmp_path, engine, body):
    app = create_app(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), engine=engine)
    client = TestClient(app, base_url="http://127.0.0.1:8890")
    return client.post("/api/lookup", json=body, headers={"X-EC-CSRF": app.state.csrf})


def test_complete_address_starts_the_checkout_at_once(tmp_path):
    engine = Engine()
    answer = _post(tmp_path, engine, {"url": URL, "buyer": BUYER, "quantity": 1})
    assert answer.json()["staging"] is True and engine.started == [("701", 0)]


def test_no_checkout_before_the_address_and_email_are_complete(tmp_path):
    engine = Engine()
    assert _post(tmp_path, engine, {"url": URL}).json()["staging"] is False
    assert _post(tmp_path, engine, {"url": URL, "buyer": {**BUYER, "email": ""}}).json()["staging"] is False
    assert _post(tmp_path, engine, {"url": URL, "buyer": {**BUYER, "zip": ""}}).json()["staging"] is False
    assert engine.started == []


def test_no_checkout_until_required_options_are_chosen(tmp_path):
    engine = Engine(options={"Size": ["S", "M"]})
    assert _post(tmp_path, engine, {"url": URL, "buyer": BUYER}).json()["staging"] is False
    assert (
        _post(tmp_path, engine, {"url": URL, "buyer": BUYER, "options": {"Size": "M"}}).json()["staging"]
        is True
    )
    assert engine.started == [("702", 0)]
