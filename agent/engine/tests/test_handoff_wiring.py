"""The buyer hand-off wired in (docs/PRD-buyer-handoff.md): the engine asks the buyer at the walls check and
before typing only when its hook is set; the demo page (EC_HANDOFF=1) has the routes; the embeddable widget and
the real-purchase page never do. No browser, no store."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from everything_checkout.engine import handoff as handoff_mod
from everything_checkout.stores import base
from everything_checkout.stores.lookup import Blocked
from everything_checkout.widget.app import WidgetConfig, create_widget_app
from tests.test_demo_widget import BASE, OptionEngine


class Page:
    def __init__(self, captcha=True):
        self.captcha = captcha

    async def title(self):
        return "Checkout"

    async def evaluate(self, js, *_a):
        return self.captcha if js is base.CAPTCHA_ELEMENTS_JS else "Checkout"


def _detect(page):
    async def detect(_page):
        return "captcha" if page.captcha else ""

    return detect


def test_walls_check_without_the_hook_is_unchanged():
    with pytest.raises(Blocked, match="CAPTCHA"):
        asyncio.run(base.check_walls(Page()))


@pytest.mark.parametrize(("answer", "passes"), [("solved", True), ("took too long", False)])
def test_walls_check_hands_a_captcha_to_the_buyer(monkeypatch, answer, passes):
    page = Page()
    monkeypatch.setattr(handoff_mod, "detect", _detect(page))
    asked = []

    async def hook(p):
        asked.append(p)
        page.captcha = answer != "solved"  # the buyer solved it: the page has no CAPTCHA any more
        return answer

    async def scenario():
        token = base.HANDOFF_HOOK.set(hook)
        try:
            await base.check_walls(page)
        finally:
            base.HANDOFF_HOOK.reset(token)

    if passes:
        asyncio.run(scenario())
    else:
        with pytest.raises(Blocked, match="not solved by the buyer"):
            asyncio.run(scenario())
    assert asked == [page]


def test_before_typing_an_unsolved_captcha_stops_with_nothing_typed(tmp_path, monkeypatch):
    from tests.test_pay_up_to import Source, _run

    calls = []

    async def detect(_page):
        return "captcha"

    async def hook(page):
        calls.append("asked")
        return "took too long"

    monkeypatch.setattr(handoff_mod, "detect", detect)
    Source.typed = 0
    from everything_checkout.engine import runner as runner_mod

    real_init = runner_mod.Engine.__init__

    def init(self, *a, **k):
        real_init(self, *a, **k)
        self.on_handoff = hook

    monkeypatch.setattr(runner_mod.Engine, "__init__", init)
    outcome, handler = _run(tmp_path, monkeypatch, 2100)
    assert outcome.status == "stopped" and "CAPTCHA" in outcome.message
    assert calls == ["asked"] and Source.typed == 0 and handler.pressed == 0


def _app(tmp_path, monkeypatch, handoff="1", page="demo"):
    monkeypatch.setenv("EC_HANDOFF", handoff)
    env = {"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": page,
           "EC_WIDGET_PORT": "8898", "EC_WIDGET_PUBLIC_URL": BASE, "EC_WIDGET_TRUST_FORWARDED": "0"}  # fmt: skip
    return TestClient(create_widget_app(WidgetConfig.from_env(env), engine=OptionEngine()), base_url=BASE)


def _token(client):
    page = client.get("/")
    return page, page.text.split('name="ec-csrf" content="', 1)[1].split('"', 1)[0]


def test_demo_page_has_the_handoff_routes_only_when_on(tmp_path, monkeypatch):
    client = _app(tmp_path, monkeypatch)
    page, token = _token(client)
    assert 'data-on="1"' in page.text and client.get("/handoff.js").status_code == 200
    headers = {"X-EC-CSRF": token, "Origin": BASE}
    assert (
        client.post("/api/handoff/click", json={}, headers={"Origin": BASE}).status_code == 403
    )  # no session
    assert (
        client.post(
            "/api/handoff/click", json={}, headers={**headers, "Origin": "https://evil.example.net"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/handoff/click", json={"id": "x", "seq": 1, "fx": 0.5, "fy": 0.5}, headers=headers
        ).status_code
        == 404
    )  # none open
    off = _app(tmp_path / "off", monkeypatch, handoff="0")
    page, token = _token(off)
    assert 'data-on="0"' in page.text and off.get("/handoff.js").status_code == 404
    assert (
        off.post("/api/handoff/click", json={}, headers={"X-EC-CSRF": token, "Origin": BASE}).status_code
        == 404
    )
    assert off.get("/api/handoff/stream", params={"s": token}).status_code == 404


def test_the_embeddable_widget_never_has_the_handoff(tmp_path, monkeypatch):
    client = _app(tmp_path, monkeypatch, page="landing")
    assert client.app.state.handoff_desk is None
    assert client.get("/handoff.js").status_code == 404


def test_the_real_purchase_page_has_no_handoff_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("EC_HANDOFF", "1")
    from tests.buy_fakes import Page as BuyPage

    with BuyPage(tmp_path) as page:
        for path in ("/api/handoff/stream", "/buy/api/handoff/stream", "/handoff.js"):
            assert page.client.get(path).status_code in (401, 403, 404)
        assert page.client.post("/buy/api/handoff/click", json={}).status_code in (401, 403, 404)
