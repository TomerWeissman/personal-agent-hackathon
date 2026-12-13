"""Plain data passed between the page, the engine and the store handlers. No card data lives here."""

import hashlib
import json
from dataclasses import asdict, dataclass, field, replace
from urllib.parse import urlsplit

STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
    "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
    "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}  # fmt: skip


@dataclass(frozen=True)
class Buyer:
    email: str
    name: str
    phone: str
    line1: str
    city: str
    state: str
    zip: str
    line2: str = ""
    country: str = "US"

    @property
    def first_name(self) -> str:
        return self.name.split()[0] if self.name.split() else ""

    @property
    def last_name(self) -> str:
        parts = self.name.split()
        return " ".join(parts[1:]) if len(parts) > 1 else ""

    @property
    def state_name(self) -> str:
        return STATES.get(self.state.upper(), self.state)

    def complete(self) -> bool:
        return all([self.email, self.name, self.line1, self.city, self.state, self.zip])

    def values(self) -> dict[str, str]:
        """By role, as the one-pass filler names them."""
        return {
            "email": self.email, "first": self.first_name, "last": self.last_name, "name": self.name,
            "line1": self.line1, "line2": self.line2, "city": self.city, "state": self.state,
            "state_name": self.state_name, "zip": self.zip, "phone": self.phone, "country": self.country,
        }  # fmt: skip


@dataclass
class Variant:
    id: str
    title: str
    price_cents: int
    available: bool = True
    options: dict[str, str] = field(default_factory=dict)


@dataclass
class Product:
    url: str
    platform: str  # shopify | woocommerce | generic
    name: str
    store: str
    price_cents: int
    currency: str = "USD"
    product_id: str = ""
    handle: str = ""
    options: dict[str, list[str]] = field(default_factory=dict)  # required choices: name -> values
    variants: list[Variant] = field(default_factory=list)
    lookup: str = ""  # how it was found: products.js, products.json, store-api, json-ld, browser
    lookup_ms: int = 0
    image: str = ""  # https picture URL from the store's own product data (shown on the demo page)
    # False when no price could be read before the checkout (hosted and script-drawn stores): the checkout's
    # own total is then the price, and the old engine's walk gets the hard cap as its item budget.
    price_known: bool = True

    @property
    def origin(self) -> str:
        parts = urlsplit(self.url)
        return f"{parts.scheme}://{parts.netloc}"

    def variant_for(self, chosen: dict[str, str]) -> Variant | None:
        if not self.variants:
            return None
        for variant in self.variants:
            if all(variant.options.get(name) == value for name, value in chosen.items()):
                return variant if variant.available else None
        return None

    def to_page(self) -> dict:
        data = asdict(self)
        data["origin"] = self.origin
        return data


@dataclass
class Order:
    product: Product
    variant: Variant | None
    quantity: int
    buyer: Buyer
    options: dict[str, str] = field(default_factory=dict)  # chosen options (Woo adds by attribute)

    @property
    def item_cents(self) -> int:
        price = self.variant.price_cents if self.variant else self.product.price_cents
        return price * self.quantity

    def first_choice(self) -> "Order":
        """The order a walk uses when the link chose no option (2026-12-13: "Please specify your options" on Ecwid,
        "Please select the Size option" on Squarespace): the first in-stock variant and its options, the same
        choice the chat gate prices. Shared by every rung; an order that already chose is kept as it is."""
        variants = self.product.variants or []
        if self.variant is not None or not variants:
            return self
        if self.options:
            chosen = self.product.variant_for(self.options)
            return replace(self, variant=chosen) if chosen else self
        first = next((v for v in variants if v.available), None)
        if first is None or not first.options:
            return replace(self, variant=first) if first else self
        return replace(self, variant=first, options=dict(first.options))

    def fingerprint(self) -> str:
        """Same fingerprint, same pre-staged checkout. Any change in item or address means a rebuild."""
        key = [self.product.url, self.variant.id if self.variant else "", self.quantity, asdict(self.buyer),
               sorted(self.options.items())]  # fmt: skip
        return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:16]


@dataclass
class Prices:
    subtotal_cents: int | None = None
    shipping_cents: int | None = None
    tax_cents: int | None = None
    total_cents: int | None = None
    currency: str = "USD"
    # Where the total came from: "page" (the checkout page the order is placed on) or "api" (a store's cart API).
    # Only a page total may verify a real order at Pay (engine/runner.py).
    source: str = "page"

    def complete(self) -> bool:
        return self.total_cents is not None


@dataclass
class Outcome:
    status: str  # dry_run_ok | placed | asked | stopped | failed | unclear
    message: str
    total_cents: int | None = None
    order_number: str = ""
    pressed: bool = False
    line_items: list[str] = field(default_factory=list)  # the checkout's item names, read before the card
