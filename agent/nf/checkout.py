"""WS1 Checkout: checkout(option, budget, emit) -> Receipt, on a Notte cloud browser.

Built on the Everything Checkout engine (agent/engine): the engine's pre-stage opens the store's own checkout,
fills the (fake demo) address, reads item / shipping / tax / total and finds the card boxes. Then:
  1. budget rule (nf.guard.check_price on the checkout TOTAL): over budget -> the card is never entered;
     try the cheapest shipping, then a cheaper variant, else "held_over_budget".
  2. the test card 4242 4242 4242 4242 / 12/30 / 123 is typed into the card boxes,
  3. the total is read again and re-checked, the Pay button is found but NEVER pressed,
  4. the page state is read as proof -> Receipt(status="paid_test_mode").

Never pressed: Pay / Place order / Complete purchase. Three locks: the handler's press_order is replaced with a
refusal, every click this module makes goes through guard.assert_not_pay_button, and a capture-phase script in
the page swallows clicks on any pay-like button and any form submit after the card is in.

CLI:  python -m nf.checkout <product_url> --budget 40 --cap 75
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

_HERE = Path(__file__).resolve().parent
_SETTINGS = Path.home() / "hack-settings" / "nf-checkout"
# Engine state stays out of ~/ec and out of the repo (set before the engine is imported).
os.environ.setdefault("EC_DATA_DIR", str(_SETTINGS))
os.environ.setdefault("EC_POLITENESS_FILE", str(_SETTINGS / "politeness" / "visits.json"))
os.environ.setdefault("EC_LOOKUP_CACHE_DIR", str(_SETTINGS / "lookup-cache"))
os.environ.setdefault("EC_HOME_EC", str(_SETTINGS))
os.environ.setdefault("EC_VISIT_PACING", "0")
os.environ["EC_ALLOW_REAL"] = "0"
_ENGINE_SRC = _HERE.parent / "engine" / "src"
if str(_ENGINE_SRC) not in sys.path:
    sys.path.insert(0, str(_ENGINE_SRC))

try:
    from dotenv import load_dotenv

    load_dotenv(Path.home() / "hack" / ".env", override=False)
except Exception:
    pass

from nf.types import Budget, Evidence, Option, Receipt  # noqa: E402

try:
    from nf import guard as _guard
except Exception:  # the guard must exist for a demo; this stub only keeps imports alive
    _guard = None

# Tomer, 12:5x PT: a fake, obviously-demo address in every checkout (it shows on the projector; nothing ships).
DEMO_BUYER = {
    "name": "Never Forget Demo",
    # demo@example.com is a real Shop (Shopify) account: Shop popped "Confirm it's you" with a stranger's masked
    # phone over the card form (12:58 PT run). A demo address nobody uses avoids that.
    "email": "neverforget.demo@example.com",
    "phone": "4155550100",
    "line1": "1 Market St",
    "line2": "",
    "city": "San Francisco",
    "state": "CA",
    "zip": "94105",
    "country": "US",
}
JUNK_ITEMS = {"Apply", "Submit", "Scroll for more items", "Remove", "Quantity"}
TEST_CARD = ("4242" * 4, "12/30", "123")
BUYER_KEYS = ("name", "phone", "line1", "city", "state", "zip")


def _saved() -> dict:
    """Address + card saved from the /rules page (~/hack-settings/rules.yaml); defaults above otherwise."""
    try:
        import yaml
        from nf.guard import OVERRIDE_PATH
        return (yaml.safe_load(OVERRIDE_PATH.read_text()) or {}) if OVERRIDE_PATH.exists() else {}
    except Exception:
        return {}


def current_buyer() -> dict:
    b = dict(DEMO_BUYER)
    b.update({k: str(v) for k, v in (_saved().get("buyer") or {}).items() if k in BUYER_KEYS and str(v).strip()})
    return b


def current_card() -> tuple:
    c = _saved().get("card") or {}
    if c.get("number") and c.get("exp") and c.get("cvc"):
        return (str(c["number"]).replace(" ", ""), str(c["exp"]), str(c["cvc"]))
    return TEST_CARD
FORBIDDEN = re.compile(
    r"\bpay\b|\bpaypal\b|place\s+(your\s+)?order|complete\s+(purchase|order|checkout)|confirm\s+(purchase|order|and\s+pay)"
    r"|submit\s+order|buy\s+now|purchase",
    re.I,
)


class PayRefused(RuntimeError):
    pass


def _assert_not_pay(label: str) -> None:
    if _guard is not None:
        _guard.assert_not_pay_button(label)
    elif FORBIDDEN.search(" ".join((label or "").split())):
        raise PayRefused(f"refused to press {label!r}")


def _check(price: float, budget: Budget, what: str):
    if _guard is not None:
        return _guard.check_price(price, budget, what=what)
    from nf.types import Verdict

    ok = price <= min(budget.target, budget.cap)
    return Verdict(ok, f"${price:.2f} vs budget ${budget.target:.2f}", price, budget.target, budget.cap)


def _span(name: str, **attrs):
    try:
        from nf import tracing

        return tracing.span(name, **attrs)
    except Exception:
        return contextlib.nullcontext(None)


def _out(sp, data: dict) -> None:
    with contextlib.suppress(Exception):
        if sp is not None:
            sp.output(data)


# In-page lock, installed once the card is in: any click on a pay-like button and any form submit is swallowed.
PAGE_LOCK_JS = r"""(src) => {
  if (window.__nfLock) return true; window.__nfLock = true;
  const bad = new RegExp(src, 'i');
  const label = el => (el && (el.innerText || el.value || el.getAttribute('aria-label') || '') || '').replace(/\s+/g,' ').trim();
  document.addEventListener('click', e => {
    const b = e.target && e.target.closest && e.target.closest('button, input[type=submit], [role=button], a');
    if (b && (bad.test(label(b)) || b.id === 'checkout-pay-button' || b.type === 'submit')) {
      e.preventDefault(); e.stopImmediatePropagation(); window.__nfBlocked = (window.__nfBlocked||0) + 1; }
  }, true);
  document.addEventListener('submit', e => { e.preventDefault(); e.stopImmediatePropagation();
    window.__nfBlocked = (window.__nfBlocked||0) + 1; }, true);
  return true; }"""

# The pay-like button's label, read only (proof that we stopped right before it).
PAY_LABEL_JS = r"""(src) => { const bad = new RegExp(src, 'i');
  const els = [...document.querySelectorAll('#checkout-pay-button, button, input[type=submit]')];
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const hit = els.find(el => el.id === 'checkout-pay-button' && vis(el)) ||
              els.find(el => vis(el) && bad.test((el.innerText || el.value || '').replace(/\s+/g,' ')));
  return hit ? (hit.innerText || hit.value || '').replace(/\s+/g,' ').trim().slice(0, 60) : ''; }"""

# Shipping choices: radios inside something that talks about shipping/delivery, with a price or "Free".
SHIP_OPTIONS_JS = r"""() => {
  const out = [];
  document.querySelectorAll('input[type=radio]').forEach((r, i) => {
    let box = r.closest('label') || r.parentElement; let up = r;
    for (let k = 0; k < 6 && up; k++) { up = up.parentElement; if (up && /\$|free/i.test(up.innerText||'')) { box = box && /\$|free/i.test(box.innerText||'') ? box : up; break; } }
    const sect = r.closest('fieldset, section, [role=radiogroup], div[class*=shipping i], div[class*=delivery i]');
    const sectText = (sect && sect.innerText || '') + ' ' + (r.name || '');
    if (!/shipping|delivery|ship/i.test(sectText)) return;
    const text = (box && box.innerText || '').replace(/\s+/g,' ').trim();
    const m = text.match(/\$\s?([\d,]+\.\d\d)/); const free = /\bfree\b/i.test(text);
    if (!m && !free) return;
    r.setAttribute('data-nf-ship', String(i));
    out.push({i, text: text.slice(0, 80), cents: m ? Math.round(parseFloat(m[1].replace(/,/g,''))*100) : 0, checked: r.checked});
  });
  return out; }"""


def _cents(c) -> float:
    return round((c or 0) / 100, 2)


def _variant_from_url(product, url: str):
    vid = (parse_qs(urlsplit(url).query).get("variant") or [""])[0]
    if vid:
        for v in product.variants:
            if str(v.id) == vid and v.available:
                return v
    return None


def _make_order(product, variant):
    from everything_checkout.engine.models import Buyer, Order

    buyer = Buyer(**current_buyer())
    if variant is None and product.variants:
        avail = [v for v in product.variants if v.available]
        variant = avail[0] if avail else None
    options = dict(variant.options) if variant is not None and variant.options else {}
    return Order(product=product, variant=variant, quantity=1, buyer=buyer, options=options)


def _receipt(option: Option, prices, status: str, proof: dict) -> Receipt:
    return Receipt(
        option=option,
        total=_cents(getattr(prices, "total_cents", None)),
        shipping=_cents(getattr(prices, "shipping_cents", None)),
        tax=_cents(getattr(prices, "tax_cents", None)),
        status=status,
        proof=proof,
    )


async def _cheapest_shipping(staged, emit) -> bool:
    """Pick the cheapest shipping radio if it isn't chosen already. True when something changed."""
    page = staged.page
    try:
        opts = await page.evaluate(SHIP_OPTIONS_JS)
    except Exception:
        return False
    if len(opts) < 2:
        return False
    best = min(opts, key=lambda o: o["cents"])
    if best["checked"]:
        return False
    _assert_not_pay(best["text"])
    emit("log", msg=f"over budget: switching to the cheapest shipping ({best['text'][:50]})")
    with contextlib.suppress(Exception):
        await page.locator(f'[data-nf-ship="{best["i"]}"]').first.check(force=True, timeout=5000)
        await asyncio.sleep(1.0)
        return True
    return False


async def _checkout_async(option: Option, budget: Budget, emit, hold_s: float = 8.0) -> Receipt:
    from everything_checkout.config import Config
    from everything_checkout.engine.card import clear_card, type_card
    from everything_checkout.engine.runner import Engine
    from everything_checkout.payment.typed import TypedCardSource

    from nf.checkout_notte import NotteBrowser

    # A store that answers 429 still gets its own back-off (engine recipes). The engine's machine-wide "two stores
    # said 429 -> every Shopify store rests 30 min" rule protects the server that runs the live checkout API; on the
    # demo machine it would block every gift for half an hour, so Never Forget turns that one rule off (Tomer, 14:15 PT).
    from everything_checkout import politeness
    politeness.PLATFORM_REST_S = int(os.environ.get("NF_PLATFORM_REST_S", "0"))
    config = Config.from_env()
    config.ensure_dirs()
    browser = NotteBrowser()
    engine = Engine(config, browser=browser, legacy=False, store_gap_s=0.0)
    engine.no_store_spacing = True
    last_error = {"msg": ""}

    def forward(ev: dict) -> None:
        t = ev.get("type")
        if t == "stage" and ev.get("status") == "start":
            emit("step", name=f"checkout: {ev.get('name')}")
        elif t == "note":
            emit("log", msg=f"checkout: {ev.get('text')}")
        elif t == "prices":
            p = ev.get("prices") or {}
            emit("log", msg="checkout prices", prices=p)
        elif t == "error":
            last_error["msg"] = ev.get("message", "")
            emit("log", msg=f"checkout stopped: {last_error['msg']}")

    engine.emit = forward  # instance override: every engine event comes through here (never card data)

    proof: dict = {"store": option.store, "url": option.url, "budget": {"target": budget.target, "cap": budget.cap}}
    card_boxes = None
    prices = None
    try:
        # 1. product, no browser
        with _span("checkout.lookup", url=option.url) as sp:
            product = await engine.lookup(option.url, unlimited=True)
            _out(sp, {"name": product.name, "price": _cents(product.price_cents), "platform": product.platform})
        variant = _variant_from_url(product, option.url)
        order = _make_order(product, variant)
        emit("log", msg=f"checkout: {product.name} ${order.item_cents/100:.2f} on {product.platform}")
        cheaper_variants = sorted(
            (v for v in product.variants if v.available and v.price_cents < order.item_cents), key=lambda v: v.price_cents
        )
        if order.item_cents / 100 > budget.cap and not cheaper_variants:
            v = _check(order.item_cents / 100, budget, "checkout_item")
            proof.update(reason=v.reason, stage="item price")
            emit("guard", allowed=False, reason=v.reason, what="checkout_item")
            return _receipt(option, None, "skipped", proof)

        # 2. Notte browser + engine pre-stage (address filled, totals read, card boxes found, nothing typed)
        await browser.start()
        option.notte_session_id = browser.session_id
        with _span("notte.session", session_id=browser.session_id, purpose="checkout"):
            pass
        emit("browser", session_id=browser.session_id, viewer_url=browser.viewer_url, purpose="checkout")
        staged = await engine._prestage(order)
        if staged is None:
            proof.update(reason=last_error["msg"] or "the checkout couldn't be opened", stage="prestage")
            return _receipt(option, None, "skipped", proof)
        staged.handler.press_order = _refuse_press  # lock 1: the engine's one press is gone
        prices = await staged.handler.wait_prices(staged.page, cap_ms=6000) if not staged.prices.complete() else staged.prices

        # 3. budget rule on the checkout total; fix loop before any card
        tries = []
        while True:
            total = _cents(prices.total_cents)
            v = _check(total, budget, "checkout_total")
            emit("guard", allowed=v.allowed, reason=v.reason, what="checkout_total", total=total)
            tries.append({"variant": order.variant.title if order.variant else "", "total": total, "allowed": v.allowed})
            if v.allowed:
                break
            if await _cheapest_shipping(staged, emit):
                prices = await staged.handler.wait_prices(staged.page, cap_ms=8000)
                tries[-1]["fix"] = "cheapest shipping"
                if _cents(prices.total_cents) != total:
                    continue
            if cheaper_variants:
                nv = cheaper_variants.pop(0)
                emit("log", msg=f"over budget: trying a cheaper option ({nv.title}, ${nv.price_cents/100:.2f})")
                order = _make_order(product, nv)
                staged = await engine._prestage(order)
                if staged is None:
                    continue
                staged.handler.press_order = _refuse_press
                prices = staged.prices if staged.prices.complete() else await staged.handler.wait_prices(staged.page)
                continue
            proof.update(reason=v.reason, stage="dry-run total", tries=tries)
            return _receipt(option, prices, "held_over_budget", proof)
        proof["tries"] = tries

        # 4. test card into the boxes (one at a time, engine's own typing)
        page, handler = staged.page, staged.handler
        host = (urlsplit(order.product.url).hostname or "").lower()
        source = TypedCardSource(*current_card(), name=current_buyer()["name"])  # is_test_card() below refuses anything else
        if not source.is_test_card():
            raise PayRefused("card rejected")
        card = await source.get_card(order.item_cents, order.product.currency)
        with _span("checkout.fill_test_card", store=host) as sp:
            emit("step", name="checkout: entering card")
            card_boxes = staged.boxes = await handler.card_boxes(page, host)
            missed = await type_card(card_boxes, card, order.buyer.name)
            if missed:
                await clear_card(card_boxes)
                card_boxes = staged.boxes = await handler.card_boxes(page, host)
                missed = await type_card(card_boxes, card, order.buyer.name)
            if not missed and await handler.needs_dismiss(page):
                await clear_card(card_boxes)
                if await handler.before_card(page):
                    card_boxes = staged.boxes = await handler.card_boxes(page, host)
                    missed = await type_card(card_boxes, card, order.buyer.name)
            _out(sp, {"missed": list(missed or {})})
        card.wipe()
        with contextlib.suppress(Exception):
            await page.evaluate(PAGE_LOCK_JS, FORBIDDEN.pattern)  # lock 3: in-page click/submit blocker
        if missed:
            proof.update(reason="the card boxes didn't take the card: " + ", ".join(missed), stage="card")
            return _receipt(option, prices, "skipped", proof)

        # 5. read the total again with the card in; re-check the budget; find (never press) the Pay button
        prices = await handler.wait_prices(page, cap_ms=8000)
        total = _cents(prices.total_cents)
        v = _check(total, budget, "checkout_total_after_card")
        emit("guard", allowed=v.allowed, reason=v.reason, what="checkout_total_after_card", total=total)
        if not v.allowed:
            await clear_card(card_boxes)
            proof.update(reason=v.reason, stage="total after card")
            return _receipt(option, prices, "held_over_budget", proof)
        ready = await handler.pay_button_ready(page)
        pay_label = ""
        with contextlib.suppress(Exception):
            pay_label = await page.evaluate(PAY_LABEL_JS, FORBIDDEN.pattern)
        filled = {}
        for role, (_frame, box) in (card_boxes or {}).items():
            with contextlib.suppress(Exception):
                val = await box.input_value(timeout=2000)
                digits = re.sub(r"\D", "", val)
                filled[role] = ("****" + digits[-4:]) if role == "number" else ("filled" if val else "empty")
        shot = ""
        with contextlib.suppress(Exception):
            shots = _SETTINGS / "shots"
            shots.mkdir(parents=True, exist_ok=True)
            shot = str(shots / f"checkout-{int(time.time())}.png")
            await page.screenshot(path=shot, timeout=10000)
        proof.update(
            stage="card filled, stopped before Pay",
            checkout_url=page.url.split("?")[0],
            title=await page.title(),
            line_items=[x for x in (staged.line_items or []) if x not in JUNK_ITEMS],
            subtotal=_cents(prices.subtotal_cents),
            card_fields=filled,
            pay_button_seen=bool(ready),
            pay_button_label=pay_label,
            pay_pressed=False,
            variant=order.variant.title if order.variant else "",
            ship_to=(lambda b: f"{b['name']}, {b['line1']}, {b['city']} {b['state']} {b['zip']}")(current_buyer()),
            screenshot=shot,
            notte_session_id=browser.session_id,
            method=staged.tier,
        )
        emit("receipt", status="paid_test_mode", total=total, store=option.store, pay_button=pay_label)
        if hold_s:
            await asyncio.sleep(hold_s)  # the filled form stays on the live view for a moment
        return _receipt(option, prices, "paid_test_mode", proof)
    except PayRefused:
        raise
    except Exception as error:
        from everything_checkout.safety import scrub

        msg = scrub(f"{type(error).__name__}: {error}")[:300]
        emit("error", where="checkout", message=msg)
        proof.update(reason=msg, stage="error")
        return _receipt(option, prices, "skipped", proof)
    finally:
        if card_boxes:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(clear_card(card_boxes), 5)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(browser.close(), 30)
        emit("browser", session_id=browser.session_id, viewer_url=None, closed=True)


async def _quick_async(url: str) -> dict:
    """Read the product from the store with no browser (the engine's own lookup): catches dead sites, missing
    pages, stores that block automated checkouts, sold-out items. About 1-3 s."""
    from everything_checkout import politeness
    from everything_checkout.config import Config
    from everything_checkout.engine.runner import Engine
    politeness.PLATFORM_REST_S = int(os.environ.get("NF_PLATFORM_REST_S", "0"))
    config = Config.from_env()
    config.ensure_dirs()
    engine = Engine(config, browser=None, legacy=False, store_gap_s=0.0)
    engine.no_store_spacing = True
    engine.emit = lambda ev: None
    try:
        p = await engine.lookup(url, unlimited=True, browser=False, quiet=True)
    except Exception as e:
        return {"ok": False, "reason": str(e)[:160] or type(e).__name__}
    avail = [v for v in (p.variants or []) if v.available]
    if p.variants and not avail:
        return {"ok": False, "reason": "sold out"}
    cents = min((v.price_cents for v in avail), default=p.price_cents)
    return {"ok": bool(cents), "name": p.name, "price": (cents or 0) / 100, "image": getattr(p, "image", "") or "",
            "platform": p.platform, "reason": "" if cents else "no price"}


def quick_check(url: str) -> dict:
    """Sync wrapper of _quick_async (own event loop; safe from worker threads)."""
    try:
        return asyncio.run(_quick_async(url))
    except Exception as e:
        return {"ok": False, "reason": f"{type(e).__name__}: {str(e)[:120]}"}


async def _refuse_press(*_a, **_k):
    raise PayRefused("never press Pay: press_order is disabled in Never Forget")


def checkout(option: Option, budget: Budget, emit=None, hold_s: float = 8.0) -> Receipt:
    """Sync entry (runs its own event loop; from async code use `await checkout_async(...)`)."""
    if emit is None:
        from nf.events import emit as emit
    with _span("checkout", store=option.store, url=option.url, target=budget.target, cap=budget.cap) as sp:
        try:
            asyncio.get_running_loop()
            running = True
        except RuntimeError:
            running = False
        if running:  # called from inside a loop: run in a worker thread with its own loop
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(1) as ex:
                r = ex.submit(asyncio.run, _checkout_async(option, budget, emit, hold_s)).result()
        else:
            r = asyncio.run(_checkout_async(option, budget, emit, hold_s))
        _out(sp, {"status": r.status, "total": r.total, "shipping": r.shipping, "tax": r.tax,
                  "reason": r.proof.get("reason", "")})
        return r


async def checkout_async(option: Option, budget: Budget, emit=None, hold_s: float = 8.0) -> Receipt:
    if emit is None:
        from nf.events import emit as emit
    return await _checkout_async(option, budget, emit, hold_s)


def _main() -> None:
    import argparse
    import json
    from dataclasses import asdict

    ap = argparse.ArgumentParser(description="Never Forget checkout: dry run to a filled test card, never Pay")
    ap.add_argument("url")
    ap.add_argument("--budget", type=float, default=40.0)
    ap.add_argument("--cap", type=float, default=75.0)
    ap.add_argument("--hold", type=float, default=3.0, help="seconds the filled form stays on the live view")
    a = ap.parse_args()
    host = (urlsplit(a.url).hostname or "").removeprefix("www.")
    ev = Evidence(quote="(cli)", date="", sender="", kind="cli", msg_id=0, gift_angle="")
    opt = Option(title="", price=0.0, currency="USD", store=host, url=a.url, image="", evidence=ev)
    with contextlib.suppress(Exception):
        from nf import tracing

        tracing.init()
    r = checkout(opt, Budget(target=a.budget, cap=a.cap), hold_s=a.hold)
    print(json.dumps(asdict(r), indent=2, default=str))
    with contextlib.suppress(Exception):
        from nf import tracing

        tracing.flush()


if __name__ == "__main__":
    _main()
