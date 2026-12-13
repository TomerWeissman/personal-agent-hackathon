# Everything Checkout

Paste a product link, fill your details, press Pay: the store's own checkout is filled and paid as fast as
possible, with the card the buyer types in. Separate product: imports nothing from other products; the few
pieces forked from the old engine name their source in their docstrings.

## Run it (VPS)

```bash
products/everything_checkout/bin/run.sh            # page on http://127.0.0.1:8890 (nice -n 15)
ssh -L 8890:127.0.0.1:8890 <vps>                   # from the laptop, then open http://localhost:8890
```

Settings (environment only): `EC_PORT` (8890 via run.sh), `EC_DATA_DIR` (run.sh: `~/ec/data`; recipes and
the browser profile with its HTTP cache), `EC_HEADLESS` (1), `EC_ALLOW_REAL` (0: Dry run cannot be turned off).
`PLAYWRIGHT_BROWSERS_PATH` defaults to `~/ec/pw-browsers` in run.sh.

## What the page does

1. Paste a link: the item price shows at once (store API, no browser).
2. With options, email and address complete, about 1 s after typing stops, the engine pre-stages in the
   background: cart link with prefill, checkout open, stop at payment, card fields found but never typed.
   "Getting shipping and tax..." then item, shipping, tax, total. Any change rebuilds; leaving drops it.
3. Button: "Pay $item + shipping and tax" before the full price, "Pay $total" after.
4. Pay: the card is typed, the total is read again and must equal what was shown (else "Total is $X. Pay?"),
   then Place order is pressed exactly once. Pressed before the full price: pays only if total <= item +
   max($5, 10%); hard cap $250. In Dry run (on by default) it stops right before Place order.
5. Per-stage timings show under the button.

## Dry run (milestone 1)

```bash
bin/run.sh &                                       # then:
~/ec/venv/bin/python bin/dry_run.py http://127.0.0.1:8890 https://store.nonesuch.com/products/paper-sky-cd-mp3-bundle
```

A dry run takes only a processor test card (4242...); any other number is refused before a browser opens.

## Public site (everything.dativon.com)

```bash
products/everything_checkout/bin/run_landing.sh    # 127.0.0.1:8900, data in ~/ec/landing-data
```

The landing page, the agent demo (/demo-chat), the checkout link page (/checkout) and the in-chat MCP widget,
all served by widget/app.py. The old local quote demo (demo/ app, bin/run_demo.sh, bin/demo_check.py) was
removed on 2026-12-13; its shared pieces (SSRF guard, guard proxy, rate windows, waitlist store) live in
everything_checkout/guard/.

## Widget (local build, PRD in docs/PRD-widget.md, awaiting Tomer's approval)

```bash
products/everything_checkout/bin/run_widget.sh     # widget 127.0.0.1:8893 + demo host site 127.0.0.1:8894
# open http://127.0.0.1:8894/?product=<shopify product url>   (from a laptop: ssh -L 8894:... -L 8893:...)
~/ec/venv/bin/python products/everything_checkout/bin/widget_dry_run.py http://127.0.0.1:8893 <product url>
```

A host embeds `<script src=".../widget.js" data-host-key="hk_...">` plus `<div data-everything-checkout
data-product-url="...">`, or calls `EverythingCheckout.mount / buyLink / on`. The widget page (`/w`) loads only
inside an iframe on an origin the host key allows (Sec-Fetch-Dest, Referer, frame-ancestors); chats use signed
`/buy` links. The card is typed only into the card box iframe and goes straight to the vault for a single-use
token (local mock vault, test cards only); the engine detokenizes only while typing. Hosts get events only
(price, full_price, stage, ready_to_pay, outcome, error), filtered field by field in `widget/events.py`.
Pay is enabled only after the full price and a consent line naming the store. Dry runs only by construction.
Host keys live in `~/ec/widget-data/hosts.json` (`hk_demo_local` is seeded for ports 8894). Fraud and
politeness limits: `widget/fraud.py`.

## Layout

- `engine/`: runner (lookup, pre-stage, pay, cancel, status events), warm browser, one-pass fill, card typing,
  timings. No UI.
- `payment/`: the payment slot. `Card` (bytearrays, wiped), typed and test sources. Later: hosted iframe +
  vault, Link.
- `stores/`: no-browser lookup, platform handlers (Shopify Tier 1 now).
- `demo/`: the public demo (guard proxy, netguard, limits, quotes, early access, page).
- `widget/`: the embeddable widget (host keys, fraud limits, events filter, widget page, card box, widget.js).
- `web/`: FastAPI app and `static/checkout.js`, the `<everything-checkout>` web component.
- `recipes/`: per-store facts (tier, lookup route, back-off). Never buyer or card data.

## Tests

```bash
cd products/everything_checkout && nice -n 15 ~/ec/venv/bin/pytest -n 2 tests && ~/ec/venv/bin/ruff check .
```
