"""The payment slot. The engine asks for a card only at the last moment, through one call:

    card = await source.get_card(amount_cents, currency)

v1: TypedCardSource, the card the person typed into the page. Later: Link, Basis Theory or Stripe Issuing
sources plug in here with the same call and no engine change (see docs/PRD.md, "Payment slot").
"""

from everything_checkout.payment.base import Card, PaymentSource
from everything_checkout.payment.typed import TypedCardSource

__all__ = ["Card", "PaymentSource", "TypedCardSource"]
