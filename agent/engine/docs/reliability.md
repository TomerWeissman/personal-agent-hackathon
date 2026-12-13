# Reliability: new engine vs old engine

The gate Tomer set (INBOX 2026-12-11T00:48Z, 02:23Z): before a store type is called done, the new engine and the
old engine (release/dec10-speed) dry-run the same stores, one visit per store per engine, spaced. The new engine
must pass every store the old one passes, with a success rate no lower, and be clearly faster. Each run below
shows per store: result, time to full price, time to the test card in the boxes, the method the new engine used
(tier1, generic, legacy fallback, and what it fell back from), and whether it matches or beats the old engine.

## How it runs

- `python tools/reliability/gate.py --engine both --stores tools/reliability/gate_stores.json --label gate`
  (the gate) and `bin/regression.sh` (the new engine on docs/regression-stores.md). Results are appended here as
  dated sections; raw lines in `~/ec/reliability-data/results.jsonl`.
- Both engines dry-run: the public 4242 test card goes into the store's card boxes and is cleared; nothing is
  pressed. Pass = reached the payment step, read the total, and the test card went into the card boxes.
- Old engine: `tools/reliability/old_engine_dry.py` in its own worktree (~/ec/old-engine) and venv
  (~/ec/old-venv), HOME pointed at a scratch folder, the old Checkout API's own dry-run path without the API
  (its option pick, `navigate_with_playwright` with fast_walk, `CheckoutBrowser.inspect`, the dry fill). Never
  the live service, its data, keys or ports.
- New engine: `tools/reliability/new_engine_dry.py` through the page's own endpoints on its own instance
  (127.0.0.1:8896). If the engine asks "Total is $X. Pay?" the driver confirms once, as a buyer would, and the
  report says so (the full price shown first was not final).
- Politeness: 45 s between any two visits, 10 minutes between two visits to one store (either engine), a 403/429
  or wall is recorded and never retried, at most 2 browsers on the machine, load at most 6, nice 15.
- Timings are from the driver's start: old = fresh browser + walk + total + fill; new = lookup + pre-stage (warm
  browser) + Pay dry run. The new engine keeps one warm browser, as in production; the old one started a fresh
  browser per job (its warm pool was optional).

## Old engine side: was blocked on this VPS (2026-12-11 02:30 UTC), resolved 03:15 UTC

The old engine refuses to run unless Chromium's sandbox is on (agent_pay sandbox_guard, a safety guard for real
cards), and on this VPS the sandbox only starts for browsers under the AppArmor rule
`/etc/apparmor.d/openpay-chromium`, which covers only `~/.cache/ms-playwright/chromium-*/` (the live service's
browser install). Our Chromium in ~/ec/pw-browsers has no rule, so every old-engine run ended at browser start
("The browser can't start its sandbox here"). Turning the guard off was refused by the safety check and was not
done. Resolved by Tomer's decision (a): the gate's old-engine runs launch the existing sandboxed Chromium 1255 in
`~/.cache/ms-playwright` by path only (read-only; nothing written there, PLAYWRIGHT_BROWSERS_PATH never points at
it), with their own profile under ~/ec/reliability-data and the old engine's guard untouched. Round 1 below is
new engine only; gate 1 after it is the side-by-side.

## Gate round 1, Shopify, new engine only (2026-12-11 02:28 to 02:37 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| puravidabracelets | shopify | fail | 9.7 s | 13.3 s | Total is $12.99. Pay? | tier1 |
| deathwishcoffee | shopify | pass | 12.9 s | 21.0 s |  | tier1 |
| tentree | shopify | pass | 11.0 s | 18.0 s |  | tier1 |
| savannahbee | shopify | pass | 7.5 s | 12.9 s |  | tier1 |
| theartofshaving | shopify | pass | 5.3 s | 11.8 s |  | tier1 |
| brooklinen | shopify | pass | 7.7 s | 16.0 s |  | tier1 |
| popchart | shopify | blocked |  |  | popchart.co asked us to slow down (429); try again later |  |
| outerlayer | shopify | blocked |  |  | outerlayer.com asked us to slow down (429); try again later |  |
| hanjigifts | shopify | fail |  |  | the checkout never showed a total | tier1 |
| mollyjogger | shopify | pass | 5.9 s | 10.8 s |  | tier1 |

Runs 10, passed 6 (60%), median full price 7.6 s, median card in 14.5 s.


Old engine on the same set: not run (blocked, see above). So the "matches / beats" column is empty and no
verdict on Shopify is possible yet.

What the failures say (for the engine builder; one visit each, none retried):
- puravidabracelets: pre-stage read $11.78 (shipping $5.00, no tax line yet), Pay read $12.99, so the engine
  asked. The full price was taken before tax settled. (Driver now confirms once, as a buyer would; later runs
  show it as "total changed".)
- hanjigifts: "the checkout never showed a total" on the Shopify path. Needs a look at its checkout summary.
- popchart, outerlayer: 429 on `/products/<handle>.js` at lookup (each store had 1 to 2 earlier GETs in the
  previous 20 minutes from the lookup check and the old-engine pick). Recorded as blocked, not retried tonight.
  The brief's measured fact holds: `.js` 429s; `/products.json?limit=N` was reliable.
- Times: link to card in is 10.8 to 21.0 s here, versus about 6 s to card ready in the survey: the driver's
  "card in" includes the Pay dry run (find boxes, type, re-read total), and deathwishcoffee and tentree spent
  4 to 6 s more in "open checkout" than in the survey.

## BigCommerce, new engine only (2026-12-11 02:41 and 02:52 UTC)

stores/bigcommerce.py on mountaincrestgardens.com (chick-charms-gold-nugget-plug, $6.99), driven directly
(the runner does not register it yet), cold browser each time, test card typed into Square's frame and cleared,
Place Order never pressed.

| Run (UTC) | Result | Method | Full price | Card in | Item / ship / tax / total | Why |
|---|---|---|---|---|---|---|
| 02:41 | fail | tier1 (storefront API) | | | | checkout page read before its script drew it: "no way on" (fixed: read again once the page changes) |
| 02:52 | pass | tier1 (storefront API), 1 checkout step | 11.0 s | 12.9 s | 6.99 / 6.99 / 1.44 / 15.42 | |

Storefront calls (from inside the product page, as the store's checkout makes them): cart 0.5 s, billing
address 0.3 s, consignment with rates 1.4 s, rate chosen 0.7 s. The survey's generic walk on the same store
took 26.5 s to full price and 32.7 s to card ready. Old engine: not measured (blocked, see above).

## Reliability gate 1: old vs new, Shopify and BigCommerce (old 2026-12-11 03:15 to 03:33 UTC, new 02:28 to 02:52 UTC)

| Store | Platform | Old | Old: full price | Old: card in | Old: why | New | New: full price | New: card in | New: why | New: method | New vs old |
|---|---|---|---|---|---|---|---|---|---|---|---|
| puravidabracelets | shopify | pass | 49.6 s | 66.7 s |  | fail | 9.7 s | 13.3 s | Total is $12.99. Pay? | tier1 | not yet |
| deathwishcoffee | shopify | pass | 53.0 s | 65.6 s |  | pass | 12.9 s | 21.0 s |  | tier1 | beats (3.1x faster) |
| tentree | shopify | pass | 48.3 s | 63.1 s |  | pass | 11.0 s | 18.0 s |  | tier1 | beats (3.5x faster) |
| savannahbee | shopify | pass | 44.6 s | 56.4 s |  | pass | 7.5 s | 12.9 s |  | tier1 | beats (4.4x faster) |
| theartofshaving | shopify | pass | 35.9 s | 47.0 s |  | pass | 5.3 s | 11.8 s |  | tier1 | beats (4.0x faster) |
| brooklinen | shopify | pass | 64.1 s | 96.6 s |  | pass | 7.7 s | 16.0 s |  | tier1 | beats (6.0x faster) |
| hanjigifts | shopify | fail |  |  | the store doesn't ship this item to the buyer's US address (its "Country/Region" list has no United States), s | fail |  |  | the checkout never showed a total | tier1 | both fail |
| mollyjogger | shopify | pass | 35.5 s | 50.1 s |  | pass | 5.9 s | 10.8 s |  | tier1 | beats (4.6x faster) |
| mountaincrestgardens | bigcommerce | pass | 80.3 s | 83.4 s |  | pass | 11.0 s | 12.9 s |  | tier1 | beats (6.5x faster) |
| popchart | shopify |  |  |  |  | blocked |  |  | popchart.co asked us to slow down (429); try again later |  | fails |
| outerlayer | shopify |  |  |  |  | blocked |  |  | outerlayer.com asked us to slow down (429); try again later |  | fails |

| Engine | Runs | Passed | Success rate | Median full price | Median card in |
|---|---|---|---|---|---|
| old | 9 | 8 | 89% | 49.0 s | 64.4 s |
| new | 11 | 7 | 64% | 7.7 s | 12.9 s |

Stores the old engine passed: 8. The new engine passed 7 of them.
Old passes, new fails (port the missing handling): puravidabracelets.


How to read it:
- Old engine: sandbox on, Chromium 1255 from the AppArmor-covered install used read-only by path (Tomer's
  decision (a)), Playwright 1.65.2 in its own venv, fresh browser per run (startup about 5 s is in its times).
  New engine: warm browser, round 1 results above; BigCommerce new run is stores/bigcommerce.py driven directly
  at 02:52 with a cold browser.
- Same set only: popchart and outerlayer have no old run (they 429'd the new engine's lookup and rest 24 h),
  so on the 9 stores both engines ran, old passed 8 of 9 (89%) and new 7 of 9 (78%).
- puravidabracelets is the one store old passes and new doesn't. Both engines read the same final total
  ($12.99). The new engine's pre-stage showed $11.78 (shipping in, tax not yet), so at Pay it stopped and
  asked "Total is $12.99. Pay?" instead of finishing the dry run. A buyer would say yes and it would go
  through, but by the gate's rule it is a fail: the Shopify full-price read must wait for the tax line (or
  for the store's recalculation to settle) before it is shown. Handling to port: the old engine reads the
  total once, after the page settles (prototype totals.py / read_total).
- hanjigifts fails on both: the store's checkout has no United States in its country list (old engine's
  words). The new engine said only "never showed a total"; port the old reason (navigator NO_SHIPPING_HERE).
- Speed: where both pass, new is 3.1x to 6.5x faster to the test card in the boxes (median 12.9 s vs 64.4 s;
  full price median 7.7 s vs 49.0 s).

Verdict per platform:
- Shopify: not yet. Faster everywhere it passes, but one store the old engine passes (puravidabracelets) still
  fails, and 2 stores (popchart, outerlayer) have no comparison yet.
- BigCommerce: better on the one store measured (pass on both, 6.5x faster). One store is not enough to call
  it done; the runner does not register the handler yet.

## Reliability gate 2: 6 more Shopify, 5 WooCommerce (old 03:38 to 03:58 UTC, new 04:00 to 04:35 UTC)

| Store | Platform | Old | Old: full price | Old: card in | Old: why | New | New: full price | New: card in | New: why | New: method | New vs old |
|---|---|---|---|---|---|---|---|---|---|---|---|
| greerchicago | shopify | pass | 36.7 s | 44.9 s |  | pass | 7.9 s | 13.6 s |  | shopify | beats (3.3x faster) |
| lindsayletters | shopify | pass | 53.6 s | 63.1 s |  | fail |  |  | the page has no product data to read the price from |  | not yet |
| cca-bookstore | shopify | pass | 30.8 s | 38.1 s |  | fail |  |  | the store prices this in CAD, not US dollars, for a US buyer; only USD works for now | shopify | not yet |
| fiercelycurious | shopify | fail |  |  | the worker couldn't find its way to the payment step on this store | blocked |  |  | fiercelycurious.com asked us to slow down (403); try again later | shopify | both fail |
| editorskeys | shopify | fail |  |  | the store doesn't ship this item to the buyer's US address (its checkout says "Your order cannot be shipped to |  |  |  |  |  |  |
| nomz | shopify | fail |  |  | the product page wasn't found: the store showed its "page not found" page. Check the link to the item |  |  |  |  |  |  |
| offermanwoodshop | woocommerce | pass | 45.7 s | 55.0 s |  | pass | 4.6 s | 12.5 s |  | woocommerce | beats (4.4x faster) |
| greenmountaingrills | woocommerce | blocked |  |  | CAPTCHA before payment: sent to your phone. The store showed a CAPTCHA before the card step, and the worker ne |  |  |  |  |  |  |
| eephusleague | woocommerce | fail |  |  | the card fields were not found: the card number, expiry and security code boxes must all be showing, and they  |  |  |  |  |  |  |
| nalgene | woocommerce | blocked |  |  | CAPTCHA before payment: sent to your phone. The store showed a CAPTCHA before the card step, and the worker ne |  |  |  |  |  |  |
| vanleeuwenicecream | woocommerce | fail |  |  | the link's page shows no price and no add button, so it is not one item's page for sale here, and nothing was  |  |  |  |  |  |  |

| Engine | Runs | Passed | Success rate | Median full price | Median card in |
|---|---|---|---|---|---|
| old | 11 | 4 | 36% | 41.2 s | 49.9 s |
| new | 5 | 2 | 40% | 6.2 s | 13.1 s |

Stores the old engine passed: 4. The new engine passed 2 of them.
Old passes, new fails (port the missing handling): lindsayletters, cca-bookstore.


New-engine runs were skipped where the old engine showed a store-side stop or a wall, to keep visits down:
editorskeys (no US shipping), nomz (page not found), vanleeuwenicecream (no price on the page), nalgene and
greenmountaingrills (CAPTCHA before the card step; resting 24 h), eephusleague (PayPal only, per Builder A;
not a gate store). Method is the engine's own tier name for the rung that worked (shopify = Tier 1 permalink,
woocommerce = Tier 1 Store API cart for prices plus the store's checkout page). No run used the generic or
legacy rung.

Where new fails and old passes (handling to port):
- lindsayletters: the no-browser lookup found no product data ("no product data to read the price from"), so
  the engine never opened a browser. The old engine went product page, cart link, checkout. Port: when
  products.json and .js give nothing, fall to the browser (the old engine reads the product in the page).
- cca-bookstore: the new engine refused "prices in CAD, not USD"; the old engine reached the checkout in USD
  (Shopify Markets converts for a US address; the old navigator's `_refuse_shopify_currency` checks the
  checkout's currency, not the catalog's). Port: judge currency on the checkout page, not on products.json.
- fiercelycurious: 403 to the new engine's lookup (resting 24 h, not retried); the old engine got through the
  pages but lost its way. Both fail.

### puravidabracelets re-run after Builder A's tax-settle fix (98a52fb), new engine only (04:00 UTC)

Passed: full price shown, then Pay dry run reached the card boxes, 20.5 s link to test card in; the old engine's
time on the same store was 66.7 s. But the full price shown before Pay was still $11.47 and Pay read $12.99, so
the engine asked "Total is $12.99. Pay?" and the driver confirmed once. The full price is still read before
tax on this store: the fix is not complete here.

Verdict per platform after gates 1 and 2:
- Shopify: NOT YET. Pass/fail now matches the old engine on gate 1 (puravidabracelets passes after one
  confirmation), but on gate 2 the old engine passes lindsayletters and cca-bookstore and the new one does not.
  Where both pass (8 stores) the new engine is 3.1x to 6.0x faster.
- WooCommerce: matches on the one comparable store (offermanwoodshop: both pass, new 12.5 s vs old 55.0 s,
  4.4x). The other 4 Woo stores stopped the old engine too (CAPTCHA, PayPal only, no price), so this is 1 of 1;
  too few to call it done.
- BigCommerce: better on 1 store (gate 1).

## Reliability gate 3: Wix, Squarespace, Magento (old 04:36 to 04:47 UTC, new 04:26 to 05:39 UTC)

| Store | Platform | Old | Old: full price | Old: card in | Old: why | New | New: full price | New: card in | New: why | New: method | New vs old |
|---|---|---|---|---|---|---|---|---|---|---|---|
| hydrascapestickers | wix | pass | 66.9 s | 70.8 s |  | pass | 21.3 s | 22.3 s |  | wix (tier1) | beats (3.2x faster) |
| houseofsuppliez | wix | pass | 56.3 s | 63.2 s |  | pass | 38.5 s | 39.7 s |  | wix (tier1) | beats (1.6x faster) |
| weirdohbirds | wix | fail |  |  | the store's checkout showed its own error ("We couldn’t load the checkout") and went no further, so your phone | fail |  |  | to checkout: the Wix cart had no way to its checkout (cart empty?) | wix | both fail |
| bettylupaperie | squarespace | fail |  |  | the worker couldn't find its way to the payment step on this store | fail |  |  | NavigationError: the worker couldn't find its way to the payment step on this store | legacy (after squarespace, generic) | both fail |
| honeybearbakeshop | squarespace | fail |  |  | the item is sold out or unavailable at the store (its page shows "Sold Out"), so nothing was added |  |  |  |  |  |  |
| zumiez | magento | fail |  |  | the "ADD TO MY BAG" button stayed covered or out of reach for 20 s (a pop-up or banner the worker couldn't clo | blocked |  |  | www.zumiez.com asked us to slow down (403); try again later | magento | both fail |

| Engine | Runs | Passed | Success rate | Median full price | Median card in |
|---|---|---|---|---|---|
| old | 6 | 2 | 33% | 61.6 s | 67.0 s |
| new | 5 | 2 | 40% | 29.9 s | 31.0 s |

Stores the old engine passed: 2. The new engine passed 2 of them.


Notes:
- Wix rows are stores/wix.py driven directly (tools/reliability/direct_dry.py; not registered in the runner
  yet), cold browser, test card typed and cleared, nothing pressed; the latest run per store is shown. First
  runs (04:26 to 04:28) failed on all three before the checkout: page-load cart reads and Wix's analytics posts
  ("addToCart" click events on frog.wix.com) were taken for the add, and the side cart was looked for only in
  the main page. Fixed (12e3318, b2ca047), then one more visit each, 30+ min later: hydrascapestickers and
  houseofsuppliez passed. Both needed the old engine's second press: the first press came before Wix wired the
  button (no add call), the second sent `/_api/cart-v2/v2/carts/current/add-line-items`. That wait is about 8 s
  of the new time (the old engine's networkidle wait); a sharper "button wired" condition would cut it.
- weirdohbirds: both fail. The add press sent no add call; the cart page said "CART IS EMPTY"; the old engine
  went on to Wix's "We couldn't load the checkout".
- Squarespace (Builder A's route through the runner): bettylupaperie fell through squarespace and generic to
  the legacy rung, which lost its way exactly as the old engine did. honeybearbakeshop is sold out (old engine),
  not re-run.
- Magento (Builder A's route): zumiez answered 403 to the new engine (resting, not retried); the old engine's
  add button was covered. No Magento comparison yet: frontiercoop.com answered 403 to one catalog read and
  trainworld.com's catalog search found no product in two reads, so there is no second Magento store tonight.

Verdict per platform from this gate:
- Wix: better on 2 of 2 comparable stores (both pass, 1.6x and 3.2x faster), 1 store both fail.
- Squarespace: matches on 1 (both fail); no store where either engine passes yet. Not yet measured.
- Magento: not yet (no comparable run).

## Confirmation run 2026-12-12 set, PARTIAL (old 16:53 to 17:46 UTC, new 17:47 to 18:20 UTC; paused)

| Store | Platform | Old | Old: full price | Old: card in | Old: why | New | New: full price | New: card in | New: why | New: method | New vs old |
|---|---|---|---|---|---|---|---|---|---|---|---|
| lindsayletters | shopify | pass | 47.9 s | 55.4 s |  | fail |  |  | the page has no product data to read the price from |  | not yet |
| cca-bookstore | shopify | pass | 25.7 s | 31.0 s |  | fail |  |  | the store prices this in CAD, not US dollars, for a US buyer; only USD works for now | shopify | not yet |
| puravidabracelets | shopify | pass | 51.0 s | 82.1 s |  | pass | 38.7 s | 43.5 s |  | shopify | beats (1.9x faster) |
| sunnydayco | shopify | pass | 31.4 s | 40.0 s |  | pass | 36.4 s | 41.0 s |  | shopify | matches |
| stuckonyoudesigncompany | shopify | pass | 29.2 s | 36.2 s |  | pass | 35.7 s | 40.6 s |  | shopify | matches |
| artxnikki | shopify | pass | 31.1 s | 40.5 s |  | pass | 36.9 s | 42.7 s |  | shopify | matches |
| shoplaurakelly | woocommerce | pass | 35.9 s | 46.9 s |  | pass | 35.7 s | 40.7 s |  | shopify | beats (1.2x faster) |
| mistymountainsoap | woocommerce | pass | 26.9 s | 28.9 s |  | fail |  |  | choose Fragrance first |  | not yet |
| firebrand.marketing | woocommerce | fail |  |  | the item has options to choose (size) and the link doesn't pick one, so nothing was added. Send the link to th | fail |  |  | choose Size first |  | both fail |
| intentionboutique | woocommerce | fail |  |  | the item has options to choose (color) and the link doesn't pick one, so nothing was added. Send the link to t | fail |  |  | choose color first |  | both fail |
| relicblade | squarespace | pass | 60.2 s | 68.5 s |  | fail |  |  | no ready event in time | generic (after squarespace) | not yet |
| elementarycoffee | squarespace | pass | 51.8 s | 61.6 s |  | fail |  |  | no ready event in time | legacy (after squarespace, generic) | not yet |
| thenoblepaperie | squarespace | pass | 56.7 s | 64.8 s |  | pass | 51.3 s | 58.3 s |  | squarespace | beats (1.1x faster) |
| myhappyrose | squarespace | pass | 80.9 s | 88.7 s |  | interrupted |  |  | run stopped mid-visit to free the browser slot (not a failure) |  |  |
| hydrascapestickers | wix | pass | 58.9 s | 61.4 s |  |  |  |  |  |  |  |
| houseofsuppliez | wix | pass | 44.0 s | 48.5 s |  |  |  |  |  |  |  |
| styledwithstrength | wix | pass | 45.1 s | 48.1 s |  |  |  |  |  |  |  |
| mamadragons | wix | fail |  |  | the product page wasn't found: the store showed its "page not found" page. Check the link to the item |  |  |  |  |  |  |
| mountaincrestgardens | bigcommerce | pass | 70.2 s | 74.0 s |  |  |  |  |  |  |  |
| carsondellosa | bigcommerce | fail |  |  | the product page wasn't found: the store showed its "page not found" page. Check the link to the item |  |  |  |  |  |  |
| tiptop-online-store | bigcommerce | blocked |  |  | CAPTCHA before payment: sent to your phone. The store showed a CAPTCHA before the card step, and the worker ne |  |  |  |  |  |  |
| starwest-botanicals | bigcommerce | blocked |  |  | CAPTCHA before payment: sent to your phone. The store showed a CAPTCHA before the card step, and the worker ne |  |  |  |  |  |  |
| trainworld | magento | fail |  |  | the checkout needs an account sign-in, which the worker can't do, so this store can't be used |  |  |  |  |  |  |

| Engine | Runs | Passed | Success rate | Median full price | Median card in |
|---|---|---|---|---|---|
| old | 23 | 16 | 70% | 46.5 s | 52.0 s |
| new | 13 | 6 | 46% | 36.6 s | 41.9 s |

Stores the old engine passed: 16. The new engine passed 6 of them.
Old passes and new fails so far: lindsayletters, cca-bookstore, mistymountainsoap, relicblade, elementarycoffee (see notes; mistymountainsoap is a driver bug). Not yet run by the new engine (paused): myhappyrose (interrupted), hydrascapestickers, houseofsuppliez, styledwithstrength, mountaincrestgardens; the rates above count only what ran.


Paused at 18:20 UTC by the manager to free the browser slot for the local demo (myhappyrose's new-engine visit
was cut off: interrupted, not failed). The new engine's remaining 5 stores run when the pause ends.

Notes:
- New-engine times in this run (36 to 58 s) include the machine-wide politeness budget's waits (one new store
  per 30 s machine-wide, shared with Builder A's and the hub's runs), so they are not comparable with gates 1 to
  3 (12 to 22 s on Shopify). The comparison of pass/fail stands; the speed column here understates the new engine.
- lindsayletters (no product data at lookup) and cca-bookstore (refused as CAD) still fail the same way after
  their rest: Builder A's fixes for these two had not changed the outcome on this run.
- mistymountainsoap, firebrand.marketing, intentionboutique: "choose <option> first" is the gate driver's bug
  (it picked no value when Woo variations carry no option values); fixed in tools/reliability/new_engine_dry.py
  (first value of each required choice). firebrand and intentionboutique also stop the old engine (the link
  picks no option). These three get one more new-engine visit after the pause, 30+ min later.
- relicblade, elementarycoffee: the driver waited 75 s for the full price while the ladder walked squarespace,
  generic and the old engine's walk; raised to 180 s. Both still ended in the ladder's later rungs: relicblade's
  Squarespace step 2 Continue didn't move on; elementarycoffee's Squarespace step 2 saw a pickup layout ("no
  single way on"). For Builder A.
- shoplaurakelly is a Shopify store (the link shape suggested Woo); its row counts under Shopify.
- New old-engine findings: mamadragons and carsondellosa links are stale (page not found); tiptop-online-store
  and starwest-botanicals show a CAPTCHA before the card step (resting 24 h, not new-engine visited); trainworld
  needs an account sign-in at checkout.

## Correction: lindsayletters "pass" on the old engine was a wrong-item fault (2026-12-11 18:50 UTC)

Builder A found that the gate's link https://lindsayletters.com/products/wild-garland-art-print-by-lindsay-letters
answers 301 to lindsayletters.co, where the product path answers 302 to the store's home page: the item is
gone. Yet the old engine "passed" there twice (gate 2 at 03:40 UTC and the confirmation run at 16:54 UTC), each
time reaching a US Shopify checkout (`/checkouts/cn/.../en-us`) with a total of $108.39.

What it carted: our records can't name the item. The harness kept only the total and the checkout path, its
`picked` field is empty (the old dry run's own option pick read nothing: its product fetch doesn't follow a
redirect to another host), and each job's browser profile is deleted after the run. But it can't have been
the linked item, which no longer exists at the link. The old navigator walked from wherever the link landed:
its only guard for a link that leads elsewhere (`navigator._unpriced_redirect`) fires only when the landing page
shows no price at all, and a store home page shows prices, so the walk took a home-page item's add button
and went on to the checkout. The same $108.39 both times fits one same home-page item.

So both lindsayletters rows are an old-engine fault (wrong item), not a pass, and not a new-engine gap. The new
engine's "no product data to read the price from" on that link was the right answer. In the tables above, read
the lindsayletters old-engine "pass" as **fail (wrong item)**; gate 2 then has old 3 of 11 (not 4), and the
confirmation run old 15 of 23 (not 16), and lindsayletters drops out of "old passes, new fails" in both.

Why it matters beyond the gate: the live Checkout API runs the same navigator. A product link that redirects to
a priced page (home page, collection, another product) would be walked as if it were the item, and a real order
could buy something else at another price. Proposed fix for both engines: after opening the link, if the
landing page is not the link's own product (different path, or no single item's add button and price that
match the product data), stop with "the link leads to another page" instead of walking. For the gate harness:
record the checkout's line-item names (read-only) next to the total, so a wrong item shows in the results.

The row now uses https://lindsayletters.co/products/sea-foam-abstract (from a web search result, not visited).

## Regression: new engine (2026-12-11 19:32 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| puravidabracelets | shopify | pass | 37.9 s | 44.7 s |  | shopify |
| deathwishcoffee | shopify | pass | 37.5 s | 46.5 s |  | shopify |
| tentree | shopify | pass | 37.7 s | 44.4 s |  | shopify |
| savannahbee | shopify | pass | 37.5 s | 43.5 s |  | shopify |
| theartofshaving | shopify | pass | 35.4 s | 40.3 s |  | shopify |
| brooklinen | shopify | pass | 65.3 s | 77.8 s |  | shopify |
| hanjigifts | shopify | fail |  |  | This store doesn't ship to the United States (its checkout says "not available for delivery"). Nothing was add | shopify |
| mollyjogger | shopify | pass | 35.4 s | 40.7 s |  | shopify |
| offermanwoodshop | woocommerce | pass | 32.4 s | 40.6 s |  | woocommerce |
| mountaincrestgardens | bigcommerce | pass | 41.5 s | 44.4 s |  | bigcommerce |
| greerchicago | shopify | pass | 35.4 s | 40.4 s |  | shopify |
| lindsayletters | shopify | fail |  |  | the product page answered 404 |  |
| cca-bookstore | shopify | fail |  |  | the store prices this in CAD, not US dollars, for a US buyer; only USD works for now | shopify |
| editorskeys | shopify | fail |  |  | that option isn't available |  |
| nomz | shopify | fail |  |  | the product page answered 404 |  |
| eephusleague | woocommerce | fail | 31.1 s |  | this store takes PayPal only at checkout (no card option), so nothing was typed | woocommerce |
| vanleeuwenicecream | woocommerce | fail |  |  | NavigationError: the link's page shows no price and no add button, so it is not one item's page for sale here, | legacy (after woocommerce, generic) |
| hydrascapestickers | wix | pass | 58.0 s | 60.0 s |  | wix |
| houseofsuppliez | wix | pass | 57.3 s | 59.3 s |  | wix |
| weirdohbirds | wix | fail |  |  | NavigationError: the store's checkout showed its own error ("We couldn’t load the checkout") and went no furth | legacy (after wix, generic) |
| bettylupaperie | squarespace | fail |  |  | NavigationError: the worker couldn't find its way to the payment step on this store | legacy (after squarespace, generic) |
| honeybearbakeshop | squarespace | fail |  |  | NavigationError: the item is sold out or unavailable at the store (its page shows "Sold Out"), so nothing was  | legacy (after squarespace, generic) |
| sunnydayco | shopify | pass | 37.4 s | 42.6 s |  | shopify |
| stuckonyoudesigncompany | shopify | pass | 35.2 s | 40.6 s |  | shopify |
| artxnikki | shopify | pass | 36.5 s | 40.7 s |  | shopify |
| shoplaurakelly | woocommerce | pass | 37.0 s | 42.3 s |  | shopify |
| mistymountainsoap | woocommerce | pass | 31.9 s | 37.7 s |  | woocommerce |
| firebrand.marketing | woocommerce | pass | 32.8 s | 41.7 s |  | woocommerce |
| intentionboutique | woocommerce | fail | 78.2 s |  | NavigationError: the item has options to choose (color) and the link doesn't pick one, so nothing was added. S | legacy (after woocommerce, generic) |
| relicblade | squarespace | fail |  |  | no ready event in time | legacy (after squarespace, generic) |
| elementarycoffee | squarespace | pass | 100.6 s | 109.4 s |  | legacy |
| thenoblepaperie | squarespace | pass | 49.1 s | 55.9 s |  | squarespace |
| myhappyrose | squarespace | fail |  |  | the checkout shows a different item (Clearify Inhaler) than the link's "Clearify Inhaler — happyRose Aromather | legacy (after squarespace, generic) |
| styledwithstrength | wix | pass | 57.2 s | 59.0 s |  | wix |
| mamadragons | wix | fail |  |  | the product page answered 404 |  |
| carsondellosa | bigcommerce | fail |  |  | the product page answered 404 |  |
| trainworld | magento | fail |  |  | the store's checkout needs an account sign-in; guest checkout isn't offered | magento |

Runs 37, passed 21 (57%), median full price 37.5 s, median card in 43.5 s.

## Old-list: new engine (2026-12-11 21:15 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| ghostlyowl-book | stripe-hosted | fail |  |  | the fallback reached the pay step but no total could be read | legacy (after hosted, generic) |
| darla | shopify | pass | 94.6 s | 97.8 s |  | legacy (after shopify, generic) |
| sightglasscoffee | shopify | pass | 38.4 s | 42.9 s |  | shopify |
| jototheworld | woocommerce | pass | 34.2 s | 46.3 s | total changed after full price ($5.39 shown, $0.60 at Pay); confirmed once  | woocommerce |
| legendaryletters | woocommerce | fail | 32.6 s |  | the store's checkout needs an account sign-in; guest checkout isn't offered | legacy (after woocommerce, generic) |
| strictlymedicinalseeds | woocommerce | pass | 32.2 s | 36.7 s |  | woocommerce |
| homesteadneedlearts | woocommerce | fail | 38.9 s |  | this store takes PayPal only at checkout (no card option), so nothing was typed | woocommerce |
| chocolatenecessities | woocommerce | fail | 38.8 s | 75.0 s | Stopped before Place order: no total could be read | woocommerce |
| group | bigcommerce | pass | 36.2 s | 38.0 s |  | bigcommerce |
| kristenallredmusic | bigcommerce | pass | 39.1 s | 41.9 s |  | bigcommerce |
| carsondellosa | bigcommerce | pass | 35.7 s | 144.6 s |  | bigcommerce |
| abridgeclub | wix | pass | 48.5 s | 50.3 s |  | wix |
| rebeccaink | wix | pass | 55.0 s | 57.3 s |  | wix |
| hydrascapestickers | wix | pass | 43.1 s | 45.2 s |  | wix |
| ghostlyowl-audio | stripe-hosted | fail |  |  | the fallback reached the pay step but no total could be read | legacy (after hosted, generic) |
| shopgocozy | squarespace | fail |  |  | the checkout shows a different item (Sweet Cherry Pie! Desktop Wallpaper) than the link's "Pink + Red Cherry P | squarespace |
| nameart | squarespace | pass | 42.6 s | 45.3 s |  | squarespace |
| elementarycoffee | squarespace | pass | 96.4 s | 104.2 s |  | legacy |
| relicblade | squarespace | pass | 123.8 s | 132.2 s |  | legacy |
| ladyandthecarpenter | ecwid | pass | 129.1 s | 131.8 s |  | legacy (after woocommerce, generic) |
| cabinfeveralaska | ecwid | fail |  |  | the link leads to another page (www.cabinfeveralaska.com/store/alaska-fireweed-wildflower-seed-packet), not th |  |
| bethbryan | ecwid | pass | 77.2 s | 82.9 s |  | legacy (after woocommerce, generic) |
| aestheticallypleasing | lemonsqueezy | fail |  |  | the link leads to another page (aestheticallypleasing.lemonsqueezy.com/checkout/cart/cf4f486f-[redacted]ff34f3 |  |
| capturedforyou | lemonsqueezy | fail |  |  | the link leads to another page (capturedforyou.lemonsqueezy.com/checkout/cart/29751fbc-923f-4551-b231-98f117c3 |  |
| theembeddedrustacean | lemonsqueezy | fail |  |  | the link leads to another page (theembeddedrustacean.lemonsqueezy.com/checkout/cart/493d1ef5-c57a-476e-b16d-f8 |  |
| aig | gumroad | fail |  |  | the checkout shows a different item (Add a tip?; No Tip) than the link's "The Midjourney Styles Collection - M | hosted |
| ngdesign | gumroad | fail |  |  | the checkout shows a different item (Add a tip?; No Tip) than the link's "Gradient Wallpaper Pack", so nothing | hosted |
| kimmyw | gumroad | fail |  |  | the checkout shows a different item (Add a tip?; No Tip) than the link's "Cute Pokemon Printable Digital Stick | hosted |
| drelizabethrodgers | stripe-hosted | fail | 33.6 s | 35.8 s | the Place order button wasn't ready; nothing pressed | hosted |

Runs 29, passed 15 (52%), median full price 43.1 s, median card in 50.3 s.

## Recheck: new engine (2026-12-11 22:49 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| chocolatenecessities | woocommerce | pass | 39.6 s | 55.5 s |  | woocommerce |
| shopgocozy | squarespace | pass | 79.2 s | 83.7 s |  | legacy (after squarespace) |
| cabinfeveralaska | ecwid | fail |  |  | the store doesn't ship this item: its checkout offers only pickup ("Pick up at Cabin Fever"), not delivery to  | legacy (after woocommerce, generic) |
| aestheticallypleasing | lemonsqueezy | fail |  |  | the page has no product data to read the price from |  |
| capturedforyou | lemonsqueezy | fail |  |  | the page has no product data to read the price from |  |
| theembeddedrustacean | lemonsqueezy | fail |  |  | the page has no product data to read the price from |  |
| aig | gumroad | pass | 35.1 s | 37.8 s |  | hosted |
| ngdesign | gumroad | pass | 34.9 s | 37.9 s |  | hosted |
| kimmyw | gumroad | pass | 34.3 s | 37.2 s |  | hosted |
| ghostlyowl-book | stripe-hosted | pass | 34.7 s | 37.2 s |  | hosted |
| ghostlyowl-audio | stripe-hosted | pass | 34.4 s | 36.7 s |  | hosted |
| drelizabethrodgers | stripe-hosted | fail | 35.8 s | 38.3 s | the Place order button wasn't ready; nothing pressed | hosted |

Runs 12, passed 7 (58%), median full price 34.9 s, median card in 37.8 s.

## Recheck-lemon: new engine (2026-12-12 00:20 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| aestheticallypleasing | lemonsqueezy | fail |  |  | the checkout shows a different item ((optional)) than the link's "VOX LYNK", so nothing was paid | hosted |
| capturedforyou | lemonsqueezy | fail |  |  | the checkout shows a different item ((optional)) than the link's "Subway Wallpapers", so nothing was paid | hosted |
| theembeddedrustacean | lemonsqueezy | fail |  |  | the checkout shows a different item ((optional)) than the link's "Wired World: A Beginner's Guide to Embedded  | hosted |

Runs 3, passed 0 (0%), median full price n/a, median card in n/a.

## Recheck-final: new engine (2026-12-12 00:27 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| drelizabethrodgers | stripe-hosted | fail | 36.3 s | 45.0 s | the Place order button wasn't ready; nothing pressed | hosted |
| aestheticallypleasing | lemonsqueezy | pass | 39.6 s | 42.0 s |  | hosted |
| capturedforyou | lemonsqueezy | pass | 40.0 s | 42.8 s |  | hosted |
| theembeddedrustacean | lemonsqueezy | pass | 41.0 s | 43.9 s |  | hosted |

Runs 4, passed 3 (75%), median full price 40.0 s, median card in 42.8 s.

## Wba-round1: new engine (2026-12-12 00:56 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| darla | shopify | pass | 67.3 s | 72.9 s |  | legacy |
| sightglasscoffee | shopify | fail |  |  | This store asked us to slow down; try again in 15 min |  |
| jototheworld | woocommerce | pass | 35.6 s | 59.9 s | total changed after full price ($5.39 shown, $0.60 at Pay); confirmed once  | woocommerce |
| strictlymedicinalseeds | woocommerce | pass | 32.2 s | 37.4 s |  | woocommerce |
| group | bigcommerce | pass | 36.1 s | 37.9 s |  | bigcommerce |
| kristenallredmusic | bigcommerce | pass | 92.0 s | 98.7 s |  | legacy (after bigcommerce, generic) |
| abridgeclub | wix | pass | 54.3 s | 56.1 s |  | wix |
| rebeccaink | wix | pass | 53.7 s | 56.4 s |  | wix |
| nameart | squarespace | pass | 42.2 s | 45.3 s |  | squarespace |
| ladyandthecarpenter | ecwid | pass | 102.8 s | 105.8 s |  | legacy |
| bethbryan | ecwid | pass | 72.3 s | 77.2 s |  | legacy |
| aig | gumroad | pass | 38.9 s | 42.8 s |  | hosted |

Runs 12, passed 11 (92%), median full price 53.7 s, median card in 56.4 s.

### Web Bot Auth: unsigned vs signed

| Store | Platform | Unsigned | Signed | Difference | Signed reason |
|---|---|---|---|---|---|
| abridgeclub | wix | pass | pass |  |  |
| aig | gumroad | pass | pass |  |  |
| bethbryan | ecwid | pass | pass |  |  |
| darla | shopify | pass | fail | signing hurts | This store asked us to slow down; try again in 15 min |
| group | bigcommerce | pass | pass |  |  |
| jototheworld | woocommerce | pass | pass |  |  |
| kristenallredmusic | bigcommerce | pass | pass |  |  |
| ladyandthecarpenter | ecwid | pass | pass |  |  |
| nameart | squarespace | pass | pass |  |  |
| rebeccaink | wix | pass | pass |  |  |
| sightglasscoffee | shopify | fail | pass | signing helps |  |
| strictlymedicinalseeds | woocommerce | pass | pass |  |  |

Unsigned: 11 of 12 passed. Signed: 11 of 12 passed.

## Recheck-stripe: new engine (2026-12-12 01:52 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| drelizabethrodgers | stripe-hosted | fail | 35.6 s | 44.3 s | the Place order button wasn't ready; nothing pressed | hosted |

Runs 1, passed 0 (0%), median full price n/a, median card in n/a.

## Recheck-stripe2: new engine (2026-12-12 01:56 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| drelizabethrodgers | stripe-hosted | pass | 35.3 s | 37.5 s |  | hosted |

Runs 1, passed 1 (100%), median full price 35.3 s, median card in 37.5 s.

## Correction 2026-12-12: cca-bookstore

cca-bookstore.com sells only in Canadian dollars, also when asked for the US market (re-check 2026-12-12 15:06 UTC, d019a0c notes: product page with ?country=US&currency=USD gave CAD; after the /localization form, still CAD). The new engine's stop ("the store prices this in CAD, not US dollars") is correct. The old engine's two "passes" (2026-12-11 03:42 and 16:55 UTC) read a total of 67.68 as US dollars from a CA$ checkout: a currency misread, now counted as an old-engine fault, not a new-engine gap. Shopify gap against the old engine: none left on our sets.

## Rotation: new engine (2026-12-13 00:35 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| saintbernard | shopify | fail |  |  | that option isn't available |  |
| shop.skirball.org | shopify | fail |  |  | the link leads to another page (shop.skirball.org/), not the product, so nothing was added |  |
| shop.kemperart.org | shopify | fail |  |  | the product page wasn't found: the store showed its "page not found" page. Check the link to the item | legacy (after generic) |
| store.phxart.org | shopify | fail |  |  | store.phxart.org blocks automated checkouts from our server; try again in 15 min |  |
| mercantile.wordpress.org | woocommerce | fail |  |  | the link leads to another page (mercantile.wordpress.org/product-category/collectibles/pins/), not the product |  |
| pinupsforvets | bigcommerce | pass | 38.4 s | 41.2 s |  | bigcommerce |
| rentonhistory.org | wix | fail |  |  | the link is a shop, category or information page, not one item's page, so nothing was added. Send the link to  | legacy (after generic) |
| swordfernstudios.company.site | ecwid | fail |  |  | the worker couldn't find its way to the payment step on this store | legacy (after generic) |
| strandbooks | custom | fail |  |  | www.strandbooks.com blocks automated checkouts from our server; try again in 15 min |  |
| fatbraintoys | custom | fail |  |  | www.fatbraintoys.com blocks automated checkouts from our server; try again in 15 min | generic |

Runs 10, passed 1 (10%), median full price 38.4 s, median card in 41.2 s.

Per platform, the last 7 days of rotation runs (new engine, last run per store):

| Platform | Stores run | Passed | Pass rate |
|---|---|---|---|
| shopify | 4 | 0 | 0% |
| custom | 2 | 0 | 0% |
| woocommerce | 1 | 0 | 0% |
| bigcommerce | 1 | 1 | 100% |
| wix | 1 | 0 | 0% |
| ecwid | 1 | 0 | 0% |
| all | 10 | 1 | 10% |


Triage: 7 of 9 failures are store-side (3 stale links in the list, 3 bot walls, 1 category link). Ours to check: saintbernard "option isn't available" (option picker or sold out) and swordfernstudios Ecwid (walker never reached payment).

## Bugfix: new engine (2026-12-13 01:00 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| saintbernard | shopify | fail |  |  | sold out at the store: no variant can be bought (store-side, not an engine failure) |  |
| swordfernstudios.company.site | ecwid | fail |  |  | the worker couldn't find its way to the payment step on this store | legacy (after generic) |

Runs 2, passed 0 (0%), median full price n/a, median card in n/a.

## Rotation: new engine (2026-12-13 04:36 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| freshieandzero | shopify | fail |  |  | freshieandzero.com blocks automated checkouts from our server; try again in 15 min |  |
| helenwinnemores | shopify | fail |  |  | This store asked us to slow down; try again in 15 min |  |
| riflepaperco | shopify | pass | 38.9 s | 45.8 s |  | shopify |
| belleandblush | shopify | fail |  |  | This store asked us to slow down; try again in 15 min |  |
| taooftea.com | woocommerce | pass | 35.1 s | 44.2 s |  | woocommerce |
| dayerskwahsorg2 | bigcommerce | fail |  |  | lookup failed: the checkout couldn't go on |  |
| luckybunnyllc.wixsite.com | wix | fail |  |  | the worker couldn't find its way to the payment step on this store | legacy (after wix, generic) |
| creatingwithd.company.site | ecwid | fail |  |  | the item has options to choose (the store says "Please specify your options") and the link doesn't pick one, s | legacy (after ecwid, generic) |
| bellroy | custom | fail |  |  | Shopify is limiting requests from our server; try again in 20 min |  |
| powells | custom | fail |  |  | www.powells.com blocks automated checkouts from our server; try again in 15 min |  |

Runs 10, passed 2 (20%), median full price 37.0 s, median card in 45.0 s.

Per platform, the last 7 days of rotation runs (new engine, last run per store):

| Platform | Stores run | Passed | Pass rate |
|---|---|---|---|
| shopify | 8 | 1 | 12% |
| custom | 4 | 0 | 0% |
| woocommerce | 2 | 1 | 50% |
| bigcommerce | 2 | 1 | 50% |
| wix | 2 | 0 | 0% |
| ecwid | 2 | 0 | 0% |
| all | 20 | 3 | 15% |


Triage: store-side: freshieandzero and powells (bot walls), helenwinnemores and belleandblush (429 slow-down), bellroy (skipped: the Shopify platform rest started by those 429s). Ours to check: dayerskwahsorg2 BigCommerce ("lookup failed: the checkout could not go on", unclear reason), luckybunnyllc Wix (walker never reached payment), creatingwithd Ecwid (product with required options; the engine should pick the first in-stock option instead of stopping). Shopify note: this IP drew 429s again within one batch; Shopify stores are skipped until the rest clears.

## Recheck: new engine (2026-12-13 08:36 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| dayerskwahsorg2 | bigcommerce | fail |  |  | lookup failed: the store's address doesn't exist any more (the site may be gone) |  |
| luckybunnyllc.wixsite.com | wix | fail |  |  | the worker couldn't find its way to the payment step on this store | legacy (after wix, generic) |
| swordfernstudios.company.site | ecwid | fail |  |  | the worker couldn't find its way to the payment step on this store | legacy (after ecwid, generic) |
| creatingwithd.company.site | ecwid | fail |  |  | the item has options to choose (the store says "Please specify your options") and the link doesn't pick one, s | legacy (after ecwid, generic) |

Runs 4, passed 0 (0%), median full price n/a, median card in n/a.

Triage: dayerskwahsorg2 is store-side (the site is gone; drop it from the list). Ours, still failing after 7a357ad/7518619: creatingwithd and swordfern (Ecwid rung did not get past options / to payment), luckybunnyllc (Wix rung still stuck). Sent back to B with the new logs.

## Rotation: new engine (2026-12-13 08:46 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| a856-citystore.nyc.gov | shopify | fail |  |  | the link leads to another page (a856-citystore.nyc.gov/), not the product, so nothing was added |  |
| favatea.com | woocommerce | fail |  |  | favatea.com blocks automated checkouts from our server; try again in 15 min | legacy (after woocommerce, generic) |
| sarasota-art-museum-shop | bigcommerce | pass | 37.4 s | 39.6 s |  | bigcommerce |
| notespiremusic | squarespace | fail |  |  | the item has options to choose (the store says "Please select the Size option.") and the link doesn't pick one | legacy (after squarespace, generic) |
| runayoga.wixsite.com | wix | fail |  |  | the product page wasn't found: the store showed its "page not found" page. Check the link to the item | legacy (after generic) |
| oliviassoaps.company.site | ecwid | fail |  |  | the link's page shows no price and no add button, so it is not one item's page for sale here, and nothing was  | legacy (after generic) |
| uncommongoods | custom | fail |  |  | the add press left the store's cart empty (its cart says "Your cart is empty") and the store gave no reason, s | legacy (after generic) |
| burrow | custom | fail |  |  | the product page wasn't found: the store showed its "page not found" page. Check the link to the item | legacy (after generic) |
| shop.lfla.org | shopify | fail |  |  | the product page wasn't found: the store showed its "page not found" page. Check the link to the item | legacy (after generic) |
| camelbak | salesforce | fail |  |  | the worker couldn't find its way to the payment step on this store | legacy (after generic) |

Runs 10, passed 1 (10%), median full price 37.4 s, median card in 39.6 s.

Per platform, the last 7 days of rotation runs (new engine, last run per store):

| Platform | Stores run | Passed | Pass rate |
|---|---|---|---|
| shopify | 10 | 1 | 10% |
| custom | 6 | 0 | 0% |
| woocommerce | 3 | 1 | 33% |
| bigcommerce | 3 | 2 | 67% |
| wix | 3 | 0 | 0% |
| ecwid | 3 | 0 | 0% |
| squarespace | 1 | 0 | 0% |
| salesforce | 1 | 0 | 0% |
| all | 30 | 4 | 13% |


Triage: store-side: a856-citystore (link redirects to home), runayoga, burrow and shop.lfla (product pages gone), favatea (bot wall), uncommongoods and camelbak (big retailers, cart refused / no way to payment). Ours: notespiremusic (Squarespace: required size option not picked) and oliviassoaps.company.site (only generic and legacy tried; the Ecwid rung was skipped). Stale links to refresh: a856-citystore, runayoga, burrow, shop.lfla.

## Recheck: new engine (2026-12-13 09:24 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| notespiremusic | squarespace | fail |  |  | the item has options to choose (the store says "Please select the Size option.") and the link doesn't pick one | legacy (after squarespace) |
| oliviassoaps.company.site | ecwid | fail |  |  | the link's page shows no price and no add button, so it is not one item's page for sale here, and nothing was  | legacy (after ecwid, generic) |
| swordfernstudios.company.site | ecwid | fail |  |  | no ready event in time | legacy (after ecwid, generic) |
| creatingwithd.company.site | ecwid | fail |  |  | the item has options to choose (the store says "Please specify your options") and the link doesn't pick one, s | legacy (after ecwid, generic) |

Runs 4, passed 0 (0%), median full price n/a, median card in n/a.

Triage: all 4 still fail on 0f8d848 despite de0e57c/cc044cd. Engine fixes held back from the live demo; back to B to reproduce offline from saved pages first.

## Recheck: new engine (2026-12-13 11:41 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| notespiremusic | squarespace | fail |  |  | checkout step 3: Continue didn't move on (errors: none shown; empty required: none; unchosen: none; in frames: | legacy (after squarespace) |
| swordfernstudios.company.site | ecwid | fail |  |  | no ready event in time | legacy (after ecwid, generic) |
| creatingwithd.company.site | ecwid | fail |  |  | checkout step 1: no way on to the payment step | legacy (after ecwid, generic) |

Runs 3, passed 0 (0%), median full price n/a, median card in n/a.

Triage: still 0 of 3 on ec82e1e. notespiremusic now reaches checkout step 3 (network evidence captured); the Ecwid pair still stops. Parked for today to spare the stores; B works offline from the new logs; next live re-check tomorrow.

## Rotation: new engine (2026-12-13 12:35 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| shop.nyhistory.org | shopify | fail |  |  | shop.nyhistory.org blocks automated checkouts from our server; try again in 15 min | legacy (after generic) |
| cacticoffeeroasters.com | woocommerce | pass | 33.2 s | 41.6 s |  | woocommerce |
| racingmuseum | bigcommerce | fail |  |  | the product page wasn't found: the store showed its "page not found" page. Check the link to the item | legacy (after generic) |
| diynamics.ucla.edu | squarespace | fail |  |  | diynamics.ucla.edu blocks automated checkouts from our server; try again in 15 min | squarespace |
| hammerstep.wixsite.com | wix | fail |  |  | add to cart: no "Add to Cart" on the Wix product page | legacy (after wix, generic) |
| emperorsoasis.company.site | ecwid | fail |  |  | checkout step 5: Continue didn't move on ("Continue" pressed twice, the page unchanged) | legacy (after ecwid, generic) |
| barnesandnoble | custom | fail |  |  | the product page wasn't found: the store showed its "page not found" page. Check the link to the item | legacy (after generic) |
| shop.clevelandart.org | shopify | fail |  |  | the link leads to another page (shop.clevelandart.org/), not the product, so nothing was added |  |
| crayola | custom | fail |  |  | add to cart: no "Add to cart" button was found on the product page | legacy (after generic) |
| surlatable | salesforce | fail |  |  | www.surlatable.com blocks automated checkouts from our server; try again in 15 min |  |

Runs 10, passed 1 (10%), median full price 33.2 s, median card in 41.6 s.

Per platform, the last 7 days of rotation runs (new engine, last run per store):

| Platform | Stores run | Passed | Pass rate |
|---|---|---|---|
| shopify | 12 | 1 | 8% |
| custom | 8 | 0 | 0% |
| woocommerce | 4 | 2 | 50% |
| bigcommerce | 4 | 2 | 50% |
| wix | 4 | 0 | 0% |
| ecwid | 4 | 0 | 0% |
| squarespace | 2 | 0 | 0% |
| salesforce | 2 | 0 | 0% |
| all | 40 | 5 | 12% |


Triage: store-side: shop.nyhistory, diynamics.ucla.edu, surlatable (bot walls), racingmuseum, barnesandnoble, shop.clevelandart (dead links), crayola (big retailer, no add button for automated browsers). Ours to check: emperorsoasis.company.site (Ecwid, Continue at step 5 leaves the page unchanged; same family as swordfern) and hammerstep.wixsite.com (Wix, no Add to Cart found; check sold out or a different button).

## Rotation: new engine (2026-12-13 16:35 UTC)

| Store | Platform | Result | Full price | Card in | Why | Method |
|---|---|---|---|---|---|---|
| shop.crystalbridges.org | shopify | fail |  |  | the link leads to another page (shop.crystalbridges.org/), not the product, so nothing was added |  |
| buffalobillfoldcompany.com | woocommerce | fail |  |  | buffalobillfoldcompany.com blocks automated checkouts from our server; try again in 15 min | generic (after woocommerce) |
| lulubelles | bigcommerce | fail |  |  | lulubelles.mybigcommerce.com blocks automated checkouts from our server; try again in 15 min | legacy (after bigcommerce, generic) |
| pistonperformance2.wixsite.com | wix | fail |  |  | the product page wasn't found: the store showed its "page not found" page. Check the link to the item | legacy (after generic) |
| mlbfarmstore.company.site | ecwid | fail |  |  | add to cart: no "Add to cart" button was found on the product page | legacy (after ecwid, generic) |
| handmadeselling.gumroad.com | gumroad | pass | 46.0 s | 93.2 s |  | legacy (after hosted, generic) |
| kurgo | custom | fail |  |  | the link leads to another page (www.kurgo.com/p/collaps-a-bowl/K00098), not the product, so nothing was added |  |
| mud-pie | custom | fail |  |  | lookup failed: the store's site has a broken secure connection (its certificate) |  |
| otterbox | salesforce | fail |  |  | the product page wasn't found: the store showed its "page not found" page. Check the link to the item | legacy (after generic) |
| shop.icamiami.org | shopify | fail |  |  | sold out at the store: no variant can be bought (store-side, not an engine failure) |  |

Runs 10, passed 1 (10%), median full price 46.0 s, median card in 93.2 s.

Per platform, the last 7 days of rotation runs (new engine, last run per store):

| Platform | Stores run | Passed | Pass rate |
|---|---|---|---|
| shopify | 13 | 1 | 8% |
| custom | 10 | 0 | 0% |
| woocommerce | 5 | 2 | 40% |
| bigcommerce | 5 | 2 | 40% |
| wix | 5 | 0 | 0% |
| ecwid | 5 | 0 | 0% |
| salesforce | 3 | 0 | 0% |
| squarespace | 2 | 0 | 0% |
| gumroad | 1 | 1 | 100% |
| all | 49 | 6 | 12% |


Triage: store-side: buffalobillfoldcompany, lulubelles (bot walls), shop.crystalbridges, kurgo (links redirect), pistonperformance2, otterbox (product pages gone), mud-pie (broken certificate), shop.icamiami (sold out). Ours: mlbfarmstore.company.site (Ecwid, no add button found; check sold out vs a button we miss) and handmadeselling.gumroad.com (passed, but only through legacy after the hosted Gumroad fast path failed; 93 s to card).
