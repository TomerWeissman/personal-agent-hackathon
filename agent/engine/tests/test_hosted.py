"""Hosted and script-drawn stores (old engine study, 2026-12-11): a link with no price before its checkout is
still bought (browser read, then the ladder; the walk's item budget is the hard cap), and Stripe-hosted
checkouts (Payment Links, Checkout, Gumroad, Lemon Squeezy) get a fast path. No browser, no store."""

import asyncio

import pytest

from everything_checkout.config import Config
from everything_checkout.engine import runner as runner_mod
from everything_checkout.engine.identity import leads_elsewhere
from everything_checkout.engine.legacy_walk import legacy_job
from everything_checkout.engine.models import Buyer, Order
from everything_checkout.engine.runner import Engine, Refused, methods_for
from everything_checkout.stores import hosted
from everything_checkout.stores import lookup as lk
from everything_checkout.stores.base import CannotBuy

BUYER = Buyer("a@b.co", "Test Buyer", "2175550123", "100 N Main St", "Springfield", "IL", "62701")


@pytest.mark.parametrize(
    ("url", "yes"),
    [
        ("https://buy.stripe.com/14AdR91jf8Vj2wu7ur1Jm01", True),
        ("https://checkout.stripe.com/c/pay/cs_test_abc", True),
        ("https://seller.gumroad.com/l/abc", True),
        ("https://shop.lemonsqueezy.com/checkout/buy/0a1b2c", True),
        ("https://shop.lemonsqueezy.com/", False),  # not a buy link
        ("https://stripe.com/pricing", False),
        ("https://shop.example-store.com/products/mug", False),
    ],
)
def test_hosted_links(url, yes):
    assert hosted.is_hosted(url) is yes
    assert (lk.guess_platform(url, {}) == "hosted") is yes


def test_gumroad_opens_straight_at_its_checkout():
    assert (
        hosted.checkout_url("https://seller.gumroad.com/l/abc")
        == "https://seller.gumroad.com/l/abc?wanted=true"
    )
    assert hosted.checkout_url("https://seller.gumroad.com/l/abc?a=1").endswith("a=1&wanted=true")
    assert hosted.checkout_url("https://buy.stripe.com/x") == "https://buy.stripe.com/x"


def test_gumroad_tiers_and_memberships_are_refused():
    assert "versions: $2.99+, $5.99+" in hosted.gumroad_tiers(
        ["$2.99+ Buy MACRO", "$5.99+ Buy BUNDLE", "Share"]
    )
    assert hosted.gumroad_tiers(["$2.99 I want this!"]) == ""
    assert hosted.membership(["Subscribe"], "Monthly plan") == "Subscribe"
    assert "$40 a month" in hosted.membership(["Pay"], "Access for $40 a month")
    assert hosted.membership(["Pay $12.00"], "One-time purchase $12.00") == ""


def test_hosted_checkout_hosts_are_not_leads_elsewhere():
    assert (
        leads_elsewhere("https://store.example.com/products/x", "https://checkout.stripe.com/c/pay/cs_1")
        == ""
    )
    assert leads_elsewhere("https://seller.gumroad.com/l/abc", "https://gumroad.com/checkout") == ""
    assert leads_elsewhere("https://store.example.com/products/x", "https://store.example.com/") != ""


def test_unpriced_product_and_walk_budget():
    product = lk.unpriced("https://buy.stripe.com/abc", "Pro Font License | Studio")
    assert product.platform == "hosted" and not product.price_known and product.name == "Pro Font License"
    order = Order(product, None, 1, BUYER)
    job = legacy_job(order, product.url)
    assert job.max_item_usd == 250.0  # the hard cap, not $5 of slack over an unknown $0
    plain = lk.unpriced("https://shop.example-store.com/item/7", "")
    assert plain.platform == "generic" and plain.name == ""


def test_methods_for_hosted_starts_with_the_fast_path():
    assert methods_for("hosted", {})[0] == "hosted"


@pytest.fixture
def engine(tmp_path, monkeypatch):
    built = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), store_gap_s=0)
    built.budget.lookup_allowed = lambda domain, limit=1: (True, 0)

    async def no_pace(domain):
        return 0

    built.budget.pace_new_store = no_pace
    built.budget.record_lookup = lambda domain: None
    return built


def test_no_price_without_a_browser_reads_the_page_then_falls_to_the_ladder(engine, monkeypatch):
    def no_price(url, recipe):
        raise lk.NotFound("the page has no product data to read the price from")

    async def browser_no_price(url):
        missing = lk.NotFound("the page has no product data to read the price from")
        missing.title = "Hand-poured Candle - Ecwid store"
        raise missing

    monkeypatch.setattr(engine, "_lookup_sync", no_price)
    monkeypatch.setattr(engine, "_browser_lookup", browser_no_price)
    product = asyncio.run(engine.lookup("https://candles.company.site/products/hand-poured-candle-p1"))
    # an Instant Site host goes to the Ecwid rung however its page was read (oliviassoaps, 2026-12-13)
    assert not product.price_known and product.name == "Hand-poured Candle" and product.platform == "ecwid"


def test_a_link_that_leads_elsewhere_is_still_refused(engine, monkeypatch):
    def elsewhere(url, recipe):
        raise lk.LeadsElsewhere(
            "the link leads to another page (s.com/), not the product, so nothing was added"
        )

    monkeypatch.setattr(engine, "_lookup_sync", elsewhere)
    with pytest.raises(Refused, match="leads to another page"):
        asyncio.run(engine.lookup("https://s.example-store.com/products/x"))


def test_hosted_reads_stripes_total_and_refuses_a_membership():
    class Page:
        url = "https://buy.stripe.com/abc"

        def __init__(self, text, buttons):
            self.text, self.buttons = text, buttons

        async def evaluate(self, js):
            if js is hosted.CUSTOMER_PRICE_JS:
                return False
            return self.buttons if js is hosted.BUTTONS_JS else self.text

    prices = asyncio.run(
        hosted.Hosted().read_prices(Page("Pro Font\n$29.00\nSubtotal\n$29.00\nTotal due\n$29.00", []))
    )
    assert prices.total_cents == 2900 and prices.shipping_cents == 0
    with pytest.raises(CannotBuy, match="membership or subscription"):
        asyncio.run(hosted.Hosted()._refuse_what_it_cant_buy(Page("Pro plan\n$12 per month", ["Subscribe"])))
    monkey = Page("x", ["$2.99+ Buy MACRO", "$5.99+ Buy BUNDLE"])
    monkey.url = "https://seller.gumroad.com/l/abc?wanted=true"
    with pytest.raises(CannotBuy, match="options to choose"):
        asyncio.run(hosted.Hosted()._refuse_what_it_cant_buy(monkey))


def test_hosted_is_registered():
    assert "hosted" in runner_mod.METHODS


@pytest.mark.parametrize("title", ["Checkout", "Stripe Checkout", "Pay", "Gumroad", "", "Secure checkout"])
def test_generic_page_titles_are_not_item_names(title):
    assert lk.unpriced("https://buy.stripe.com/abc", title).name == ""


def test_an_unpriced_item_is_never_paid_by_the_slack_rule():
    from everything_checkout.safety import ASK, PAY, price_decision

    assert price_decision(0, 300) == PAY  # a known $0 item with $3 total: the slack rule (old behaviour)
    assert price_decision(0, 300, price_known=False) == ASK  # unpriced: whatever the total, ask
    assert price_decision(0, 100, price_known=False) == ASK
    assert price_decision(0, 2900, shown_total_cents=2900, price_known=False) == PAY  # saw it and pressed Pay
    assert price_decision(0, 2900, shown_total_cents=2500, price_known=False) == ASK
    assert price_decision(0, 2900, confirmed_total_cents=2900, price_known=False) == PAY  # said yes to it
    assert (
        price_decision(0, 30000, confirmed_total_cents=30000, price_known=False) != PAY
    )  # the cap still holds


def test_the_engine_passes_price_known_to_the_rule():
    import inspect

    source = inspect.getsource(runner_mod.Engine._pay)
    assert "price_known=" in source


class StripePage:
    def __init__(self, reading, url="https://buy.stripe.com/7sI4ih54rgmB9nWdQS", text=""):
        self.reading, self.url, self.text = reading, url, text

    async def evaluate(self, js):
        from everything_checkout.legacy.agent_pay.browser import STRIPE_TOTAL_JS

        return self.reading if js == STRIPE_TOTAL_JS else self.text


def test_stripes_hosted_total_is_read_from_its_summary():
    """buy.stripe.com (old Checkout API list, 2026-12-11): "no total could be read". Stripe shows the total as
    its summary's amount, not beside a "Total" label; the old engine read those parts."""
    usd = {"total": "$12.00", "chosen": "", "options": []}
    assert asyncio.run(hosted.stripe_page_total(StripePage(usd))) == 1200
    switched = {"total": "", "chosen": "$4.34", "options": ["CA$5.95", "$4.34"]}
    assert asyncio.run(hosted.stripe_page_total(StripePage(switched))) == 434
    not_usd = {"total": "€4,00", "chosen": "€4,00", "options": ["€4,00", "$4.34"]}
    assert asyncio.run(hosted.stripe_page_total(StripePage(not_usd))) is None
    elsewhere = StripePage(usd, url="https://shop.example-store.com/checkout")
    assert asyncio.run(hosted.stripe_page_total(elsewhere)) is None  # by host only, never by looks
    prices = asyncio.run(hosted.Hosted().read_prices(StripePage(usd, text="Pay Acme\n$12.00\nPay")))
    assert prices.total_cents == 1200 and prices.complete()


def test_the_old_walk_reads_stripes_total_too():
    from everything_checkout.engine.legacy_walk import LegacyHandler

    usd = {"total": "$12.00", "chosen": "", "options": []}
    prices = asyncio.run(LegacyHandler().read_prices(StripePage(usd, text="Ghostly Owl Book\n$12.00\nPay")))
    assert prices.total_cents == 1200


def test_a_lemon_squeezy_buy_link_goes_on_unpriced_not_refused(engine):
    """Old Checkout API list, 2026-12-11 (all 3 sellers): /checkout/buy/<id> answers 302 to /checkout, a page
    with no product data; the browser lands on /checkout/cart/<uuid>, also no product data. That must go on as an
    unpriced hosted product (price from the checkout), not "the page has no product data"."""
    import httpx

    url = "https://capturedforyou.lemonsqueezy.com/checkout/buy/93b1d70b-2529-4ed7-bafe-722752a680ae"

    def handle(request):
        if request.url.path.startswith("/checkout/buy/"):
            return httpx.Response(
                302, headers={"Location": "https://capturedforyou.lemonsqueezy.com/checkout"}
            )
        return httpx.Response(
            200, text="<html><head><title>Checkout</title></head><body><div id=app></div></body></html>"
        )

    engine.lookup_client = lambda: httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True)

    async def browser_no_price(u):
        missing = lk.NotFound("the page has no product data to read the price from")
        missing.title = "Checkout"
        raise missing

    engine._browser_lookup = browser_no_price
    product = asyncio.run(engine.lookup(url))
    assert product.platform == "hosted" and product.price_known is False and product.name == ""
    assert methods_for(product.platform, {})[0] == "hosted"


def test_lemon_squeezys_plain_checkout_page_is_its_own():
    asked = "https://capturedforyou.lemonsqueezy.com/checkout/buy/93b1d70b-2529-4ed7-bafe-722752a680ae"
    assert leads_elsewhere(asked, "https://capturedforyou.lemonsqueezy.com/checkout") == ""
    assert (
        leads_elsewhere("https://s.example-store.com/products/mug", "https://s.example-store.com/checkout")
        != ""
    )


@pytest.mark.slow
def test_stripes_own_submit_button_is_found_and_waited_for():
    """buy.stripe.com (drelizabethrodgers), 2026-12-11: "the Place order button wasn't ready" in 6 ms. Stripe's
    submit button is found by its own markup whatever it says, and waited for until Stripe enables it; a
    required terms box is ticked. A fake buy.stripe.com page served by the browser itself (no network)."""
    import os

    from playwright.async_api import async_playwright

    PAGE = """<form><label><input type=checkbox id=termsOfServiceConsentCheckbox required> I agree</label>
      <button class="SubmitButton" type=submit disabled><span>Donate</span></button></form>
      <script>setTimeout(() => document.querySelector('.SubmitButton').disabled = false, 1200)</script>"""

    async def run():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.route(
                    "https://buy.stripe.com/**",
                    lambda route: route.fulfill(body=PAGE, content_type="text/html"),
                )
                await page.goto("https://buy.stripe.com/4gwaIecvBfJo7Oo5kk")
                handler = hosted.Hosted()
                await handler.preflight(page)
                ticked = await page.evaluate(
                    "document.getElementById('termsOfServiceConsentCheckbox').checked"
                )
                ready = await handler.pay_button_ready(page)
                label = await (await handler._pay(page)).inner_text()
                return ticked, ready, label
            finally:
                await browser.close()

    ticked, ready, label = asyncio.run(run())
    assert ticked is True and ready is True and label == "Donate"


@pytest.mark.slow
def test_a_customer_chosen_price_link_is_refused_and_the_button_state_is_logged(caplog):
    """drelizabethrodgers (buy.stripe.com), 2026-12-11: the pay button never enabled and no empty required box
    was seen. A link that asks the buyer to choose the amount stops plainly (we never guess one); and the log
    says whether Stripe's button was found, its label, its state and Stripe's own messages."""
    import os

    from playwright.async_api import async_playwright

    CHOOSE = """<label>Choose amount <input id=customUnitAmount value="6.00"></label>
      <button class="SubmitButton" type=submit disabled>Pay</button>"""
    STUCK = """<div role=alert>Your card number is incomplete.</div>
      <input autocomplete=email><button class="SubmitButton" type=submit disabled>Donate</button>"""

    async def run():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                pages = {"/choose": CHOOSE, "/stuck": STUCK}
                await page.route("https://buy.stripe.com/**", lambda route: route.fulfill(
                    body=pages[route.request.url.split("buy.stripe.com", 1)[1]], content_type="text/html"))  # fmt: skip
                await page.goto("https://buy.stripe.com/choose")
                refused = ""
                try:
                    await hosted.Hosted()._refuse_what_it_cant_buy(page)
                except CannotBuy as error:
                    refused = str(error)
                await page.goto("https://buy.stripe.com/stuck")
                monkey = hosted.READY_WAIT_S
                hosted.READY_WAIT_S = 0.3
                try:
                    ready = await hosted.Hosted().pay_button_ready(page)
                finally:
                    hosted.READY_WAIT_S = monkey
                return refused, ready
            finally:
                await browser.close()

    with caplog.at_level("INFO"):
        refused, ready = asyncio.run(run())
    assert refused == "this link asks the buyer to choose the amount, so nothing was added"
    assert ready is False
    assert (
        '"found": true' in caplog.text
        and '"label": "Donate"' in caplog.text
        and '"disabled": true' in caplog.text
    )
    assert "Your card number is incomplete." in caplog.text


@pytest.mark.slow
def test_stripes_enabled_submit_button_with_its_hidden_processing_label_is_ready():
    """drelizabethrodgers (buy.stripe.com), 2026-12-12: Stripe's button was found, shown and enabled (label
    "Pay\\nProcessing": its spinner label is always in the page), yet "not ready"; a hidden "Pay with Link"
    button earlier in the page matched the words. The ready check and the press use Stripe's own button."""
    import os

    from playwright.async_api import async_playwright

    PAGE = """<button type=button style="display:none">Pay with Link</button>
      <form><input autocomplete=email><input autocomplete=cc-number><input autocomplete=cc-name>
      <button class="SubmitButton SubmitButton--complete" type=submit>
        <span class="SubmitButton-Text">Pay</span>
        <span class="SubmitButton-Text SubmitButton-Text--processing" style="opacity:0">Processing</span>
      </button></form>
      <script>document.querySelector('form').addEventListener('submit', e => { e.preventDefault(); window.pressed = 1; })</script>"""

    async def run():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.route(
                    "https://buy.stripe.com/**",
                    lambda route: route.fulfill(body=PAGE, content_type="text/html"),
                )
                await page.goto("https://buy.stripe.com/4gwaIecvBfJo7Oo5kk")
                handler = hosted.Hosted()
                ready = await handler.pay_button_ready(page)
                classes = await (await handler._pay(page)).get_attribute("class")
                await page.evaluate(
                    "document.querySelector('.SubmitButton').setAttribute('aria-busy', 'true')"
                )
                hosted.READY_WAIT_S, saved = 0.3, hosted.READY_WAIT_S
                try:
                    busy = await handler.pay_button_ready(page)
                finally:
                    hosted.READY_WAIT_S = saved
                return ready, classes, busy
            finally:
                await browser.close()

    ready, classes, busy = asyncio.run(run())
    assert ready is True and "SubmitButton" in classes  # the same element the press would use
    assert busy is False  # aria-busy: not ready
