"""Local demo widget (EC_WIDGET_PAGE=demo): the page gets a session, options pick the variant and quantity goes
into the order, only test cards reach the engine, and every pay is a dry run. No browser, no store visited."""

import asyncio
import re

import pytest
from fastapi.testclient import TestClient

from everything_checkout.engine.models import Product, Variant
from everything_checkout.stores.lookup import _shopify_product
from everything_checkout.widget.app import WidgetConfig, create_widget_app
from tests.test_widget_app import BUYER, FakeEngine

BASE = "http://127.0.0.1:8898"
URL = "https://shop.example-store.com/products/book"


class OptionEngine(FakeEngine):
    def __init__(self):
        super().__init__()
        self.product_obj = Product(URL, "shopify", "Book", "shop.example-store.com", 1300,
                                   options={"Format": ["CD + MP3", "MP3 only"]},
                                   variants=[Variant("11", "CD", 1300, True, {"Format": "CD + MP3"}),
                                             Variant("22", "MP3", 999, True, {"Format": "MP3 only"})])  # fmt: skip
        self.orders = []

    def product(self, url):
        return self.product_obj if url == URL else None

    def request_prestage(self, order):
        self.orders.append(order)
        super().request_prestage(order)


@pytest.fixture
def demo(tmp_path):
    env = {"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "demo",
           "EC_WIDGET_PORT": "8898", "EC_WIDGET_PUBLIC_URL": BASE, "EC_WIDGET_TRUST_FORWARDED": "0"}  # fmt: skip
    engine = OptionEngine()
    app = create_widget_app(WidgetConfig.from_env(env), engine=engine)
    return TestClient(app, base_url=BASE), engine


def _headers(client):
    page = client.get("/")
    assert page.status_code == 200 and "demo-widget.js" in page.text
    assert "img-src 'self' data: https:" in page.headers["content-security-policy"]
    token = page.text.split('name="ec-csrf" content="', 1)[1].split('"', 1)[0]
    return {"X-EC-CSRF": token, "Origin": BASE}


def _order(**extra):
    return {"url": URL, "buyer": BUYER, "options": {"Format": "MP3 only"}, "quantity": 3, **extra}


def test_options_pick_the_variant_and_quantity_goes_in_the_order(demo):
    client, engine = demo
    headers = _headers(client)
    looked = client.post("/api/lookup", json={"url": URL}, headers=headers).json()["product"]
    assert looked["options"] == {"Format": ["CD + MP3", "MP3 only"]} and looked["supported"] is True
    assert client.post("/api/prestage", json=_order(), headers=headers).status_code == 200
    order = engine.orders[-1]
    assert order.variant.id == "22" and order.quantity == 3 and order.item_cents == 2997
    assert order.buyer.name == BUYER["name"]  # the page sends the name on card as the shipping name


def test_demo_pay_is_a_dry_run_with_test_cards_only(demo):
    client, engine = demo
    headers = _headers(client)
    client.post("/api/lookup", json={"url": URL}, headers=headers)
    client.post("/api/prestage", json=_order(), headers=headers)
    card = {"number": "4111 1111 1111 1111", "expiry": "12 / 30", "cvc": "123"}
    refused = client.post(
        "/api/pay", json=_order(card=card, consent=True, shown_total_cents=2515), headers=headers
    )
    assert refused.status_code == 400 and "test cards" in refused.text and engine.paid == []
    card = {"number": "4242 4242 4242 4242", "expiry": "12 / 30", "cvc": "123"}
    ok = client.post(
        "/api/pay", json=_order(card=card, consent=True, shown_total_cents=2515), headers=headers
    )
    assert ok.status_code == 200 and ok.json()["outcome"]["status"] == "dry_run_ok"
    assert engine.paid == [{"dry_run": True, "test": True, "digits": 16}]


def test_demo_page_posts_need_csrf_and_our_origin(demo):
    client, _ = demo
    headers = _headers(client)
    assert client.post("/api/lookup", json={"url": URL}, headers={"Origin": BASE}).status_code == 403
    assert client.post("/api/lookup", json={"url": URL},
                       headers={**headers, "Origin": "https://evil.example.net"}).status_code == 403  # fmt: skip
    assert client.get("/", headers={"Host": "evil.example.net"}).status_code == 403


def test_shopify_options_keep_the_store_order_and_the_picture():
    data = {"title": "Tee", "handle": "tee", "options": [{"name": "Size"}],
            "featured_image": "//cdn.shopify.com/s/files/tee.jpg",
            "variants": [{"id": 1, "option1": "S", "price": 1000}, {"id": 2, "option1": "M", "price": 1000},
                         {"id": 3, "option1": "L", "price": 1000}, {"id": 4, "option1": "XL", "price": 1000}]}  # fmt: skip
    product = _shopify_product("https://s.example-store.com/products/tee", data, True, "products.js")
    assert product.options == {"Size": ["S", "M", "L", "XL"]}  # not sorted (L, M, S, XL)
    assert product.image == "https://cdn.shopify.com/s/files/tee.jpg"


class Flag:
    def __init__(self):
        self.on = False

    def done(self):
        return not self.on

    def locked(self):
        return self.on


def test_a_run_in_progress_is_never_taken_over_by_another_session(demo):
    client, engine = demo
    engine._staging, engine._pay_lock = Flag(), Flag()
    first, second = _headers(client), _headers(client)  # two tabs through the same tunnel: same IP
    client.post("/api/lookup", json={"url": URL}, headers=first)
    assert client.post("/api/prestage", json=_order(), headers=first).status_code == 200
    engine._staging.on = True  # first's checkout is being built
    busy = client.post("/api/lookup", json={"url": URL}, headers=second)
    assert busy.status_code == 409 and "Another run is in progress" in busy.text
    assert client.post("/api/prestage", json=_order(), headers=second).status_code == 409
    engine._staging.on = False
    engine._pay_lock.on = True  # first's dry run is going
    card = {"number": "4242 4242 4242 4242", "expiry": "12 / 30", "cvc": "123"}
    paid = client.post(
        "/api/pay", json=_order(card=card, consent=True, shown_total_cents=2515), headers=second
    )
    assert paid.status_code in (400, 409) and engine.paid == []
    assert client.post("/api/cancel", json={}, headers=second).status_code == 200
    assert engine.staged is not None  # another session's cancel never drops first's checkout
    engine._pay_lock.on = False
    assert (
        client.post("/api/lookup", json={"url": URL}, headers=second).status_code == 200
    )  # idle: a reload may


def test_the_same_session_pressing_pay_again_during_its_run_changes_nothing(demo):
    client, engine = demo
    engine._pay_lock = Flag()
    headers = _headers(client)
    client.post("/api/lookup", json={"url": URL}, headers=headers)
    client.post("/api/prestage", json=_order(), headers=headers)
    engine._pay_lock.on = True

    async def busy_pay(*_a, **_k):
        from everything_checkout.engine.runner import Busy

        raise Busy("a purchase is already running")

    engine.pay = busy_pay
    card = {"number": "4242 4242 4242 4242", "expiry": "12 / 30", "cvc": "123"}
    again = client.post(
        "/api/pay", json=_order(card=card, consent=True, shown_total_cents=2515), headers=headers
    )
    assert again.status_code == 409 and engine.paid == []


def test_price_line_wording_for_no_tax_and_free_shipping():
    """Runs the page's own includes() in Node (Playwright's bundled one; no browser)."""
    import json
    import re
    import subprocess
    from pathlib import Path

    import playwright

    node = Path(playwright.__file__).parent / "driver" / "node"
    js = (Path(__file__).parents[1] / "src/everything_checkout/widget/static/demo-widget.js").read_text()
    body = re.search(r"  function includes\(p\) \{.*?\n  \}\n", js, re.S).group(0)
    cases = [{"shipping_cents": 795, "tax_cents": 369}, {"shipping_cents": 563, "tax_cents": None},
             {"shipping_cents": 0, "tax_cents": 216}, {"shipping_cents": 0, "tax_cents": 0}]  # fmt: skip
    script = ("const money = c => '$' + (c / 100).toFixed(2);\n" + body
              + f"console.log(JSON.stringify({json.dumps(cases)}.map(includes)));")  # fmt: skip
    out = subprocess.run(
        [str(node), "-e", script], capture_output=True, text=True, timeout=20, check=True
    ).stdout
    assert json.loads(out) == ["Includes $7.95 shipping and $3.69 tax", "Includes $5.63 shipping, no tax",
                               "Includes free shipping and $2.16 tax", "Includes free shipping, no tax"]  # fmt: skip


# ---- live watch view (Builder B's engine/screencast.py), demo page only ----------------------------------------
def test_pay_streams_the_run_to_its_own_visitor_only(demo, monkeypatch):
    from everything_checkout.engine import screencast
    from everything_checkout.widget import app as app_mod

    client, engine = demo
    hub = client.app.state.watch_hub
    started, stopped = [], []

    async def start(page, run_id, visitor_id, fps=5, **sharp):
        started.append((page, run_id, visitor_id))
        watch = screencast.Watch(run_id, visitor_id)
        watch.offer("/9j/AAAA")  # one tiny JPEG-looking frame
        hub.watches[run_id] = watch
        return watch

    async def stop(run_id):
        stopped.append(run_id)
        watch = hub.watches.get(run_id)
        if watch:
            watch.end()

    monkeypatch.setattr(hub, "start", start)
    monkeypatch.setattr(hub, "stop", stop)
    monkeypatch.setattr(app_mod, "WATCH_WAIT_S", 1)
    mine, other = _headers(client), _headers(client)
    client.post("/api/lookup", json={"url": URL}, headers=mine)
    client.post("/api/prestage", json=_order(), headers=mine)
    engine.staged.page = object()  # the staged checkout page the stream is taken from
    card = {"number": "4242 4242 4242 4242", "expiry": "12 / 30", "cvc": "123"}
    ok = client.post("/api/pay", json=_order(card=card, consent=True, shown_total_cents=2515), headers=mine)
    assert ok.status_code == 200
    token = mine["X-EC-CSRF"]
    assert started == [(engine.staged.page, token, token)] and stopped == [token, token]  # new link, run end
    live = screencast.Watch(token, token)  # a run in progress: one frame waiting, then the run ends
    live.offer("/9j/AAAA")
    live.queue.put_nowait(screencast.END)
    hub.watches[token] = live
    seen = client.get("/api/watch", params={"s": token}).text
    assert "event: frame" in seen and "/9j/AAAA" in seen and seen.rstrip().endswith("data: {}")
    theirs = client.get("/api/watch", params={"s": other["X-EC-CSRF"]}).text
    assert "event: frame" not in theirs and "event: end" in theirs  # never another visitor's frames
    assert client.get("/api/watch", params={"s": "guess"}).status_code == 403


def test_no_watch_view_outside_the_demo_page(tmp_path):
    local = create_widget_app(
        WidgetConfig.from_env({"EC_WIDGET_DATA_DIR": str(tmp_path / "l")}), OptionEngine()
    )
    assert local.state.watch_hub is None


def _pay_once(client, headers):
    client.post("/api/lookup", json={"url": URL}, headers=headers)
    client.post("/api/prestage", json=_order(), headers=headers)
    card = {"number": "4242 4242 4242 4242", "expiry": "12 / 30", "cvc": "123"}
    return client.post(
        "/api/pay", json=_order(card=card, consent=True, shown_total_cents=2515), headers=headers
    )


def test_no_staged_page_means_live_view_unavailable_and_a_warning(demo, caplog):
    """Tomer's 8898 test: the panel waited forever and the log said nothing. Now the server logs why at WARNING
    and the visitor's stream ends with "unavailable" instead of waiting."""
    client, engine = demo
    headers = _headers(client)
    with caplog.at_level("INFO"):
        assert _pay_once(client, headers).status_code == 200  # FakeEngine's staged checkout has no page
    assert "live view not started: no staged checkout page" in caplog.text
    assert any(r.levelname == "WARNING" for r in caplog.records if "live view" in r.getMessage())
    seen = client.get("/api/watch", params={"s": headers["X-EC-CSRF"]}).text
    assert "event: unavailable" in seen and "event: frame" not in seen


def test_a_failed_start_is_logged_with_its_reason_and_ends_the_stream(demo, caplog):
    client, engine = demo
    hub = client.app.state.watch_hub
    fronted = []

    class Page:
        async def bring_to_front(self):
            fronted.append(True)

    async def refuse(*_a, **_k):
        raise RuntimeError("CDP session refused")

    hub.start = refuse
    headers = _headers(client)
    client.post("/api/lookup", json={"url": URL}, headers=headers)
    client.post("/api/prestage", json=_order(), headers=headers)
    engine.staged.page = Page()
    card = {"number": "4242 4242 4242 4242", "expiry": "12 / 30", "cvc": "123"}
    with caplog.at_level("INFO"):
        ok = client.post(
            "/api/pay", json=_order(card=card, consent=True, shown_total_cents=2515), headers=headers
        )
    assert ok.status_code == 200 and ok.json()["outcome"]["status"] == "dry_run_ok"  # the dry run went on
    assert fronted == [True]
    assert "live view not started: RuntimeError: CDP session refused" in caplog.text
    assert "event: unavailable" in client.get("/api/watch", params={"s": headers["X-EC-CSRF"]}).text


def test_a_refused_pay_also_ends_a_waiting_live_view(demo):
    client, _ = demo
    headers = _headers(client)
    client.post("/api/lookup", json={"url": URL}, headers=headers)  # nothing staged: pay is refused
    card = {"number": "4242 4242 4242 4242", "expiry": "12 / 30", "cvc": "123"}
    assert (
        client.post(
            "/api/pay", json=_order(card=card, consent=True, shown_total_cents=2515), headers=headers
        ).status_code
        == 400
    )
    assert "event: unavailable" in client.get("/api/watch", params={"s": headers["X-EC-CSRF"]}).text


# ---- owner test mode, limits that name the wait, pacing, live view from the first page -------------------------
def _owner_app(tmp_path, owner="1"):
    env = {"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "demo",
           "EC_WIDGET_PORT": "8898", "EC_WIDGET_PUBLIC_URL": BASE, "EC_WIDGET_TRUST_FORWARDED": "0",
           "EC_DEMO_OWNER": owner}  # fmt: skip
    engine = OptionEngine()
    app = create_widget_app(WidgetConfig.from_env(env), engine=engine)
    return TestClient(app, base_url=BASE, client=("127.0.0.1", 50000)), engine


def _lookups(client, headers, count, extra=None):
    return [client.post("/api/lookup", json={"url": URL}, headers={**headers, **(extra or {})}).status_code
            for _ in range(count)]  # fmt: skip


def test_owner_mode_over_the_loopback_tunnel_gets_generous_limits(tmp_path):
    client, _ = _owner_app(tmp_path)
    headers = _headers(client)
    assert set(_lookups(client, headers, 40)) == {200}  # public: 20 per 10 min


def test_owner_mode_needs_the_flag_and_no_cloudflare_header(tmp_path):
    client, _ = _owner_app(tmp_path / "a", owner="0")
    headers = _headers(client)
    answers = _lookups(client, headers, 21)
    assert answers[:20] == [200] * 20 and answers[20] == 429
    client, _ = _owner_app(tmp_path / "b")
    headers = _headers(client)
    answers = _lookups(client, headers, 21, {"CF-Connecting-IP": "203.0.113.7"})  # through Cloudflare: public
    assert answers[20] == 429


def test_a_limit_names_itself_and_the_wait(tmp_path):
    client, _ = _owner_app(tmp_path, owner="0")
    headers = _headers(client)
    _lookups(client, headers, 20)
    hit = client.post("/api/lookup", json={"url": URL}, headers=headers)
    assert re.search(r"Too many product lookups in 10 minutes from here; try again in \d+ min", hit.text), (
        hit.text
    )


def test_fraud_limits_name_the_limit_and_the_wait():
    from everything_checkout.widget.fraud import SUCCESS, Fraud, LimitHit

    clock = [1_000_000.0]
    fraud = Fraud(clock=lambda: clock[0])
    for _ in range(3):
        fraud.check_purchase("c1", "d1", "h", 2000)
        fraud.record(SUCCESS, "c1", "d1", "h", 2000)
    with pytest.raises(
        LimitHit, match=r"This card reached its limit of 3 runs in 24 hours; try again in 24 h"
    ):
        fraud.check_purchase("c1", "d2", "h", 2000)
    owner = {"card_per_day": 300, "device_per_day": 300}
    fraud.check_purchase("c1", "d1", "h", 2000, owner)  # owner mode raises it


def test_engine_pages_are_watched_from_the_first_one(demo, monkeypatch):
    client, engine = demo
    hub = client.app.state.watch_hub
    started = []

    async def start(page, run_id, visitor_id, fps=5, **sharp):
        started.append(page)
        from everything_checkout.engine import screencast

        watch = screencast.Watch(run_id, visitor_id)
        watch.page = page
        hub.watches[run_id] = watch
        return watch

    monkeypatch.setattr(hub, "start", start)
    headers = _headers(client)
    client.post("/api/lookup", json={"url": URL}, headers=headers)  # takes the run for this session

    class Page:
        async def bring_to_front(self):
            pass

    first, second = Page(), Page()

    async def open_pages():
        client.app.state.on_engine_page(first)  # the engine opens the store for shipping and tax
        await asyncio.sleep(0.05)
        client.app.state.on_engine_page(first)  # the same page again: nothing new
        client.app.state.on_engine_page(second)  # a newer page of the same run replaces it
        await asyncio.sleep(0.05)

    asyncio.run(open_pages())
    assert started == [first, second]


def test_politeness_waits_are_shown_and_the_gap_is_configurable(tmp_path, monkeypatch):
    from everything_checkout.politeness import VisitBudget

    monkeypatch.setenv("EC_VISIT_PACING", "checkout")
    monkeypatch.setenv("EC_CHECKOUT_GAP_S", "10")
    now = [1_000_000.0]
    budget = VisitBudget(tmp_path / "v.json", clock=lambda: now[0])
    assert budget.checkout_gap_s == 10
    assert budget._checkout_wait("a.com") == 0
    shown = []

    async def run():
        async def tick(_s):
            now[0] += 5

        monkeypatch.setattr(asyncio, "sleep", tick)
        return await budget.pace_checkout("b.com", on_wait=shown.append)

    asyncio.run(run())
    assert shown and 0 < shown[0] <= 10


def test_prestage_answers_with_the_price_when_already_staged(demo):
    """Run again after an "asked" stop: the order is still staged, so no new prices event would come."""
    client, _ = demo
    headers = _headers(client)
    client.post("/api/lookup", json={"url": URL}, headers=headers)
    client.post("/api/prestage", json=_order(), headers=headers)
    again = client.post("/api/prestage", json=_order(), headers=headers).json()
    assert again["prices"]["total_cents"] == 2515


# ---- random store, sharper live view ----------------------------------------------------------------------------
def test_random_store_comes_from_the_server_pool_and_never_repeats_a_store(demo):
    from everything_checkout.widget import demo_pool

    client, _ = demo
    headers = _headers(client)
    assert (
        client.post("/api/random", json={}, headers={"Origin": BASE}).status_code == 403
    )  # needs the session
    seen = [client.post("/api/random", json={}, headers=headers).json()["url"] for _ in range(6)]
    assert all(url in demo_pool.POOL for url in seen)
    hosts = [demo_pool.domain(url) for url in seen]
    assert all(a != b for a, b in zip(hosts, hosts[1:], strict=False))  # never the same store twice in a row
    assert not any("nonesuch" in url for url in demo_pool.POOL)


def test_the_pool_drops_pushed_back_and_just_visited_stores(tmp_path):
    import time as time_mod

    from everything_checkout.recipes import Recipes
    from everything_checkout.widget import demo_pool

    class Engine:
        recipes = Recipes(tmp_path)
        _last_visit: dict = {}
        store_gap_s = 10

    engine = Engine()
    first, second, third = demo_pool.POOL[:3]
    engine.recipes.back_off(demo_pool.domain(first), 600, "429 on the lookup")
    engine.recipes.update(demo_pool.domain(second), last_failure="shopify: a CAPTCHA wall")
    engine._last_visit[demo_pool.domain(third)] = time_mod.monotonic()
    usable = [url for url in demo_pool.POOL if demo_pool.usable(engine, url)]
    assert first not in usable and second not in usable and third not in usable
    assert demo_pool.pick(engine) in usable


def test_random_is_demo_page_only(tmp_path):
    local = "http://127.0.0.1:8893"  # the local widget service (not public): no demo page, no random store
    env = {"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PORT": "8893"}
    client = TestClient(create_widget_app(WidgetConfig.from_env(env), engine=OptionEngine()), base_url=local)
    page = client.get("/w?k=hk_demo_local",
                      headers={"Referer": "http://127.0.0.1:8894/", "Sec-Fetch-Dest": "iframe"})  # fmt: skip
    token = page.text.split('csrf="', 1)[1].split('"', 1)[0]
    assert (
        client.post("/api/random", json={}, headers={"X-EC-CSRF": token, "Origin": local}).status_code == 404
    )


def test_live_view_is_started_sharp(demo, monkeypatch):
    from everything_checkout.engine import screencast

    client, _ = demo
    hub = client.app.state.watch_hub
    asked = []

    async def start(page, run_id, visitor_id, fps=5, **sharp):
        asked.append(sharp)
        watch = screencast.Watch(run_id, visitor_id)
        watch.page = page
        hub.watches[run_id] = watch
        return watch

    monkeypatch.setattr(hub, "start", start)
    headers = _headers(client)
    client.post("/api/lookup", json={"url": URL}, headers=headers)

    class Page:
        async def bring_to_front(self):
            pass

    async def go():
        client.app.state.on_engine_page(Page())
        await asyncio.sleep(0.05)

    asyncio.run(go())
    assert asked == [{"quality": 75, "max_width": 1280, "max_height": 900}]


def test_link_hint_offers_only_the_random_store(demo):
    client, _ = demo
    page = client.get("/").text
    assert (
        'id="random"' in page and "try a random store" in page and "Paste a link to any product, or" in page
    )
    assert "sample product" not in page and 'id="sample"' not in page
    assert 'data-sample="https://' in page  # the page still opens with an example link


def test_demo_pay_can_go_on_with_a_confirmed_total(demo):
    """One-click Pay in the demo: when the store's total moved while the card went in, the page sends the new
    total as confirmed and the dry run goes on (the engine still checks it equals the checkout's total)."""
    client, engine = demo
    seen = []

    async def pay(order, source, dry_run=True, shown_total_cents=None, confirmed_total_cents=None):
        seen.append((dry_run, shown_total_cents, confirmed_total_cents))
        source.wipe()
        from everything_checkout.engine.models import Outcome

        return Outcome("dry_run_ok", "Dry run: stopped right before Place order", confirmed_total_cents)

    engine.pay = pay
    headers = _headers(client)
    client.post("/api/lookup", json={"url": URL}, headers=headers)
    client.post("/api/prestage", json=_order(), headers=headers)
    card = {"number": "4242 4242 4242 4242", "expiry": "12 / 30", "cvc": "123"}
    body = _order(card=card, consent=True, shown_total_cents=2515, confirmed_total_cents=2640)
    assert client.post("/api/pay", json=body, headers=headers).status_code == 200
    body = _order(card=dict(card), consent=True, shown_total_cents=2515, confirmed_total_cents="2640")
    client.post("/api/pay", json=body, headers=headers)
    assert seen == [(True, 2515, 2640), (True, 2515, None)]  # always a dry run; only an int counts


def test_pay_waits_for_the_same_orders_staging_instead_of_refusing(demo):
    """The price is shown a moment before the engine has staged the checkout; a Pay right then waits for that
    staging (of this very order) to finish instead of "wait for the full price"."""
    client, engine = demo
    headers = _headers(client)
    client.post("/api/lookup", json={"url": URL}, headers=headers)
    client.post("/api/prestage", json=_order(), headers=headers)
    staged, engine.staged = engine.staged, None  # priced, not staged yet

    class Staging:  # the engine's staging task, finishing 0.3 s later in whatever loop awaits it
        finished = False

        def done(self):
            return self.finished

        def __await__(self):
            yield from asyncio.sleep(0.3).__await__()
            engine.staged = staged
            self.finished = True

    engine._staging, engine._staging_fp = Staging(), staged.fingerprint
    card = {"number": "4242 4242 4242 4242", "expiry": "12 / 30", "cvc": "123"}
    answer = client.post(
        "/api/pay", json=_order(card=card, consent=True, shown_total_cents=2515), headers=headers
    )
    assert answer.status_code == 200 and answer.json()["outcome"]["status"] == "dry_run_ok", answer.text


def test_a_refused_pay_names_the_failed_check_in_the_log(demo, caplog):
    client, engine = demo
    headers = _headers(client)
    client.post("/api/lookup", json={"url": URL}, headers=headers)
    client.post("/api/prestage", json=_order(), headers=headers)
    card = {"number": "4242 4242 4242 4242", "expiry": "12 / 30", "cvc": "123"}
    with caplog.at_level("WARNING"):
        refused = client.post("/api/pay", json=_order(card=card, consent=True, shown_total_cents=1),
                              headers=headers)  # fmt: skip
    assert refused.status_code == 400 and "wait for the full price" in refused.text.lower()
    assert "pay refused before typing: the staged total differs from the shown one" in caplog.text
    assert "a@b.co" not in caplog.text and "ana@" not in caplog.text


def test_the_demo_runs_every_kind_of_store(demo):
    """Tomer, 2026-12-11: no "coming soon" on the demo page; the public landing page keeps Shopify only."""
    from everything_checkout.engine.models import Product as P

    client, engine = demo
    woo = "https://w.example-store.com/product/mug/"
    engine.product_obj = P(woo, "woocommerce", "Mug", "w.example-store.com", 1500)
    engine.product = lambda url: engine.product_obj if url == woo else None
    headers = _headers(client)
    looked = client.post("/api/lookup", json={"url": woo}, headers=headers).json()["product"]
    assert looked["supported"] is True
    staged = client.post("/api/prestage", json={"url": woo, "buyer": BUYER}, headers=headers)
    assert staged.status_code == 200 and "coming soon" not in staged.text


def test_the_random_pool_has_more_than_shopify():
    from everything_checkout.widget import demo_pool

    kinds = {"/products/" in url for url in demo_pool.POOL}
    assert kinds == {True, False}
    assert any("product-page" in url for url in demo_pool.POOL)  # Wix
    assert any("/shop/p/" in url for url in demo_pool.POOL)  # Squarespace
    assert not any("nonesuch" in url for url in demo_pool.POOL)


def test_the_screencast_keeps_acking_after_two_frames_arrive_at_once(monkeypatch):
    """Tomer, 2026-12-11: frames during staging, none during Pay. Two frames arriving together left nothing to
    ack on the next wake, and the acker returned for good, so Chrome sent no more frames. It must keep going."""
    from everything_checkout.engine import screencast

    monkeypatch.setattr(screencast, "ACK_GAP_S", 0.1)
    acks, handlers = [], {}

    class Session:
        def on(self, name, handler):
            handlers[name] = handler

        async def send(self, method, params=None):
            if method == "Page.screencastFrameAck":
                acks.append(params["sessionId"])

        async def detach(self):
            pass

    class Context:
        async def new_cdp_session(self, page):
            return Session()

    class Page:
        url = "https://shop.example-store.com/checkouts/cn/x"
        context = Context()

        def on(self, *_a):
            pass

        def remove_listener(self, *_a):
            pass

    async def scenario():
        hub = screencast.WatchHub(screencast.WatchPolicy(True, True, False))
        watch = await hub.start(Page(), "t", "t", fps=1000)
        frame = handlers["Page.screencastFrame"]

        async def drain():
            async for _ in watch.frames():
                pass

        reader = asyncio.ensure_future(drain())
        frame({"data": "/9j/A", "sessionId": 1})
        await asyncio.sleep(0.01)
        frame({"data": "/9j/B", "sessionId": 2})  # the acker wakes for B and waits out its gap...
        await asyncio.sleep(0.03)
        frame(
            {"data": "/9j/C", "sessionId": 3}
        )  # ...when C comes too (two in flight: a restarted screencast)
        await asyncio.sleep(0.4)
        frame({"data": "/9j/D", "sessionId": 4})  # later: Pay starts typing
        await asyncio.sleep(0.4)
        alive = not watch.acker.done()
        await hub.stop("t")
        reader.cancel()
        return alive

    assert asyncio.run(scenario()) is True and acks[-1] == 4
