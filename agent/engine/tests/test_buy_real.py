"""Real-purchase page: the real-order gate and rules (PRD R13 to R22, R27 to R29). A FAKE engine only: it records
each Pay and each "press"; nothing reaches a store and no real card is ever used (the 4242 test card is sent)."""

import json
import subprocess
import sys
import time

import pytest

from everything_checkout.buy import real
from everything_checkout.buy.real import MachineLock
from everything_checkout.buy.store import Store
from tests.buy_fakes import EMAIL, NOT_4242, TEST_CARD, FakeEngine, Page, no_card_in


def real_body(order, total, confirmed=None):
    body = {**order, "card": dict(TEST_CARD), "shown_total_cents": total}
    if confirmed is not None:
        body["confirmed_total_cents"] = confirmed
    return body


def test_dry_run_works_and_refuses_anything_but_the_test_card(tmp_path):
    with Page(tmp_path) as page:
        csrf = page.sign_in()
        order = page.staged(csrf)
        ok = page.api("pay", {**order, "card": dict(TEST_CARD), "shown_total_cents": 1999}, csrf)
        assert ok.status_code == 200 and ok.json()["outcome"]["status"] == "dry_run_ok"
        bad = page.api("pay", {**order, "card": dict(NOT_4242), "shown_total_cents": 1999}, csrf)
        assert bad.status_code == 400 and no_card_in(bad.text)
        assert page.engine.presses == 0


@pytest.mark.parametrize("switch", ["no_env", "no_flag"])
def test_r13_r20_real_refused_before_the_body_when_the_switch_is_off(tmp_path, switch):
    page = Page(tmp_path, real_on=True)
    if switch == "no_flag":
        page.settings.flag_file.unlink()
    else:
        page.settings.env_file.write_text("EC_BUY_REAL=0\n")
    with page:
        csrf = page.sign_in()
        # A body that isn't JSON at all: refused before it is read, so the card parser never sees it.
        answer = page.client.post("/buy/api/pay-real", content=b"\xff not json", headers={
            "Origin": "https://127.0.0.1", "X-EC-CSRF": csrf, "Content-Type": "application/json"})  # fmt: skip
        assert answer.status_code == 403 and "off" in answer.json()["error"]
        assert page.engine.pays == []


def test_r20_off_takes_effect_on_the_next_request_without_a_restart(tmp_path):
    with Page(tmp_path, real_on=True) as page:
        csrf = page.sign_in()
        order = page.staged(csrf)
        assert page.api("pay-real", real_body(order, 1999), csrf).json()["outcome"]["status"] == "placed"
        page.settings.flag_file.unlink()  # bin/buy off
        order = page.staged(csrf)
        assert page.api("pay-real", real_body(order, 1999), csrf).status_code == 403
        assert page.engine.presses == 1


def test_r13_the_engine_gets_allow_real_only_inside_a_gated_real_pay(tmp_path):
    with Page(tmp_path, real_on=True) as page:
        csrf = page.sign_in()
        order = page.staged(csrf)
        page.api("pay", {**order, "card": dict(TEST_CARD), "shown_total_cents": 1999}, csrf)
        page.api("pay-real", real_body(order, 1999), csrf)
        assert [p["allow_real"] for p in page.engine.pays] == [False, True]
        assert page.engine.config.allow_real is False  # back off after the call


def test_r10_r13_real_needs_session_and_csrf(tmp_path):
    with Page(tmp_path, real_on=True) as page:
        assert (
            page.client.post(
                "/buy/api/pay-real", json={}, headers={"Origin": "https://127.0.0.1"}
            ).status_code
            == 401
        )
        csrf = page.sign_in()
        order = page.staged(csrf)
        assert page.api("pay-real", real_body(order, 1999), "wrong").status_code == 403
        assert (
            page.api(
                "pay-real", real_body(order, 1999), csrf, headers={"Origin": "https://evil.example"}
            ).status_code
            == 403
        )
        assert page.engine.pays == []


def test_r15_server_side_totals_usd_only_and_a_confirmation_used_once(tmp_path):
    engine = FakeEngine(total_cents=1999, pay_total=2199)
    with Page(tmp_path, engine=engine, real_on=True) as page:
        csrf = page.sign_in()
        order = page.staged(csrf)
        assert page.api("pay-real", real_body(order, 1500), csrf).status_code == 400  # not what the page sent
        assert (
            page.api("pay-real", real_body(order, 1999, confirmed=2199), csrf).status_code == 400
        )  # never asked
        asked = page.api("pay-real", real_body(order, 1999), csrf).json()["outcome"]
        assert asked["status"] == "asked" and asked["total_cents"] == 2199 and engine.presses == 0
        placed = page.api("pay-real", real_body(order, 1999, confirmed=2199), csrf).json()["outcome"]
        assert placed["status"] == "placed" and engine.presses == 1
        order = page.staged(csrf)
        assert (
            page.api("pay-real", real_body(order, 1999, confirmed=2199), csrf).status_code == 400
        )  # used once
    euro = FakeEngine(currency="EUR")
    with Page(tmp_path / "eur", engine=euro, real_on=True) as page:
        csrf = page.sign_in()
        order = page.staged(csrf)
        refused = page.api("pay-real", real_body(order, 1999), csrf)
        assert refused.status_code == 400 and "US dollars" in refused.json()["error"] and euro.pays == []


def test_r15_no_real_pay_before_the_full_price(tmp_path):
    with Page(tmp_path, real_on=True) as page:
        csrf = page.sign_in()
        page.api("lookup", {"url": "https://shop.example/products/a"}, csrf)
        order = {"url": "https://shop.example/products/a", "options": {}, "quantity": 1,
                 "buyer": {"email": "b@example.com", "name": "B B", "line1": "1 A St", "city": "C", "state": "IL",
                           "zip": "62701"}}  # fmt: skip
        assert page.api("pay-real", real_body(order, None), csrf).status_code == 400
        assert page.engine.pays == []


def test_r16_day_limits_count_placed_and_unclear_and_lock_after_three_bad(tmp_path):
    now = time.time()
    store = Store(tmp_path / "b.db")
    for total in (5000, 5000):
        store.log_order(EMAIL, "s", total, "placed")
    store.log_order(EMAIL, "s", 1000, "stopped")
    assert real.budget_refusal(store, EMAIL, 1000, now) == ""
    store.log_order(EMAIL, "s", 14000, "unclear")
    assert "3 real purchases" in real.budget_refusal(store, EMAIL, 100, now)
    other = Store(tmp_path / "c.db")
    other.log_order(EMAIL, "s", 20000, "placed")
    assert "total" in real.budget_refusal(other, EMAIL, 6000, now)
    assert "cap" in real.budget_refusal(Store(tmp_path / "d.db"), EMAIL, 25001, now)
    assert real.budget_refusal(other, EMAIL, 6000, now + 25 * 3600) == ""  # rolling 24 h
    bad = Store(tmp_path / "e.db")
    for outcome in ("failed", "unclear"):
        bad.log_order(EMAIL, "s", 100, outcome)
    assert not real.lock_if_due(bad, EMAIL, now)
    bad.log_order(EMAIL, "s", 100, "failed")
    assert real.lock_if_due(bad, EMAIL, now) and bad.locked(EMAIL)


def test_r16_locked_account_refused_before_the_body(tmp_path):
    with Page(tmp_path, engine=FakeEngine(outcome="failed"), real_on=True) as page:
        csrf = page.sign_in()
        for _ in range(3):
            order = page.staged(csrf)
            page.api("pay-real", real_body(order, 1999), csrf)
        order = page.staged(csrf)
        refused = page.api("pay-real", real_body(order, 1999), csrf)
        assert refused.status_code == 403 and "locked" in refused.json()["error"]
        assert page.engine.presses == 3


HOLDER = """import sys
from everything_checkout.buy.real import MachineLock
lock = MachineLock(sys.argv[1])
print("held" if lock.acquire() else "busy", flush=True)
sys.stdin.read()
lock.release()
"""


def test_r17_one_real_purchase_on_the_machine_across_processes(tmp_path):
    """Another process (its own interpreter, as another page would be) holds the lock: this one can't take it
    until that one lets go. A subprocess, not multiprocessing: Python 3.14's forkserver start method would have to
    import this test module in the child, which fails when pytest runs from the repo root."""
    path = tmp_path / "real-order.lock"
    other = subprocess.Popen([sys.executable, "-c", HOLDER, str(path)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)  # fmt: skip
    try:
        assert other.stdout.readline().strip() == "held"
        assert not MachineLock(path).acquire()
    finally:
        other.stdin.close()
        other.wait(10)
    mine = MachineLock(path)
    assert mine.acquire()
    second = subprocess.run([sys.executable, "-c", HOLDER, str(path)], input="", capture_output=True, text=True,
                            timeout=20)  # fmt: skip
    assert second.stdout.strip() == "busy"  # and the other way round
    mine.release()


def test_r17_page_answers_409_while_another_process_holds_the_lock(tmp_path):
    with Page(tmp_path, real_on=True) as page:
        csrf = page.sign_in()
        order = page.staged(csrf)
        held = MachineLock(page.settings.lock_file)
        assert held.acquire()
        try:
            assert page.api("pay-real", real_body(order, 1999), csrf).status_code == 409
        finally:
            held.release()
        assert page.engine.presses == 0


def test_r14_r18_log_no_card_cancel_refused_during_real_pay_and_last_outcome(tmp_path):
    engine = FakeEngine(pay_delay=0.4)
    with Page(tmp_path, engine=engine, real_on=True) as page:
        csrf = page.sign_in()
        order = page.staged(csrf)
        import threading

        result = {}
        paying = threading.Thread(
            target=lambda: result.update(r=page.api("pay-real", real_body(order, 1999), csrf))
        )
        paying.start()
        time.sleep(0.15)
        assert page.api("cancel", {}, csrf).status_code == 409 and engine.cancels == 0
        paying.join(5)
        assert result["r"].json()["outcome"]["status"] == "placed" and engine.presses == 1
        last = page.api("last").json()["last"]
        assert last["outcome"] == "placed" and last["order_number"] == "1001" and last["total_cents"] == 1999
        rows = page.app.state.store.all("SELECT * FROM real_orders")
        dump = json.dumps(rows)
        assert no_card_in(dump) and "Main St" not in dump and "buyer@example.com" not in dump


def test_r28_notice_on_placed_and_unclear(tmp_path):
    for outcome in ("placed", "unclear"):
        with Page(tmp_path / outcome, engine=FakeEngine(outcome=outcome), real_on=True) as page:
            csrf = page.sign_in()
            order = page.staged(csrf)
            page.api("pay-real", real_body(order, 1999), csrf)
            assert page.notices and page.notices[-1][0] == EMAIL and outcome in page.notices[-1][1]
            assert no_card_in(json.dumps(page.notices))


def test_r21_r22_card_never_in_responses_and_browser_state_cleared_after_a_real_order(tmp_path):
    with Page(tmp_path, real_on=True) as page:
        csrf = page.sign_in()
        cache = page.settings.browser_dir / "Default" / "Cache"
        cache.mkdir(parents=True)
        (cache / "f").write_text("x")
        order = page.staged(csrf)
        answer = page.api("pay-real", real_body(order, 1999), csrf)
        assert no_card_in(answer.text) and page.engine.closed == 1 and not cache.exists()


def test_r11_purchase_page_has_no_live_view(tmp_path):
    with Page(tmp_path) as page:
        page.sign_in()
        markup = page.client.get("/buy").text
        assert "watch" not in markup.lower() and "screencast" not in markup.lower()
        assert page.client.get("/buy/api/watch").status_code == 404


# --- Change 2026-12-11, approved by Tomer: an early Pay commits the full payment when it arrives ---


def early_body(order):
    return {**order, "card": dict(TEST_CARD), "shown_total_cents": None, "early": True}


def request_prestage_only(page, csrf):
    page.api("lookup", {"url": "https://shop.example/products/sticker"}, csrf)
    order = {"url": "https://shop.example/products/sticker", "options": {}, "quantity": 1,
             "buyer": {"email": "buyer@example.com", "name": "Test Buyer", "phone": "2175550123",
                       "line1": "100 N Main St", "line2": "", "city": "Springfield", "state": "IL", "zip": "62701"}}  # fmt: skip
    assert page.api("prestage", order, csrf).status_code == 200
    return order


def test_early_pay_waits_for_the_full_price_and_pays_it_once_without_asking(tmp_path):
    engine = FakeEngine(total_cents=2345, prestage_delay=0.4)
    with Page(tmp_path, engine=engine, real_on=True) as page:
        csrf = page.sign_in()
        order = request_prestage_only(page, csrf)
        assert not page.app.state.prices.staged  # Pay pressed before any full price arrived
        answer = page.api("pay-real", early_body(order), csrf)
        outcome = answer.json()["outcome"]
        assert outcome["status"] == "placed" and outcome["total_cents"] == 2345
        assert engine.pays[0]["shown"] == 2345 and engine.pays[0]["confirmed"] is None
        assert engine.presses == 1 and len(engine.pays) == 1  # nothing pressed twice
        log = page.app.state.store.all("SELECT total_cents, outcome FROM real_orders")
        assert log == [{"total_cents": 2345, "outcome": "placed"}]


def test_early_pay_over_the_cap_stops_and_presses_nothing(tmp_path):
    engine = FakeEngine(total_cents=26000, prestage_delay=0.2)
    with Page(tmp_path, engine=engine, real_on=True) as page:
        csrf = page.sign_in()
        order = request_prestage_only(page, csrf)
        answer = page.api("pay-real", early_body(order), csrf)
        assert answer.status_code == 403 and "cap" in answer.json()["error"]
        assert engine.pays == [] and engine.presses == 0


def test_early_pay_keeps_the_day_limit(tmp_path):
    engine = FakeEngine(total_cents=6000, prestage_delay=0.2)
    with Page(tmp_path, engine=engine, real_on=True) as page:
        page.app.state.store.log_order("tester@example.com", "s", 20000, "placed")
        csrf = page.sign_in()
        order = request_prestage_only(page, csrf)
        answer = page.api("pay-real", early_body(order), csrf)
        assert answer.status_code == 403 and "total" in answer.json()["error"] and engine.presses == 0


def test_early_pay_non_usd_and_no_price_in_time_pay_nothing(tmp_path, monkeypatch):
    from everything_checkout.buy import app as buy_app

    euro = FakeEngine(currency="EUR", prestage_delay=0.2)
    with Page(tmp_path / "eur", engine=euro, real_on=True) as page:
        csrf = page.sign_in()
        order = request_prestage_only(page, csrf)
        answer = page.api("pay-real", early_body(order), csrf)
        assert answer.status_code == 400 and "US dollars" in answer.json()["error"] and euro.pays == []
    monkeypatch.setattr(buy_app, "EARLY_WAIT_S", 0.3)
    slow = FakeEngine(prestage_delay=5)
    with Page(tmp_path / "slow", engine=slow, real_on=True) as page:
        csrf = page.sign_in()
        order = request_prestage_only(page, csrf)
        answer = page.api("pay-real", early_body(order), csrf)
        assert answer.status_code == 400 and "in time" in answer.json()["error"] and slow.pays == []


def test_after_a_full_price_was_shown_a_changed_total_still_asks(tmp_path):
    engine = FakeEngine(total_cents=1999, pay_total=2199)
    with Page(tmp_path, engine=engine, real_on=True) as page:
        csrf = page.sign_in()
        order = page.staged(csrf)
        # "early" is ignored once a shown total is sent: the visitor saw $19.99, so $21.99 asks
        outcome = page.api("pay-real", {**real_body(order, 1999), "early": True}, csrf).json()["outcome"]
        assert outcome["status"] == "asked" and engine.presses == 0


class HookEngine(FakeEngine):
    async def pay(self, order, source, dry_run=True, shown=None, confirmed=None, pay_up_to_cents=None):
        self.pay_up_to = pay_up_to_cents
        return await super().pay(order, source, dry_run, shown, confirmed)


def test_early_pay_passes_the_engine_hook_when_it_exists(tmp_path):
    engine = HookEngine(prestage_delay=0.2)
    with Page(tmp_path, engine=engine, real_on=True) as page:
        page.app.state.store.log_order("tester@example.com", "s", 5000, "placed")
        csrf = page.sign_in()
        order = request_prestage_only(page, csrf)
        page.api("pay-real", early_body(order), csrf)
        assert engine.pay_up_to == 20000  # min($250 cap, the day's $250 minus $50 spent)
        order = page.staged(csrf)
        page.api("pay-real", real_body(order, 1999), csrf)
        assert engine.pay_up_to is None  # not passed when the visitor saw the full price


def test_r15_an_unpriced_item_cannot_skip_the_full_price(tmp_path):
    """Hosted and script-drawn stores have no item price before the checkout (price_known False): the real page
    still needs the server's own full price and the visitor's Pay for it; no total is paid without it."""
    from everything_checkout.engine.models import Product

    class Unpriced(FakeEngine):
        def product(self, url):
            return Product(url=url, platform="hosted", name="Font License", store="buy.stripe.com", price_cents=0,
                           price_known=False)  # fmt: skip

        def request_prestage(self, order, wait_s=None):
            pass  # the checkout's total never came

    engine = Unpriced(total_cents=300)
    with Page(tmp_path, engine=engine, real_on=True) as page:
        csrf = page.sign_in()
        page.api("lookup", {"url": "https://buy.stripe.com/abc"}, csrf)
        order = {"url": "https://buy.stripe.com/abc", "options": {}, "quantity": 1,
                 "buyer": {"email": "b@example.com", "name": "B B", "line1": "1 A St", "city": "C", "state": "IL",
                           "zip": "62701"}}  # fmt: skip
        for shown in (None, 300):  # no full price from the server, even a small claimed one
            assert page.api("pay-real", real_body(order, shown), csrf).status_code == 400
        assert engine.pays == [] and engine.presses == 0


# ---- review round 2 ----------------------------------------------------------------------------------------
def test_a1_no_new_checkout_while_a_real_purchase_runs(tmp_path):
    """A1: /buy/api/prestage during a real Pay would drop the page being paid on."""
    import threading

    engine = FakeEngine(pay_delay=0.5)
    with Page(tmp_path, engine=engine, real_on=True) as page:
        csrf = page.sign_in()
        order = page.staged(csrf)
        calls = []
        original = engine.request_prestage
        engine.request_prestage = lambda o, wait_s=None: (calls.append(o), original(o, wait_s))
        result = {}
        paying = threading.Thread(
            target=lambda: result.update(r=page.api("pay-real", real_body(order, 1999), csrf))
        )
        paying.start()
        time.sleep(0.15)
        other = {**order, "buyer": {**order["buyer"], "line1": "1 Other St"}}
        assert page.api("prestage", other, csrf).status_code == 409 and calls == []
        paying.join(5)
        assert result["r"].json()["outcome"]["status"] == "placed" and engine.presses == 1


def test_a2_a_dropped_request_keeps_the_bookkeeping_until_the_purchase_ends(tmp_path):
    """A2: a cancelled /pay-real released the lock and left the order row "started" while the engine still
    typed and pressed. Now the handler waits for the purchase, records it, then re-raises."""
    import asyncio

    import httpx

    from tests.buy_fakes import BASE, ORIGIN

    engine = FakeEngine(pay_delay=0.5)
    with Page(tmp_path, engine=engine, real_on=True) as page:
        csrf = page.sign_in()
        order = page.staged(csrf)

        jar = "; ".join(f"{c.name}={c.value}" for c in page.client.cookies.jar)

        async def go():
            transport = httpx.ASGITransport(app=page.app)
            async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
                task = asyncio.ensure_future(client.post("/buy/api/pay-real", json=real_body(order, 1999),
                                                         headers={**ORIGIN, "X-EC-CSRF": csrf, "Cookie": jar}))  # fmt: skip
                await asyncio.sleep(0.15)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

        asyncio.run(go())
        rows = page.app.state.store.all("SELECT outcome FROM real_orders")
        assert [r["outcome"] for r in rows] == ["placed"] and engine.presses == 1  # recorded, pressed once
        assert MachineLock(page.settings.lock_file).acquire()  # released only after the purchase ended


def test_a8_a_staged_total_is_filed_under_the_order_the_engine_staged():
    """A8: a slow older staging landed under the newest order's fingerprint (self.requested)."""
    prices = real.Prices(requested="new")
    prices.on_event(
        {"type": "prices", "method": "shopify", "fingerprint": "old", "prices": {"total_cents": 999}}
    )
    assert "new" not in prices.staged and prices.staged["old"]["total"] == 999
    prices.on_event(
        {"type": "prices", "method": "shopify", "prices": {"total_cents": 5}}
    )  # no fingerprint: ignored
    assert set(prices.staged) == {"old"}
    assert real.ORDER_CAP_CENTS == 25_000  # B11: one constant with the engine's cap
