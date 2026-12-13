"""Real-purchase page: the buyer hand-off (docs/PRD-buyer-handoff.md R12), behind EC_BUY_HANDOFF=1 in buy.env.
A FAKE engine and a fake hand-off only: no browser, no store, no card (nothing here presses anything)."""

import asyncio
import json
import time
from dataclasses import dataclass

from everything_checkout.buy.app import SESSION_COOKIE
from everything_checkout.buy.handoff import LINK_NOTE, BuyHandoff, enabled, store_link
from everything_checkout.engine.models import Buyer, Order, Product, Variant
from everything_checkout.widget.handoff_desk import HandoffDesk
from tests.buy_fakes import BUYER, PRODUCT_URL, TEST_CARD, FakeEngine, Page

ON = {"EC_BUY_HANDOFF": "1"}
SIGN_IN_WALL = "the checkout needs an account (sign-in only)"


@dataclass
class Area:
    width: float = 300
    height: float = 80


class FakeHandoff:
    """One picture of the challenge's region, the clicks it is given, then "solved" after `lasts` seconds."""

    made: list = []
    lasts = 0.6

    def __init__(self, page):
        self.page, self.result, self.counts, self.clicks, self.sent = page, "", {}, [], False
        self.start = time.monotonic()
        FakeHandoff.made.append(self)

    async def ending(self):
        return "solved" if time.monotonic() - self.start > self.lasts else ""

    async def picture(self):
        if self.sent:
            return None
        self.sent = True
        return 1, "QUJD", Area()

    async def click(self, seq, fx, fy):
        self.clicks.append((seq, fx, fy))
        return "sent"

    async def close(self, result):
        self.result = self.result or result


def order(url=PRODUCT_URL, variant=None, platform="shopify"):
    product = Product(url=url, platform=platform, name="Sticker", store="shop.example", price_cents=1500)
    return Order(product=product, variant=variant, quantity=1, buyer=Buyer(**BUYER), options={})


class Engine:
    def __init__(self):
        self.events, self.staged, self.on_handoff = [], None, None

    def emit(self, event):
        self.events.append(event)


def gate(switch=lambda: True):
    desk = HandoffDesk(None, factory=FakeHandoff)
    handoff = BuyHandoff(switch, desk)
    engine = Engine()
    handoff.attach(engine)
    return handoff, engine


def stage(name):
    return {"type": "stage", "name": name, "status": "start"}


# --- the switch (off by default; R11's rule for this page) ---


def test_switch_reads_only_ec_buy_handoff():
    assert (
        enabled(ON)
        and not enabled({})
        and not enabled({"EC_HANDOFF": "1"})
        and not enabled({"EC_BUY_HANDOFF": "0"})
    )


def test_off_by_default_no_hook_no_routes_no_link(tmp_path):
    with Page(tmp_path) as page:
        csrf = page.sign_in()
        page.staged(csrf)
        assert page.app.state.handoff is None
        assert getattr(page.engine, "on_handoff", None) is None
        assert page.api("handoff/stream").status_code == 404
        assert page.api("handoff/click", {"id": "x", "seq": 1, "fx": 0.5, "fy": 0.5}, csrf).status_code == 404
        assert page.api("store-link").json() == {"link": None}
        assert page.client.get("/buy/static/handoff.js").status_code == 404
        assert 'name="ec-handoff" content="0"' in page.client.get("/buy").text


def test_on_wires_the_hook_and_the_panel(tmp_path):
    with Page(tmp_path, env=ON) as page:
        csrf = page.sign_in()
        page.staged(csrf)
        handoff = page.app.state.handoff
        assert page.engine.on_handoff == handoff.on_handoff
        assert handoff.desk.watch_hub is None  # no live view on this page: region pictures only
        assert 'name="ec-handoff" content="1"' in page.client.get("/buy").text
        script = page.client.get("/buy/static/handoff.js")
        assert script.status_code == 200 and "mountHandoff" in script.text
        # The picture is a data: image; the page's CSP already allows exactly that (R12).
        assert "img-src 'self' https: data:" in script.headers["content-security-policy"]


def test_turning_the_switch_off_needs_no_restart(tmp_path):
    with Page(tmp_path, env=ON) as page:
        handoff = page.app.state.handoff
        page.settings.env_file.write_text("EC_BUY_HANDOFF=0\n")
        handoff.owner = "someone"
        assert asyncio.run(handoff.on_handoff(object())) == "hand-off is off"


# --- region pictures, the session's own hand-off, clicks only (R2, R4, R8 on this page's session) ---


def test_the_buyer_who_asked_sees_the_picture_and_clicks_others_cannot(tmp_path):
    FakeHandoff.made.clear()
    with Page(tmp_path, engine=make_engine(), env=ON, approve=("a@example.com", "b@example.com")) as page:
        handoff = page.app.state.handoff
        handoff.desk.factory = FakeHandoff
        csrf_b = page.sign_in("b@example.com")
        cookie_b = page.client.cookies.get(SESSION_COOKIE)
        csrf_a = page.sign_in("a@example.com")
        cookie_a = page.client.cookies.get(SESSION_COOKIE)
        page.staged(csrf_a)  # A asked for the run: the hand-off is A's
        challenge_page = object()
        result = page.client.portal.start_task_soon(handoff.on_handoff, challenge_page)
        end = time.time() + 2
        while handoff.desk.current(csrf_a) is None and time.time() < end:
            time.sleep(0.01)
        desk = handoff.desk.current(csrf_a)
        assert desk is not None
        click = {"id": desk.id, "seq": 1, "fx": 0.5, "fy": 0.5}

        def as_user(cookie):
            page.client.cookies.clear()
            page.client.cookies.set(SESSION_COOKIE, cookie, domain="127.0.0.1", path="/")

        as_user(cookie_b)
        assert page.api("handoff/click", click, csrf_b).status_code == 404  # not B's hand-off
        as_user(cookie_a)
        assert page.api("handoff/click", click, "wrong").status_code == 403  # CSRF
        no_origin = page.client.post("/buy/api/handoff/click", json=click,
                                     headers={"Origin": "https://evil.example", "X-EC-CSRF": csrf_a})  # fmt: skip
        assert no_origin.status_code == 403
        keys = page.api("handoff/click", {"id": desk.id, "text": "hello"}, csrf_a)
        assert keys.status_code == 400  # clicks only: no keys, no text
        assert page.api("handoff/click", {**click, "id": "stale"}, csrf_a).status_code == 409
        assert page.api("handoff/click", click, csrf_a).status_code == 202
        stream = page.api("handoff/stream").text
        assert result.result(timeout=3) == "solved"
        events = [line for line in stream.splitlines() if line.startswith("data: ")]
        picture = json.loads(events[0][6:])
        assert picture == {"id": desk.id, "seq": 1, "jpeg": "QUJD", "w": 300, "h": 80}
        assert json.loads(events[-1][6:]) == {"result": "solved"}
        assert FakeHandoff.made[-1].page is challenge_page and FakeHandoff.made[-1].clicks == [(1, 0.5, 0.5)]
        assert [e["state"] for e in page.engine.emitted if e.get("type") == "handoff"] == ["open", "closed"]


# --- never during or after card typing (R12) ---


def test_no_hand_off_once_the_card_is_being_typed():
    async def run():
        handoff, engine = gate()
        engine.staged = type("Staged", (), {"page": object()})()
        handoff.pay_started("me", order())
        handoff.on_event(stage("type card"))
        during = await handoff.on_handoff(engine.staged.page)
        handoff.pay_ended()
        after_same_page = await handoff.on_handoff(engine.staged.page)
        return during, after_same_page, engine.events

    during, after, events = asyncio.run(run())
    assert during == after == "a card was already typed"
    assert events == []  # no panel was ever opened


def test_late_typing_event_after_the_pay_still_counts():
    handoff, engine = gate()
    engine.staged = type("Staged", (), {"page": object()})()
    handoff.pay_started("me", order())
    handoff.pay_ended()  # the HTTP call returned before the consumer saw the engine's last events
    handoff.on_event(stage("type card"))
    assert asyncio.run(handoff.on_handoff(engine.staged.page)) == "a card was already typed"
    assert order().fingerprint() in handoff.typed


def test_a_fresh_page_before_any_card_gets_the_hand_off():
    FakeHandoff.lasts = 0.0

    async def run():
        handoff, engine = gate()
        handoff.claim("me", order())
        return await handoff.on_handoff(object()), engine.events

    try:
        result, events = asyncio.run(run())
    finally:
        FakeHandoff.lasts = 0.6
    assert result == "solved"
    assert [e["state"] for e in events] == ["open", "closed"]


def test_no_buyer_no_hand_off():
    handoff, _engine = gate()
    assert asyncio.run(handoff.on_handoff(object())) == "no buyer"


# --- the store's own link: sign-in walls and unsolved CAPTCHAs, before any card, never after Place order ---


def test_sign_in_wall_gives_the_store_link_to_the_buyer_who_asked_only():
    handoff, _engine = gate()
    handoff.claim("me", order())
    assert handoff.link("me") is None  # nothing stopped yet
    handoff.on_event({"type": "error", "where": "prestage", "message": SIGN_IN_WALL})
    assert handoff.link("me") == {"url": PRODUCT_URL, "why": "sign-in", "note": LINK_NOTE}
    assert handoff.link("someone-else") is None and handoff.link("") is None


def test_unsolved_captcha_gives_the_link_and_a_later_plain_error_keeps_it():
    FakeHandoff.lasts = 0.0

    async def run():
        handoff, _engine = gate()
        handoff.claim("me", order())
        handoff.desk.factory = Unsolved
        result = await handoff.on_handoff(object())
        handoff.on_event({"type": "error", "where": "prestage", "message": "x blocks automated checkouts"})
        return result, handoff.link("me")

    class Unsolved(FakeHandoff):
        async def ending(self):
            return "took too long"

    try:
        result, link = asyncio.run(run())
    finally:
        FakeHandoff.lasts = 0.6
    assert result == "took too long" and link["why"] == "captcha"


def test_pay_stopped_for_an_unsolved_captcha_gives_the_link():
    handoff, _engine = gate()
    handoff.pay_started("me", order())
    handoff.on_event({"type": "outcome", "status": "stopped", "pressed": False,
                      "message": "a CAPTCHA before payment wasn't solved (took too long)"})  # fmt: skip
    handoff.pay_ended()
    assert handoff.link("me")["why"] == "captcha"


def test_no_link_after_place_order_ever_for_that_order():
    handoff, _engine = gate()
    handoff.pay_started("me", order())
    handoff.on_event(stage("Place order (once)"))
    handoff.on_event({"type": "outcome", "status": "unclear", "pressed": True, "message": SIGN_IN_WALL})
    handoff.pay_ended()
    assert handoff.link("me") is None
    handoff.claim("me", order())  # a new pre-stage of the same order hits a sign-in wall
    handoff.on_event({"type": "error", "where": "prestage", "message": SIGN_IN_WALL})
    assert handoff.link("me") is None


def test_no_link_once_a_card_was_typed_for_that_order():
    handoff, _engine = gate()
    handoff.pay_started("me", order())
    handoff.on_event(stage("type card"))
    handoff.on_event({"type": "outcome", "status": "stopped", "pressed": False, "message": SIGN_IN_WALL})
    assert handoff.link("me") is None  # during the Pay
    handoff.pay_ended()
    assert handoff.link("me") is None  # and after it


def test_no_link_with_the_switch_off():
    handoff, _engine = gate(switch=lambda: False)
    handoff.claim("me", order())
    handoff.on_event({"type": "error", "where": "prestage", "message": SIGN_IN_WALL})
    assert handoff.link("me") is None


def test_store_link_shapes_and_no_card_data():
    variant = Variant(id="4242", title="Default", price_cents=1500)
    shopify = store_link(order(variant=variant))
    assert (
        shopify.startswith("https://shop.example/cart/4242:1?")
        and "checkout%5Bemail%5D=buyer%40example.com" in shopify
    )
    assert "4242424242424242" not in shopify and "cvc" not in shopify.lower()
    gumroad = store_link(order(url="https://someone.gumroad.com/l/thing", platform="generic"))
    assert gumroad == "https://someone.gumroad.com/l/thing?wanted=true"
    assert store_link(order(url="http://plain.example/p", platform="generic")) == ""


# --- the page end to end with the fake engine ---


class StagesEngine(FakeEngine):
    """Says what a real engine says during a real Pay: the card typed, Place order pressed."""

    emitted: list

    def emit(self, event):
        self.emitted.append(event)
        super().emit(event)

    async def pay(self, order, source, dry_run=True, shown=None, confirmed=None):
        self.emit({"type": "stage", "name": "type card", "status": "start"})
        if not dry_run:
            self.emit({"type": "stage", "name": "Place order (once)", "status": "start"})
        return await super().pay(order, source, dry_run, shown, confirmed)


def make_engine():
    engine = StagesEngine()
    engine.emitted = []
    return engine


def wait_for(check, cap=2.0):
    end = time.time() + cap
    while not check() and time.time() < end:
        time.sleep(0.01)
    return check()


def test_page_sign_in_wall_link_then_none_after_a_real_order(tmp_path):
    with Page(tmp_path, engine=make_engine(), env=ON, real_on=True) as page:
        csrf = page.sign_in()
        body = page.staged(csrf)
        page.engine.emit({"type": "error", "where": "prestage", "message": SIGN_IN_WALL})
        assert wait_for(lambda: page.api("store-link").json()["link"] is not None)
        assert page.api("store-link").json()["link"]["url"] == PRODUCT_URL
        out = page.api("pay-real", {**body, "card": dict(TEST_CARD), "shown_total_cents": 1999}, csrf)
        assert out.json()["outcome"]["status"] == "placed"
        page.engine.emit({"type": "error", "where": "prestage", "message": SIGN_IN_WALL})
        time.sleep(0.1)
        assert page.api("store-link").json() == {"link": None}
        assert page.engine.presses == 1


def test_page_dry_run_typing_blocks_the_hand_off_on_that_page(tmp_path):
    with Page(tmp_path, engine=make_engine(), env=ON) as page:
        csrf = page.sign_in()
        body = page.staged(csrf)
        handoff = page.app.state.handoff
        page.engine.staged = type("Staged", (), {"page": object()})()
        page.api("pay", {**body, "card": dict(TEST_CARD), "shown_total_cents": 1999}, csrf)
        assert wait_for(lambda: page.engine.staged.page in handoff.typed_pages)
        answer = page.client.portal.call(handoff.on_handoff, page.engine.staged.page)
        assert answer == "a card was already typed"
