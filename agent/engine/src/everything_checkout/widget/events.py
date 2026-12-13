"""What a host page may see (PRD-widget R3): a whitelist of event types and fields, built field by field from
the engine's events. Anything not listed here never leaves our origin: no card data, no buyer address, email,
phone or name, no notes, no internal run ids."""

from everything_checkout.safety import scrub

STAGE_NAMES = {
    "open checkout (cart link + prefill)": "checkout_open", "check prefill, fill the rest": "details_filled",
    "shipping and tax": "shipping_and_tax", "card fields ready": "card_fields_ready", "type card": "card_typed",
    "store recalculates, read total": "total_checked", "Place order button ready": "ready_to_place",
    "Place order (once)": "order_placed", "confirmation": "confirmation", "start browser": "warming_up",
    "checkout ready": "checkout_ready", "card out, dismiss opt-in, card in again": "opt_in_dismissed",
}  # fmt: skip


def _cents(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def host_event(event: dict) -> dict | None:
    kind = event.get("type")
    if kind == "product":
        product = event.get("product") or {}
        return {"type": "price", "item_cents": _cents(product.get("price_cents")),
                "currency": str(product.get("currency", "USD"))[:3], "store": str(product.get("store", ""))[:120],
                "name": str(product.get("name", ""))[:200]}  # fmt: skip
    if kind == "prices":
        prices = event.get("prices") or {}
        return {"type": "full_price", "item_cents": _cents(prices.get("subtotal_cents")),
                "shipping_cents": _cents(prices.get("shipping_cents")), "tax_cents": _cents(prices.get("tax_cents")),
                "total_cents": _cents(prices.get("total_cents")), "currency": str(prices.get("currency", "USD"))[:3]}  # fmt: skip
    if kind == "stage" and event.get("status") in ("done", "failed"):
        name = STAGE_NAMES.get(event.get("name", ""), "other")
        return {"type": "stage", "name": name, "status": event["status"], "ms": _cents(event.get("ms"))}
    if kind == "ready":
        return {"type": "ready_to_pay"}
    if kind == "outcome":
        number = str(event.get("order_number") or "")
        return {"type": "outcome", "status": str(event.get("status", ""))[:20],
                "total_cents": _cents(event.get("total_cents")), "order_number": scrub(number)[:40]}  # fmt: skip
    if kind == "error":
        return {"type": "error", "code": "checkout_failed"}
    return None
