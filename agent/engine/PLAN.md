# Everything Checkout: plan

## Goal

A checkout that buys any product from any online store as fast as possible, paying with card details the
buyer types in. End goal: any app, store or chat embeds it as a widget.

## Milestones

1. Shopify on store.nonesuch.com (paper-sky-cd-mp3-bundle): page works end to end in dry run, two runs 2+
   minutes apart, card-leak grep, timings in STATUS.md.
2. Timing survey of about 15 stores (docs/store-timings.md).
3. WooCommerce Tier 1. 4. Tier 2 for the platforms the survey shows matter. 5. Recipe cache. 6. Port Web Bot Auth.

## Speed tiers

Pick the fastest per store; fall through to a slower tier only BEFORE payment (StopBeforePayment).

- Tier 0, no browser: WooCommerce Store API checkout with the store's own payment flow, only when exactly like
  the store's front end. Many stores 403 scripts, so optional. Needs legal review before production.
- Tier 1, browser for payment only.
  - Shopify (built): cart permalink `/cart/<variant>:<qty>?checkout[email]=...&checkout[shipping_address][...]`
    lands on the one-page checkout with contact and address in and shipping and tax computed. Fill only what
    the prefill missed, in one pass. Card fields are one iframe per field on checkout.pci.shopifyinc.com, typed
    one after another (focus is page-wide, so concurrent typing sends keys to the wrong frame). Read the total once the store's recalculation settles, press `#checkout-pay-button` once.
  - WooCommerce (next): Store API cart from inside the page (same cookies), then `/checkout/` prefilled.
- Tier 2, any other store: one page per step, all fields in one page.evaluate, condition waits only, recipe cache.
- Everywhere: warm Chromium, persistent HTTP cache per store origin with no cookie or storage reuse between
  purchases, images/fonts/media/analytics blocked through CDP Fetch (never the checkout's own scripts or any
  payment, captcha or bot-check host), recipe per store domain, no LLM in the hot path, per-stage timings.

## Engine API (internal, no UI)

`lookup(url)`, `request_prestage(order)` (debounced, per-store gap and 403/429 back-off), `pay(order, source,
dry_run, shown_total, confirmed_total)` and `cancel()`, plus a stream of status events (stages with ms,
prices, ready, outcome). The page is one client of it; a widget, an API or a chat bot would be others.

## End goal: embeddable widget

- Engine: what exists now, behind a small API. Later served per tenant; the warm browser pool sits behind it.
- Payment slot: the card is captured only by our component. Next, a hosted iframe on our own origin backed by a
  vault (Basis Theory or similar) so neither the host page nor our engine process sees raw digits until the
  moment of typing; a tokenized source such as Link plugs in through the same `get_card(amount, currency)` call.
- Web: `<everything-checkout>` is already a self-contained web component (shadow DOM, no libraries, talks only
  to the API, store data set as text). Embedding means serving checkout.js from our origin with a per-host
  token in place of the local CSRF token.

## What we learned from the old engine

Read-only, branch release/dec10-speed (products/agent_card/checkout_worker, products/checkout_api,
products/agent_card/prototype), plus live probes on the Mac (2026-12-10) and the VPS (2026-12-11).

Speed
- Old engine median 47 s. Tomer's real order took 113 s because no held session was free ("at capacity"), so
  the card call walked the store again. Here the pre-staged page is the session; Pay never re-walks.
- Batch filling (one evaluate, one settle, one read-back, retype only losers) was the old speed fix.
- Block via CDP Fetch, not page.route (which turns the HTTP cache off). Never block payment, captcha or bot-check
  hosts. Settle on DOM or value conditions, not networkidle.

Per platform
- Shopify: the permalink must use the product's own variant, never another. Landing on the home page means the
  store won't sell that variant that way; selling-plan items can't use it; some checkouts bounce to the cart.
  The old engine typed the phone twice (Shopify redraws a value set at once): read a box back only after a
  ~250 ms settle, type keys only into an empty box. "Save my information for a faster checkout" can create a
  Shop account on pay: untick its own checkbox, else stop before the press. Shop Pay consent: "Not now" only
  when it is a type=button next to the opt-in words.
- WooCommerce: classic `form.checkout`, `#place_order`, `#terms`; checkout path varies (/check-out/,
  /checkout-2/); PayPal can be the default method (switch to card); WooPayments is a late Stripe Payment
  Element with invisible hCaptcha, so Tier 0 can't match the front end there. Woo greys out (.blockUI) while
  it recomputes totals. Store API cart from inside the page with the nonce header; `?rest_route=` fallback.
  Stripe Link: dismiss its code box with its own controls only, untick its save box.
- Many Woo hosts 403 every non-browser client (mamaslearningcorner.com): look up in the browser there.

Fields
- Autocomplete first, then name/id/placeholder/label words; selectWoo hidden selects count as shown; country,
  state, city and ZIP overwrite geo presets; footer/newsletter forms never filled; the company box is never the
  street; card, coupon and password boxes never touched by the address filler.

Card frames
- A card goes only into frames on the store's own site or a known processor (prototype card_frames rule).
- Shopify: iframe per field (number, expiry "MM / YY", verification_value, name); each frame holds all inputs
  but shows only its own.

Confirmation and failure
- Success: thank-you URL (/thank-you, /thank_you, /orders/) or the page's words ("Thank you", "Order
  confirmed"), with the order number when shown. Anything else after the press is "unclear", never retried.
- Failure mix in the old store checks: navigation 15, form filling 13, options 5, unsupported flow 4, consents
  3, payment-method choice 2, false walls 2, outcome reading 1, plus 16 store walls (CAPTCHA, Cloudflare).
- Stuck reasons worth reporting plainly: a seller's own required question (only the buyer can answer), an
  invisible reCAPTCHA v3 turning the browser away, a payment option that redirects to an external page.

Politeness and blocks
- Shopify /products/<handle>.js and .json can 429 under load; /products.json?limit=N was reliable. Keep the
  route that worked in the recipe. Back off on 403/429.
- The VPS is a datacenter IP: expect more bot walls. Web Bot Auth signing (checkout_worker web_bot_auth.py)
  is the known mitigation; port it in milestone 6.

## Method ladder (Tomer, 2026-12-11 02:23Z)

Per store the engine tries, in order: (a) the Tier 1 fast path (Shopify permalink prefill; Woo in-page,
next), (b) the fast generic walk (stores/generic.py, Builder B), (c) the old engine's own walk, forked into
legacy/ and driven over CDP on our same warm browser (engine/legacy_walk.py). Handover happens only during
pre-stage, before any card is typed, with the reason noted on the page and in the log; a 403/429 stops the
ladder. The store's recipe records the method that worked (and its time) and the next purchase starts
there. Each handover is counted per store and across stores (`recipes/_all_stores.json`, `fallbacks`): the
most counted cases are ported into the fast path first. Card boxes, typing, totals, the price rule, the cap,
the dry-run stop and the single press are always our runner's, whatever rung reached the pay step.
`EC_FORCE_STUCK=shopify,generic` forces rungs to give up, for testing the handover only.

## Old engine handling: ported / not yet

Every piece of handling in the old engine (release/dec10-speed: checkout_worker, prototype agent_pay,
checkout_api), all platforms. Port, don't reinvent: each port names its source file. Status as of 2026-12-11.
[x] in the fast path; [~] handled today through the fallback rung (legacy/, the old code itself); [ ] not yet.

In the fast path
- [x] Shopify cart permalink with prefill, own variant only (navigator `_shopify_cart`, `asked_variant`)
- [x] One-pass field naming and fill, read-back, retype losers; sign-up boxes unticked (forms.py)
- [x] Typing that sticks: settle before read-back, key-by-key only into an empty box (box_typing.py)
- [x] Which frames may hold a card (prototype card_frames.py)
- [x] Card box selectors (prototype browser.py); on the fallback rung also the old finder itself
      (`find_card_box`: labels, words beside boxes, month/year dropdowns, gift cards ruled out)
- [x] Shop account opt-in: untick its box in every frame, safe "Not now" before the card only, stop if it stays
      on (shop_optin.py)
- [x] Payment-method choice: card method when PayPal or another is default (payment_choice.py)
- [x] Stripe's folded Card row; Stripe Link save box untick (payment_choice.py, stripe_link.py), helpers
      in engine/payment_choice.py, used by the fallback rung and next by Woo
- [x] Blocking images/fonts/media/trackers via CDP Fetch, never payment/captcha hosts (fast_walk.py)
- [x] Chromium flags, no form memory (browser_launch.py, prototype chromium.py)
- [x] Scrubbing card-shaped digits from logs and messages (scrub.py)
- [x] Price rule and hard cap (policy.py, adapted to the approved page design)
- [x] Order taken words and number, Shopify thank-you URL (prototype browser.py ORDER_TAKEN, navigator)
- [x] Per-store recipe with lookup route, method that worked and 403/429 back-off (playbooks, polite.py)
- [x] Warm browser instead of a cold start per job (warm_pool.py, one warm context here)
- [x] Totals from page text on any page: labelled total, breakdown (prototype totals.py, used as is)
- [x] Shopify dead ends end the purchase with the store's words and stop the ladder (CannotBuy): no shipping
      to the buyer's country (navigator NO_SHIPPING), not in USD (navigator `_refuse_shopify_currency`,
      SHOPIFY_NOT_USD), cart link to the home page (SHOPIFY_CART_HOME), the store's checkout error
      (STORE_ERROR), bot walls and queues, which also back the store off (walls.py WALL_TEXT, WALL_TITLE)
- [x] Shopify checkout reopened in English (navigator `_shopify_checkout_in_english`)
- [x] Shopify three-page checkouts: Continue to shipping / payment, never the order button (navigator
      CONTINUE, `_next_control`)
- [x] Shopify "go back to the cart" detected at once and handed to the old walk, which handles it
      (navigator CART_DETAILS_FIRST, `_back_to_the_cart_if_asked`)
- [x] Security-code boxes by id or label (Authorize.Net CIM; old browser.py LABELS)
- [x] WooCommerce Tier 1 (stores/woocommerce.py): Store API cart and full price from inside the page with the
      nonce, the API used for the cart and prices only, never an order (polite.py `woo_cart`,
      `store_api_root`, `cart_holds`, `address`); the store's own checkout for the card and the press; guest
      gate and checkout path via the cart's button (playbooks/woocommerce.md); card method over PayPal,
      Stripe's Card row, Link save box (payment_choice.py, stripe_link.py); terms box (forms.py); busy layer
      (forms.py BUSY_JS); PayPal-only checkouts end plainly (navigator PAYPAL_ONLY); walls on its pages
      (walls.py); order-received outcome
- [x] Squarespace rung (stores/squarespace.py): the item's own div add button, the cart's Checkout drawn after
      load, steps moved on by navigator CONTINUE words with step_choices.py CHOICE_JS (cheapest rate), the pay
      step's exact shape (navigator SQUARESPACE_PAY_STEP_JS, `_squarespace_buttons`, `tick_same_as_shipping`,
      `_continue_at_the_bottom`); live round 2 pending
- [x] Magento rung (stores/magento.py): full price from the guest-cart REST API (cart and prices only, never an
      order), the order through the store's pages by the old walk; no live Magento store tested yet
- [x] Shopify lookup is one request; browser lookup (navigator SHOPIFY_PRODUCT_JS) when the catalog lacks the
      item or after a 429/403 back-off; machine-wide politeness budget (politeness.py)
- [x] Walls shared by every fast path (stores/base.py check_walls, from walls.py); the old walk's Wall
      exceptions end the ladder as dead ends or blocks, never another method

Through the fallback rung today, to port into the fast path by fallback count
- [~] Currency on non-Shopify pages (navigator `not_in_usd`)
- [~] Back to the cart for delivery details: the walk itself (navigator `_back_to_the_cart_if_asked`)
- [~] Shopify subscription-only items (navigator SHOPIFY_SUBSCRIPTION_ONLY; the cart link adds nothing and
      the old walk says why)
- [~] Product option selection on the page when the permalink can't be used (navigator, `woo_choice`)
- [~] Multi-step checkouts: walk to the pay step, Continue buttons, pressed-in-place, cart link (navigator
      `_walk_to_pay_step`, `_next_control`, `_go_to_cart`, `_pay_step`); generic.py ports the control words
- [~] Consent and terms checkboxes, required radio choices on a step (step_choices.py, forms.py terms);
      fast path: generic.py has CHOICE_JS, HEARD_OF_US_JS, TICK_TERMS_JS, UNTICK_JS (Builder B)
- [~] Billing same as shipping (navigator `tick_same_as_shipping`)
- [~] Gift fields and seller's own required questions: stop and say so (seller_answers.py, stuck_reasons.py)
- [~] Phone box quirks: dial-code picker, US-only masks, value redrawn (phone_box.py)
- [~] Stripe Link code box: dismiss with its own controls only (stripe_link.py `keep_link_away`)
- [~] Address check modals (AvaTax "Verify your address") (address_check.py)
- [~] Walls beyond Shopify: CAPTCHA elements, account required, false-wall detection (walls.py);
      fast path: generic.py has WALL_STATUSES, WALL_TEXT/WALL_TITLE short-page rule, LOGIN_ONLY_JS (no CAPTCHA check yet)
- [~] Popups and lead forms: close safely (navigator `_clear_popups`, `_close_lead_form`); fast path:
      generic.py closes CLOSE_POPUP / FEWEST_COOKIES controls only inside a dialog or fixed layer
- [~] Departures: who sent the browser off the store (departures.py, navigator `_stay_on_the_store`)
- [~] Why nothing can be added: sold out, pre-order, auction, recurring price, pickup only (navigator
      `why_nothing_to_add`, preorder.py, `_pickup_only`)
- [~] Wix pages (navigator `_wix_page`, `_pressed_too_early`, /cart-page, WIX_BOOKING; Builder B, stores/wix.py),
      hosted Stripe checkouts in USD (navigator)
- [~] robots.txt per ADR-0015/0020 (robots.py; the fallback runs without a RobotsGuard, as ADR-0020 allows)

Not yet
- [ ] Outcome reading beyond Shopify: store's own markers (prototype store_pages.py)
- [ ] Buyer time zone for the browser from the billing state (timezones.py)
- [ ] Email plus-alias so Link doesn't recognise the buyer (email_alias.py)
- [ ] Web Bot Auth request signing (web_bot_auth.py, request_signer.py; milestone 6)
- [ ] Frozen tab cut and tab guard (prototype tab_cut.py, tab_guard.py)
- [ ] Stage clock split into page loads, waits and the rest (stage_clock.py)
- [ ] CAPTCHA assist by the buyer (captcha_assist.py; product decision needed)

Not carried over on purpose (belongs to the old relay/agent product, not this one): relay jobs, approval by
phone, sealed card typer process, web push, MCP server, live traces to R2, feature flags, practice store.
