# Everything Checkout: handoff (2026-12-11, VPS, milestone 1 done)

Branch `feat/everything-checkout` in ~/ec/repo. Nothing imports from other products; forked pieces name their
source in the docstring. See README.md (how to run) and PLAN.md (tiers, widget end goal, old-engine lessons,
and the "Old engine handling: ported / not yet" checklist).

## Done

- Engine (`engine/runner.py`): `lookup` (no browser, cached 10 min, 403/429 back-off in the recipe),
  `request_prestage` (debounced, one store visit per 10 s at most, stops at payment, finds the card boxes but
  never types), `pay` (find boxes again, type, re-read total, price rule, Shop opt-in check, Place order button
  check, press once and never retried; dry run stops right before the press), `cancel`, status events with
  per-stage timings, and the link-to-full-price and link-to-card-ready times.
- Payment slot: dry runs accept only processor test cards; real orders need EC_ALLOW_REAL=1 (off).
- Price rule: shown total must match exactly, else ask; a "yes" is only good for that exact total; cap $250.
- Web (`web/app.py`, `web/static/checkout.js`): 127.0.0.1 only, local Host required on every request, CSRF
  header plus local Origin on every POST, card parsed by hand and wiped, scrubbed errors, one purchase at a
  time (409). The page is a `<everything-checkout>` web component (shadow DOM, no libraries), with Tomer's
  headline ("Let your customers buy anything, directly on your site.").
- `bin/run.sh` (port 8890, nice 15), `bin/dry_run.py` (drives the page's own endpoints with the test card).
- Tests: 37 unit (price rule, scrub incl. exception text and log filter, Card wipe/repr, test-card check,
  Shopify summary and prefill URL, Shopify/Woo/JSON-LD lookups, host/Origin/CSRF, card never echoed, engine
  refusals) plus 1 slow browser test (card typing into three iframes).

## Milestone 1 result (store.nonesuch.com, paper-sky-cd-mp3-bundle, $13 CD)

| Run (UTC) | Lookup | Link to full price | Link to card fields ready | Pay: find boxes / type card / re-read total | Total at stop |
|---|---|---|---|---|---|
| 01:00:13 | 0.18 s | 10.3 s (cold browser 1.3 s) | 12.7 s | 0.71 / 0.91 / 0.33 s (Pay to stop 3.0 s) | $23.15 |
| 01:02:48 | cached | 6.1 s (warm browser) | 8.6 s | 0.44 / 0.85 / 0.32 s (Pay to stop 2.7 s) | $23.15 |

Both `dry_run_ok`, nothing pressed. $13.00 + $7.99 shipping + $2.16 tax. Link-to-price times include the
engine's 0.3 s debounce and the store-visit spacing; the page itself adds a 1 s typing debounce.

## Fixed on the way (each cost one store visit, all 2+ minutes apart; 7 checkout visits in total)

1. Card frames typed concurrently: keyboard focus is page-wide, so keys landed in the wrong frame. Now one box
   at a time (regression test with three iframes).
2. Read-back before Shopify redrew the box: 250 ms settle (box_typing.py).
3. Shop's "Remember me / Save my information ... By paying, you agree to create a Shop account / Not now":
   no checkbox, only a Not now button, in the main frame. Ported shop_optin.py (every frame, safe Not now
   before the card only). If it shows after typing, the boxes are emptied, Not now pressed, card typed again.
   In the two clean runs it was dismissed during pre-stage.

## Leak grep (after the runs)

Test number (plain, spaced, dashed; plus UTF-16 in the profile) in ~/ec/data (server log, dry run outputs,
recipes, Chromium profile and cache), ~/ec outside venv, scratch/tmp: none. In products/everything_checkout:
none in the tree now (earlier commits on this branch hold it only in tests and in one refusal message).
Other products and ~/ec/CLAUDE.md hold it in their own tests and docs.

## Public demo (2026-12-11, ready to deploy, not deployed; REMOVED 2026-12-13)

Removed on Tomer's cleanup list (2026-12-13); its live pieces moved to everything_checkout/guard/. Was: the
`demo/` package plus `bin/run_demo.sh` (127.0.0.1:8892, ~/ec/demo-data) and `bin/demo_check.py`. See
README "Public demo". End-to-end check through the guard proxy, brooklinen.com classic-core-sheet-set (one
visit): item price 0.21 s, full price 7.0 s server side (8.2 s client, cold browser 0.8 s excluded): $159.00
+ free shipping + $16.31 tax = $175.31. allbirds.com was tried once first: its product URL now redirects to a
collection, so no price (the guard and proxy path worked). Tests: 55 more (SSRF incl. DNS to private
addresses and redirects, proxy refusals, rate limits, CSRF/Origin/Host, early-access storage, no pay path),
plus a slow browser test that Chromium behind the proxy can't reach loopback (verified it does reach it
without the proxy).

Known limits: one checkout at a time globally (cookies are cleared per quote in one warm context); a burst of
visitors queues (8 max, 45 s). Visitor IP comes from CF-Connecting-IP, which only cloudflared should set
(the app only listens on 127.0.0.1). Shopify only; other platforms show "coming soon" after the item price.

## Widget (2026-12-11, local build, PRD awaiting Tomer)

docs/PRD-widget.md (T3, reviewed by prd-reviewer, findings folded in). Built: `payment/vault.py` (vault
interface, MockVault, VaultCardSource), `widget/` (hostkeys with signed buy links and kill switches, fraud and
pre-stage limits, host event whitelist, app on 8893, demo host on 8894, widget.js, widget page, card box),
`bin/run_widget.sh`, `bin/widget_dry_run.py`. The local page component got a widget mode (card box instead of
card fields, token-only Pay, consent line, Pay only after full price). The engine got an optional lookup
client factory so widget lookups go through the guard proxy. Tests: 24 unit tests for the widget; a slow
browser test of the embed path (tests/test_widget_browser.py) written but not yet run (browsers paused while
Tomer made his real purchase); live dry run on one new Shopify store pending the same go.
Known gaps vs PRD: Turnstile after a tripped limit, alerts (R12), capacity
beyond one purchase at a time, fraud counters in memory only.

## Method ladder and the old engine as fallback (2026-12-11, Tomer 02:23Z)

- `legacy/`: 30 files forked from release/dec10-speed (checkout_worker walk and agent_pay helpers), imports
  rewritten, code unchanged, each naming its source; learning (LLM), captcha assist, survey, worker config
  and policy, relay, typer and traces left out. Excluded from ruff so it stays diffable.
- `engine/legacy_walk.py`: the old walk (`navigator.reach_pay_step`) runs on our same warm Chromium through a
  loopback CDP port, in a worker thread (it is sync Playwright), on a page we opened. On its pay step our
  runner takes over; when our card finder misses, the old `find_card_box` marks the boxes (never sees a card).
  Totals read with the old pure-text `totals.py`; a total is final only once shipping has a value.
- `engine/runner.py`: ladder fast path -> generic (Builder B, plugged in) -> legacy; handover only in
  pre-stage, reason noted and logged, 403/429 stops; recipe keeps `method`, `method_ms`, `fallbacks`,
  `last_failure`; `_all_stores.json` sums the cases. `EC_FORCE_STUCK=shopify,generic` for tests.
- Typing learned separate month/year boxes (dropdowns included).
- Live (page on 127.0.0.1:8895, data ~/ec/ladder-data, one visit each):
  - darla.com (Shopify), shopify and generic forced stuck: the old walk reached the pay step in 34 s, our
    runner typed the test card (1.3 s), re-checked $1.20, stopped before Place order: dry_run_ok.
  - eephusleague.com (Woo, 2 visits) and mistymountainsoap.com (Woo): natural handover, generic stuck at
    "checkout step 1: no way on to the payment step", the old walk reached the pay step with the full price
    ($38.00 incl. $8 shipping; $15.90), then no card box found. On mistymountainsoap the boxes are in the
    page (Authorize.Net CIM, autocomplete cc-number) and our finder finds that markup offline, so the live
    miss needs the new diagnostics (next visit).
- Tests: unit ladder tests (handover, recipe start, counts, 403/429 stop, forced stuck, last-rung failure,
  shipping-final rule) and 2 slow local-shop tests (forced handover; natural fallback to the old card finder
  with label-only boxes and month/year dropdowns), both ending dry_run_ok with no order sent.

## Shopify ports and WooCommerce Tier 1 (2026-12-11, 03:35 to 03:55 UTC)

- Shopify fast path, ported from legacy/navigator.py and walls.py: no shipping to the buyer's country
  (hanjigifts.com: "This store doesn't ship to the United States"), not in USD, cart link to the home page,
  the store's own checkout error, walls and queues, checkout reopened in English, three-page checkouts'
  Continue buttons, "go back to the cart" handed to the old walk at once. Dead ends raise CannotBuy, which
  stops the ladder (no other method gets past them).
- WooCommerce Tier 1 (stores/woocommerce.py), Store API for the cart and prices only, the store's own
  checkout page for the card and the single press. Live dry runs, one visit each:
  - offermanwoodshop.com (Stripe Payment Element): full price 6.0 s (API, before /checkout/), card ready
    10.0 s, card typed 1.3 s, dry_run_ok $16.70.
  - mistymountainsoap.com (Authorize.Net CIM): full price 3.9 s, card ready 7.6 s, dry_run_ok $15.90 (the
    generic walk took 11.8 s, the old walk 54 s).
  - firebrand.marketing: full price 4.8 s, card ready 12.7 s, dry_run_ok $3.00.
  - greenmountaingrills.com: API full price $17.14 in 14.7 s, then a CAPTCHA before the card step (found by
    the old walk): a wall, which now stops the ladder at the first rung that sees it. Don't revisit.
  - eephusleague.com: PayPal-only checkout (no card option): now a plain dead end at the Woo rung. Its
    whole-dollar Store API prices (currency_minor_unit 0) are read right now.
  - economycandy.com: the in-page Store API call failed (fixed: calls go to the page's own origin after a
    redirect); its checkout needs an account sign-in: a dead end.
- Lookup: a /products/ link on a Woo store (greenmountaingrills) is looked up through its Store API.
- Card-leak grep: only vendor scripts in the browser's code cache hold the test number (Stripe's own test-card
  table, Squarespace's placeholder text, timezone digits); logs, data files and the product tree are clean.

## Shopify gate-2 fixes and platform rungs (2026-12-11, 03:57 to 04:45 UTC)

- Shopify (d9d6789, 6ba4505): a total is final only after the checkout's own recalculation calls (GraphQL /
  Proposal) have been quiet 1.5 s; a checkout opened in another currency gets the old engine's order (product
  page, Shopify.currency.active, then the cart link again); no product data without a browser on a /products/
  link: read in the warm browser (<handle>.js from inside the page, else ShopifyAnalytics.meta); "Subtotal ·
  1 item" read. puravidabracelets.com confirmed: $12.99 with tax shown before Pay, same at Pay, dry_run_ok.
  lindsayletters.com and cca-bookstore.com answered 429 to /products.json at the lookup (04:41, 04:43): the
  engine stopped and backed off; not confirmed, not revisited tonight.
- Squarespace rung (stores/squarespace.py, from navigator.py's Squarespace pay-step handling): passes the
  local test; live it adds to cart in under 1 s where the generic walk can't, but on elementarycoffee.co the
  cart's Checkout appeared only after load (fixed) and on relicblade.com its checkout steps didn't reach the
  payment step in 56 s, so the old walk finished both (dry_run_ok $16.65; relicblade "asked" because the driver
  pressed Pay before the 80 s walk showed a price). Paused (priority change).
- Magento rung (stores/magento.py): full price from the guest-cart REST API (cart and prices only, never an
  order), the order through the store's pages via the old walk. Unit-tested; no live Magento store yet.
- Wix: handed to Builder B (stores/wix.py). Old-engine Wix specifics to carry: wait for its scripts before
  Add to Cart, one more press only if no cart request went out, cart at /cart-page, option errors in its own
  markup, Bookings pages are not items (navigator.py).

## Politeness budget and lookup rules (2026-12-11 04:47 UTC; for Builder B's gate tools too)

This IP also serves the live Checkout API, and 4 Shopify stores answered 429 tonight. The engine now:
- looks a Shopify item up with ONE request (/products.json); a catalog without the item, or a Shopify page
  without variant ids, is read in the warm browser (its <handle>.js from inside the page);
- records lookup_method "browser" in a store's recipe after a 429/403 at lookup; after the back-off, that
  store's lookups go browser-first. A 429 still stops and backs off; methods never switch inside it;
- keeps a machine-wide budget in `everything_checkout/politeness.py` (`VisitBudget`), shared by every process
  through a locked file (EC_POLITENESS_FILE, default ~/ec/politeness/visits.json):
  `lookup_allowed(domain)`, `record_lookup(domain)`, `await pace_new_store(domain)`, `record_visit(domain)`.
  One lookup request per store per 10 min outside the cache; with EC_VISIT_PACING=1, one new store per 30 s
  machine-wide. Test drivers and the gate should set EC_VISIT_PACING=1 (the engine then paces its lookups)
  or call VisitBudget directly before any request of their own (e.g. the old-engine side of the gate).

## Squarespace round 2 (2026-12-11, 04:48 to 05:27 UTC)

- The Squarespace rung now gets through add to cart (about 1 s, where the generic walk finds no button), the
  cart's Checkout and the first two checkout steps (steps moved on by navigator CONTINUE words, step choices
  from step_choices.py CHOICE_JS). Step 3 still holds on both live stores, so the old walk finishes them:
  - elementarycoffee.co: step 3 is a delivery choice drawn as buttons ("North St. Shop Location / Pickup info"),
    no Continue shown; the old walk chose shipping: dry_run_ok $16.65.
  - relicblade.com: step 3 says "Enter the required information" with no empty required box and the rate
    chosen; the old walk reached the pay step; "asked" only because the driver's wait ran out (now 5 min).
  - A held step now names its error texts, empty required boxes and unchosen controls, for the next
    read-only look. Both stores have had several visits tonight: leave them until tomorrow.
- Magento: no small live Magento store found tonight (a web search found none; frontiercoop.com now uses
  /products/ links). The rung is unit-tested only.

## Shopify settle and Squarespace step 3, offline first (2026-12-11, 05:05 to 05:32 UTC)

- Shopify settle is event-driven (2a4ae17): with the checkout's last recalculation answer in, a summary showing
  its tax (or "Including $X in taxes") is final at once; only a summary with no tax information waits 1.0 s.
  Two fresh stores, pacing on, dry_run_ok: pineberrypaper.com pre-stage to full price 6.1 s (link 9.0 s),
  $11.54 incl. $1.07 tax; creativien.com 5.7 s ($15.00, no tax line: the 1.0 s window), its link time 22.9 s is
  mostly the machine-wide 30 s pacing between new stores.
- Squarespace step 3: physical goods keep the shipping address in Stripe's Address Element frame (old playbook
  squarespace.md, forms.py #156). Ported: those frames get the address only, never an email or a card frame.
  Tested offline; relicblade and elementarycoffee are not revisited tonight, so this is unconfirmed live.
  elementarycoffee's "North St. Shop Location / Pickup info" button is the pickup alternative: never pressed.

## Web Bot Auth, milestone 6 (2026-12-11, 05:40 to 06:05 UTC; NOT committed yet, see below)

- engine/web_bot_auth.py forks the old engine's checkout_worker/web_bot_auth.py (RFC 9421 signer in the wire
  format verifiers check: Signature-Agent as a quoted string, ("@authority" "signature-agent"), created, a 60 s
  expiry, keyid = JWK thumbprint, alg, nonce, tag="web-bot-auth"; the directory signature; 0600 Ed25519 key
  files) and request_signer.py's policy (sign a tab's own site; never a payment provider's host, never another
  third party; three headers plus "EverythingCheckout/1.0 (+<agent>/bot)" on the User-Agent; bodies never read).
- Wiring: the warm browser signs through its existing DevTools Fetch handler (fails open); the no-browser
  lookups through an httpx request hook. OFF by default: on only with EC_WEB_BOT_AUTH_KEY_FILE (our own 0600
  key under ~/ec; anything under a checkout-api folder is refused) and EC_WEB_BOT_AUTH_AGENT (the https origin
  that will serve our key directory at /.well-known/http-message-signatures-directory). Nothing is registered
  or published; the live Checkout API's key and config are never read.
- Tests: throwaway keys generated in the tests (signature verifies with the public key, exact header format,
  directory signature, policy, key-file rules, env rules, lookup hook never signs a payment host, no buyer
  data in the headers) and a browser test (own site signed, another site untouched). 211 tests pass with slow.
- Needs Tomer: our own key (made with make_key_file under ~/ec, mode 600), where its public directory is
  hosted (e.g. https://everything.dativon.com/.well-known/http-message-signatures-directory, serving
  jwks_text(key) with a directory_signature), and whether to reuse the company's already-registered identity
  instead. Registering with verifiers (Cloudflare and others) is outward-facing: his decision.
- Wix (Builder B's stores/wix.py) registered as the wix fast path, generic and legacy behind it.
- Not committed: the commit was refused in this session because it needs the git author address in the
  command. Changed paths: pyproject.toml, src/everything_checkout/engine/{web_bot_auth.py,browser.py,
  runner.py}, tests/{test_web_bot_auth.py,test_web_bot_auth_browser.py,test_ladder.py}, HANDOFF.md.

## Public widget demo (2026-12-11, ready to deploy, not deployed)
- (Removed 2026-12-13 with the "landing" page mode; the public site is bin/run_landing.sh.) Was: bin/run_public_widget.sh (EC_WIDGET_PUBLIC=1, 127.0.0.1:8897, public URL https://everything.dativon.com, data ~/ec/public-widget-data). Smoke: curl -fsS http://127.0.0.1:8896/healthz.
- Same widget service (widget/app.py) in public mode: GET / serves widget/static/public.html (demo landing, widget.js embedded with host key hk_public_demo, host events panel, early-access form); GET /public.js; POST /api/early-access (page cookie CSRF).
- No vault on the path: card.js posts {order, card} to /api/pay on the component's same-origin {ec:'pay'} message and replies {ec:'paid'|'pay-error'}; the widget page never sees the digits. Server refuses non-test cards first (TEST_CARDS_ONLY). MockVault (payment/vault.py) was removed on 2026-12-13 (Tomer's cleanup list).
- Public-only rules: Shopify only (gate_platform, lookup returns supported=false for others), one run at a time across visitors (lease, 180 s), per-IP windows (lookup 20, prestage 6, pay 4 per 10 min; early access 5 per hour), visitor IP from CF-Connecting-IP.
- Smoke driver: bin/widget_dry_run.py http://127.0.0.1:8897 <shopify product url> hk_public_demo.
- Tests: tests/test_public_widget.py, tests/test_widget_app.py, slow tests/test_widget_browser.py (public page in Chromium, card box refuses a non-test card).
- Live: one dry run on ugmonk.com showed a total without shipping as the full price; fixed in stores/shopify.py (SHIPPING_GRACE_MS, stop before payment if shipping never loads). Confirmation run on baronfig.com: shown $39.64 equals the Pay-time total, link to full price 7.14 s, link to card ready 10.73 s, card typed 0.85 s, Pay to stop 3.10 s (shipping loaded in time there, so the grace wait was not triggered live). Port 8897 (8896 is B's regression page).

## Live watch view (Builder B, 2026-12-11; wired into the demo by Builder A in a27d42d)

`engine/screencast.py` + `web/static/watch.js`, tests in `tests/test_screencast.py` (unit + 2 slow browser).
- Server API (stable): `WatchHub(WatchPolicy(public_demo=True, dry_run_only=True, allow_real=False))` (any
  other policy raises `WatchRefused`, also at construction); `await hub.start(page, run_id, visitor_id)` on the
  staged page when Pay is pressed (one per visitor, `MAX_GLOBAL` 2 at once, else `WatchRefused`);
  `hub.get(run_id, visitor_id)` returns the watch only to that visitor; `screencast.sse(watch)` yields `frame`
  events `{"jpeg": <base64>, "host": <store host>}` then one `end`; `await hub.stop(run_id)` at the outcome or
  cancel; `hub.stop_all()` on shutdown. Each watch also stops itself after 180 s.
- Frames: DevTools `Page.startScreencast` (jpeg, quality 50, max 640x480), acked per frame, passed on at most
  5 a second, at most 2 waiting per visitor (oldest dropped); never written, logged or kept after sending.
- Client: `<script src=".../watch.js">`, then `EverythingWatch.mountWatch(slot)` returns `{open(url), close(),
  isOpen()}`; the panel slides (max-height) open on `open` and shut on `close`; the store host is set as text;
  the page's CSP needs `img-src data:`.
- Never on the real-purchase page or embedded hosts (policy), and the demo takes the test card only.

## Real-purchase page (Builder B, 2026-12-11; PRD approved by Tomer, docs/PRD-real-purchase-page.md)

`src/everything_checkout/buy/` (app, accounts, emailer, oauth, ratelimit, store, real, cli, settings, static),
`bin/run_buy.sh start|stop|status` (127.0.0.1:8895, PID file), `bin/buy` (Tomer's controls). Data and env
file in ~/ec/buy-data (0700; buy.db and buy.env 0600). Ports name their Checkout API source files.
- Sign-in: email magic link (console link on localhost until RESEND_API_KEY and EMAIL_FROM are in buy.env),
  confirm page then POST to redeem, 12-hour `__Host-` session, approved list only; Google when
  GOOGLE_CLIENT_ID/SECRET are set (redirect `<EC_BUY_PUBLIC_URL>/buy/auth/google/callback`).
- Real orders: refused before the body is read unless EC_BUY_REAL=1 in buy.env AND `bin/buy on`, a session of an
  approved email, CSRF and Origin, and no lock. Then: totals must equal what the page itself sent (or the exact
  asked total, once), USD only, full price first, $250 per order, 3 orders and $250 per rolling 24 h, one real
  purchase per machine (flock), the engine's allow_real on only for that call, Cancel refused while paying, the
  log, a notice, browser cache cleared after. No engine change was needed.
- Tests: tests/test_buy_signin.py, test_buy_real.py, test_buy_cli.py (fake engine; no store, no real card).
- Gaps vs the PRD: R19 (3DS) relies on the engine's outcome reading (unclear after the press; no pre-press
  check); R23's idle close has no test; no UX review yet; the "one real purchase per machine" lock is taken only
  by this page (the local page on 8890 doesn't take it; it needs EC_ALLOW_REAL=1 to place real orders anyway).

## Open issues / next

- Port the "not yet" items in PLAN.md's checklist, Shopify-relevant first (English/USD checkout, cart bounce,
  options on page, consent/terms, phone box, payment-method choice, walls and false walls, outcome reading).
- Link-to-full-price is 6 to 10 s vs 5.5 s measured on the Mac: "open checkout" 2.4 to 4.2 s and "check
  prefill, fill the rest" 1.2 to 2.7 s (includes the Shop opt-in dismiss and its 750 ms settle). Worth trimming.
- No git identity on the VPS: commits use `git -c user.name=... -c user.email=...` with Tomer's handoff author.
- Next store visit to store.nonesuch.com should wait: it was visited 7 times on 2026-12-11 00:45 to 01:03 UTC.
