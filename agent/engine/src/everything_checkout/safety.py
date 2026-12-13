"""The rules that never bend: the price rule, the hard cap, and scrubbing card digits out of any text.

Price rule (Tomer, 2026-12-10):
- If the person already saw the full price (pre-staged total on the button) and the checkout still shows exactly
  that total, pay. If it shows another total, ask.
- Otherwise pay without asking only if total <= item price + max($5, 10%).
- Anything else within the hard cap: stop before Place order and ask "Total is $X. Pay?".
- After an ASK, pay only if the total is still exactly the one the person said yes to.
- Over $250: never pay, not even with a confirm.
"""

import logging
import re
from collections.abc import Iterable

HARD_CAP_CENTS = 25_000
MIN_SLACK_CENTS = 500
REDACTED = "[redacted]"
# 12 to 19 digits, with spaces or dashes between: anything card-number shaped.
DIGIT_RUN = re.compile(r"(?<!\d)(?:\d[ -]?){11,18}\d(?!\d)")

PAY, ASK, STOP = "pay", "ask", "stop"


def slack_cents(item_cents: int) -> int:
    return max(MIN_SLACK_CENTS, (item_cents + 9) // 10)


def price_decision(
    item_cents: int,
    total_cents: int,
    shown_total_cents: int | None = None,
    confirmed_total_cents: int | None = None,
    price_known: bool = True,
    pay_up_to_cents: int | None = None,
) -> str:
    """PAY, ASK or STOP for this total.

    `shown_total_cents`: the full price the page showed on the button before Pay was pressed. When given,
    the checkout must still show exactly that total, or the person is asked.
    `confirmed_total_cents`: the total the person said yes to after an ASK.
    `price_known`: False when no item price was read before the checkout (hosted and script-drawn stores):
    then nothing is ever paid by the slack rule, whatever the total; only a total the person saw (shown) or
    confirmed is paid.
    `pay_up_to_cents`: the real-purchase page's early press (Tomer, 2026-12-11: pressing Pay before the full
    price commits the payment): pay whatever the checkout shows if it is above zero and at most this (never
    above the hard cap); otherwise stop. None: the rule below, unchanged.
    Order: the cap, then pay_up_to_cents, then a matching confirmed or shown total, then the unpriced rule,
    then the slack rule.
    """
    if total_cents <= 0 or total_cents > HARD_CAP_CENTS:
        return STOP
    if pay_up_to_cents is not None:
        return PAY if total_cents <= min(pay_up_to_cents, HARD_CAP_CENTS) else STOP
    if confirmed_total_cents is not None and total_cents == confirmed_total_cents:
        return PAY
    if shown_total_cents is not None:
        return PAY if total_cents == shown_total_cents else ASK
    if not price_known:
        return ASK
    if total_cents <= item_cents + slack_cents(item_cents):
        return PAY
    return ASK


def scrub(text: object, secrets: Iterable[str | bytes | bytearray] = ()) -> str:
    """`text` with every secret (and its digits alone) and every card-shaped digit run replaced."""
    out = str(text)
    for secret in secrets:
        value = secret.decode(errors="ignore") if isinstance(secret, bytes | bytearray) else str(secret)
        for form in {value, re.sub(r"\D", "", value)}:
            if len(form) >= 3:
                out = out.replace(form, REDACTED)
    return DIGIT_RUN.sub(REDACTED, out)


class ScrubFilter(logging.Filter):
    """On every handler: no log line can carry a card-shaped number."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = scrub(record.getMessage())
        record.args = ()
        return True


def install_log_scrubber() -> None:
    root = logging.getLogger()
    for handler in root.handlers or [logging.StreamHandler()]:
        handler.addFilter(ScrubFilter())
        if handler not in root.handlers:
            root.addHandler(handler)


# An exception's class name at the start of a reason ("NavigationError: ...", "TimeoutError: ..."): never shown
# to people (Tomer, 2026-12-11).
CLASS_PREFIX = re.compile(
    r"^(?:\s*[A-Z][A-Za-z0-9_]*(?:Error|Exception|Stuck|Wall|Wanted|Refused|NotFound|Blocked|"
    r"Timeout|Failure)\b\s*:?\s*)+"
)
PLAIN_NAMES = {
    "TimeoutError": "a page of the store took too long",
    "TargetClosedError": "the store's page closed",
    "ConnectionError": "the store couldn't be reached",
}


def plain(text: object, error: BaseException | None = None) -> str:
    """A reason for people: no exception class names. Empty after stripping: a plain phrase for the error."""
    out = CLASS_PREFIX.sub("", str(text or "")).strip()
    if out:
        return out
    name = type(error).__name__ if error is not None else ""
    return PLAIN_NAMES.get(name, "the checkout couldn't go on")
