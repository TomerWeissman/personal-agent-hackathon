"""One dry run of the OLD engine (release/dec10-speed) on one store, for the reliability gate.

Runs only inside the old engine's own venv (~/ec/old-venv) with the old code from its own worktree
(~/ec/old-engine) on the path, and with HOME pointed at a scratch folder so nothing of the live service's
(~/.agent-pay*, ~/.checkout-api, ~/checkout-api) is read or written. It never starts the Checkout API, never
uses its database, keys, Link stand-in or ports. Started by tools/reliability/gate.py, never by hand.

What it does is the old Checkout API's dry run (checkout_api/worker/runner_api.py `_run_checkout_walk` with a
test key on a real store), without the API around it:
1. the dry run's option pick: a Shopify product with several variants starts from the first in-stock one's
   cart link, one with a single variant from its cart link too (`_pick_first_option`,
   `_cart_link_for_one_variant`, dry_run.first_in_stock / only_variant);
2. a fresh job browser (browser_launch.job_browser), the walk with fast_walk and polite as the dry run sets
   them (runner.navigate_with_playwright, skip_robots as production, ADR-0020), store answers simulated;
3. agent_pay's CheckoutBrowser.inspect: the real total (its in-memory screenshot is taken before any card is
   on the page and dropped here);
4. dry_run._fill_on without the screenshots: the public 4242 test card into the card boxes the old engine
   finds (only frames card_frames.may_hold_card allows), then the boxes are emptied. Nothing is pressed.

Prints one JSON line: passed, step reached, reason, total, and times in ms from the start.
"""

import contextlib
import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

BUYER = {
    "name": "Test Buyer",
    "email": "ec-reliability@example.com",
    "mobile": "2175550123",
    "address": {"line1": "100 N Main St", "line2": "", "city": "Springfield", "state": "IL"},
    "zip": "62701",
}


def _start_url(url: str, variant: str) -> str:
    host = urlsplit(url).hostname
    return f"https://{host}/cart/{variant}:1"


def _pick(url: str) -> tuple[str, bool, str]:
    """(start url, cart_ready, what was picked): the old dry run's own option pick, read-only."""
    from checkout_api.worker.dry_run import first_in_stock, only_variant
    from relay_app.cart_links import fetch_json

    found = None
    with contextlib.suppress(Exception):
        found = first_in_stock(url, fetch_json)
    if found:
        return _start_url(url, found[0]), True, found[1]
    one = None
    with contextlib.suppress(Exception):
        one = only_variant(url, fetch_json)
    if one:
        return _start_url(url, one), True, "only variant"
    return url, False, ""


def _fill_test_card(cdp_url: str, store_host: str, after_card_button: str) -> tuple[bool, str]:
    """dry_run._fill_on, minus the screenshots. Presses nothing; the boxes are emptied in finally."""
    from agent_pay import browser as ap
    from agent_pay import held
    from agent_pay.card_frames import may_hold_card
    from checkout_api.worker.dry_run import CARD_FORM_WAIT_MS, _card_values, _put, _store_page

    with held.browser(cdp_url) as browser:
        page = _store_page(browser, store_host)
        boxes: dict = {}
        try:
            if after_card_button:
                from checkout_worker.navigator import _continue_at_the_bottom

                _continue_at_the_bottom(page, after_card_button)
            if not ap._wait_for_card_form(page, CARD_FORM_WAIT_MS):
                return False, ap.card_frame_problem(page.frames) or "card boxes didn't show on the pay step"
            try:
                boxes = ap.card_boxes(page.frames, page.url)
            except ap.CheckoutError as error:
                return False, str(error)
            if not all(may_hold_card(box.owner_frame()) for box in boxes.values()):
                return False, "the card boxes aren't in a frame a card may go in"
            missed = [role for role, box in boxes.items() if not _put(box, _card_values(role))]
            if missed:
                return False, "the card form wouldn't take the test card (" + ", ".join(missed) + ")"
            return True, ""
        finally:
            if boxes:
                with contextlib.suppress(Exception):
                    ap._clear(list(boxes.values()))


def run(url: str, profiles: Path) -> dict:
    from agent_pay import held
    from agent_pay.browser import CheckoutBrowser
    from checkout_worker import fast_walk, polite
    from checkout_worker.browser_launch import job_browser
    from checkout_worker.jobs import parse_job
    from checkout_worker.runner import navigate_with_playwright

    t0 = time.perf_counter()
    ms = lambda: int((time.perf_counter() - t0) * 1000)  # noqa: E731
    result: dict = {"engine": "old", "url": url, "passed": False, "step": "start", "reason": ""}
    try:
        start, cart_ready, picked = _pick(url)
        result.update(start=start, picked=picked, pick_ms=ms())
        host = urlsplit(url).hostname or ""
        job = parse_job(
            {
                "job_id": "reliability",
                "account_id": "reliability",
                "url": start,
                "description": f"Item from {host}",
                "quantity": 1,
                "max_item_usd": 250,
                "buyer": BUYER,
                "real_cards_allowed": False,
                "cart_ready": cart_ready,
            }
        )
        job = replace(job, simulate_store_answers=True)
        with job_browser(os.environ, profiles) as browser:
            result.update(step="browser", browser_ms=ms())
            with fast_walk.on(), polite.on(pacing=False, store_api=False):
                step = navigate_with_playwright(browser.cdp_url, job, start, skip_robots=True)
            result.update(step="pay_step", pay_step_ms=ms(), pay_url_path=urlsplit(step.url).path)
            with held.holding():
                checkout = CheckoutBrowser(browser.cdp_url).inspect(
                    step.url, step.pay_button, after_card_button=step.after_card_button
                )
                checkout_total = checkout.total_usd
                breakdown = dict(checkout.breakdown or {})
                del checkout  # its screenshot (taken before any card) is dropped unread
                result.update(step="total", total_ms=ms(), total_usd=checkout_total, breakdown=breakdown)
                filled, why = _fill_test_card(browser.cdp_url, host, step.after_card_button)
            result.update(card_ms=ms())
            if filled:
                result.update(step="card_filled", passed=True)
            else:
                result.update(reason=why)
    except Exception as error:
        # The old engine's own words (they are written for buyers and carry no card); never a traceback.
        result["reason"] = (str(error) or type(error).__name__)[:300]
        result["error_type"] = type(error).__name__
    result["elapsed_ms"] = ms()
    return result


def main() -> None:
    url, profiles = sys.argv[1], Path(sys.argv[2])
    print("RESULT " + json.dumps(run(url, profiles)), flush=True)


if __name__ == "__main__":
    main()
