"""The shared "first available option" step (rotations 2026-12-13): an order whose link chose no option walks
with the first in-stock variant's options on every rung; pages that show options only in their form get the
same choice in the page (stores/options.py). No store visited."""

import asyncio

from everything_checkout.engine.models import Buyer, Order, Product, Variant
from everything_checkout.stores import options

BUYER = Buyer(email="buyer@example.com", name="Test Buyer", phone="2175550123", line1="100 N Main St",
              line2="", city="Springfield", state="IL", zip="62701", country="US")  # fmt: skip


def product(variants):
    return Product(url="https://shop.example.com/products/tee", platform="squarespace", name="Tee",
                   store="shop", price_cents=2000, variants=variants)  # fmt: skip


def test_no_option_chosen_walks_with_the_first_in_stock_variant():
    variants = [Variant("1", "S", 2000, False, {"Size": "S"}), Variant("2", "M", 2000, True, {"Size": "M"})]
    order = Order(product(variants), None, 1, BUYER)
    walk = order.first_choice()
    assert walk.variant.id == "2" and walk.options == {"Size": "M"}
    assert order.options == {} and order.fingerprint() != walk.fingerprint()  # the page's order is untouched


def test_a_chosen_option_or_a_product_without_options_is_kept():
    variants = [Variant("1", "S", 2000, True, {"Size": "S"}), Variant("2", "M", 2000, True, {"Size": "M"})]
    chosen = Order(product(variants), None, 1, BUYER, options={"Size": "M"})
    assert chosen.first_choice().variant.id == "2" and chosen.first_choice().options == {"Size": "M"}
    plain = Order(product([]), None, 1, BUYER)
    assert plain.first_choice() is plain


def test_the_store_asking_for_an_option_is_recognised():
    for words in ("Please specify your options", "Please select the Size option", "Please choose an option"):
        assert options.OPTIONS_WANTED.search(words)
    assert not options.OPTIONS_WANTED.search("Select a shipping method")


class Page:
    def __init__(self, words="", chosen=2):
        self.words, self.chosen, self.scripts = words, chosen, []

    async def evaluate(self, script, arg=None):
        self.scripts.append(script)
        return self.chosen if script == options.FIRST_CHOICE_JS else self.words


def test_the_shared_chooser_and_the_check_after_the_add():
    page = Page(words="Size\nPlease select the Size option\nAdd to cart")
    assert asyncio.run(options.choose_first_options(page)) == 2
    assert asyncio.run(options.still_wants_options(page)) == "Please select the Size option"


def test_a_covered_continue_is_pressed_by_its_own_click():
    """swordfernstudios.company.site (2026-12-13): Continue on Ecwid's delivery step timed out under a notice bar
    and the walk stopped. The same control's own click() presses it; an order button is still never pressed."""
    from everything_checkout.stores.generic import Generic

    class Control:
        def __init__(self, name):
            self.name, self.calls = name, []

        @property
        def first(self):
            return self

        async def evaluate(self, script, *a):
            self.calls.append(script)
            return self.name

        async def click(self, timeout=0):
            raise TimeoutError("covered")

    class Page:
        def __init__(self, control):
            self.control = control

        def locator(self, selector):
            return self.control

    control = Control("Continue")
    asyncio.run(Generic()._press(Page(control), "m1"))
    assert any("el.click()" in c for c in control.calls)
    order = Control("Place order")
    try:
        asyncio.run(Generic()._press(Page(order), "m1"))
    except Exception as error:
        assert "order button" in str(error)
    assert not any("el.click()" in c for c in order.calls)


def test_only_a_post_to_the_cart_counts_as_the_add():
    from types import SimpleNamespace as NS

    from everything_checkout.stores.squarespace import is_cart_add

    def answer(method):
        return NS(
            url="https://shop.example.com/api/commerce/shopping-cart/entries", request=NS(method=method)
        )

    assert is_cart_add(answer("POST")) and not is_cart_add(answer("GET"))


def test_rungs_log_their_code_and_a_version_marker():
    import inspect

    from everything_checkout.engine import runner

    source = inspect.getsource(runner.Engine._try_method)
    assert "options_mod.VERSION" in source and "__file__" in source
    assert options.VERSION.startswith("options-")


def test_a_delivery_choice_that_cant_be_clicked_is_chosen_by_its_own_click():
    """swordfernstudios.company.site (10:22, 2026-12-13): the first USPS option was marked but its styled label
    wasn't clickable in time, so neither delivery option was chosen and Continue went nowhere."""
    from everything_checkout.stores import generic

    class Target:
        def __init__(self):
            self.scripts = []

        @property
        def first(self):
            return self

        async def click(self, timeout=0):
            raise TimeoutError("not clickable")

        async def evaluate(self, script, *a):
            self.scripts.append(script)

    class Page:
        def __init__(self):
            self.target = Target()

        async def evaluate(self, script, *a):
            return "USPS Priority Mail" if script == generic.CHOICE_JS else ""

        def locator(self, selector):
            return self.target

    page = Page()
    asyncio.run(generic.Generic()._step_choices(page))
    assert any("el.click()" in s for s in page.target.scripts)


def test_the_furthest_stop_is_reported_not_the_last_rungs():
    from everything_checkout.engine.runner import progress

    squarespace = "checkout step 3: Continue didn't move on (in frames: ['Please try again. ⚠️'])"
    legacy = 'the item has options to choose (the store says "Please select the Size option.") and nothing was added'
    assert progress(squarespace) > progress(legacy)
    assert progress("the worker couldn't find its way to the payment step on this store") < progress(
        squarespace
    )
    assert (
        progress("checkout step 2: x")
        < progress("checkout step 3: x")
        < progress("the card fields didn't show")
    )


def test_squarespace_logs_network_trouble_without_queries():
    from types import SimpleNamespace as NS

    from everything_checkout.stores.squarespace import watch_network

    handlers, seen = {}, []
    page = NS(on=lambda name, fn: handlers.__setitem__(name, fn))
    watch_network(page, seen)
    handlers["response"](NS(status=402, url="https://api.stripe.com/v1/elements/address?email=a%40b.c"))
    handlers["response"](NS(status=200, url="https://ok.example.com/x"))
    handlers["requestfailed"](NS(url="https://m.stripe.network/inner.html?x=1", failure="net::ERR_BLOCKED"))
    assert seen == [
        "402 api.stripe.com/v1/elements/address",
        "failed m.stripe.network/inner.html (net::ERR_BLOCKED)",
    ]


def test_squarespace_waits_for_a_step_to_draw_before_calling_it_stuck():
    """notespiremusic.com (11:05, 2026-12-13): read 5 s in, before the checkout drew anything."""
    from everything_checkout.stores import squarespace

    shapes = [{"squarespace": True, "stepCount": 0, "names": []}] * 3 + [
        {"squarespace": True, "stepCount": 1, "names": ["Continue"]}
    ]

    class Page:
        async def evaluate(self, script, *a):
            return shapes.pop(0) if len(shapes) > 1 else shapes[0]

        async def wait_for_timeout(self, ms):
            await asyncio.sleep(0)

    found = asyncio.run(squarespace.Squarespace()._step_drawn(Page(), cap_s=2))
    assert found["stepCount"] == 1 and found["names"] == ["Continue"]


def test_a_squarespace_human_check_refusal_is_a_wall():
    """notespiremusic.com (11:42, 2026-12-13): two hCaptcha frames said "Please try again" and the store's
    checkout API answered 400 on the customer details."""
    from types import SimpleNamespace as NS

    from everything_checkout.stores.squarespace import human_check_refused

    frames = [
        NS(url="https://www.notespiremusic.com/checkout"),
        NS(url="https://37b330a0307a.w.hcaptcha.com/x"),
    ]
    page = NS(frames=frames)
    assert human_check_refused(page, {"frames": ["Please try again. ⚠️"]}, [])
    assert human_check_refused(
        page, {"frames": []}, ["400 www.notespiremusic.com/api/v1/commerce-checkout-service/carts/x/customer"]
    )
    assert not human_check_refused(page, {"frames": []}, ["failed images.squarespace-cdn.com/x (blocked)"])
    assert not human_check_refused(
        NS(frames=frames[:1]), {"frames": ["Please try again. ⚠️"]}, []
    )  # no hCaptcha


def test_gumroad_product_pages_get_their_own_buy_button_pressed():
    """handmadeselling.gumroad.com (16:45, 2026-12-13): ?wanted=true no longer opened the checkout, the hosted rung
    waited 15 s for card boxes on the product page; the old walk pressed "I want this!" and reached them."""
    from everything_checkout.stores import hosted

    assert hosted.GUMROAD_BUY.search("I want this!") and hosted.GUMROAD_BUY.search("Add to cart")
    assert not hosted.GUMROAD_BUY.search("Pay $12") and not hosted.GUMROAD_BUY.search("Place order")

    class Control:
        def __init__(self):
            self.clicked = False

        @property
        def first(self):
            return self

        async def count(self):
            return 1

        async def is_visible(self):
            return True

        async def click(self, timeout=0):
            self.clicked = True
            page.url = "https://gumroad.com/checkout"

    class Page:
        url = "https://handmadeselling.gumroad.com/l/pmydrm?wanted=true"

        def __init__(self):
            self.control = Control()

        def get_by_role(self, role, name=None):
            return self.control

        async def wait_for_url(self, pattern, timeout=0):
            return None

    page = Page()
    assert asyncio.run(hosted.Hosted()._gumroad_buy(page)) and page.control.clicked
