# Test stores (about 300) for daily rotation

Real, public, US-shipping stores across platforms, one cheap ordinary item each, for the gate's rotation mode
(`tools/reliability/gate.py --stores docs/test-stores-200.md --rotate 40 --engine new --label rotation`): each
day about 40 stores, none visited more than once in 7 days, platform quotas in proportion to this list. Built
2026-12-12 from the usable stores of docs/regression-stores.md and docs/regression-stores-old-engine.md plus
public search results only: no store was visited to build it. Platforms of search-found stores are read from
their link shapes and are confirmed (or corrected) by the engine's own lookup on the first run. Prices in the
notes come from search snippets where shown; the engine's cap and price rule apply anyway. Excluded: stores
resting after a 403/429 or wall, store.nonesuch.com, mamaslearningcorner.com, marketplaces (Amazon, Etsy,
eBay, Walmart and the like), subscriptions, memberships, alcohol, weapons, adult items, medicines.

Size: 295 stores (about 300, reached 2026-12-12), added in batches (Tomer approved continuous runs on stores customers would
actually buy from, 2026-12-12). Batches add well-known US brands and popular independent stores (apparel,
beauty, coffee, books, home, toys, pets, electronics accessories), one ordinary item under $60 each, found in
public search results only (no store visited); the Notes say "batch N". The Platform column is a guess from the
link shape: "custom", "salesforce" and "square" mean no platform handler, so those stores test Tier 2. The first list's
gap stays: public search rarely reaches WooCommerce, Squarespace and Magento product links (the search tool
ignores URL operators), and trainworld.com (the one Magento candidate) is left out because the old engine found
it needs a sign-in at checkout. Rotation quotas follow this list's actual mix.

| Store | Platform | Product link | Notes |
|---|---|---|---|
| puravidabracelets | shopify | https://www.puravidabracelets.com/products/neon-moon-bracelet?variant=39353291243606 | gate, survey (regression list) |
| deathwishcoffee | shopify | https://www.deathwishcoffee.com/products/bold-soul-scoop?variant=40191094718519 | gate, survey (regression list) |
| tentree | shopify | https://www.tentree.com/products/womens-thong?variant=41607264567482 | gate, survey (regression list) |
| savannahbee | shopify | https://savannahbee.com/products/savannah-bee-stickers?variant=44033578696928 | gate, survey (regression list) |
| theartofshaving | shopify | https://www.theartofshaving.com/products/black-brush-stand?variant=59187673170001 | gate, survey (regression list) |
| brooklinen | shopify | https://www.brooklinen.com/products/classic-core-sheet-set | gate, public demo check (regression list) |
| popchart | shopify | https://popchart.co/products/cats-categorized | gate (regression list) |
| outerlayer | shopify | https://outerlayer.com/products/felt-cherry-ornament | gate (regression list) |
| hanjigifts | shopify | https://hanjigifts.com/products/every-holiday-party-time-sticker-set | gate (regression list) |
| mollyjogger | shopify | https://www.mollyjogger.com/products/safety-match-sampler | gate (regression list) |
| greerchicago | shopify | https://greerchicago.com/products/gab-art-design-love-is-so-cool-greeting-card | gate 2 (regression list) |
| lindsayletters | shopify | https://lindsayletters.co/products/sea-foam-abstract | gate 2; link replaced 2026-12-11 (the old one led to the home page) (regression list) |
| cca-bookstore | shopify | https://cca-bookstore.com/products/black-architect | gate 2 (regression list) |
| sunnydayco | shopify | https://sunnydayco.com/products/shop-local-small-vinyl-sticker-waterproof-scratch-resistant | fresh (Builder A) (regression list) |
| stuckonyoudesigncompany | shopify | https://stuckonyoudesigncompany.com/products/small-business-sticker | fresh (Builder A) (regression list) |
| artxnikki | shopify | https://artxnikki.com/products/support-your-local-small-business-sticker | fresh (Builder A) (regression list) |
| darla | shopify | https://darla.com/products/dry-skull-dreams-gitano-blouse | $1.20 (sale). S2 shop-darla reached the pay step (Shopify Payments). Known: phone typed twice (fixed #178); Shop account consent "Not now" (old-engine list) |
| sightglasscoffee | shopify | https://sightglasscoffee.com/products/sightglass-sticker-sheet | Sticker sheet (~$2 + $5 shipping). R1 reached approval. Known: shipping line loads after the total (old-engine list) |
| saintbernard | shopify | https://www.saintbernard.com/products/noteworthy-birthdayfest-greeting-card | Letterpress greeting card, $6.00; from search results, not visited (search) |
| shop.skirball.org | shopify | https://shop.skirball.org/products/happy-birthday-greeting-card-2 | Happy Birthday greeting card, about $5 to $7; link replaced 2026-12-13 (the old one led to the home page); from search results, not visited (search) |
| shop.kemperart.org | shopify | https://shop.kemperart.org/products/aww-thanks-cat-risograph-thank-you-card | Cat risograph thank-you card, about $6.25; link replaced 2026-12-13 (the old one was a 404); from search results, not visited (search) |
| store.phxart.org | shopify | https://store.phxart.org/products/birthday-banner-letterpress-card | Letterpress card, price unverified; from search results, not visited (search) |
| freshieandzero | shopify | https://freshieandzero.com/products/birthday-greeting-card-happy-birth-month | Greeting card, price unverified; from search results, not visited (search) |
| helenwinnemores | shopify | https://helenwinnemores.com/products/ilee-papergoods-mother-s-day-card-grandma-copy | Greeting card, $6.00; from search results, not visited (search) |
| riflepaperco | shopify | https://riflepaperco.com/products/folk | Birthday card, $6.50; from search results, not visited (search) |
| belleandblush | shopify | https://www.belleandblush.com/products/rifle-paper-co-margaux-birthday-card | Birthday card, about $6; from search results, not visited (search) |
| shop.nyhistory.org | shopify | https://shop.nyhistory.org/products/catisse-icatrus-cat-pin | Enamel pin, $12.50; from search results, not visited (search) |
| shop.icamiami.org | shopify | https://shop.icamiami.org/products/joan-meowro-cat-artist-pin | Enamel pin, price unverified; from search results, not visited (search) |
| doggiedrawings | shopify | https://doggiedrawings.net/products/labrador-pin | Enamel pin, $12.00; from search results, not visited (search) |
| artisans.coop | shopify | https://artisans.coop/products/cat-face-enamel-pin | Enamel pin, price unverified; from search results, not visited (search) |
| shop.besa.org | shopify | https://shop.besa.org/products/enamel-tree-pin | Enamel pin, price unverified; from search results, not visited (search) |
| store.fieldmuseum.org | shopify | https://store.fieldmuseum.org/products/chicago-lettering-works-pin | Pin, price unverified; from search results, not visited (search) |
| shop.americasnationalparks.org | shopify | https://shop.americasnationalparks.org/products/national-park-geek-patch | Embroidered patch, price unverified; from search results, not visited (search) |
| shop.chrysler.org | shopify | https://shop.chrysler.org/products/museum-nerd-holographic-vinyl-sticker | Vinyl sticker, price unverified; from search results, not visited (search) |
| stadiumcustomkicks | shopify | https://stadiumcustomkicks.com/products/stadium-custom-kicks-metallic-sticker | Sticker, $4.00; from search results, not visited (search) |
| beautyhabit | shopify | https://www.beautyhabit.com/collections/candles-home/products/emily-lex-studio-frog-prince-sticker | Vinyl sticker, $4.00; from search results, not visited (search) |
| shop.illinoisstatemuseum.org | shopify | https://shop.illinoisstatemuseum.org/products/sunset-moth-acrylic-charm | Acrylic charm, $10.00; from search results, not visited (search) |
| shop.nmwa.org | shopify | https://shop.nmwa.org/products/keychain-delulu | Keychain, $10.00; from search results, not visited (search) |
| store.cartermuseum.org | shopify | https://store.cartermuseum.org/products/enamel-key-chain-cat | Enamel keychain, $14.99; from search results, not visited (search) |
| littleredhen | shopify | https://www.littleredhen.org/products/keychain-enamel | Enamel keychain, price unverified; from search results, not visited (search) |
| shop.carlemuseum.org | shopify | https://shop.carlemuseum.org/products/bc-pre-01 | Enamel keychain, price unverified; from search results, not visited (search) |
| gouletpens | shopify | https://www.gouletpens.com/products/rhodia-classic-side-staplebound-a5-notebook-black-dot-grid | Notebook, $5.00; from search results, not visited (search) |
| archerandolive | shopify | https://www.archerandolive.com/products/bookshelf-dot-grid-notebook-copy | Notebook, $39.00; from search results, not visited (search) |
| fieldnotesbrand | shopify | https://fieldnotesbrand.com/products/pitch-black-memo-book | Memo book 3-pack, $14.95; from search results, not visited (search) |
| ifixit | shopify | https://www.ifixit.com/products/field-notes-3-pack | Memo book 3-pack, price unverified; from search results, not visited (search) |
| harney.com | shopify | https://www.harney.com/products/taiwan-honey-black | Taiwan Honey Black loose tea, 2 oz tin, $33.00; from search results, not visited (search) |
| novelteatins.com | shopify | https://novelteatins.com/products/bookish-green-tea-lover-loose-leaf-bundle | Green tea loose leaf bundle, $27.95; from search results, not visited (search) |
| wildriverscoffeeco.com | shopify | https://wildriverscoffeeco.com/products/single-origin-colombia-12oz-whole-bean-coffee-1 | Colombia whole bean coffee 12 oz, price unverified; from search results, not visited (search) |
| lehmans.com | shopify | https://www.lehmans.com/products/pure-raw-honey-12-oz | Raw honey 12 oz, price unverified; from search results, not visited (search) |
| morrisandking.com | shopify | https://www.morrisandking.com/products/m-k-south-carolina-honey-12oz | South Carolina honey 12 oz, price unverified; from search results, not visited (search) |
| shop.threesixtyfivecollective.com | shopify | https://shop.threesixtyfivecollective.com/products/wing-dance-apiary-fat-bee-honey | Wildflower honey 12 oz, price unverified; from search results, not visited (search) |
| cabotscandy.com | shopify | https://www.cabotscandy.com/products/1-lb-box-of-assorted-saltwater-taffy | Saltwater taffy 1 lb, $12.95; from search results, not visited (search) |
| cranberrysweets.com | shopify | https://cranberrysweets.com/products/saltwater-taffy-1-lb | Saltwater taffy 1 lb, $10.95; from search results, not visited (search) |
| thecandymaker.com | shopify | https://thecandymaker.com/products/fresh-salt-water-taffy | Salt water taffy 1 lb, $12.98; from search results, not visited (search) |
| 1845meat.com | shopify | https://1845meat.com/products/smoked-1845-peppered-beef-jerky-3-oz-bag-1 | Peppered beef jerky 3 oz, $10.95; from search results, not visited (search) |
| groworganic.com | shopify | https://www.groworganic.com/products/red-habanero-hot-sauce-5-oz-bottle | Habanero hot sauce 5 oz, $9.49; from search results, not visited (search) |
| scovilled.com | shopify | https://scovilled.com/products/torchbearer-all-natural-37-tarnation-hot-sauce | Hot sauce 5 oz, $9.50; from search results, not visited (search) |
| heatonist.com | shopify | https://heatonist.com/products/torchbearer-honey-badger | Hot sauce, price unverified; from search results, not visited (search) |
| heathotsauce.com | shopify | https://heathotsauce.com/collections/onion/products/torchbearer-sultry-sauce | Hot sauce, price unverified; from search results, not visited (search) |
| amishcountrysoapco.com | shopify | https://amishcountrysoapco.com/products/lavender-handmade-bar-soap | Lavender bar soap, $6; from search results, not visited (search) |
| scandaloussoap.com | shopify | https://scandaloussoap.com/products/lavish-lavender-cold-process-soap | Lavender soap bar, price unverified; from search results, not visited (search) |
| weaverleathersupply.com | shopify | https://www.weaverleathersupply.com/products/soy-wax-candle-8-oz | Soy candle 8 oz, price unverified; from search results, not visited (search) |
| candlechemistry.com | shopify | https://candlechemistry.com/products/soy-candles | Soy candle 8 oz, $21.00; from search results, not visited (search) |
| wonderfulscents.com | shopify | https://wonderfulscents.com/products/8-oz-soy-candle-hand-poured-with-cotton-wick-in-glass-status-jar | Soy candle 8 oz, $18.53; from search results, not visited (search) |
| madsportsstuff.com | shopify | https://www.madsportsstuff.com/products/merino-wool-hiking-socks-crew-length | Merino hiking socks, price unverified; from search results, not visited (search) |
| rawganique.com | shopify | https://rawganique.com/products/mountain-hiker-organic-wool-socks-equinox | Organic wool socks, price unverified; from search results, not visited (search) |
| shop.peregrinefund.org | shopify | https://shop.peregrinefund.org/products/clay-mugs | 11 oz stoneware mug, price unverified; from search results, not visited (search) |
| klinewooddesign.com | shopify | https://klinewooddesign.com/products/handmade-wooden-spoons | Wooden spoon, $33.00; from search results, not visited (search) |
| chive.com | shopify | https://chive.com/products/heirloom-tomato-vegetable-seeds-packet | Tomato seed packet, $4.95; from search results, not visited (search) |
| survivalgardenseeds.com | shopify | https://survivalgardenseeds.com/products/10-tomato-collection | Tomato seed collection, price unverified; from search results, not visited (search) |
| trueleafmarket.com | shopify | https://trueleafmarket.com/products/tomato-seeds-heirloom-blend-organic | Tomato seed blend, price unverified; from search results, not visited (search) |
| backtotheroots.com | shopify | https://backtotheroots.com/products/heirloom-tomato-medley | Tomato seed bundle, price unverified; from search results, not visited (search) |
| autumnprairiepumpkins.com | shopify | https://autumnprairiepumpkins.com/products/lavender-lemongrass-soap-handmade-cold-process | Soap bar, price unverified; from search results, not visited (search) |
| mistymountainsoap | woocommerce | https://mistymountainsoap.com/product/cupcake-soap-mini-berry-ridge/ | confirm: passed A's dry run 2026-12-11 (Authorize.Net, Woo Tier 1, $15.90) (regression list) |
| firebrand.marketing | woocommerce | https://www.firebrand.marketing/product/the-icon-sticker/ | confirm: passed A's dry run 2026-12-11 (Woo Tier 1, $3.00) (regression list) |
| intentionboutique | woocommerce | https://intentionboutique.com/product/clover-flower-glossy-sticker/ | fresh (Builder A; link from a web search, $4.44, multi-vendor Woo, has color options) (regression list) |
| jototheworld | woocommerce | https://jototheworld.com/product/music-notes-pillow-cover-crochet-pattern-pdf | Pattern PDF (sibling bought at $5.39). Store API [stripe]; real purchase done (order #58148). Known: MailerLite opt-in pre-ticked (fixed #170) (old-engine list) |
| legendaryletters | woocommerce | https://www.legendaryletters.com/product/classic-tv-genie-valentine/ | $3.00 card. Store API [stripe, ppcp-gateway]; S2 woo-legendary reached the Stripe Payment Element; checkout path /checkout-2/ (old-engine list) |
| strictlymedicinalseeds | woocommerce | https://strictlymedicinalseeds.com/product/squash-yellow-crookneck-packet-of-30-seeds-organic/ | Seed packet. Authorize.Net CIM card inputs in the page (WB strictlymed reached the pay step). Known: selectWoo state left unset (fixed #170); checkout path /che (old-engine list) |
| chocolatenecessities | woocommerce | https://chocolatenecessities.com/shop/jet-fighter/ | Square SDK frame on the product page held "Add to cart" (batch 6; handled in the old navigator) (old-engine list) |
| mercantile.wordpress.org | woocommerce | https://mercantile.wordpress.org/product/wapuu-pin/ | Wapuu pin, $4.00; link replaced 2026-12-13 (the old item redirected to its category); from search results, not visited (search) |
| taooftea.com | woocommerce | https://taooftea.com/product/lychee/ | Loose leaf tea 4 oz tin, price unverified; from search results, not visited (search) |
| favatea.com | woocommerce | https://favatea.com/product/wellbeing-herbal-tea/ | Herbal loose tea, price unverified; from search results, not visited (search) |
| cacticoffeeroasters.com | woocommerce | https://www.cacticoffeeroasters.com/product/12oz-bag-whole-bean/ | Whole bean coffee 12 oz, $21.00; from search results, not visited (search) |
| buffalobillfoldcompany.com | woocommerce | https://buffalobillfoldcompany.com/shop/buffalo-wool-socks/ | Bison wool socks, price unverified; from search results, not visited (search) |
| mountaincrestgardens | bigcommerce | https://mountaincrestgardens.com/chick-charms-gold-nugget-plug/ | survey (Tier 2) (regression list) |
| carsondellosa | bigcommerce | https://www.carsondellosa.com/145387--seasonal-145387/ | fresh (web search; BigCommerce per the old engine's notes) (regression list) |
| group | bigcommerce | https://www.group.com/product/akeelah-and-the-bee-movie-night-pdf-download/9780764497612/ | $2.99 PDF. Cybersource card fields; real purchase done (Tomer confirmed) (old-engine list) |
| kristenallredmusic | bigcommerce | https://kristenallredmusic.com/solfeggietto-cpe-bach-intermediate-piano/ | $1.00 sheet music PDF. Braintree hosted fields; real purchase reached the card, refused by the processor (card suspected). Short product page (the wall check's  (old-engine list) |
| pinupsforvets | bigcommerce | https://pinupsforvets.mybigcommerce.com/pin-ups-for-vets-logo-bumper-sticker/ | Bumper sticker, $5.99; from search results, not visited (search) |
| sarasota-art-museum-shop | bigcommerce | https://sarasota-art-museum-shop.mybigcommerce.com/ai-weiwei-finger-up-mug/ | Mug, $20.00; from search results, not visited (search) |
| lulubelles | bigcommerce | https://lulubelles.mybigcommerce.com/aqua-de-soi-9oz-soy-candle-in-tin-pura-vida/ | Soy candle tin, $15.00; from search results, not visited (search) |
| kitchentablesac | bigcommerce | https://kitchentablesac.mybigcommerce.com/monstera-leaf-enamel-pin/ | Enamel pin, $10.00; from search results, not visited (search) |
| flicker-flair-llc7 | bigcommerce | https://flicker-flair-llc7.mybigcommerce.com/soy-candles/f-f-210g-soy-candle/clean-210g-soy-candle/ | Soy candle, $22.00; from search results, not visited (search) |
| discoverwebstore | bigcommerce | https://discoverwebstore.mybigcommerce.com/greeting-card-care-package-set/ | Greeting card set, $7.00; from search results, not visited (search) |
| fun-store | bigcommerce | https://fun-store.mybigcommerce.com/enamel-brain-pin/ | Enamel pin, $7.50; from search results, not visited (search) |
| tuckerstore | bigcommerce | https://tuckerstore.mybigcommerce.com/tucker-hibbert-team-68-enamel-pin/ | Enamel pin, $2.00; from search results, not visited (search) |
| planesoffame | bigcommerce | https://planesoffame.mybigcommerce.com/spitfire-socks/ | Socks, $5.00; from search results, not visited (search) |
| westernpacificstore | bigcommerce | https://westernpacificstore.mybigcommerce.com/western-pacific-embroidered-patch/ | Patch, $4.95; from search results, not visited (search) |
| tbird-clothing-co | bigcommerce | https://tbird-clothing-co.mybigcommerce.com/sockwell-compression-socks/ | Merino socks, $38 to $42; from search results, not visited (search) |
| aboverubiesbookstore | bigcommerce | https://aboverubiesbookstore.mybigcommerce.com/encouraging-magnets/ | Magnet, $3.00; from search results, not visited (search) |
| way-fruit-farm3 | bigcommerce | https://way-fruit-farm3.mybigcommerce.com/gardners-candies-chocolate-bar/ | Chocolate bar, price unverified; from search results, not visited (search) |
| one-stop-anime | bigcommerce | https://one-stop-anime.mybigcommerce.com/candy-bar-hersheys-milk-chocolate-with-almonds/ | Candy bar, price unverified; from search results, not visited (search) |
| alaska-geographic | bigcommerce | https://alaska-geographic.mybigcommerce.com/matted-print-8x10-glutton-puffin-megan-genevieve/ | Matted print, $20 to $25; from search results, not visited (search) |
| bettylupaperie | squarespace | https://www.bettylupaperie.com/embellishments/p/wedding-detail-cards | gate 3; both engines lose their way (regression list) |
| relicblade | squarespace | https://www.relicblade.com/shop/p/gear-cards | confirm after rest: Squarespace fast path held at step 3 on 2026-12-11 (Stripe Address Element fill since added); the old walk reached the pay step (regression list) |
| thenoblepaperie | squarespace | https://www.thenoblepaperie.com/shop/p/shop-small-vinyl-sticker | fresh (Builder A) (regression list) |
| myhappyrose | squarespace | https://www.myhappyrose.com/shop/p/clearify-inhaler | fresh (Builder A) (regression list) |
| shopgocozy | squarespace | https://www.shopgocozy.com/wallpaperandart/p/sweet-cherry-pie-desktop-wallpaper | $0.75 wallpaper (digital). S2 sq-gocozy: Stripe Payment + Address Element. Known: card before review (PRD-0026); "Incomplete phone number" in billing (old-engine list) |
| nameart | squarespace | https://www.nameart.com/shop/p/letter-alphabet-art-digital-bw-h10 | $0.99 download. S2 sq-nameart (Stripe). Known: CONTINUE with empty card boxes; review page after the card (old-engine list) |
| notespiremusic | squarespace | https://www.notespiremusic.com/store-2/p/square-vinyl-stickers | Vinyl stickers, price unverified; from search results, not visited (search) |
| diynamics.ucla.edu | squarespace | https://diynamics.ucla.edu/store/p/diynamics-stickers-vinyl-decals | Vinyl decals, from $2.00; from search results, not visited (search) |
| hydrascapestickers | wix | https://www.hydrascapestickers.com/product-page/grand-canyon-miniscape | gate 3 (regression list) |
| houseofsuppliez | wix | https://www.houseofsuppliez.com/product-page/acrylic-powder-20 | gate 3 (regression list) |
| styledwithstrength | wix | https://www.styledwithstrength.org/product-page/shop-small-yall-sticker-women-small-business-stickers | fresh (Builder A) (regression list) |
| mamadragons | wix | https://www.mamadragons.org/product-page/die-cut-sneakers-stickers | fresh (web search result) (regression list) |
| abridgeclub | wix | https://www.abridgeclub.com/product-page/a-bee-is-buzzing-mp3-download | $1.49 MP3. Wix Payments (cashier-pci.wixapps.net); real purchase charged (worker said "unclear: GATEWAY TIMEOUT"). Known: required phone (fixed #175); /cart fro (old-engine list) |
| rebeccaink | wix | https://www.rebeccaink.com/product-page/lion | $2.00 coloring page (digital). Known: a guessed /cart and go_back timed out (SB rebeccaink); follow the side cart's own link (old-engine list) |
| hammerstep.wixsite.com | wix | https://hammerstep.wixsite.com/hammerstep-2016/product-page/og-hammerstep-sticker | Bumper sticker, $1.99; from search results, not visited (search) |
| mkturner.wixsite.com | wix | https://mkturner.wixsite.com/yhtm/product-page/butt-emote-sticker | Die-cut sticker, $2; from search results, not visited (search) |
| raeandesigns.wixsite.com | wix | https://raeandesigns.wixsite.com/raeandesigns-new/product-page/alef-bet-baby-blocks-greeting-card | Greeting card, $4.99; from search results, not visited (search) |
| archerwoodsllc.wixsite.com | wix | https://archerwoodsllc.wixsite.com/my-site/product-page/ratty-birthday-greeting-card-5-x-7-envelope-included | Greeting card, $4.00; from search results, not visited (search) |
| happytutu24.wixsite.com | wix | https://happytutu24.wixsite.com/rhonda-hull/product-page/illuminated-calligraphy-assorted-quote-greeting-cards-set-of-10 | Greeting cards set of 10, $11.99; from search results, not visited (search) |
| michaelajerabek.wixsite.com | wix | https://michaelajerabek.wixsite.com/my-site/product-page/floral-handcrafted-soap-bars | Soap bars, price unverified; from search results, not visited (search) |
| beauty2yourdoor.wixsite.com | wix | https://beauty2yourdoor.wixsite.com/website/product-page/soap-bars-aromatherapy | Soap bars, price unverified; from search results, not visited (search) |
| ladyandthecarpenter | ecwid | https://www.ladyandthecarpenter.com/store/KQC-Bumper-Stickers-p708820194 | Bumper sticker. R1 pressed through bag and "Go to Checkout"; checkout /store/checkout/{delivery,payment} (old-engine list) |
| cabinfeveralaska | ecwid | https://www.cabinfeveralaska.com/store/Alaska-Fireweed-Wildflower-Seed-Packet-p868772853 | Seed packet. Known: pickup option needs a date; choose shipping (old-engine list) |
| bethbryan | ecwid | https://bethbryan.com/2024/10/free-outlander-premiere-party-invitations-printables/Let-it-Snow-Free-Christmas-Printable-p160516255 | $1.00 printable, Ecwid inside a WordPress post (Stripe). Known: the walk left the widget for the post's links (scope to the widget) (old-engine list) |
| swordfernstudios.company.site | ecwid | https://swordfernstudios.company.site/Tree-Frog-Sticker-Mushroom-Sticker-Vinyl-Waterproof-p644464824 | Vinyl sticker, $3.00; from search results, not visited (search) |
| creatingwithd.company.site | ecwid | https://creatingwithd.company.site/products/Vinyl-Waterproof-Stickers-p397542272 | Vinyl sticker, $2.50; from search results, not visited (search) |
| emperorsoasis.company.site | ecwid | https://emperorsoasis.company.site/products/Goat-Milk-Sea-Moss-Soap-Bar-p617282824 | Soap bar, price unverified; from search results, not visited (search) |
| mlbfarmstore.company.site | ecwid | https://mlbfarmstore.company.site/products/Creamy-Goat-Milk-Soap-p391492409 | Goat milk soap, price unverified; from search results, not visited (search) |
| precioussudz.company.site | ecwid | https://precioussudz.company.site/Goatmilk-Soap-p258117848 | Goat milk soap, $6.97; from search results, not visited (search) |
| thefloridaroom.company.site | ecwid | https://thefloridaroom.company.site/products/Lemon-Little-Notes-p686649216 | Notecards, price unverified; from search results, not visited (search) |
| lucky777cat333.company.site | ecwid | https://lucky777cat333.company.site/NobleWorks-Cute-Good-Luck-Card-with-Envelope-Lucky-Stationery-Card-Lots-of-Luck-C7357GLG-p511736927 | Greeting card, price unverified; from search results, not visited (search) |
| aig | gumroad | https://aig.gumroad.com/l/styles | $1.00 styles pack. S2 gum-aig reached the phone. Known: reCAPTCHA Enterprise frames at the pay step; Link save ticked (untick, #155/#161) (old-engine list) |
| ngdesign | gumroad | https://ngdesign.gumroad.com/l/gradientwallpapers | Digital (up to $10). R1 reached approval (old-engine list) |
| kimmyw | gumroad | https://kimmyw.gumroad.com/l/pokemonstickers | Digital stickers (up to $10). Reached approval (digital agent findings) (old-engine list) |
| handmadeselling.gumroad.com | gumroad | https://handmadeselling.gumroad.com/l/pmydrm | Printable sticker pack (digital), price unverified; from search results, not visited (search) |
| q1store.gumroad.com | gumroad | https://q1store.gumroad.com/l/Stickersflores | Printable stickers (digital), price unverified; from search results, not visited (search) |
| cardmik.gumroad.com | gumroad | https://cardmik.gumroad.com/l/pixelartdigitalandprintablestickers | Printable stickers (digital), price unverified; from search results, not visited (search) |
| kellyscreations.gumroad.com | gumroad | https://kellyscreations.gumroad.com/l/KevinPlansPrintable | Planner stickers PDF, price unverified; from search results, not visited (search) |
| aestheticallypleasing | lemonsqueezy | https://aestheticallypleasing.lemonsqueezy.com/checkout/buy/8e0ffbd8-9296-484f-8dcf-07e0d04769a1 | $0.99 digital. S2 ls-aesthetic reached the phone. Known: state empty and Pay disabled in every field record (old-engine list) |
| capturedforyou | lemonsqueezy | https://capturedforyou.lemonsqueezy.com/checkout/buy/93b1d70b-2529-4ed7-bafe-722752a680ae | $1.00 digital. S2 ls-subway reached the phone. Known: as above (old-engine list) |
| theembeddedrustacean | lemonsqueezy | https://theembeddedrustacean.lemonsqueezy.com/checkout/buy/d4455eaa-c85c-4afd-9e22-e1020490e051 | Digital (up to $20). R1 reached approval (old-engine list) |
| ghostlyowl-book | stripe-hosted | https://buy.stripe.com/7sI4ih54rgmB9nWdQS | $5.95 book PDF (price from the seller's page). Payment Link (old-engine list) |
| ghostlyowl-audio | stripe-hosted | https://buy.stripe.com/7sI9CB9kH4DT6bKcMP | $9.95 audio download. Payment Link (old-engine list) |
| drelizabethrodgers | stripe-hosted | https://buy.stripe.com/4gwaIecvBfJo7Oo5kk | Health eBook (up to $30). Marked unverified in the old file: price not confirmed (old-engine list) |
| allbirds | shopify | https://www.allbirds.com/products/anytime-ankle-sock | Anytime ankle sock (apparel); from search results, not visited (search, batch 1) |
| wildone | shopify | https://wildone.com/products/poop-bag-carrier | Poop bag carrier, about $9 to $12 (pets); from search results, not visited (search, batch 1) |
| flybyjing | shopify | https://flybyjing.com/products/chengdu-crunch | Xtra Crunchy chili crisp 6oz (food); from search results, not visited (search, batch 1) |
| peakdesign | shopify | https://www.peakdesign.com/products/anchor-4-pack | Anchor 4-pack, $14.95 (electronics accessories); from search results, not visited (search, batch 1) |
| bombas | shopify | https://bombas.com/products/womens-tri-block-ankle-sock | Tri-Block ankle sock, $14.50 (apparel); from search results, not visited (search, batch 1) |
| graza | shopify | https://www.graza.co/products/drizzle | Drizzle olive oil 500 mL, about $21 (food); from search results, not visited (search, batch 1) |
| colourpop | shopify | https://colourpop.com/products/say-i-do | Pressed powder shadow single, about $5 (beauty); from search results, not visited (search, batch 1) |
| onyxcoffeelab | shopify | https://onyxcoffeelab.com/products/southern-weather | Southern Weather 10oz, $21.50 (coffee; one-time bag, not the subscription); from search results, not visited (search, batch 1) |
| blueland | shopify | https://www.blueland.com/products/hand-soap-sets | Hand soap starter set, about $18 (home); from search results, not visited (search, batch 1) |
| nomadgoods | shopify | https://nomadgoods.com/products/cable-usb-c-kevlar-white-1-5m | USB-C cable 1.5m, $27 (electronics accessories); from search results, not visited (search, batch 1) |
| tower28beauty | shopify | https://www.tower28beauty.com/products/shine-on-lip-gloss-jelly | ShineOn lip jelly, $16 (beauty); from search results, not visited (search, batch 1) |
| summerfridays | shopify | https://summerfridays.com/products/lip-butter-balm | Lip butter balm, $24 one-time (beauty); from search results, not visited (search, batch 1) |
| kosas | shopify | https://kosas.com/products/wet-lip-oil-gloss | Wet lip oil gloss, $25 (beauty); from search results, not visited (search, batch 1) |
| eatfishwife | shopify | https://eatfishwife.com/products/new-smoked-atlantic-salmon-3-pack | Smoked salmon 3-pack, $33 (food); from search results, not visited (search, batch 1) |
| parachutehome | shopify | https://parachutehome.com/products/waffle-towels-terra | Waffle towel, $9 to $15 final sale (home); from search results, not visited (search, batch 1) |
| gymshark | shopify | https://www.gymshark.com/products/gymshark-crew-socks-3pk-socks-brown-aw26 | Crew socks 3-pack, $16 (apparel); from search results, not visited (search, batch 1) |
| melissaanddoug | shopify | https://www.melissaanddoug.com/products/farm-chunky-puzzle-8-pieces | Farm chunky puzzle, about $10 to $25 (toys); from search results, not visited (search, batch 1) |
| earthrated | shopify | https://www.earthrated.com/products/bag-refills | Poop bag refill rolls, $7.99 (pets); from search results, not visited (search, batch 1) |
| lacolombe | shopify | https://www.lacolombe.com/products/nizza | Nizza 12oz bag, $16 (coffee; one-time, not the subscription); from search results, not visited (search, batch 1) |
| vervecoffee | shopify | https://www.vervecoffee.com/products/streetlevel | Streetlevel 12oz, about $22 (coffee; one-time); from search results, not visited (search, batch 1) |
| stumptowncoffee | shopify | https://www.stumptowncoffee.com/products/hair-bender | Hair Bender 12oz, $19 (coffee; one-time); from search results, not visited (search, batch 1) |
| strandbooks | custom | https://www.strandbooks.com/tote-bag-navy-9789112331929.html | Navy tote, $24.95 (books); platform guess: custom (.html paths), Tier 2; from search results, not visited (search, batch 1) |
| satechi | shopify | https://satechi.net/products/usb-c-to-usb-3-0-adapter-cable/Z2lkOi8vc2hvcGlmeS9Qcm9kdWN0VmFyaWFudC8zMjk3NjEwNTQzOTMyMA== | USB-C to USB 3.0 adapter cable, $14.99 (electronics accessories); headless Shopify link shape; from search results, not visited (search, batch 1) |
| nativeunion | shopify | https://www.nativeunion.com/products/belt-cable-usb-c-to-usb-c | Belt cable USB-C, $19.99 (electronics accessories); from search results, not visited (search, batch 1) |
| fablepets | shopify | https://fablepets.com/products/signature-leash | Signature leash, $49 (pets); from search results, not visited (search, batch 1) |
| fatbraintoys | custom | https://www.fatbraintoys.com/toy_companies/fat_brain_toy_co/playtab_modular_sensory_activity_board_for_babies_and_toddlers.cfm | PlayTab, about $10 (toys); platform guess: custom (.cfm), Tier 2; from search results, not visited (search, batch 1) |
| greatjonesgoods | shopify | https://greatjonesgoods.com/products/great-whisk | Great Whisk, about $20 (home, kitchen); from search results, not visited (search, batch 1) |
| omsom | shopify | https://omsom.com/products/japanese-yuzu-miso-glaze-starter-3-pack | Yuzu miso glaze 3-pack (food); from search results, not visited (search, batch 1) |
| kyliecosmetics | shopify | https://kyliecosmetics.com/products/matte-lip-kit | Matte lip kit, $35 (beauty); from search results, not visited (search, batch 1) |
| outdoorvoices | shopify | https://www.outdoorvoices.com/products/ov-club-crew-sock-3-pack | Club crew sock 3-pack, $19.99 (apparel); from search results, not visited (search, batch 1) |
| meundies | shopify | https://www.meundies.com/products/supima-cotton-ankle-socks | Ankle socks, about $14 (apparel); from search results, not visited (search, batch 1) |
| bellroy | custom | https://bellroy.com/products/key-cover | Key cover (accessories); platform guess: custom, Tier 2; from search results, not visited (search, batch 1) |
| anker | shopify | https://www.anker.com/products/a2724 | PowerDrive III Duo USB-C car charger, $19.99 (electronics accessories); from search results, not visited (search, batch 1) |
| blackriflecoffee | shopify | https://www.blackriflecoffee.com/products/organic-coffee | Organic coffee 12oz whole bean (coffee; one-time); from search results, not visited (search, batch 1) |
| skullcandy | shopify | https://www.skullcandy.com/products/jib-usb-c | Jib USB-C wired earbuds, about $10 to $15 (electronics accessories); from search results, not visited (search, batch 1) |
| powells | custom | https://www.powells.com/apparel/powells-kitty-of-books-canvas-tote-bag-1110000377742 | Kitty of Books tote, $28 (books); platform guess: custom, Tier 2; from search results, not visited (search, batch 1) |
| uncommongoods | custom | https://www.uncommongoods.com/product/classic-literature-mug | Classic literature mug, $18 (home, gifts); platform guess: custom, Tier 2; from search results, not visited (search, batch 1) |
| camelbak | salesforce | https://www.camelbak.com/product/chute-mag-20oz-bottle-with-tritan%E2%84%A2-renew/CB-2471.html | Chute Mag 20oz bottle (home, outdoors); platform guess: Salesforce Commerce Cloud (.html, dwvar), Tier 2; from search results, not visited (search, batch 1) |
| crayola | custom | https://www.crayola.com/products/crayons/crayons-8-count-523008 | 8-count crayons (toys); platform guess: custom, Tier 2; from search results, not visited (search, batch 2) |
| magnatiles | shopify | https://magnatiles.com/products/micromags-travel-set | microMAGS 26-piece travel set, $19.99 (toys); from search results, not visited (search, batch 2) |
| ruffwear | shopify | https://ruffwear.com/products/trail-runner-bowl | Trail Runner bowl, $19.99 (pets); from search results, not visited (search, batch 2) |
| westpaw | shopify | https://www.westpaw.com/products/drifty-dog-toy | Drifty dog toy, about $10 to $30 (pets); from search results, not visited (search, batch 2) |
| thamesandkosmos | shopify | https://thamesandkosmos.com/products/magnetic-science | Magnetic Science kit, $24.95 (toys); from search results, not visited (search, batch 2) |
| mrsmeyers | shopify | https://mrsmeyers.com/products/liquid-hand-soap-peppermint | Peppermint hand soap, $5.29 (home); from search results, not visited (search, batch 2) |
| lush | custom | https://www.lush.com/us/en_us/p/big-blue-bath-bomb | Big Blue bath bomb, $6.50 (beauty); platform guess: custom, Tier 2; from search results, not visited (search, batch 2) |
| containerstore | custom | https://www.containerstore.com/s/closet/closet-drawer-organizers/32-compartment-drawer-organizer/12d?productId=10000146 | 32-compartment drawer organizer, about $11 to $15 (home); platform guess: custom, Tier 2; from search results, not visited (search, batch 2) |
| surlatable | salesforce | https://www.surlatable.com/product/sur-la-table-pasta-kitchen-towel/7896541 | Pasta kitchen towel, about $14 to $20 (home); platform guess: Salesforce Commerce Cloud, Tier 2; from search results, not visited (search, batch 2) |
| bathandbodyworks | custom | https://www.bathandbodyworks.com/p/fresh-balsam-single-wick-candle-028033961 | Single wick candle, about $15 to $17 (home); platform guess: custom, Tier 2; from search results, not visited (search, batch 2) |
| michaels | custom | https://www.michaels.com/product/acrylic-paint-24-piece-set-by-craft-smart-10518563 | Craft Smart 24-piece acrylic paint set, about $14.49 (crafts); platform guess: custom, Tier 2; from search results, not visited (search, batch 2) |
| dickblick | custom | https://www.dickblick.com/products/blick-studio-hardbound-sketchbook/ | Studio hardbound sketchbook, about $11 (crafts, books); platform guess: custom, Tier 2; from search results, not visited (search, batch 2) |
| thespicehouse | shopify | https://www.thespicehouse.com/products/sumac | Sumac 2.4 oz jar, $9.99 (food); from search results, not visited (search, batch 2) |
| kingarthurbaking | custom | https://shop.kingarthurbaking.com/items/bread-flour | Bread flour, $6.95 (food); platform guess: custom, Tier 2; from search results, not visited (search, batch 2) |
| mooreandgiles | bigcommerce | https://mooreandgiles.com/leather-tassel-keychain/ | Leather tassel keychain (accessories); platform guess: BigCommerce (a BigCommerce award finalist; root-slug links); from search results, not visited (search, batch 2) |
| saddlebackleather | bigcommerce | https://saddlebackleather.com/leather-keychain-colorado-rockies/ | Leather keychain, about $15 to $25 (accessories); platform guess: BigCommerce (named in BigCommerce's brand roundup; root-slug links); from search results, not visited (search, batch 2) |
| mizunousa | bigcommerce | https://www.mizunousa.com/product/baseball-performance-otc-sock/370230 | Performance OTC baseball sock, $15 (apparel, sports); platform guess: BigCommerce (2026 award winner), headless link shape, may run as Tier 2; from search results, not visited (search, batch 2) |
| lammes | shopify | https://lammes.com/products/texas-chewie%C2%AE-pecan-pralines | Texas Chewie pralines 6 oz, $26.95 (food, candy); search shows both Shopify and BigCommerce links, Shopify guessed from this one; from search results, not visited (search, batch 2) |
| natori | shopify | https://www.natori.com/products/congo-robe-black | Congo robe, about $58 (apparel); from search results, not visited (search, batch 2) |
| muji.us | shopify | https://www.muji.us/products/compact-fountain-pen-nbf4cc4s | Compact fountain pen, $18.90 (stationery, home); from search results, not visited (search, batch 2) |
| scrubdaddy | woocommerce | https://scrubdaddy.com/product/scrub-daddy-original/ | Original sponge, $3.99 (home); on the WooCommerce US showcase; from search results, not visited (search, batch 2) |
| cariboucoffee | woocommerce | https://www.cariboucoffee.com/product/caribou-blend/ | Caribou Blend bag, about $8 to $18 (coffee; one-time); platform guess: WooCommerce (US showcase, /product/ links); from search results, not visited (search, batch 2) |
| auntfannies | woocommerce | https://auntfannies.com/product/glass-window-vinegar-wash/ | Glass and window cleaner, $11.99 (home); on the WooCommerce US showcase; from search results, not visited (search, batch 2) |
| sidewalkdog | woocommerce | https://www.sidewalkdog.com/shop/mn-dog-hoodie/ | MN Dog hoodie (pets, apparel); on the WooCommerce US showcase; from search results, not visited (search, batch 2) |
| chia | woocommerce | https://chia.com/products/classic-kitten-chia-pet | Classic Kitten Chia Pet, $22.99 (toys, home); platform guess: WooCommerce (on its showcase; a WooCommerce cart parameter in search links) though links look Shopify-shaped; from search results, not visited (search, batch 2) |
| coalandcanary | wix | https://www.coalandcanary.com/product-page/basic-b-1 | Basic B unscented candle, about $40 (home); named among Wix store examples; from search results, not visited (search, batch 2) |
| hiddenvalley | custom | https://www.hiddenvalley.com/ranch-shop/accessories/hidden-valley-ranch-mug/ | Ranch mug, $15 (home, gifts); platform guess: custom, Tier 2; from search results, not visited (search, batch 2) |
| roosterbrother | woocommerce | https://www.roosterbrother.com/product/espresso/ | Espresso blend 1 lb, $21 (coffee; one-time); on the WooCommerce US showcase; from search results, not visited (search, batch 3) |
| jococups | woocommerce | https://jococups.com/usa/product/6oz-utility-joco-cup/ | Utility 6oz glass cup, $22 (home); on the WooCommerce showcase, US storefront; from search results, not visited (search, batch 3) |
| tylerstx | bigcommerce | https://www.tylerstx.com/tyler-s-texas-embroidered-cap/ | Texas embroidered cap, $24.99 (apparel); a BigCommerce case study; from search results, not visited (search, batch 3) |
| ascolour | bigcommerce | https://ascolour.com/staple-tee-5001/ | Staple tee, $20 US (apparel); a BigCommerce case study; from search results, not visited (search, batch 3) |
| jennifertaylorhome | bigcommerce | https://www.jennifertaylorhome.com/luna-12-round-sphere-accent-ball-throw-pillow-fawn-brown/ | Luna round pillow, about $49 (home); named in BigCommerce's home and garden examples; from search results, not visited (search, batch 3) |
| jeffdunham | woocommerce | https://secure.jeffdunham.com/product/jeff-dunham-unhinged-in-hollywood-tee/ | Unhinged in Hollywood tee, $30 (apparel); on the WooCommerce showcase; from search results, not visited (search, batch 3) |
| booksamillion | custom | https://www.booksamillion.com/p/Books-Million-Canvas-Tote-Bag/Books-A-Million/F9781532567179 | Canvas tote, $19.99 (books); platform guess: custom, Tier 2; from search results, not visited (search, batch 3) |
| petco | custom | https://www.petco.com/shop/en/petcostore/product/petco-puffin-plush-dog-toy | Puffin plush dog toy (pets); platform guess: custom, Tier 2; from search results, not visited (search, batch 3) |
| belkin | salesforce | https://www.belkin.com/p/usb-c-to-usb-c-cable/P-CAB003.html | USB-C cable 1m, $14.99 (electronics accessories); platform guess: Salesforce Commerce Cloud (.html), Tier 2; from search results, not visited (search, batch 3) |
| hpb | custom | https://hpb.com/products/let-s-hang-and-read-book-sloth-tote-bag-704907497948 | Book sloth tote (books); platform guess: custom, Tier 2; from search results, not visited (search, batch 3) |
| outofprint | shopify | https://outofprint.com/products/pride-and-prejudice-puffin-in-bloom-tote-bag | Pride and Prejudice tote (books); from search results, not visited (search, batch 3) |
| chroniclebooks | shopify | https://www.chroniclebooks.com/products/classic-cookbooks | Classic Cookbooks 1000-piece puzzle, $18.95 (books, toys); from search results, not visited (search, batch 3) |
| penguinrandomhouse | custom | https://www.penguinrandomhouse.com/books/798795/paddington-bear-tote-bag-by-out-of-print/ | Paddington tote, $22 (books); platform guess: custom, Tier 2; from search results, not visited (search, batch 3) |
| kongcompany | bigcommerce | https://www.kongcompany.com/kong-classic/ | KONG Classic, about $8 to $26 by size (pets); platform guess: BigCommerce (root-slug links), may run as Tier 2; from search results, not visited (search, batch 3) |
| popsockets | salesforce | https://www.popsockets.com/en-us/p/grips/clear-%E2%80%94-adhesive-popgrip/805136.html | Clear adhesive PopGrip, about $10 (electronics accessories); platform guess: Salesforce Commerce Cloud (.html), Tier 2; from search results, not visited (search, batch 3) |
| burtsbees | custom | https://www.burtsbees.com/product/honey-lip-balm/ | Honey lip balm, $3.99 (beauty); platform guess: custom, Tier 2; from search results, not visited (search, batch 3) |
| elfcosmetics | shopify | https://www.elfcosmetics.com/products/glow-reviver-lip-oil | Glow Reviver lip oil, $9 (beauty); from search results, not visited (search, batch 3) |
| yankeecandle | custom | https://www.yankeecandle.com/product/lavender-vanilla/_/R-1152884 | Samplers votive, about $1 to $2 (home); platform guess: custom (Oracle-style links), Tier 2; from search results, not visited (search, batch 3) |
| carhartt | salesforce | https://www.carhartt.com/product/A205/knit-beanie | Knit logo patch beanie, $19.99 (apparel); platform guess: Salesforce Commerce Cloud, Tier 2; from search results, not visited (search, batch 3) |
| hydroflask | salesforce | https://www.hydroflask.com/standard-mouth-flex-straw-cap | Standard mouth flex straw cap, about $15 (home); platform guess: Salesforce Commerce Cloud, Tier 2; from search results, not visited (search, batch 3) |
| columbia | salesforce | https://www.columbia.com/p/sweater-weather-pom-beanie-2010971.html | Sweater Weather pom beanie (apparel); platform guess: Salesforce Commerce Cloud (.html), Tier 2; from search results, not visited (search, batch 3) |
| squishmallows | woocommerce | https://squishmallows.com/product/cameron-cam/ | Cameron Cat 8 inch, $14.99 (toys); platform guess: WooCommerce (/product/ links); from search results, not visited (search, batch 3) |
| stanley1913 | shopify | https://www.stanley1913.com/products/quencher-h2o-flowstate-tumbler-lid-40-oz | FlowState replacement lid 40 oz, $10 (home); from search results, not visited (search, batch 3) |
| originalshavecompany | woocommerce | https://originalshavecompany.com/shop/shaving-products/shaving-soap/col-conk-lime-shave-soap/ | Col Conk lime shave soap (beauty, grooming); on the WooCommerce US showcase; from search results, not visited (search, batch 4) |
| mahalo.care | woocommerce | https://mahalo.care/shop/mahalo-balm/ | Mahalo balm 15ml, $42 (beauty; Hawaii); WooCommerce per its showcase listing; from search results, not visited (search, batch 4) |
| eephusleague | woocommerce | https://eephusleague.com/product/the-halfliner/ | HalfLiner baseball scorebook (books, sports); on the WooCommerce showcase; from search results, not visited (search, batch 4) |
| mikasasports | woocommerce | https://mikasasports.com/shop/indoor-volleyball/v1-5w/ | V1.5W mini volleyball, $14.99 (toys, sports); on the WooCommerce US showcase; from search results, not visited (search, batch 4) |
| shop.massaudubon.org | bigcommerce | https://shop.massaudubon.org/honeybee-kissed-lip-soother | Honeybee lip soother, $12, was out of stock in the snippet (beauty; museum shop); platform guess: BigCommerce (root-slug links); from search results, not visited (search, batch 4) |
| shop.shsmo.org | bigcommerce | https://shop.shsmo.org/wildflower-honey-lip-balm-by-messner-bee-farm/ | Wildflower honey lip balm, $5.50 (beauty; museum shop); platform guess: BigCommerce (root-slug links); from search results, not visited (search, batch 4) |
| shop.ncbg.unc.edu | woocommerce | https://shop.ncbg.unc.edu/product/honey-lip-balm/ | Honey lip balm (beauty; botanical garden shop); platform guess: WooCommerce (/product/ links); from search results, not visited (search, batch 4) |
| okeeffemuseum | woocommerce | https://www.okeeffemuseum.org/product/bear-lake-nm-bookmark/ | Bear Lake bookmark, $6.95 (books, museum shop); platform guess: WooCommerce (/product/ and product-tag links); from search results, not visited (search, batch 4) |
| portersquarebooks | custom | https://portersquarebooks.com/product/2026-indepedent-bookstore-day-tote-bag | Independent Bookstore Day tote, $17.99 (books; indie bookstore); platform guess: custom (IndieCommerce-style), Tier 2; from search results, not visited (search, batch 4) |
| dandelionbookshop | square | https://www.dandelionbookshop.com/items/m9gkche71s9ujhxz/chicago-indie-bookstore-tote | Chicago indie bookstore tote, $23.99 (books; indie bookstore); platform guess: Square Online (/items/ links), Tier 2; from search results, not visited (search, batch 4) |
| crocs | salesforce | https://www.crocs.com/p/letter-a/10006994.html | Letter A Jibbitz charm, about $2 to $7 (accessories); platform guess: Salesforce Commerce Cloud (.html), Tier 2; from search results, not visited (search, batch 4) |
| lodgecastiron | shopify | https://www.lodgecastiron.com/products/scraper-combo | Pan scraper 2-pack, $6.95 (home, kitchen); from search results, not visited (search, batch 4) |
| oxo | custom | https://www.oxo.com/oxo-good-grips-scoop-and-smash-avocado-tool.html | Scoop and smash avocado tool, $12.99 (home, kitchen); platform guess: custom (.html), Tier 2; from search results, not visited (search, batch 4) |
| verabradley | shopify | https://verabradley.com/products/zip-card-pouch-lanyard-5232321372 | Zip card pouch lanyard, about $21 (accessories); from search results, not visited (search, batch 4) |
| lecreuset | salesforce | https://www.lecreuset.com/signature-silicone-medium-spatula/42073.html | Signature silicone medium spatula, about $19 (home, kitchen); platform guess: Salesforce Commerce Cloud (.html), Tier 2; from search results, not visited (search, batch 4) |
| williams-sonoma | custom | https://www.williams-sonoma.com/products/open-kitchen-by-williams-sonoma-stainless-steel-spatula/ | Open Kitchen stainless spatula, about $14.95 (home, kitchen); platform guess: custom, Tier 2; from search results, not visited (search, batch 4) |
| petsmart | salesforce | https://www.petsmart.com/cat/toys/interactive-and-electronic/kong-kitty-kong-cat-toy---treat-dispensing-76672.html | Kitty KONG cat toy, $5.99 (pets); platform guess: Salesforce Commerce Cloud (.html), Tier 2; from search results, not visited (search, batch 4) |
| ulta | custom | https://www.ulta.com/p/lip-therapy-lip-balm-pimprod2048307?sku=2633486 | Vaseline Lip Therapy, $4.99 (beauty); platform guess: custom, Tier 2; from search results, not visited (search, batch 4) |
| clinique | custom | https://www.clinique.com/products/chubby-stick-moisturizing-lip-color-balm | Chubby Stick lip balm, $26 (beauty); platform guess: custom, Tier 2; from search results, not visited (search, batch 4) |
| store.history.idaho.gov | custom | https://store.history.idaho.gov/GiftShopItem.aspx?I=2218 | Idaho State Museum magnet, about $3 (museum shop); platform guess: custom (ASP.NET), Tier 2; from search results, not visited (search, batch 5) |
| shop.detroithistorical.org | shopify | https://shop.detroithistorical.org/products/old-school-set-of-5-magnets | Set of 5 magnets, $25 (museum shop); from search results, not visited (search, batch 5) |
| shop.heinzhistorycenter.org | shopify | https://shop.heinzhistorycenter.org/products/fort-pitt-museum-magnet | Fort Pitt Museum magnet, about $3.50 (museum shop); from search results, not visited (search, batch 5) |
| store.wnpa.org | shopify | https://store.wnpa.org/products/protect-our-national-parks-sticker-052892 | Protect Our National Parks sticker, $4.99 (park store); search shows both Shopify and older .html links; from search results, not visited (search, batch 5) |
| conservancyforcvnp.org | woocommerce | https://conservancyforcvnp.org/product/national-parks-reusable-stickers-park-animals | Reusable sticker set, $12.95 (toys; park conservancy store); platform guess: WooCommerce (/product/ links); from search results, not visited (search, batch 5) |
| rareseeds | bigcommerce | https://www.rareseeds.com/pink-banana/ | Pink Banana squash seed packet (garden); platform guess: BigCommerce (root-slug links); from search results, not visited (search, batch 5) |
| rei | custom | https://www.rei.com/product/188426/rei-co-op-nalgene-sustain-graphic-wide-mouth-water-bottle-32-fl-oz | Nalgene 32 oz bottle, $17 (outdoors, home); platform guess: custom, Tier 2; from search results, not visited (search, batch 5) |
| oldnavy.gap.com | custom | https://oldnavy.gap.com/browse/product.do?pid=684901002 | Athletic quarter crew socks 6-pack (apparel); platform guess: custom, Tier 2; from search results, not visited (search, batch 5) |
| anthropologie | custom | https://www.anthropologie.com/shop/pressed-floral-mug | Pressed floral mug, about $14 to $24 (home); platform guess: custom (URBN), Tier 2; from search results, not visited (search, batch 5) |
| hobbylobby | custom | https://www.hobbylobby.com/crafts-hobbies/basic-crafts/chenille-stems-pom-poms/deep-sea-craft-kit/p/81181402 | Deep Sea craft kit, $8.99 (crafts, toys); platform guess: custom (SAP-style /p/ links), Tier 2; from search results, not visited (search, batch 5) |
| kohls | custom | https://www.kohls.com/product/prd-7136519/copco-insulated-travel-mug-with-handle-16-oz-light-blue-double-wall-bpa-free.jsp | Copco insulated travel mug 16 oz (home); platform guess: custom (.jsp), Tier 2; from search results, not visited (search, batch 5) |
| urbanoutfitters | custom | https://www.urbanoutfitters.com/shop/sleepy-kitty-sculpted-ceramic-mug | Sleepy Kitty mug, $20 (home); platform guess: custom (URBN), Tier 2; from search results, not visited (search, batch 5) |
| dickssportinggoods | custom | https://www.dickssportinggoods.com/p/bombas-solid-ankle-socks-25obxusldstrpdlmnmoa/25obxusldstrpdlmnmoa | Bombas solid ankle socks, about $14 (apparel, sports); platform guess: custom, Tier 2; from search results, not visited (search, batch 5) |
| nalgene | woocommerce | https://nalgene.com/product/16oz-wide-mouth-bottle/ | 16oz wide mouth bottle, $14.99 (outdoors, home); platform guess: WooCommerce (/product/ and attribute_pa_ links); from search results, not visited (search, batch 5) |
| darntough | shopify | https://darntough.com/products/mens-merino-wool-light-hiker-no-show-cushioned-lightweight-hiking-socks | Light Hiker no-show socks (apparel); from search results, not visited (search, batch 5) |
| kleankanteen | shopify | https://www.kleankanteen.com/products/water-bottle-classic-18-oz | Classic 18oz steel bottle, $19.95 (home, outdoors); from search results, not visited (search, batch 5) |
| nylabone | custom | https://www.nylabone.com/products/product-type/chew-toys/power-chew/power-chew-flavored-durable-chew-toy-for-dogs | Power Chew textured bone (pets); platform guess: custom, Tier 2; from search results, not visited (search, batch 5) |
| schylling | woocommerce | https://schylling.com/product/thunder-shaker/ | Thunder Shaker toy (toys); platform guess: WooCommerce (/product/ and product-category links); some items paused for demand; from search results, not visited (search, batch 5) |
| jetpens | custom | https://www.jetpens.com/Field-Notes-Lucky-Memo-Books-3.5-x-5.5-48-Pages-Ledger-Pack-of-3/pd/51952 | Field Notes Lucky memo books 3-pack, about $13 (stationery); platform guess: custom, Tier 2; from search results, not visited (search, batch 5) |
| toys.hape.com | shopify | https://toys.hape.com/products/basic-builder-set | Basic Builder set (toys); from search results, not visited (search, batch 5) |
| explodingkittens | shopify | https://www.explodingkittens.com/products/exploding-kittens-original-edition | Exploding Kittens original edition card game (toys, games); from search results, not visited (search, batch 5) |
| penzeys | custom | https://www.penzeys.com/online-catalog/empty-jars/c-24/p-1616/pd-s | Empty spice jar, about $3 to $4 (home, kitchen); platform guess: custom, Tier 2; from search results, not visited (search, batch 5) |
| bodum | custom | https://www.bodum.com/us/en/1543-01us-brazil | Brazil 3-cup French press (home, coffee); platform guess: custom, Tier 2; from search results, not visited (search, batch 5) |
| adagio | custom | https://www.adagio.com/black/english_breakfast_tea.html | English Breakfast tea (tea; one-time, not the subscription); platform guess: custom (.html), Tier 2; from search results, not visited (search, batch 5) |
| ravensburger.us | custom | https://www.ravensburger.us/en-US/products/jigsaw-puzzles/puzzles-for-adults/one-piece-300-pc-puzzle-12001498 | One Piece 300-piece puzzle, $8.49 (toys; the link says puzzles-for-adults, meaning jigsaws for grown-ups); platform guess: custom, Tier 2; from search results, not visited (search, batch 5) |
