"""A card held in memory only: bytearrays, wiped in `finally`, never in repr, logs or errors.

Python strings can't be wiped, so a field becomes a str only for the instant it is handed to the page
(`reveal`), and that str is dropped right after. Nothing here is ever written to disk.
"""

import re
from typing import Protocol


def _wipe(buffer: bytearray) -> None:
    for index in range(len(buffer)):
        buffer[index] = 0
    del buffer[:]


class Card:
    __slots__ = ("_fields",)

    def __init__(self, number: str | bytearray, exp_month: str, exp_year: str, cvc: str, name: str = ""):
        digits = re.sub(r"\D", "", number.decode() if isinstance(number, bytearray) else number)
        year = re.sub(r"\D", "", exp_year)[-2:]
        self._fields = {
            "number": bytearray(digits.encode()),
            "month": bytearray(re.sub(r"\D", "", exp_month).zfill(2)[-2:].encode()),
            "year": bytearray(year.encode()),
            "cvc": bytearray(re.sub(r"\D", "", cvc).encode()),
            "name": bytearray(name.encode()),
        }

    def reveal(self, field: str) -> str:
        """One field as a str, for handing straight to the page. Don't keep it."""
        return self._fields[field].decode()

    def length(self, field: str) -> int:
        return len(self._fields[field])

    def expiry(self) -> str:
        return f"{self.reveal('month')} / {self.reveal('year')}"

    def valid(self) -> bool:
        number = self._fields["number"]
        return (
            12 <= len(number) <= 19 and len(self._fields["cvc"]) in (3, 4) and len(self._fields["year"]) == 2
        )

    def number_is_one_of(self, numbers) -> bool:
        """Compared as bytes, so the number never becomes a str here."""
        mine = bytes(self._fields["number"])
        return any(mine == str(n).encode() for n in numbers)

    def keyed_fingerprint(self, key: bytes) -> str:
        """An HMAC of the number with a process secret: for per-card limits, never reversible, never the number."""
        import hashlib
        import hmac

        return hmac.new(key, bytes(self._fields["number"]), hashlib.sha256).hexdigest()[:24]

    def secrets(self) -> list[bytearray]:
        """For scrubbing error text: the number and the security code."""
        return [self._fields["number"], self._fields["cvc"]]

    def wipe(self) -> None:
        for buffer in self._fields.values():
            _wipe(buffer)

    def __repr__(self) -> str:
        return "Card(<hidden>)"

    __str__ = __repr__

    def __enter__(self) -> "Card":
        return self

    def __exit__(self, *exc) -> None:
        self.wipe()


class PaymentSource(Protocol):
    """Where the card comes from. Called once per purchase, right before the card is typed."""

    kind: str

    async def get_card(self, amount_cents: int, currency: str) -> Card: ...

    def valid(self) -> bool: ...  # complete card details (the engine checks this before anything else)

    def is_test_card(self) -> bool: ...  # a processor test card (the only kind a dry run accepts)

    def wipe(self) -> None: ...
