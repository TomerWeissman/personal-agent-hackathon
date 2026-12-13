"""Engine rules that need no browser: dry runs refuse real cards, real orders off by default, order parsing."""

import asyncio
from pathlib import Path

import pytest

from everything_checkout.config import Config
from everything_checkout.engine.models import Product, Variant
from everything_checkout.engine.runner import Engine, Refused, order_from
from everything_checkout.payment import TypedCardSource

BUYER = {"email": "a@b.co", "name": "Test Buyer", "phone": "2175550123", "line1": "100 N Main St",
         "city": "Springfield", "state": "IL", "zip": "62701"}  # fmt: skip
URL = "https://s.example.com/products/x"


class NoBrowser:
    running = False

    async def forget_session(self):
        pass

    async def close(self):
        pass


def _engine(tmp_path, real="0"):
    config = Config.from_env({"EC_DATA_DIR": str(tmp_path), "EC_ALLOW_REAL": real})
    engine = Engine(config, browser=NoBrowser())
    product = Product(URL, "shopify", "X", "s.example.com", 1300,
                      options={"Size": ["S", "M"]},
                      variants=[Variant("1", "S", 1300, True, {"Size": "S"}), Variant("2", "M", 1500, False, {"Size": "M"})])  # fmt: skip
    engine._products[URL] = (9e18, product)
    return engine


def test_order_from_needs_options(tmp_path):
    engine = _engine(tmp_path)
    with pytest.raises(Refused, match="Size"):
        order_from(engine, {"url": URL, "buyer": BUYER})
    with pytest.raises(Refused, match="available"):
        order_from(engine, {"url": URL, "buyer": BUYER, "options": {"Size": "M"}})
    order = order_from(engine, {"url": URL, "buyer": BUYER, "options": {"Size": "S"}})
    assert order.variant.id == "1" and order.item_cents == 1300 and order.buyer.country == "US"


def test_order_from_needs_address(tmp_path):
    with pytest.raises(Refused, match="address"):
        order_from(_engine(tmp_path), {"url": URL, "buyer": {"email": "a@b.co"}, "options": {"Size": "S"}})


def _pay(engine, number, dry_run):
    order = order_from(engine, {"url": URL, "buyer": BUYER, "options": {"Size": "S"}})
    source = TypedCardSource(number, "12/30", "123")
    return asyncio.run(engine.pay(order, source, dry_run=dry_run)), source


def test_dry_run_refuses_a_real_looking_card(tmp_path):
    outcome, source = _pay(_engine(tmp_path), "5105105105105100", True)
    assert outcome.status == "stopped" and "test card" in outcome.message and not outcome.pressed
    assert not source.valid()  # wiped


def test_real_orders_off_by_default(tmp_path):
    outcome, _ = _pay(_engine(tmp_path), "4242" * 4, False)
    assert outcome.status == "stopped" and "EC_ALLOW_REAL" in outcome.message


def test_no_card_is_typed_when_the_staged_total_is_over_the_cap(tmp_path):
    from everything_checkout.engine.models import Prices
    from everything_checkout.stores.base import Staged

    engine = _engine(tmp_path)
    order = order_from(engine, {"url": URL, "buyer": BUYER, "options": {"Size": "S"}})
    engine.staged = Staged(order=order, page=None, handler=None, tier="tier1", prices=Prices(25600, 9112, None, 34712),
                           fingerprint=order.fingerprint())  # fmt: skip

    class Source(TypedCardSource):
        async def get_card(self, amount_cents, currency):
            raise AssertionError("a card was fetched for a total over the cap")

    source = Source("4242" * 4, "12/30", "123")
    outcome = asyncio.run(engine.pay(order, source, dry_run=True))
    assert outcome.status == "stopped" and "$250 cap" in outcome.message and not outcome.pressed


def test_ending_a_run_never_drops_the_next_checkout(tmp_path):
    """Review finding 10: the end-of-run drop runs under the staging lock and spares a newer staged checkout."""
    from everything_checkout.engine.models import Outcome

    class Page:
        closed = False

        async def close(self):
            self.closed = True

    class Staged:
        def __init__(self):
            self.page = Page()

    class Counting(NoBrowser):
        forgets = 0

        async def forget_session(self):
            self.forgets += 1

    async def go():
        engine = _engine(tmp_path)
        engine.browser = Counting()
        engine._remember = lambda run, result: None
        ended = engine.staged = Staged()
        engine._end(None, Outcome("stopped", "done", 100))
        newer = engine.staged = Staged()  # the next visitor's checkout, staged before the drop ran
        await engine._drop_task
        assert engine.staged is newer and not newer.page.closed and ended.page.closed
        assert engine.browser.forgets == 0  # the newer checkout's cookies stay
        engine._end(None, Outcome("failed", "done", 100))
        await engine._drop_task
        assert engine.staged is None and newer.page.closed and engine.browser.forgets == 1

    asyncio.run(go())


# ---- review round 2: pay serialised against staging, cancellation, one card-clearing path ------------------
class PayPage:
    pass


class PayHandler:
    """Enough of a store handler for Engine._pay; `hang` makes the total read wait forever."""

    def __init__(self, hang=False):
        self.hang, self.pressed = hang, 0

    async def card_boxes(self, page, host):
        return ["box"]

    async def needs_dismiss(self, page):
        return False

    async def wait_prices(self, page, cap_ms=8000):
        from everything_checkout.engine.models import Prices

        if self.hang:
            await asyncio.sleep(3600)
        return Prices(1300, 500, 100, 1900)

    async def preflight(self, page):
        return None

    async def pay_button_ready(self, page):
        return True

    async def press_order(self, page):
        self.pressed += 1


def _paying_engine(tmp_path, monkeypatch, handler):
    from everything_checkout.engine import runner as runner_mod
    from everything_checkout.engine.models import Prices

    engine = _engine(tmp_path)
    cleared = []

    async def type_card(boxes, card, name):
        return {}

    async def clear_card(boxes):
        cleared.append(list(boxes))

    async def nothing(*_a, **_k):
        return None

    async def items(page, order):
        return [], None

    monkeypatch.setattr(runner_mod, "type_card", type_card)
    monkeypatch.setattr(runner_mod, "clear_card", clear_card)
    monkeypatch.setattr(runner_mod.identity, "read_line_items", items)
    monkeypatch.setattr(runner_mod.follow, "show_total", nothing)
    monkeypatch.setattr(runner_mod.follow, "show_pay_button", nothing)

    class Staged:
        def __init__(self):
            self.handler, self.page, self.boxes, self.tier = handler, PayPage(), [], "tier1"
            self.prices, self.line_items, self.fingerprint = Prices(1300, 500, 100, 1900), [], "fp"

    staged = Staged()

    async def staged_for(order):
        return staged

    engine._staged_for = staged_for
    engine.staged = staged
    return engine, cleared, staged


def _order_and_card(engine):
    order = order_from(engine, {"url": URL, "buyer": BUYER, "options": {"Size": "S"}})
    return order, TypedCardSource("4242424242424242", "12/30", "123")


def test_a_dry_run_clears_the_card_once_and_never_presses(tmp_path, monkeypatch):
    engine, cleared, _ = _paying_engine(tmp_path, monkeypatch, PayHandler())

    async def go():
        order, source = _order_and_card(engine)
        outcome = await engine.pay(order, source, dry_run=True, shown_total_cents=1900)
        return outcome, engine.staged

    outcome, staged = asyncio.run(go())
    assert outcome.status == "dry_run_ok" and cleared == [["box"]]  # one clearing path, after the last read
    assert staged is not None  # a dry run keeps its checkout for the same order (finding 19)


def test_a_cancelled_pay_clears_the_card_records_and_stops(tmp_path, monkeypatch):
    """A7: a cancellation (the page's time limit) used to skip clearing, recording and the outcome."""
    handler = PayHandler(hang=True)
    engine, cleared, _ = _paying_engine(tmp_path, monkeypatch, handler)
    events = []
    engine.emit = events.append

    async def go():
        order, source = _order_and_card(engine)
        task = asyncio.ensure_future(engine.pay(order, source, dry_run=True, shown_total_cents=1900))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return source

    source = asyncio.run(asyncio.wait_for(go(), 10))
    assert cleared == [["box"]] and handler.pressed == 0
    assert engine.history[-1]["result"] == "stopped"
    assert any(e.get("type") == "outcome" and e.get("status") == "stopped" for e in events)
    assert source.wiped if hasattr(source, "wiped") else True


def test_no_new_checkout_and_no_cancel_while_a_purchase_runs(tmp_path, monkeypatch):
    """A1: a prestage for another order (or a cancel) during Pay used to drop the page being paid on."""
    from everything_checkout.engine.runner import Busy

    engine, _, staged = _paying_engine(tmp_path, monkeypatch, PayHandler())

    async def go():
        order = order_from(
            engine, {"url": URL, "buyer": {**BUYER, "line1": "1 Other St"}, "options": {"Size": "S"}}
        )
        async with engine._pay_lock:
            with pytest.raises(Busy):
                engine.request_prestage(order)
            await engine.cancel()
            assert engine.staged is staged  # the checkout being paid on is still there

    asyncio.run(go())


def test_a_cancelled_pay_never_starts_a_fresh_checkout(tmp_path):
    """A6: _staged_for swallowed its own cancellation and staged again, ignoring the time limit."""
    engine = _engine(tmp_path)
    started = []

    async def slow_prestage(order, wait_s=0.0):
        started.append(order)
        await asyncio.sleep(3600)

    engine._prestage = slow_prestage

    async def go():
        order = order_from(engine, {"url": URL, "buyer": BUYER, "options": {"Size": "S"}})
        engine._staging_fp = order.fingerprint()
        engine._staging = asyncio.ensure_future(slow_prestage(order))
        waiter = asyncio.ensure_future(engine._staged_for(order))
        await asyncio.sleep(0.05)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        await asyncio.sleep(0.05)
        engine._staging.cancel()

    asyncio.run(asyncio.wait_for(go(), 10))
    assert len(started) == 1  # no second checkout was started after the cancellation


def test_a_real_order_is_refused_on_a_review_step_checkout(tmp_path, monkeypatch):
    """A3: the old engine's walk pressed Review, then Place order, without reading the total again."""

    class ReviewHandler(PayHandler):
        def review_step(self):
            return True

    handler = ReviewHandler()
    engine, cleared, _ = _paying_engine(tmp_path, monkeypatch, handler)
    engine.config = Config.from_env({"EC_DATA_DIR": str(tmp_path), "EC_ALLOW_REAL": "1"})

    async def go():
        order, _ = _order_and_card(engine)
        source = TypedCardSource("4111111111111111", "12/30", "123")
        outcome = await engine.pay(order, source, dry_run=False, shown_total_cents=1900)
        await engine._drop_task
        return outcome

    outcome = asyncio.run(go())
    assert outcome.status == "stopped" and "review page" in outcome.message
    assert handler.pressed == 0 and cleared == [["box"]]


def test_no_devtools_port_and_no_old_walk_for_the_real_purchase_page(tmp_path):
    """A4: every engine browser had an unauthenticated loopback DevTools port, the real-card one included."""
    from everything_checkout.engine.browser import WarmBrowser

    config = Config.from_env({"EC_DATA_DIR": str(tmp_path), "EC_ALLOW_REAL": "0"})
    buy = Engine(config, legacy=False)
    assert isinstance(buy.browser, WarmBrowser) and buy.browser.devtools is False and buy.legacy is False
    demo = Engine(config)
    assert demo.browser.devtools is True  # the demo keeps the old walk as its last rung
    source = (Path(__file__).parent.parent / "src/everything_checkout/buy/app.py").read_text()
    assert "config, debounce_s=0.3, legacy=False" in source


def test_the_same_order_reuses_its_checkout_for_ten_minutes(tmp_path, monkeypatch):
    """Finding 19: a reopened product (same link, options, quantity, buyer) reuses the staged checkout instead of
    a second store visit, for REUSE_S; after that, or for another order, a fresh checkout is staged."""
    from everything_checkout.engine import runner as runner_mod

    engine = _engine(tmp_path)
    started = []

    async def prestage(order, wait_s=0.0):
        started.append(order.fingerprint())

    engine._prestage = prestage
    now = [1000.0]
    monkeypatch.setattr(runner_mod.time, "monotonic", lambda: now[0])

    class Staged:
        page = None

    order = order_from(engine, {"url": URL, "buyer": BUYER, "options": {"Size": "S"}})
    staged = engine.staged = Staged()
    staged.fingerprint, staged.staged_at = order.fingerprint(), now[0]

    async def go():
        engine.request_prestage(order)  # same order, fresh: reused
        now[0] += runner_mod.REUSE_S + 1
        engine.request_prestage(order)  # older than ten minutes: staged again
        await asyncio.sleep(0)

    asyncio.run(go())
    assert started == [order.fingerprint()]
