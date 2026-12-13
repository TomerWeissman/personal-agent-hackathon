"""One dry run of a store handler driven directly (before the runner registers it), for the gate.

    python tools/reliability/direct_dry.py everything_checkout.stores.wix:Wix <product url> <label> <platform>

Polite as gate.py (it uses its Visits, load and browser checks: waits for the 10-minute same-store gap, 45 s
between visits, at most 2 browsers, load at most 6; refuses a store resting after a 403/429). Pre-stages with
the handler (cold browser, own profile under the reliability data folder, deleted after), finds the card boxes,
types the public 4242 test card and clears it; never presses anything after. Appends one result line to
results.jsonl in gate.py's shape, so `gate.py --from-results` reports it beside the old engine.
"""

import asyncio
import contextlib
import datetime as dt
import importlib
import json
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate  # noqa: E402

from everything_checkout.engine.browser import WarmBrowser  # noqa: E402
from everything_checkout.engine.card import clear_card, type_card  # noqa: E402
from everything_checkout.engine.models import Buyer, Order, Product  # noqa: E402
from everything_checkout.engine.timing import Run  # noqa: E402
from everything_checkout.payment import Card  # noqa: E402
from everything_checkout.stores.base import StopBeforePayment  # noqa: E402

BUYER = Buyer(email="ec-reliability@example.com", name="Test Buyer", phone="2175550123", line1="100 N Main St",
              city="Springfield", state="IL", zip="62701")  # fmt: skip


async def dry(handler_cls, url: str, platform: str, profile: Path) -> dict:
    t0 = time.perf_counter()
    ms = lambda: int((time.perf_counter() - t0) * 1000)  # noqa: E731
    out: dict = {"engine": "new", "url": url, "passed": False, "step": "start", "reason": ""}
    browser = WarmBrowser(profile)
    try:
        await browser.start()
        product = Product(url=url, platform=platform, name="", store=urlsplit(url).hostname, price_cents=0)
        order = Order(product=product, variant=None, quantity=1, buyer=BUYER)
        run, handler = Run("prestage", lambda _event: None), handler_cls()
        out["methods"] = [getattr(handler, "name", platform)]
        try:
            staged = await handler.open_checkout(browser, order, run, {})
            out.update(step="total", total_ms=ms(), prices=staged.prices.__dict__, methods=[staged.tier])
            host = urlsplit(staged.page.url).hostname or ""
            boxes = await handler.card_boxes(staged.page, host)
            card = Card("4242" * 4, "12", "30", "123")
            try:
                missed = await type_card(boxes, card, "")
            finally:
                with contextlib.suppress(Exception):
                    await clear_card(boxes)
                card.wipe()
            out.update(card_ms=ms(), order_button_ready=await handler.pay_button_ready(staged.page))
            if missed:
                out["reason"] = "the card boxes didn't keep: " + ", ".join(sorted(missed))
            else:
                out.update(step="card_filled", passed=True)
        except StopBeforePayment as stop:  # GenericStuck and CannotBuy included: plain words, no card
            out["reason"] = str(stop)[:300]
        except Exception as error:
            out["reason"] = f"{type(error).__name__}"
        out["notes"] = run.notes[:8]
        out["stages"] = [(s.get("name"), s.get("ms")) for s in run.stages]
        with contextlib.suppress(Exception):
            out["facts"] = handler.recipe_facts()
    finally:
        with contextlib.suppress(Exception):
            await browser.close()
    out["elapsed_ms"] = ms()
    return out


def main() -> None:
    import os

    os.environ["EC_VISIT_PACING"] = "1"
    target, url, label, platform = sys.argv[1:5]
    module, name = target.split(":")
    handler_cls = getattr(importlib.import_module(module), name)
    host = gate.host_of(url)
    if host in gate.NEVER_VISIT or host in gate.recently_blocked(gate.DATA / "results.jsonl"):
        raise SystemExit(f"{host} is not to be visited now")
    visits = gate.Visits(gate.DATA / "visits.json")
    visits.wait_for(host, 60)
    gate.budget_before(url, old=False)
    gate.wait_until_quiet(need_browser=True)
    visits.mark(host)
    profile = gate.DATA / f"direct-{host}"
    try:
        result = asyncio.run(dry(handler_cls, url, platform, profile))
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    visits.mark(host)
    with contextlib.suppress(Exception):
        gate.VisitBudget(pacing=True).record_visit(gate.raw_host(url))
    now = dt.datetime.now(dt.UTC)
    result.update(store=host.split(".")[0] if host.count(".") else host, platform=platform, label=label,
                  round=now.strftime("%Y-%m-%d %H:%M UTC"), at=now.isoformat(timespec="seconds"),
                  blocked=gate.blocked(result), note="handler driven directly (tools/reliability/direct_dry.py)")  # fmt: skip
    with open(gate.DATA / "results.jsonl", "a") as out:
        out.write(json.dumps(result) + "\n")
    print("RESULT " + json.dumps(result, default=str))


if __name__ == "__main__":
    main()
