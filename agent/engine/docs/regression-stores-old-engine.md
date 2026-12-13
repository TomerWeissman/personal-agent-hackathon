# Regression stores: what the old engine names as working

Every store the old engine (release/dec10-speed, the Checkout API's engine) names as working, for the gate and the
regression runner. Read only with `git show release/dec10-speed:<path>` from:
`brain/research/playbooks/*.md` (shopify, woocommerce, bigcommerce, wix, squarespace, ecwid, hosted-stripe,
other-hosted), `products/agent_card/e2e/matrix/checkout_types.json` (the canaries and real purchases),
`products/agent_card/e2e/matrix/tests/*.py` and `products/agent_card/relay/` (store_check.py, tests). No store was
visited to build this list; product links come from those files, or are left empty where the old files name the
store but not a product (web searches found no product page for those, 2026-12-11).

Left out on purpose: store.nonesuch.com and mamaslearningcorner.com (403s), membership and subscription-only
items (Gumroad xms-membership, Lemon Squeezy meditationlifeskillsstore), and the phone-only big retailers
(Amazon, eBay, Etsy, Walmart: the old worker never ran them). Rows below "Working" with no product link are
listed by the runner's plan and not run until a link is added.

Run it: `python tools/reliability/gate.py --stores docs/regression-stores-old-engine.md --section "Working on
the old engine" --engine both --label old-list --plan` (then without `--plan`), or `--engine new` for the new
engine alone. "Evidence" quotes the old files' own words: S2 = a stored session-2 run, R1 = continuous round 1,
LE = a live Checkout API row, WB/SB/DT = stub batches.

## Working on the old engine

| Store | Platform | Product link | Notes (price, evidence, known issues) |
|---|---|---|---|
| ghostlyowl-book | stripe-hosted | https://buy.stripe.com/7sI4ih54rgmB9nWdQS | $5.95 book PDF (price from the seller's page). Payment Link |
| darla | shopify | https://darla.com/products/dry-skull-dreams-gitano-blouse | $1.20 (sale). S2 shop-darla reached the pay step (Shopify Payments). Known: phone typed twice (fixed #178); Shop account consent "Not now" |
| sightglasscoffee | shopify | https://sightglasscoffee.com/products/sightglass-sticker-sheet | Sticker sheet (~$2 + $5 shipping). R1 reached approval. Known: shipping line loads after the total |
| craftrecordings | shopify | | Digital. S2 shop-craft reached the pay step; real purchase "unclear: Phone is invalid" (phone typed twice, fixed #178). No product link in the old files |
| polyvinylrecords | shopify | | Physical ($11.41 in R1). R1 reached the pay step. No product link in the old files |
| jototheworld | woocommerce | https://jototheworld.com/product/music-notes-pillow-cover-crochet-pattern-pdf | Pattern PDF (sibling bought at $5.39). Store API [stripe]; real purchase done (order #58148). Known: MailerLite opt-in pre-ticked (fixed #170) |
| legendaryletters | woocommerce | https://www.legendaryletters.com/product/classic-tv-genie-valentine/ | $3.00 card. Store API [stripe, ppcp-gateway]; S2 woo-legendary reached the Stripe Payment Element; checkout path /checkout-2/ |
| strictlymedicinalseeds | woocommerce | https://strictlymedicinalseeds.com/product/squash-yellow-crookneck-packet-of-30-seeds-organic/ | Seed packet. Authorize.Net CIM card inputs in the page (WB strictlymed reached the pay step). Known: selectWoo state left unset (fixed #170); checkout path /checkout-page/ |
| homesteadneedlearts | woocommerce | https://www.homesteadneedlearts.com/catalog/sale/accentuate-blending-filament/ | $3.00. Store API [ppcp-card-button-gateway, ppcp-gateway] (PayPal card button); LE row labelled Woo |
| chocolatenecessities | woocommerce | https://chocolatenecessities.com/shop/jet-fighter/ | Square SDK frame on the product page held "Add to cart" (batch 6; handled in the old navigator) |
| sheetmusicmarketplace | woocommerce | | Marketplace PDFs ($2.99 to $14.90). `pay-stripe-wcgw`. Known: currency check pending (#187). No product link in the old files |
| bsidevinyl | woocommerce | | `pay-stripe-wcgw`. Known: optional account password box read as a login wall (#187); Omnisend opt-in pre-ticked. No product link |
| adaptiveseeds | woocommerce | | Seeds. `pay-stripe-other`. Known: selectWoo state unset (fixed #170). No product link |
| wilkerdos | woocommerce | | `pay-stripe-other`. Known: terms unticked, MailerLite ticked (fixed #170). No product link |
| playdoughtoplato | woocommerce | | WooPayments. Real purchase reached the card: refused by the processor ("security code is incorrect"; Apple Cash card suspected). No product link |
| group | bigcommerce | https://www.group.com/product/akeelah-and-the-bee-movie-night-pdf-download/9780764497612/ | $2.99 PDF. Cybersource card fields; real purchase done (Tomer confirmed) |
| kristenallredmusic | bigcommerce | https://kristenallredmusic.com/solfeggietto-cpe-bach-intermediate-piano/ | $1.00 sheet music PDF. Braintree hosted fields; real purchase reached the card, refused by the processor (card suspected). Short product page (the wall check's short-page rule) |
| carsondellosa | bigcommerce | https://www.carsondellosa.com/114244-e1--nature-explorers-incentive-printable-chart-114244-e1/ | $1.99 printable. BigCommerce assets on the page (canary). Our 2026-12-11 survey link to another product was stale; this one is the old canary's |
| abridgeclub | wix | https://www.abridgeclub.com/product-page/a-bee-is-buzzing-mp3-download | $1.49 MP3. Wix Payments (cashier-pci.wixapps.net); real purchase charged (worker said "unclear: GATEWAY TIMEOUT"). Known: required phone (fixed #175); /cart from the side cart |
| rebeccaink | wix | https://www.rebeccaink.com/product-page/lion | $2.00 coloring page (digital). Known: a guessed /cart and go_back timed out (SB rebeccaink); follow the side cart's own link |
| hydrascapestickers | wix | https://www.hydrascapestickers.com/product-page/banff-miniscape | Mini sticker (physical, $10.07 with $1.99 shipping in SB). R1 reached approval. Known: geo-preset state/ZIP overwritten (fixed #156) |
| ghostlyowl-audio | stripe-hosted | https://buy.stripe.com/7sI9CB9kH4DT6bKcMP | $9.95 audio download. Payment Link |
| shopgocozy | squarespace | https://www.shopgocozy.com/wallpaperandart/p/sweet-cherry-pie-desktop-wallpaper | $0.75 wallpaper (digital). S2 sq-gocozy: Stripe Payment + Address Element. Known: card before review (PRD-0026); "Incomplete phone number" in billing |
| nameart | squarespace | https://www.nameart.com/shop/p/letter-alphabet-art-digital-bw-h10 | $0.99 download. S2 sq-nameart (Stripe). Known: CONTINUE with empty card boxes; review page after the card |
| elementarycoffee | squarespace | https://www.elementarycoffee.co/shop/elementary-pencil | Wooden pencil (physical). R1 and SB reached the card section after #156. Known: Address Element; card before review |
| relicblade | squarespace | https://www.relicblade.com/shop/p/gear-cards | Gear cards. Named in the old card-frame guard tests (test_card_frame_guard.py) |
| mrmixer | squarespace | | Physical. SB sq-mrmixer reached the card section. Known: +972 dial code (fixed #175 on Wix). No product link |
| chatwinbooks | squarespace | | Read-only probes reached the phone step (PRD-0026 notes). No product link |
| franklygoodcoffee | squarespace | | Card form beside CONTINUE seen by the collector (2026-11-12). No product link |
| ladyandthecarpenter | ecwid | https://www.ladyandthecarpenter.com/store/KQC-Bumper-Stickers-p708820194 | Bumper sticker. R1 pressed through bag and "Go to Checkout"; checkout /store/checkout/{delivery,payment} |
| cabinfeveralaska | ecwid | https://www.cabinfeveralaska.com/store/Alaska-Fireweed-Wildflower-Seed-Packet-p868772853 | Seed packet. Known: pickup option needs a date; choose shipping |
| bethbryan | ecwid | https://bethbryan.com/2024/10/free-outlander-premiere-party-invitations-printables/Let-it-Snow-Free-Christmas-Printable-p160516255 | $1.00 printable, Ecwid inside a WordPress post (Stripe). Known: the walk left the widget for the post's links (scope to the widget) |
| aestheticallypleasing | lemonsqueezy | https://aestheticallypleasing.lemonsqueezy.com/checkout/buy/8e0ffbd8-9296-484f-8dcf-07e0d04769a1 | $0.99 digital. S2 ls-aesthetic reached the phone. Known: state empty and Pay disabled in every field record |
| capturedforyou | lemonsqueezy | https://capturedforyou.lemonsqueezy.com/checkout/buy/93b1d70b-2529-4ed7-bafe-722752a680ae | $1.00 digital. S2 ls-subway reached the phone. Known: as above |
| theembeddedrustacean | lemonsqueezy | https://theembeddedrustacean.lemonsqueezy.com/checkout/buy/d4455eaa-c85c-4afd-9e22-e1020490e051 | Digital (up to $20). R1 reached approval |
| aig | gumroad | https://aig.gumroad.com/l/styles | $1.00 styles pack. S2 gum-aig reached the phone. Known: reCAPTCHA Enterprise frames at the pay step; Link save ticked (untick, #155/#161) |
| ngdesign | gumroad | https://ngdesign.gumroad.com/l/gradientwallpapers | Digital (up to $10). R1 reached approval |
| kimmyw | gumroad | https://kimmyw.gumroad.com/l/pokemonstickers | Digital stickers (up to $10). Reached approval (digital agent findings) |
| torasshuuken | gumroad | | DT g6 reached the phone (Link save ticked). No product link in the old files |
| drelizabethrodgers | stripe-hosted | https://buy.stripe.com/4gwaIecvBfJo7Oo5kk | Health eBook (up to $30). Marked unverified in the old file: price not confirmed |

## Named by the old engine but not working there (reference; not run by default)

| Store | Platform | Product link | Why (old notes) |
|---|---|---|---|
| economycandy | woocommerce | https://www.economycandy.com/product/zotz-grape/ | Square for WooCommerce only; Builder A found sign-in required (2026-12-11) |
| mrsrichardsonsclass | woocommerce | | PayPal is the default ("PROCEED TO PAYPAL"); depends on #186 |
| teachingmama | woocommerce | | Visible reCAPTCHA (wall); also PayPal default |
| autosportlabs, gamblersanon | woocommerce | | Visible reCAPTCHA (wall) |
| heyjune, pattylyons | woocommerce | | Forced account at checkout (wall) |
| anikasdiylife | woocommerce | | FunnelKit "Place order now $3.99" with an icon glyph; Stripe broken on the store |
| draftingsuppliesdew | bigcommerce | | Login wall right after ADD TO CART (possibly false; open) |
| liliarnold, cottageofsweets | wix | | Required phone (fixed #175, not re-run); PayPal smart buttons beside the card |
| carolynskrisps, diosa.jewelry | squarespace | | Payment step not found |
| myhappyrose, hamishjacksonpottery | squarespace | https://www.myhappyrose.com/shop/p/clearify-inhaler | Pages too slow for the old walk |
| dustandform | squarespace | | No Add to cart found |
| sietefoods | shopify | | Headless storefront (checkout on *.myshopify.com); unproven |
| deviselearning | lemonsqueezy | https://deviselearning.lemonsqueezy.com/checkout/buy/c52ff7a8 | Shows CA$9.99 to a US buyer (not USD) |
| notionoctopus | lemonsqueezy | | Pay-what-you-want variant; unknown |
| cole487 | gumroad | | Stripe Radar hCaptcha right after the press (unclear; not charged as far as known) |
| redlands-soap-co | square-online | https://redlands-soap-co.square.site/product/sisal-soap-sack/303 | Square Online: timeouts after Add to Cart; robots disallow /s/checkout/ |
| happybodysoaps | square-online | https://happybodysoaps.square.site/product/small-lavender-soap/83 | Timeouts ("Continue to cart") |
| soapocrisy | square-online | https://soapocrisy.square.site/product/oatmeal-honey-soap/119 | Timeout after add |
| dethpsun | bigcartel | | A gallery "Next" pressed onto another product (fixed #180); re-run pending |
| creativeryan | sellfy | | PayPal smart buttons only; "Remember my details" pre-ticked |
| (Payhip, Ko-fi stores) | other-hosted | | Walled in the old runs |
