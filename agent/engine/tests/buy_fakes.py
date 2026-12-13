"""A fake engine and helpers for the real-purchase page tests. No browser, no store, no card ever charged:
the fake records each Pay (and each "press" of Place order) so the tests can prove the gate and the single press.
"""

import asyncio
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from fastapi.testclient import TestClient

from everything_checkout.buy.app import PRE_COOKIE, create_app
from everything_checkout.buy.settings import Settings
from everything_checkout.engine.models import Outcome, Product
from everything_checkout.engine.runner import Refused

BASE = "https://127.0.0.1"
ORIGIN = {"Origin": BASE}
EMAIL = "tester@example.com"
PRODUCT_URL = "https://shop.example/products/sticker"
BUYER = {"email": "buyer@example.com", "name": "Test Buyer", "phone": "2175550123", "line1": "100 N Main St",
         "line2": "", "city": "Springfield", "state": "IL", "zip": "62701"}  # fmt: skip
TEST_CARD = {"number": "4242 " * 3 + "4242", "expiry": "12/30", "cvc": "123"}
# Visa's public test number, which the engine's dry-run list doesn't hold: used only to prove a dry run refuses
# anything but the 4242 card. Never a real card; nothing here reaches a store.
NOT_4242 = {"number": "4111 1111 1111 1111", "expiry": "12/30", "cvc": "123"}


@dataclass
class FakeConfig:
    allow_real: bool = False


@dataclass
class FakeEngine:
    total_cents: int = 1999
    currency: str = "USD"
    outcome: str = "placed"
    pay_total: int | None = None  # what the checkout shows at Pay (None: same as staged)
    config: FakeConfig = field(default_factory=FakeConfig)
    queues: list = field(default_factory=list)
    pays: list = field(default_factory=list)
    presses: int = 0
    cancels: int = 0
    closed: int = 0
    history: list = field(default_factory=list)
    pay_delay: float = 0.0

    def subscribe(self):
        queue = asyncio.Queue()
        self.queues.append(queue)
        return queue

    def unsubscribe(self, queue):
        if queue in self.queues:
            self.queues.remove(queue)

    def emit(self, event):
        for queue in list(self.queues):
            queue.put_nowait(event)

    async def lookup(self, url):
        if not url.startswith("https://"):
            raise Refused("that doesn't look like a product link")
        return self.product(url)

    def product(self, url):
        return Product(url=url, platform="shopify", name="Sticker", store="shop.example", price_cents=1500)

    prestage_delay: float = 0.0

    def request_prestage(self, order, wait_s=None):
        fingerprint = (
            order.fingerprint()
        )  # carried by the event, as the real engine does (review round 2, A8)
        if self.prestage_delay:
            asyncio.get_running_loop().call_later(self.prestage_delay, self._staged_prices, fingerprint)
            return
        self._staged_prices(fingerprint)

    def _staged_prices(self, fingerprint=""):
        prices = {"subtotal_cents": 1500, "shipping_cents": 300, "tax_cents": self.total_cents - 1800,
                  "total_cents": self.total_cents, "currency": self.currency}  # fmt: skip
        self.emit(
            {
                "type": "prices",
                "run": "r",
                "prices": prices,
                "method": "shopify",
                "line_items": ["Sticker"],
                "fingerprint": fingerprint,
            }  # fmt: skip
        )

    async def pay(self, order, source, dry_run=True, shown=None, confirmed=None):
        self.pays.append({"dry_run": dry_run, "shown": shown, "confirmed": confirmed,
                          "allow_real": self.config.allow_real, "test_card": source.is_test_card()})  # fmt: skip
        if dry_run and not source.is_test_card():
            raise Refused("a dry run takes only a processor test card (the 4242 one)")
        if not dry_run and not self.config.allow_real:
            raise Refused("real orders are off")
        if self.pay_delay:
            await asyncio.sleep(self.pay_delay)
        total = self.pay_total if self.pay_total is not None else self.total_cents
        if confirmed is None and shown is not None and total != shown:
            return Outcome("asked", f"Total is ${total / 100:.2f}. Pay?", total)
        if dry_run:
            return Outcome("dry_run_ok", "stopped before Place order", total)
        self.presses += 1
        if self.outcome == "placed":
            return Outcome("placed", "order taken", total, "1001", pressed=True)
        return Outcome(self.outcome, "no confirmation appeared", total, pressed=True)

    async def cancel(self):
        self.cancels += 1

    async def close(self):
        self.closed += 1


def make_settings(tmp_path: Path, env: dict | None = None, real_on: bool = False) -> Settings:
    settings = Settings.load(tmp_path / "buy-data")
    lines = [f"{k}={v}" for k, v in (env or {}).items()]
    if real_on:
        lines.append("EC_BUY_REAL=1")
        settings.flag_file.touch()
    if lines:
        settings.env_file.write_text("\n".join(lines) + "\n")
        settings.env_file.chmod(0o600)
    settings.env = {k: v for k, v in (l.split("=", 1) for l in lines)}  # noqa: E741
    return settings


class Page:
    """A TestClient on the app with an outbox for sign-in links and notices."""

    def __init__(self, tmp_path, engine=None, env=None, real_on=False, approve=(EMAIL,)):
        self.settings = make_settings(tmp_path, env, real_on)
        self.engine = engine or FakeEngine()
        self.links, self.notices = [], []
        self.app = create_app(
            self.settings, engine=self.engine,
            link_sender=lambda to, link: self.links.append((to, link)),
            notice_sender=lambda to, subject, text: self.notices.append((to, subject, text)),
        )  # fmt: skip
        for email in approve:
            self.app.state.store.approve(email)
        self.client = TestClient(self.app, base_url=BASE)

    def __enter__(self):
        self.client.__enter__()
        return self

    def __exit__(self, *exc):
        self.client.__exit__(*exc)

    def pre(self) -> str:
        self.client.get("/buy")
        return self.client.cookies.get(PRE_COOKIE)

    def wait_links(self, n=1, cap=2.0):
        end = time.time() + cap
        while len(self.links) < n and time.time() < end:
            time.sleep(0.02)
        return self.links

    def sign_in(self, email=EMAIL) -> str:
        pre = self.pre()
        self.client.post("/buy/signin", data={"email": email, "pre": pre}, headers=ORIGIN)
        link = self.wait_links()[-1][1]
        token = re.search(r"token=([^&]+)", link).group(1)
        answer = self.client.post("/buy/auth", data={"token": token, "pre": pre}, headers=ORIGIN,
                                  follow_redirects=False)  # fmt: skip
        assert answer.status_code == 303, answer.text
        return self.csrf()

    def csrf(self) -> str:
        page = self.client.get("/buy").text
        return re.search(r'name="ec-csrf" content="([^"]+)"', page).group(1)

    def api(self, path, body=None, csrf=None, headers=None):
        merged = {**ORIGIN, "X-EC-CSRF": csrf or "", **(headers or {})}
        if body is None:
            return self.client.get(f"/buy/api/{path}")
        return self.client.post(f"/buy/api/{path}", json=body, headers=merged)

    def staged(self, csrf, url=PRODUCT_URL) -> dict:
        self.api("lookup", {"url": url}, csrf)
        order = {"url": url, "options": {}, "quantity": 1, "buyer": BUYER}
        assert self.api("prestage", order, csrf).status_code == 200
        end = time.time() + 2
        prices = self.app.state.prices
        while not prices.staged and time.time() < end:
            time.sleep(0.02)
        return order


def no_card_in(text: str) -> bool:
    digits = re.sub(r"\D", "", text)
    return "4242424242424242" not in digits and "4111111111111111" not in digits
