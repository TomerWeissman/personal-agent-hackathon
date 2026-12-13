# Store timing survey (milestone 2)

Run 2026-12-11 00:48 to 01:24 UTC from the VPS (datacenter IP), headless Chromium, images, fonts, media and
trackers blocked, one browser, one session per store (a second visit only where the first one showed a bug in
the survey tool itself). Raw results, including every attempt: `store-timings.json`. Tool:
`tools/survey.py`, store list: `tools/survey_stores.json`.

Never typed a card and never pressed an order or pay button. Buyer: Jordan Avery, ec-survey@example.com,
233 S Wacker Dr, Chicago IL 60606.

## How to read the times

- **Lookup**: the package's no-browser `stores.lookup.lookup()` on the product link (runs on paste, before the
  browser).
- **Full price**: browser start to item, shipping, tax and total shown on the checkout page with the address
  in (for Shopify, two equal reads 300 ms apart, so about 0.3 s is the stability check).
- **Store API totals** (Woo only): when the in-page Store API `update-customer` answer already held the full
  totals, before `/checkout/` was even opened. This is the earliest the page could show the full price.
- **Card ready**: browser start to a visible card-number box inside the payment frame (or in the page).
- Link to full price for a buyer = lookup + full price (the browser needs the variant id from the lookup).
- Product picking (a catalog feed read, untimed) stands in for "the buyer found a product".

## Results

| Store | Platform | Route | Lookup | Full price | Card ready | Item / ship / tax / total | Payment frame | Outcome |
|---|---|---|---|---|---|---|---|---|
| theartofshaving.com | Shopify | prefill permalink | 0.11 s products.json | 4.4 s | 4.2 s | 10.00 / 0 / none / 10.00 | checkout.pci.shopifyinc.com | ok |
| deathwishcoffee.com | Shopify | prefill permalink | 0.12 s products.json | 5.9 s | 5.7 s | 6.00 / 0 / 0.53 / 6.53 | checkout.pci.shopifyinc.com | ok |
| tentree.com | Shopify | prefill permalink | 0.54 s products.json | 5.9 s | 5.0 s | 12.00 / 7.50 / (misread) / 19.50 | checkout.pci.shopifyinc.com | ok, tax parser bug |
| savannahbee.com | Shopify | prefill permalink | 0.18 s products.json | 7.9 s | 5.6 s | 5.25 / 12.46 / 1.88 / 19.59 | checkout.pci.shopifyinc.com | ok |
| puravidabracelets.com | Shopify | prefill permalink | 0.15 s products.json | 9.6 s | 9.3 s | 5.40 / 5.00 / 1.09 / 11.49 | checkout.pci.shopifyinc.com | ok, prefill missed country |
| offermanwoodshop.com | Woo | Store API cart, /checkout/ | failed (package bug) | 5.7 s (API 3.2 s) | 6.9 s | 5.00 / 11.70 / 0 / 16.70 | js.stripe.com Payment Element | ok on 2nd visit |
| greenmountaingrills.com | Woo | Store API cart, /checkout/ | 1.08 s store-api | 17.2 s (API 15.2 s) | 17.1 s | 5.74 / 13.54 / 0.40 / 19.68 | card boxes in the store's own page | ok, slow live carrier rates |
| eephusleague.com | Woo | Store API cart, /checkout/ | 0.23 s store-api | API 3.3 s | not seen | 30 / 8 / 0 / 38 (API) | unknown | page totals unread (no cents), no card box in 90 s |
| nalgene.com | Woo | Store API cart, /checkout/ | 3.6 s store-api | API 15.8 s | not reached | 5.00 / 10.00 / 0.51 / 15.51 (API) | flex.cybersource.com (Microform) | guest gate, Turnstile |
| scrubdaddy.com | Woo | none | 0.53 s store-api | blocked | blocked | | | Cloudflare challenge (403) on the product page |
| vanleeuwenicecream.com | Woo | Store API cart | 0.39 s store-api | refused | | | | add-item 400 "product is protected" |
| lamarzoccousa.com | Woo | | | | | | | no purchasable product $5 to $60 in the API (no visit) |
| mountaincrestgardens.com | BigCommerce | Tier 2 walk | failed (no JSON-LD) | 26.5 s | 32.7 s | 6.99 / 6.99 / 1.46 / 15.44 | web.squarecdn.com (Square) | ok, 3 Continue steps |
| anchorandcrew.com | BigCommerce | Tier 2 walk | failed (no JSON-LD) | unread (GBP) | 20.5 s | GBP, ship 5.00 | web.squarecdn.com (Square) | UK store, prices in GBP |
| zumiez.com | Magento | Tier 2 walk | 1.1 s json-ld | | | | | no Add to cart rendered in 12 s (2 visits), reCAPTCHA Enterprise on page |
| upliftdesk.com | custom (Next.js) | Tier 2 walk | 3.4 s json-ld | | | | | checkout.upliftdesk.com answered 403 "Rejected." |
| hydrascapestickers.com | Wix | Tier 2 walk | 0.34 s json-ld | | | | | cart stayed empty after Add to Cart (2 visits) |
| houseofsuppliez.com | Wix | Tier 2 walk | 0.35 s json-ld | | | | | cart stayed empty after Add to Cart |
| papierpatate.com | Wix | Tier 2 walk | 1.2 s json-ld | | | | | cart stayed empty after Add to Cart (EUR store) |
| shopnotworkrelated.com | Squarespace | Tier 2 walk | 0.04 s json-ld | | | | | no Add to cart (store sold out) |
| bettylupaperie.com | Squarespace | Tier 2 walk | 0.47 s json-ld | | | | | cart empty after add (custom $188 item) |

Money in dollars unless noted. Shopify medians: full price 5.9 s, card ready 5.6 s, lookup 0.15 s, so link to
full price is about 6 s and link to card fields ready is about 6 s.

## Findings

**Shopify Tier 1 is the fast, reliable path.** 5 of 5 stores reached full price (4.4 to 9.6 s) and card fields
(4.2 to 9.3 s) with the prefill permalink, no blocks from the datacenter IP, `products.json` answered 200 on
every store (0.1 to 0.5 s). The pci card frames usually attach before the totals settle, so card ready is
not the bottleneck; the checkout page load (1.8 to 3.2 s to `/checkouts/cn/`) and the shipping calculation
are. The 4 to 7 s Pay target is realistic.

**WooCommerce Tier 1 matters and the Store API is the key.** The Store API answered 200 to plain httpx on all
7 Woo stores, even scrubdaddy.com whose pages sit behind a Cloudflare challenge. The in-page
`update-customer` answer already holds item, shipping, tax and total, so the page can show the full price
before `/checkout/` loads (3.2 s on offermanwoodshop, 3.3 s on eephusleague). Host speed dominates: nalgene
took about 3.7 s per API call, greenmountaingrills took 10 s on `update-customer` (7 live carrier rates).
Cut the calls: take the product id from the lookup (skip `/products?slug=`) and the nonce from the add-item
answer or the page (skip `GET /cart`), so 2 calls instead of 4. Checkouts vary a lot: a sign-in or
"Continue as guest" gate (nalgene), Stripe Payment Element (offerman), card boxes in the page
(greenmountaingrills), CyberSource Flex Microform (nalgene), Cloudflare Turnstile on checkout (nalgene),
products the Store API refuses to add (vanleeuwen, a protection plugin), prices without cents (eephus).
Woo Tier 1 needs: guest-gate click, a gateway map (Stripe, WooPayments, CyberSource, Square, in-page),
and a browser add-to-cart fallback when the Store API refuses.

**Tier 2: BigCommerce first.** The generic walker reached the card fields on 2 of 2 BigCommerce stores
(Square card frame both times) but slowly (20 to 33 s) because of the email, shipping and billing Continue
steps. BigCommerce has a cart permalink (`/cart.php?action=add&product_id=`) and a storefront checkout API
(`/api/storefront/checkouts/<id>`) that can set the email, address and shipping option directly, so a
Tier 1 style route is likely. Then Wix (3 of 3 failed the same way: Add to Cart did nothing headless; needs
its eCom cart API or a wait on its own cart call), then Squarespace (both attempts failed at add-to-cart),
then Magento (one store, product page never rendered Add to cart headless).

**What blocked us from the datacenter IP.** Cloudflare managed challenge on scrubdaddy.com product pages
(403, "Performing security verification"); upliftdesk.com's checkout subdomain answered 403 "Rejected.";
homepage GETs during store selection got 429 from bombas.com and 403 from cariboucoffee.com, solostove.com
and eamesoffice.com (those stores were not surveyed). No blocks at all on Shopify. CAPTCHAs seen but not
triggered: invisible hCaptcha inside Stripe (offerman), Cloudflare Turnstile (nalgene), reCAPTCHA
Enterprise (zumiez). Web Bot Auth (milestone 6) matters for Woo and custom stores more than for Shopify.

**No-browser lookup.** Shopify products.json 5 of 5, Woo Store API 6 of 7 (1 package bug), JSON-LD worked on
Wix, Squarespace, Magento and the custom store, and failed on both BigCommerce Stencil stores (no JSON-LD).

## Bugs found in the package (not fixed here; for the builder who owns src/)

1. `stores/lookup.py`: `WOO_PATH` does not match Woo permalinks such as `/store/kindlin/<slug>` (no
   `/product/` and no trailing slash), so `lookup_woo` raises `AttributeError` instead of `NotFound`
   (offermanwoodshop.com). Fall back to the Store API by slug from the last path part, or to JSON-LD.
2. `stores/shopify.py` `parse_summary`: on tentree.com it read tax = $19.50, the total (no separate tax line).
3. `stores/lookup.py`: BigCommerce product pages without JSON-LD give `NotFound`; read the Stencil page's
   `BCData` / `meta[itemprop=price]` or the storefront API instead.
4. Shopify prefill on puravidabracelets.com left the country empty, so `fill_once` filled it (one extra pass).

## Survey tool limits

- The Tier 2 walker uses fixed short sleeps after Add to cart (2 to 3 s) and clicks Continue in a loop, so
  BigCommerce times are upper bounds, not Tier 2 targets.
- Card ready means a visible card-number box; usability beyond that (focus, typing) was not tried, by design.
- One visit per store means one sample per store: timings vary with the store's load and our CPU.
