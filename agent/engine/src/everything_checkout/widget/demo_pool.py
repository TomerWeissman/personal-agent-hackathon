"""The demo's "random store" pool (Tomer, 2026-12-11): products whose stores passed a dry run on the new
engine today (docs/reliability.md, STATUS.md). Served by the widget service, which drops at request time any
store in back-off, any store whose recipe shows a 403/429, a wall or a CAPTCHA, the store picked last, and any
store opened within the engine's per-store spacing. Never store.nonesuch.com."""

import contextlib
import random
import re
import time
from urllib.parse import urlsplit

POOL = (
    # Shopify (fast path)
    "https://baronfig.com/products/confidant-hardcover-notebook",
    "https://www.studioneat.com/products/markone",
    "https://ugmonk.com/products/pocket-notebooks-set-of-3",
    "https://www.puravidabracelets.com/products/neon-moon-bracelet",
    "https://sunnydayco.com/products/shop-local-small-vinyl-sticker-waterproof-scratch-resistant",
    "https://stuckonyoudesigncompany.com/products/small-business-sticker",
    "https://artxnikki.com/products/support-your-local-small-business-sticker",
    "https://www.loveletters.com/products/shop-small-yall-sticker-sealed-plastic-sleeve",
    "https://www.deathwishcoffee.com/products/bold-soul-scoop",
    "https://savannahbee.com/products/savannah-bee-stickers",
    "https://www.mollyjogger.com/products/safety-match-sampler",
    "https://greerchicago.com/products/gab-art-design-love-is-so-cool-greeting-card",
    "https://www.theartofshaving.com/products/black-brush-stand",
    # WooCommerce, BigCommerce, Wix, Squarespace (passed on the new engine on 2026-12-11)
    "https://offermanwoodshop.com/store/kindlin/little-woodchucks-sticker-set",
    "https://shoplaurakelly.com/vinyl-sticker-shop-small/",
    "https://mistymountainsoap.com/product/cupcake-soap-mini-berry-ridge/",
    "https://www.firebrand.marketing/product/the-icon-sticker/",
    "https://mountaincrestgardens.com/chick-charms-gold-nugget-plug/",
    "https://www.hydrascapestickers.com/product-page/grand-canyon-miniscape",
    "https://www.houseofsuppliez.com/product-page/acrylic-powder-20",
    "https://www.thenoblepaperie.com/shop/p/shop-small-vinyl-sticker",
)
NEVER = ("store.nonesuch.com",)
PUSHED_BACK = re.compile(r"\b(?:403|429)\b|captcha|wall|blocked|slow down", re.IGNORECASE)


def domain(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def usable(engine, url: str, last: str = "") -> bool:
    host = domain(url)
    if host in NEVER or host == last:
        return False
    recipes = getattr(engine, "recipes", None)
    if recipes is not None:
        if recipes.blocked(host):
            return False
        recipe = recipes.get(host) or {}
        if PUSHED_BACK.search(str(recipe.get("last_failure", ""))) or any(
            PUSHED_BACK.search(str(why)) for why in (recipe.get("fallbacks") or {})
        ):
            return False
    budget = getattr(engine, "budget", None)
    if budget is not None:
        # Another process (the regression run shares the visits file) or a lookup budget that would make
        # the visitor wait: pick another store.
        with contextlib.suppress(Exception):
            if (
                budget.recently_seen(host)
                or not budget.lookup_allowed(host, getattr(engine, "lookup_limit", 3))[0]
            ):
                return False
    visited = getattr(engine, "_last_visit", {}).get(host)
    gap = getattr(engine, "store_gap_s", 0)
    return not (visited is not None and time.monotonic() - visited < gap)


def pick(engine, last: str = "", rng=random) -> str:
    """A random usable product link, or "" when none is usable right now."""
    choices = [url for url in POOL if usable(engine, url, last)]
    return rng.choice(choices) if choices else ""
