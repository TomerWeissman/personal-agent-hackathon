"""One dry run of the NEW engine on one store, through the page's own endpoints (forked from bin/dry_run.py).

    python tools/reliability/new_engine_dry.py http://127.0.0.1:8896 <product url>

Started by tools/reliability/gate.py against its own page instance (never Tomer's on 8890). Uses only the
public 4242 test card and a test buyer; the engine refuses any other card in a dry run and never presses
Place order in one. With options and none named, it takes the first in-stock variant, as the old engine's
dry run did. Prints one JSON line prefixed RESULT.
"""

import json
import re
import sys
import threading
import time

import httpx

BUYER = {"email": "ec-reliability@example.com", "name": "Test Buyer", "phone": "2175550123",
         "line1": "100 N Main St", "line2": "", "city": "Springfield", "state": "IL", "zip": "62701"}  # fmt: skip
TEST_CARD = {"number": "4242 " * 3 + "4242", "expiry": "12/30", "cvc": "123"}
PRESTAGE_WAIT_S = 300  # the ladder can walk three rungs: relicblade.com took 24 + 91 + 64 s (2026-12-11)


WAITED = re.compile(r"\b(?:waited|waiting) ([\d.]+) s\b")


def pacing_ms(events: list[dict]) -> int:
    """The engine's own politeness waits in this run, so times can be reported without them: the checkout pacing
    and store spacing (its notes say "waited N s" / "waiting N s"), and a lookup's short wait (its one "pacing"
    event before the checkout, which carries the seconds)."""
    total = 0.0
    for event in events:
        if event["type"] == "note" and (found := WAITED.search(event.get("text", ""))):
            total += float(found.group(1))
    lookup = next((e for e in events if e["type"] == "pacing" and "run" not in e), None)
    if lookup is not None:
        total += float(lookup.get("seconds") or 0)
    return int(total * 1000)


SOLD_OUT = "sold out at the store: no variant can be bought (store-side, not an engine failure)"


def sold_out(product: dict) -> bool:
    variants = product.get("variants") or []
    return bool(variants) and not any(v.get("available", True) for v in variants)


def first_options(product: dict) -> dict:
    """The first in-stock variant's options when the product has required choices, else none."""
    if not product.get("options"):
        return {}
    for variant in product.get("variants") or []:
        if variant.get("available", True) and variant.get("options"):
            return dict(variant["options"])
    # Variants without their option values (Woo variations): the first value of each required choice.
    return {name: values[0] for name, values in product["options"].items() if values}


def run(base: str, url: str) -> dict:
    result: dict = {"engine": "new", "url": url, "passed": False, "step": "start", "reason": ""}
    client = httpx.Client(base_url=base, timeout=120)
    token = client.get("/").text.split('csrf="', 1)[1].split('"', 1)[0]
    headers = {"X-EC-CSRF": token}
    events: list[dict] = []
    done = threading.Event()

    def listen() -> None:
        try:
            with httpx.stream("GET", base + "/api/events", timeout=None) as stream:
                for line in stream.iter_lines():
                    if line.startswith("data: "):
                        event = json.loads(line[6:])
                        event["t"] = time.perf_counter()
                        events.append(event)
                        if event["type"] in ("ready", "error"):
                            done.set()
        except Exception:
            done.set()

    threading.Thread(target=listen, daemon=True).start()
    time.sleep(0.5)
    t0 = time.perf_counter()
    ms = lambda at=None: int(((at or time.perf_counter()) - t0) * 1000)  # noqa: E731
    looked = client.post("/api/lookup", json={"url": url}, headers=headers).json()
    result["lookup_ms"] = ms()
    if "product" not in looked:
        result.update(step="lookup", reason=str(looked.get("error", looked))[:300], elapsed_ms=ms())
        return result
    product = looked["product"]
    result.update(step="lookup", lookup_route=product.get("lookup"), platform=product.get("platform"))
    if sold_out(product):
        # Every variant unavailable (saintbernard.com, 2026-12-13): the store's own stock, not the engine.
        result.update(reason=SOLD_OUT, store_side=True, elapsed_ms=ms())
        return result
    order = {"url": url, "options": first_options(product), "quantity": 1, "buyer": BUYER}
    staged = client.post("/api/prestage", json=order, headers=headers).json()
    if not staged.get("ok"):
        result.update(reason=str(staged.get("error", staged))[:300], elapsed_ms=ms())
        return result
    done.wait(PRESTAGE_WAIT_S)
    prices = next((e for e in events if e["type"] == "prices"), None)
    ready = next((e for e in events if e["type"] == "ready"), None)
    error = next((e for e in events if e["type"] == "error"), None)
    # The method ladder: every tier the engine tried, in order (tier1, generic, legacy ...), and its notes
    # (why it fell back), so the report shows which method got the store through.
    result["methods"] = [e.get("tier") for e in events if e["type"] == "tier"]
    result["notes"] = [e.get("text", "")[:160] for e in events if e["type"] == "note"][:8]
    result["pacing_ms"] = pacing_ms(events)
    if prices:
        result.update(step="total", total_ms=ms(prices["t"]), prices=prices["prices"])
    if ready:
        result.update(step="card_ready", card_ready_ms=ms(ready["t"]))
    if error or not ready:
        result.update(reason=(error or {}).get("message", "no ready event in time")[:300], elapsed_ms=ms())
        return result
    shown = prices["prices"]["total_cents"] if prices else None
    paid = client.post(
        "/api/pay",
        json={**order, "dry_run": True, "shown_total_cents": shown, "card": dict(TEST_CARD)},
        headers=headers,
    ).json()
    outcome = paid.get("outcome") or {}
    if outcome.get("status") == "asked" and outcome.get("total_cents"):
        # "Total is $X. Pay?": a buyer answers yes once, for that exact total (the price rule). Recorded,
        # because it means the full price shown before Pay was not the final one.
        result["asked"] = {"shown": shown, "final": outcome["total_cents"]}
        paid = client.post(
            "/api/pay",
            json={**order, "dry_run": True, "shown_total_cents": shown,
                  "confirmed_total_cents": outcome["total_cents"], "card": dict(TEST_CARD)},
            headers=headers,
        ).json()  # fmt: skip
        outcome = paid.get("outcome") or {}
    result.update(card_ms=ms(), outcome=outcome.get("status"), pressed=outcome.get("pressed"))
    if outcome.get("status") == "dry_run_ok" and not outcome.get("pressed"):
        result.update(step="card_filled", passed=True)
    else:
        result["reason"] = str(outcome.get("message") or paid.get("error") or paid)[:300]
    result["stages"] = [
        (e["kind"], e["name"], e.get("ms")) for e in events if e["type"] == "stage" and e["status"] != "start"
    ]
    result["elapsed_ms"] = ms()
    return result


def main() -> None:
    try:
        result = run(sys.argv[1], sys.argv[2])
    except Exception as error:
        result = {"engine": "new", "url": sys.argv[2], "passed": False, "step": "driver",
                  "reason": type(error).__name__}  # fmt: skip
    print("RESULT " + json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
