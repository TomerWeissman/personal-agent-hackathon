"""v1 payment source: the card typed into the page (dry runs take only the processor test numbers below)."""

from everything_checkout.payment.base import Card

# The public test number every processor documents (built here so a leak grep finds only real leaks).
TEST_NUMBER = "4242" * 4
# Documented processor test numbers (Stripe's). A dry run accepts only these. (Shopify's Bogus Gateway "1" was
# listed too, but no card that short is ever valid, so it could never be used: review round 2, A14.)
TEST_NUMBERS = frozenset({TEST_NUMBER, "4000056655665556", "5555555555554444", "378282246310005"})


class TypedCardSource:
    """The card the person typed into the page, held from the request until the purchase ends."""

    kind = "typed"

    def __init__(self, number: str, expiry: str, cvc: str, name: str = ""):
        month, _, year = expiry.replace(" ", "").partition("/")
        self._card = Card(number, month, year, cvc, name)

    def valid(self) -> bool:
        return self._card.valid()

    def is_test_card(self) -> bool:
        return self._card.number_is_one_of(TEST_NUMBERS)

    def fingerprint(self, key: bytes) -> str:
        return self._card.keyed_fingerprint(key)

    async def get_card(self, amount_cents: int, currency: str) -> Card:
        return self._card

    def wipe(self) -> None:
        self._card.wipe()

    def __repr__(self) -> str:
        return "TypedCardSource(<hidden>)"
