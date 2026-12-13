"""Price rule, hard cap, scrubbing (including exception text), and the in-memory card."""

import logging

import pytest

from everything_checkout.payment import Card, TypedCardSource
from everything_checkout.safety import ASK, PAY, STOP, ScrubFilter, price_decision, scrub

NUMBER = "4242" * 4


@pytest.mark.parametrize(
    ("item", "total", "shown", "confirmed", "want"),
    [
        (1300, 2315, 2315, None, PAY),  # full price shown, unchanged
        (1300, 2316, 2315, None, ASK),  # shown total changed by a cent
        (1300, 1800, None, None, PAY),  # item + $5 slack
        (1300, 1801, None, None, ASK),
        (10000, 11000, None, None, PAY),  # 10% beats $5
        (10000, 11001, None, None, ASK),
        (24000, 25000, None, None, PAY),  # exactly the cap
        (24000, 25001, None, None, STOP),  # over the cap
        (24000, 25001, None, 25001, STOP),  # a yes never beats the cap
        (1300, 3000, None, 3000, PAY),  # said yes to this total
        (1300, 3001, None, 3000, ASK),  # said yes to another total
        (1300, 0, None, None, STOP),
    ],
)
def test_price_decision(item, total, shown, confirmed, want):
    assert price_decision(item, total, shown, confirmed) == want


def test_scrub_digit_runs_and_secrets():
    assert NUMBER not in scrub(f"card {NUMBER} end")
    spaced, dashed = " ".join(["4242"] * 4), "-".join(["4242"] * 4)
    assert spaced not in scrub(f"card {spaced}")
    assert dashed not in scrub(dashed)
    assert "123" not in scrub("cvc 123 here", [b"123"])
    assert scrub("total $23.15 order 88203") == "total $23.15 order 88203"


def test_scrub_exception_text():
    try:
        raise ValueError(f'locator.fill("{NUMBER}") timed out, cvc=987')
    except ValueError as error:
        text = scrub(error, [bytearray(b"987")])
    assert NUMBER not in text and "987" not in text


def test_log_filter_scrubs(caplog):
    logger = logging.getLogger("ec-test")
    caplog.handler.addFilter(ScrubFilter())
    with caplog.at_level(logging.INFO):
        logger.info("typed %s", NUMBER)
    assert NUMBER not in caplog.text


def test_card_hidden_and_wiped():
    card = Card(NUMBER, "12", "2030", "123")
    assert NUMBER not in repr(card) and NUMBER not in str(card) and "123" not in repr(card)
    assert card.valid() and card.expiry() == "12 / 30"
    buffers = card.secrets()
    card.wipe()
    assert all(len(b) == 0 for b in buffers)
    assert card.length("number") == 0


def test_typed_source_test_card_check():
    test = TypedCardSource(" ".join(["4242"] * 4), "12/30", "123")
    other = TypedCardSource("5105 1051 0510 5100", "12/30", "123")
    assert test.is_test_card() and not other.is_test_card()
    assert "4242" not in repr(test)
    test.wipe()
    assert not test.valid()


def test_reasons_for_people_never_carry_exception_class_names():
    from everything_checkout.safety import plain

    assert (
        plain("NavigationError: the store's checkout needs an account")
        == "the store's checkout needs an account"
    )
    assert plain("LegacyStuck: NavigationError: no Add to cart button") == "no Add to cart button"
    assert plain("TimeoutError", TimeoutError()) == "a page of the store took too long"
    assert plain("", RuntimeError("x")) == "the checkout couldn't go on"
    assert plain("Dry run: stopped right before Place order") == "Dry run: stopped right before Place order"
    assert plain("the card fields didn't load") == "the card fields didn't load"


def test_stuck_reasons_are_plain():
    from everything_checkout.engine.runner import stuck_reason

    class NavigationError(Exception):
        pass

    assert stuck_reason(NavigationError("NavigationError: no way on")) == "no way on"
    assert stuck_reason(TimeoutError()) == "a page of the store took too long"


def test_every_test_number_can_actually_be_a_valid_card():
    """Review round 2, A14: TEST_NUMBERS held "1", which Card.valid() can never accept."""
    from everything_checkout.payment.typed import TEST_NUMBERS, TypedCardSource

    for number in TEST_NUMBERS:
        source = TypedCardSource(number, "12/30", "1234" if number.startswith("3") else "123")
        assert source.valid() and source.is_test_card(), number


def test_the_payment_source_protocol_names_the_checks_the_engine_uses():
    """B12: the engine calls valid() and is_test_card() on every source."""
    from everything_checkout.payment.base import PaymentSource

    assert {"valid", "is_test_card", "get_card", "wipe"} <= set(dir(PaymentSource))
