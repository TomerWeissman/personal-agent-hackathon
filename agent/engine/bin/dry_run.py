"""Milestone 1 driver: one dry run through the page's own endpoints, as the page would do it.

    bin/dry_run.py http://127.0.0.1:8890 https://store.nonesuch.com/products/paper-sky-cd-mp3-bundle

Uses only the public 4242 test card (12/30, 123) and a test buyer; the engine refuses any
other card in a dry run. Prints per-stage timings as JSON. Never presses Place order (dry_run is true).
"""

import json
import sys
import threading
import time

import httpx

BUYER = {"email": "ec-dryrun@example.com", "name": "Test Buyer", "phone": "2175550123",
         "line1": "100 N Main St", "line2": "", "city": "Springfield", "state": "IL", "zip": "62701"}  # fmt: skip
TEST_CARD = {"number": "4242 " * 3 + "4242", "expiry": "12/30", "cvc": "123"}


def main(base: str, url: str) -> None:
    client = httpx.Client(base_url=base, timeout=90)
    token = client.get("/").text.split('csrf="', 1)[1].split('"', 1)[0]
    headers = {"X-EC-CSRF": token}
    events: list[dict] = []
    ready = threading.Event()

    def listen() -> None:
        with httpx.stream("GET", base + "/api/events", timeout=None) as stream:
            for line in stream.iter_lines():
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    event["t"] = time.perf_counter()
                    events.append(event)
                    if event["type"] in ("ready", "error"):
                        ready.set()

    threading.Thread(target=listen, daemon=True).start()
    time.sleep(0.5)
    t0 = time.perf_counter()
    # The address goes with the lookup, as the page sends it when already filled in: the checkout opens at once.
    looked = client.post(
        "/api/lookup", json={"url": url, "buyer": BUYER, "quantity": 1}, headers=headers
    ).json()
    if "product" not in looked:
        print(json.dumps({"lookup_error": looked.get("error")}))
        return
    t_lookup = time.perf_counter()
    product = looked.get("product") or {}
    in_stock = next((v["options"] for v in product.get("variants") or [] if v.get("available")), {})
    options = {name: in_stock.get(name, values[0]) for name, values in (product.get("options") or {}).items()}
    order = {"url": url, "options": options, "quantity": 1, "buyer": BUYER}
    print(client.post("/api/prestage", json=order, headers=headers).json())
    ready.wait(300)  # all rungs of the ladder together can take several minutes
    prices = next((e for e in events if e["type"] == "prices"), None)
    ready_event = next((e for e in events if e["type"] in ("ready", "error")), None)
    shown = prices["prices"]["total_cents"] if prices else None
    t_pay = time.perf_counter()
    paid = client.post("/api/pay", json={**order, "dry_run": True, "shown_total_cents": shown,
                                         "card": dict(TEST_CARD)}, headers=headers).json()  # fmt: skip
    t_end = time.perf_counter()
    stages = [
        (e["kind"], e["name"], e.get("ms")) for e in events if e["type"] == "stage" and e["status"] != "start"
    ]
    print(
        json.dumps(
            {
                "product": {k: looked["product"][k] for k in ("name", "price_cents", "lookup")},
                "lookup_ms": int((t_lookup - t0) * 1000),
                "link_to_full_price_ms": int((prices["t"] - t0) * 1000) if prices else None,
                "link_to_card_fields_ready_ms": int((ready_event["t"] - t0) * 1000) if ready_event else None,
                "prices_before_card": prices and prices["prices"],
                "stages": stages,
                "pay_ms": int((t_end - t_pay) * 1000),
                "outcome": paid.get("outcome", paid),
                "errors": [e["message"] for e in events if e["type"] == "error"],
                "notes": [e["text"] for e in events if e["type"] == "note"],
                "method": next((e.get("method") for e in events if e["type"] == "ready"), None),
            },
            indent=1,
        )
    )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
