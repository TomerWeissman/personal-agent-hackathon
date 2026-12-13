"""One widget dry run through the widget service's endpoints, acting as the embedded iframe and its card box
would (so only the engine's own browser runs). Test card only; dry run is fixed on by the service. No vault:
the pay call carries the test card, as the card box sends it.

    bin/widget_dry_run.py http://127.0.0.1:8893 https://<shopify store>/products/<handle>
    bin/widget_dry_run.py http://127.0.0.1:8897 https://<shopify store>/products/<handle> hk_public_demo

Prints the host-visible events and timings as JSON, and checks that no host event carries card digits.
"""

import json
import re
import sys
import threading
import time

import httpx

HOST_ORIGIN = "http://127.0.0.1:8894"
BUYER = {"email": "ec-dryrun@example.com", "name": "Test Buyer", "phone": "2175550123",
         "line1": "100 N Main St", "line2": "", "city": "Springfield", "state": "IL", "zip": "62701"}  # fmt: skip
CARD_RUN = re.compile(r"(?:\d[ -]?){12,19}")


def main(base: str, url: str, host_key: str = "hk_demo_local") -> None:
    client = httpx.Client(base_url=base, timeout=180)
    host_origin = HOST_ORIGIN if host_key == "hk_demo_local" else base  # the public page hosts itself
    page = client.get(f"/w?k={host_key}", headers={"Sec-Fetch-Dest": "iframe", "Referer": host_origin + "/"})
    page.raise_for_status()
    token = page.text.split('csrf="', 1)[1].split('"', 1)[0]
    headers = {"X-EC-CSRF": token, "Origin": base}
    host_events: list[dict] = []
    own_errors: list[str] = []  # what our own widget page shows (never sent to hosts)
    ready = threading.Event()

    def listen() -> None:
        with httpx.stream("GET", f"{base}/api/events", params={"s": token}, timeout=None) as stream:
            for line in stream.iter_lines():
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    if event["type"] == "error":
                        own_errors.append(event.get("message", ""))
                    if event.get("host"):
                        host_events.append({**event["host"], "t": time.perf_counter()})
                    if event["type"] in ("ready", "error"):
                        ready.set()

    threading.Thread(target=listen, daemon=True).start()
    time.sleep(0.5)
    t0 = time.perf_counter()
    looked = client.post("/api/lookup", json={"url": url}, headers=headers)
    if looked.status_code != 200:
        print(json.dumps({"lookup": looked.status_code, "error": looked.json().get("error")}))
        return
    product = looked.json()["product"]
    in_stock = next((v["options"] for v in product.get("variants") or [] if v.get("available")), {})
    options = {name: in_stock.get(name, values[0]) for name, values in (product.get("options") or {}).items()}
    order = {"url": url, "options": options, "quantity": 1, "buyer": BUYER}
    answer = client.post("/api/prestage", json=order, headers=headers)
    if answer.status_code != 200:
        print(json.dumps({"prestage": answer.status_code, "error": answer.json().get("error")}))
        return
    ready.wait(60)
    full = next((e for e in host_events if e["type"] == "full_price"), None)
    card = {"number": " ".join(["4242"] * 4), "expiry": "12/30", "cvc": "123"}
    t_pay = time.perf_counter()
    paid = client.post("/api/pay", json={**order, "card": card, "consent": True,
                                         "shown_total_cents": full and full["total_cents"]}, headers=headers)  # fmt: skip
    card.clear()
    t_end = time.perf_counter()
    time.sleep(0.5)
    text = json.dumps(host_events) + paid.text
    after = [e for e in host_events if e["t"] >= t_pay]
    pay_total = (paid.json().get("outcome") or {}).get("total_cents") if paid.status_code == 200 else None
    typed = next((e["ms"] for e in after if e["type"] == "stage" and e["name"] == "card_typed"), None)
    print(json.dumps({
        "shown_full_price_cents": full and full["total_cents"],
        "pay_time_total_cents": pay_total,
        "shown_equals_pay_total": bool(full) and full["total_cents"] == pay_total,
        "card_typed_s": typed and round(typed / 1000, 2),
        "link_to_full_price_s": full and round(full["t"] - t0, 2),
        "link_to_ready_s": round(next((e["t"] for e in host_events if e["type"] == "ready_to_pay"), t0) - t0, 2),
        "pay_to_stop_s": round(t_end - t_pay, 2),
        "outcome": paid.json(),
        "host_events": [{k: v for k, v in e.items() if k != "t"} for e in host_events],
        "card_digits_in_host_events": bool(CARD_RUN.search(text)),
        "widget_page_errors": own_errors,
    }, indent=1))  # fmt: skip


if __name__ == "__main__":
    main(*sys.argv[1:4])
