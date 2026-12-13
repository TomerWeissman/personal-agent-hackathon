# Regression stores

The stores `bin/regression.sh` dry-runs the new engine on (one visit each, spaced; see the script's header).
Each row needs a product link; `gate.py` reads every table row that has one. Never add store.nonesuch.com.

**Where the old engine's full list lives.** The release/dec10-speed branch keeps no store-check records. The old
engine's passing stores are in the live service's files on this VPS (`~/checkout-api/autofix/regression-stores.json`,
built by `checkout_api.autofix seed-regression`, and the dry-run runner's `~/dryrun-runner/results.jsonl`). Agents
may not read those. To complete this list, Tomer (or someone allowed) exports host and product URL of every store
with a `dry_run_passed` result and adds them as rows below with source "old engine records". Until then the list
is the reliability gate's set plus the stores our own survey reached the card fields on.

| Store | Platform | Product link | Source |
|---|---|---|---|
| puravidabracelets | shopify | https://www.puravidabracelets.com/products/neon-moon-bracelet?variant=39353291243606 | gate, survey |
| deathwishcoffee | shopify | https://www.deathwishcoffee.com/products/bold-soul-scoop?variant=40191094718519 | gate, survey |
| tentree | shopify | https://www.tentree.com/products/womens-thong?variant=41607264567482 | gate, survey |
| savannahbee | shopify | https://savannahbee.com/products/savannah-bee-stickers?variant=44033578696928 | gate, survey |
| theartofshaving | shopify | https://www.theartofshaving.com/products/black-brush-stand?variant=59187673170001 | gate, survey |
| brooklinen | shopify | https://www.brooklinen.com/products/classic-core-sheet-set | gate, public demo check |
| popchart | shopify | https://popchart.co/products/cats-categorized | gate |
| outerlayer | shopify | https://outerlayer.com/products/felt-cherry-ornament | gate |
| hanjigifts | shopify | https://hanjigifts.com/products/every-holiday-party-time-sticker-set | gate |
| mollyjogger | shopify | https://www.mollyjogger.com/products/safety-match-sampler | gate |
| offermanwoodshop | woocommerce | https://offermanwoodshop.com/store/kindlin/little-woodchucks-sticker-set | survey (Woo Tier 1 pending) |
| greenmountaingrills | woocommerce | https://www.greenmountaingrills.com/products/hopper-lid-dc-trek/ | survey (Woo Tier 1 pending); not a gate store: CAPTCHA before the card step (old engine too, 2026-12-11) |
| mountaincrestgardens | bigcommerce | https://mountaincrestgardens.com/chick-charms-gold-nugget-plug/ | survey (Tier 2) |
| greerchicago | shopify | https://greerchicago.com/products/gab-art-design-love-is-so-cool-greeting-card | gate 2 |
| lindsayletters | shopify | https://lindsayletters.co/products/sea-foam-abstract | gate 2; link replaced 2026-12-11 (the old one led to the home page) |
| cca-bookstore | shopify | https://cca-bookstore.com/products/black-architect | gate 2 |
| fiercelycurious | shopify | https://fiercelycurious.com/products/become | gate 2 |
| editorskeys | shopify | https://editorskeys.com/products/livestream-keyboard-backlit | gate 2; store-side: no shipping to the US address (old engine, 2026-12-11) |
| nomz | shopify | https://nomz.com/products/halloween-variety-pack | gate 2; stale link: page not found (old engine, 2026-12-11); replace |
| eephusleague | woocommerce | https://eephusleague.com/product/the-halfliner/ | gate 2; not a gate store: PayPal only (Builder A), no card boxes (old engine too) |
| nalgene | woocommerce | https://nalgene.com/product/gene-the-nalgene-sticker/ | gate 2; not a gate store: CAPTCHA before the card step (old engine, 2026-12-11) |
| vanleeuwenicecream | woocommerce | https://vanleeuwenicecream.com/product/vegan-vanilla-bean/ | gate 2; store-side: no price or add button on the page (old engine, 2026-12-11) |
| hydrascapestickers | wix | https://www.hydrascapestickers.com/product-page/grand-canyon-miniscape | gate 3 |
| houseofsuppliez | wix | https://www.houseofsuppliez.com/product-page/acrylic-powder-20 | gate 3 |
| weirdohbirds | wix | https://www.weirdohbirds.com/product-page/cootie-tote-bag | gate 3; both engines fail (cart stays empty, Wix checkout error) |
| bettylupaperie | squarespace | https://www.bettylupaperie.com/embellishments/p/wedding-detail-cards | gate 3; both engines lose their way |
| honeybearbakeshop | squarespace | https://www.honeybearbakeshop.com/shop/p/iced-gingerbread-chai | gate 3; store-side: sold out (old engine, 2026-12-11) |
| zumiez | magento | https://www.zumiez.com/strike-gently-sword-kitten-sticker.html | gate 3; 403 to the new engine 2026-12-11 05:1x UTC, resting; old engine: add button covered |

Not listed on purpose: economycandy.com (sign-in required, Builder A). Rows marked "not a gate store" stay
for regression only.

## Confirmation set for 2026-12-12

One polite pass, old engine then new engine, one visit per store per engine: `bin/regression.sh --confirm`
(`bin/regression.sh --confirm --plan` shows the order and times and visits nothing). "confirm" rows re-check a
store after tonight's fixes or rest; "fresh" rows are new to us, found from public listings (Builder A's link
shapes, web search results, the old engine's own notes) without visiting the store. Rows without a product link
are listed by the plan and not run until someone adds one. Platform for fresh rows is a guess from the link
shape until the one-request lookup confirms it.

| Store | Platform | Product link | Note |
|---|---|---|---|
| lindsayletters | shopify | https://lindsayletters.co/products/sea-foam-abstract | confirm with a live link: the old link (lindsayletters.com/products/wild-garland-...) 301s to lindsayletters.co and then 302s to the home page (Builder A, 2026-12-11); this link is from a web search result, not visited |
| cca-bookstore | shopify | https://cca-bookstore.com/products/black-architect | confirm: refused as CAD (A's checkout-currency fix); 429 on 2026-12-11, rested |
| puravidabracelets | shopify | https://www.puravidabracelets.com/products/neon-moon-bracelet?variant=39353291243606 | confirm: full price read before tax (A's fix) |
| sunnydayco | shopify | https://sunnydayco.com/products/shop-local-small-vinyl-sticker-waterproof-scratch-resistant | fresh (Builder A) |
| stuckonyoudesigncompany | shopify | https://stuckonyoudesigncompany.com/products/small-business-sticker | fresh (Builder A) |
| artxnikki | shopify | https://artxnikki.com/products/support-your-local-small-business-sticker | fresh (Builder A) |
| shoplaurakelly | woocommerce | https://shoplaurakelly.com/vinyl-sticker-shop-small/ | fresh (Builder A; Woo by link shape) |
| mistymountainsoap | woocommerce | https://mistymountainsoap.com/product/cupcake-soap-mini-berry-ridge/ | confirm: passed A's dry run 2026-12-11 (Authorize.Net, Woo Tier 1, $15.90) |
| firebrand.marketing | woocommerce | https://www.firebrand.marketing/product/the-icon-sticker/ | confirm: passed A's dry run 2026-12-11 (Woo Tier 1, $3.00) |
| intentionboutique | woocommerce | https://intentionboutique.com/product/clover-flower-glossy-sticker/ | fresh (Builder A; link from a web search, $4.44, multi-vendor Woo, has color options) |
| relicblade | squarespace | https://www.relicblade.com/shop/p/gear-cards | confirm after rest: Squarespace fast path held at step 3 on 2026-12-11 (Stripe Address Element fill since added); the old walk reached the pay step |
| elementarycoffee | squarespace | https://www.elementarycoffee.co/shop/elementary-pencil | confirm: natural fallback to the old walk on 2026-12-11; does the Squarespace fast path take it now |
| thenoblepaperie | squarespace | https://www.thenoblepaperie.com/shop/p/shop-small-vinyl-sticker | fresh (Builder A) |
| myhappyrose | squarespace | https://www.myhappyrose.com/shop/p/clearify-inhaler | fresh (Builder A) |
| hydrascapestickers | wix | https://www.hydrascapestickers.com/product-page/grand-canyon-miniscape | confirm: through the runner (Wix registered) with the "button wired" wait |
| houseofsuppliez | wix | https://www.houseofsuppliez.com/product-page/acrylic-powder-20 | confirm: as above |
| styledwithstrength | wix | https://www.styledwithstrength.org/product-page/shop-small-yall-sticker-women-small-business-stickers | fresh (Builder A) |
| mamadragons | wix | https://www.mamadragons.org/product-page/die-cut-sneakers-stickers | fresh (web search result) |
| mountaincrestgardens | bigcommerce | https://mountaincrestgardens.com/chick-charms-gold-nugget-plug/ | confirm: through the runner (registered) |
| carsondellosa | bigcommerce | https://www.carsondellosa.com/145387--seasonal-145387/ | fresh (web search; BigCommerce per the old engine's notes) |
| tiptop-online-store | bigcommerce | https://tiptop-online-store.mybigcommerce.com/sticker-choose-kindness-watering-flowers-big-moods-1-sticker/ | fresh (Builder A; link from a web search, $2.79 sticker) |
| starwest-botanicals | bigcommerce | https://www.starwest-botanicals.com/product/peppermint-leaf-tea-bags-organic | fresh (web search; BigCommerce per the old engine's notes) |
| trainworld | magento | https://www.trainworld.com/walthers-948-10005-code-100-nickel-silver-bridge-track-end-set.html | fresh (web search, $9.99 listing; Magento per GraphQL) |
| zumiez | magento | https://www.zumiez.com/strike-gently-sword-kitten-sticker.html | confirm only if its 403 has passed: 403 to the new engine 2026-12-11, the runner skips it while the recipe says so |

Spares (not in the pass; swap in if a row above is stale): loveletters
(https://www.loveletters.com/products/shop-small-yall-sticker-sealed-plastic-sleeve, Shopify),
mochamochicake (https://mochamochicake.com/products/add-to-cart-vinyl-sticker, Shopify), nameart
(https://www.nameart.com/shop/p/letter-alphabet-art-digital-bw-h10, Squarespace, digital), figboss
(https://www.figboss.com/product-page/black-madeira-fig-cuttings-3-cuttings-per-order, Wix).
Not tomorrow: popchart, outerlayer, greenmountaingrills, fiercelycurious, frontiercoop (403 or 429 or a wall on
2026-12-11), eephusleague (PayPal only), weirdohbirds and bettylupaperie (both engines fail), nomz (stale link).
