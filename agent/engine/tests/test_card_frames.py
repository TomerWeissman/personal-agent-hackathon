"""Which frames may ever get a card: the old engine's rule exactly (card_frames.py on release/dec10-speed)."""

import pytest

from everything_checkout.engine.card import PROCESSOR_DOMAINS, may_hold_card

STORE = "shop.example-store.com"
PAGE = "https://shop.example-store.com/checkout"
PAY_STEP = "https://shop.example-store.com/store/checkout/payment"
BC_FIELD = "https://payments.bigcommerce.com/pay/abcdefghijkl/0123abcd-0123-4567-89ab-0123456789ab/field"


class Frame:
    def __init__(self, url, parent=None):
        self.url, self.parent_frame = url, parent


def _framed(*urls, top=PAGE):
    frame = Frame(top)
    for url in urls:
        frame = Frame(url, frame)
    return frame


@pytest.mark.parametrize(
    ("chain", "top", "ok"),
    [
        (["https://checkout.shop.example-store.com/x"], PAGE, True),  # the store's own site
        (["https://js.stripe.com/v3/elements-inner-card"], PAGE, True),
        (["https://checkout.paddle.com/frame"], PAGE, True),  # restored from the old list
        (["https://pay.mollie.com/card"], PAGE, True),
        (["https://js.verygoodvault.com/form"], PAGE, True),
        (["https://creditcardform.ecwid.com/credit-card-form/square"], PAY_STEP, True),
        (
            ["https://creditcardform.ecwid.com/credit-card-form/square"],
            PAGE,
            False,
        ),  # not on the payment step
        (["https://app.ecwid.com/anything"], PAY_STEP, False),  # no other Ecwid host
        (["http://creditcardform.ecwid.com/credit-card-form/square"], PAY_STEP, False),  # https only
        (
            ["https://creditcardform.ecwid.com.other.test/credit-card-form/cayan"],
            PAY_STEP,
            False,
        ),  # lookalike
        ([BC_FIELD], PAGE, True),  # BigCommerce's hosted field at its exact path
        (["https://payments.bigcommerce.com/elsewhere"], PAGE, False),
        (["https://www.bigcommerce.com/x"], PAGE, False),  # no longer any bigcommerce.com
        ([BC_FIELD, "https://payments.bigcommerce.com/inner"], PAGE, False),  # nothing inside the field
        (["https://secure.paytrace.com/hpf/all"], PAGE, True),
        (["https://other.paytrace.com/hpf/all"], PAGE, False),
        (["https://ads.example.net/frame"], PAGE, False),
        (["https://js.stripe.com/v3/x", "https://evil.example.net/inner"], PAGE, False),
        (["data:text/html,<input>"], PAGE, False),
    ],
)
def test_card_frames(chain, top, ok):
    assert may_hold_card(_framed(*chain, top=top), STORE) is ok


def test_shared_platform_shops_are_separate_sites():
    assert may_hold_card(_framed("https://a-shop.myshopify.com/x", top="https://a-shop.myshopify.com/c"),
                         "a-shop.myshopify.com")  # fmt: skip
    assert not may_hold_card(_framed("https://b-shop.myshopify.com/x", top="https://a-shop.myshopify.com/c"),
                             "a-shop.myshopify.com")  # fmt: skip


def test_processor_list_matches_the_old_engine_and_has_no_broad_hosts():
    for name in ("paddle.com", "mollie.com", "bluesnap.com", "recurly.com", "snipcart.com", "tokenex.com",
                 "verygoodvault.com", "fastspring.com", "chargebee.com", "adyenpayments.com"):  # fmt: skip
        assert name in PROCESSOR_DOMAINS
    for broad in ("ecwid.com", "bigcommerce.com", "paytrace.com"):
        assert broad not in PROCESSOR_DOMAINS
