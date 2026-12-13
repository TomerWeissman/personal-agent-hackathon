# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/jobs.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""A checkout job as the relay hands it out, checked before anything is opened.

The description is written by whatever AI found the item, so it may carry words a page planted. The worker
never acts on it: it is only cleaned and shown on the buyer's phone, under the store's host.
"""

import math
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from everything_checkout.legacy.agent_pay.store import clean_description

PRACTICE_URL = "practice:"
MAX_QUANTITY = 10
MAX_DESCRIPTION = 80
# Same shape as the relay's ids, so a job id can go straight into a URL path.
JOB_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
STATE_CODE = re.compile(r"^[A-Z]{2}$")
US_STATES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "district of columbia": "DC",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN",
    "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS", "missouri": "MO",
    "montana": "MT", "nebraska": "NE", "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ",
    "new mexico": "NM", "new york": "NY", "north carolina": "NC", "north dakota": "ND", "ohio": "OH",
    "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC",
    "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT",
    "virginia": "VA", "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
}  # fmt: skip
STATE_NAMES = {code: name.title() for name, code in US_STATES.items()}


class BadJob(Exception):
    """The job can't be run as given. Safe to send back to the relay as the reason."""


@dataclass(frozen=True)
class Buyer:
    name: str
    email: str
    line1: str
    line2: str
    city: str
    state: str  # two-letter code, or empty
    zip: str
    mobile: str = ""
    country: str = "US"

    @property
    def first_name(self) -> str:
        return self.name.rsplit(" ", 1)[0] if " " in self.name else self.name

    @property
    def last_name(self) -> str:
        return self.name.rsplit(" ", 1)[1] if " " in self.name else ""

    @property
    def state_name(self) -> str:
        return STATE_NAMES.get(self.state, self.state)


@dataclass(frozen=True)
class Job:
    job_id: str
    account_id: str
    url: str
    description: str
    quantity: int
    # The person's budget for the item itself (price x quantity), before shipping and tax.
    max_item_usd: float
    buyer: Buyer = field(repr=False)
    # Set by the relay from AGENT_PAY_REAL_CARD_ACCOUNTS (a list, or "*" for every account). Only true counts.
    real_cards_allowed: bool = False
    # The url is a cart or checkout the caller already filled (Checkout API's checkout_url, a Shopify cart
    # permalink): nothing is added to the cart, the walk goes on from there.
    cart_ready: bool = False
    # The delivery day the caller asked for (ISO), for a product page that wants one before its add button;
    # "" lets the walk take the first day the store offers.
    delivery_date: str = ""
    # The caller's answers to a store's own required questions, as (question words, answer) pairs
    # (seller_answers.py). Never a legal or money question: those are refused here and when filling.
    checkout_answers: tuple[tuple[str, str], ...] = ()
    # A Checkout API dry run with no answer for a store's own required pick-one question simulates a neutral
    # one (seller_answers.simulate_seller_answers) and says so. Never read from a job dict: only the Checkout
    # API's runner sets it (dataclasses.replace), and only for dry runs. A real order never guesses.
    simulate_store_answers: bool = False

    @property
    def is_practice_url(self) -> bool:
        return self.url == PRACTICE_URL


def _text(value: object, name: str, longest: int = 200) -> str:
    if not isinstance(value, str):
        raise BadJob(f"{name} is missing")
    cleaned = clean_description(value)
    if len(cleaned) > longest:
        raise BadJob(f"{name} is too long")
    return cleaned


def state_code(text: str) -> str:
    text = text.strip()
    if STATE_CODE.match(text.upper()) and text.upper() in STATE_NAMES:
        return text.upper()
    return US_STATES.get(text.lower(), "")


def _split_address(address: str) -> tuple[str, str, str, str]:
    """'1 Main St, Apt 2, San Francisco, CA 94103' -> line1, line2, city, state. Best effort for one line."""
    parts = [part.strip() for part in address.split(",") if part.strip()]
    if not parts:
        raise BadJob("buyer address is missing")
    state = ""
    if len(parts) >= 3:
        last = re.sub(r"\s*\d{5}(?:-\d{4})?$", "", parts[-1])
        state = state_code(last)
        if state:
            parts = parts[:-1]
    city = parts.pop() if len(parts) >= 2 else ""
    return parts[0], " ".join(parts[1:]), city, state


def parse_buyer(raw: object) -> Buyer:
    if not isinstance(raw, dict):
        raise BadJob("buyer is missing")
    address = raw.get("address")
    if isinstance(address, dict):
        line1 = _text(address.get("line1") or address.get("address_line1"), "buyer address")
        line2 = _text(address.get("line2") or address.get("address_line2") or "", "buyer address")
        city = _text(address.get("city") or "", "buyer city")
        state = state_code(_text(address.get("state") or "", "buyer state"))
    else:
        line1, line2, city, state = _split_address(_text(address, "buyer address"))
    name, email = _text(raw.get("name"), "buyer name"), _text(raw.get("email"), "buyer email")
    if not name or "@" not in email:
        raise BadJob("buyer name or email is missing")
    zip_code = _text(raw.get("zip") or raw.get("postal_code") or "", "buyer zip", 12)
    mobile = _text(raw.get("mobile") or "", "buyer mobile", 30)
    return Buyer(name, email, line1, line2, city, state, zip_code, mobile)


def _url(value: object) -> str:
    """https only, or the worker's own practice store. Anything odd is refused before a browser opens."""
    if value == PRACTICE_URL:
        return PRACTICE_URL
    if not isinstance(value, str) or len(value) > 2000:
        raise BadJob("url is missing")
    if any(char.isspace() or not char.isprintable() or char == "\\" for char in value):
        raise BadJob("url has spaces, backslashes or hidden characters")
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname or "@" in parts.netloc:
        raise BadJob("url must be a plain https address")
    return value


def _quantity(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_QUANTITY:
        raise BadJob(f"quantity must be a whole number from 1 to {MAX_QUANTITY}")
    return value


def _item_budget(raw: dict) -> float:
    """The item budget: price x quantity, before shipping and tax (Tomer, 2026-11-09). A relay from before
    then sends only max_total_usd, which is read as the item budget too."""
    value = raw.get("max_item_usd", raw.get("max_total_usd"))
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise BadJob("max_item_usd is missing")
    if not 0.01 <= value <= 10_000:
        raise BadJob("max_item_usd must be between 0.01 and 10000")
    return round(float(value), 2)


def parse_job(raw: object) -> Job:
    if not isinstance(raw, dict):
        raise BadJob("the job is not an object")
    job_id = raw.get("job_id")
    if not isinstance(job_id, str) or not JOB_ID.match(job_id):
        raise BadJob("job_id is missing")
    account_id = raw.get("account_id")
    if not isinstance(account_id, str) or not account_id:
        raise BadJob("account_id is missing")
    description = _text(raw.get("description"), "description", 500)[:MAX_DESCRIPTION].strip()
    if len(description) < 3:
        raise BadJob("description is too short")
    return Job(
        job_id=job_id,
        account_id=account_id,
        url=_url(raw.get("url")),
        description=description,
        quantity=_quantity(raw.get("quantity", 1)),
        max_item_usd=_item_budget(raw),
        buyer=parse_buyer(raw.get("buyer")),
        real_cards_allowed=raw.get("real_cards_allowed") is True,
        cart_ready=raw.get("cart_ready") is True,
        delivery_date=_delivery_date(raw.get("delivery_date")),
        checkout_answers=_checkout_answers(raw.get("checkout_answers")),
    )


ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_ANSWERS = 10
# Questions the worker never answers for anyone, whatever the caller sends: legal, money, identity and age.
NOT_OURS_TO_ANSWER = re.compile(
    r"terms|agree|consent|accept|polic|waiver|liabil|legal|signature|sign here|tax|vat|ssn|social security"
    r"|passport|licen[cs]e|\bid\b|identif|birth|\bage\b|over (?:18|21)|income|salary|credit|bank|account"
    r"|routing|card|loan|financ|password",
    re.IGNORECASE,
)


def _delivery_date(value: object) -> str:
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or not ISO_DATE.match(value):
        raise BadJob("delivery_date must be YYYY-MM-DD")
    return value


def _checkout_answers(value: object) -> tuple[tuple[str, str], ...]:
    if value in (None, {}):
        return ()
    if not isinstance(value, dict) or len(value) > MAX_ANSWERS:
        raise BadJob(f"checkout_answers must be an object of at most {MAX_ANSWERS} answers")
    pairs = []
    for question, answer in value.items():
        question = _text(question, "checkout_answers question", 60)
        answer = _text(answer, "checkout_answers answer", 200)
        if not question or not answer:
            raise BadJob("checkout_answers needs a question and an answer")
        if NOT_OURS_TO_ANSWER.search(question):
            raise BadJob(f'checkout_answers can\'t answer "{question}": only the buyer can')
        pairs.append((question, answer))
    return tuple(pairs)
