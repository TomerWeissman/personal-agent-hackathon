# Forked verbatim (imports rewritten) from products/agent_card/prototype/src/agent_pay/browser.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Reads the agent's checkout tab, then fills the approved card and submits, in one step.

The agent's Chrome is reached over the local debugging port. The agent gets no moment between the
fill and the submit, and errors never include their text, because Playwright errors can quote typed values.
"""

import contextlib
import math
import re
import subprocess
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from urllib.parse import parse_qs, unquote_plus, urlsplit

from playwright.sync_api import ElementHandle, Frame, Locator, Page

from everything_checkout.legacy.agent_pay import store_pages, tab_guard
from everything_checkout.legacy.agent_pay.autofill import BOXES, chrome_card, fill_with_chrome
from everything_checkout.legacy.agent_pay.browser_memory import block_session_files, profile_folder
from everything_checkout.legacy.agent_pay.card_frames import may_hold_card, on_a_processor, on_the_stores_site, refused_host, site_of
from everything_checkout.legacy.agent_pay.store import Card
from everything_checkout.legacy.agent_pay.totals import (
    TotalUnknown,
    split_lines,
    stripe_total,
    total_from_text,
    usd_amounts,
)

# Puts the card into the boxes it is handed, by role, from a program of its own (see pay()).
CardTyper = Callable[[Page, dict[str, ElementHandle]], None]
# The checkout worker's CAPTCHA assist (PRD-0029): the buyer solves the store's CAPTCHA on their phone through
# a live view of this page. Called as assist(page, card_boxes, on_tick); True once they have. It never solves
# anything itself. None: stop as always.
CaptchaAssist = Callable[..., bool]

SELECTORS = {
    "number": [
        'input[autocomplete="cc-number"]',
        'input[name*="cardnumber" i]',
        'input[name*="card_number" i]',
        'input[name*="card-number" i]',
        'input[name="number"]',
        'input[name="card"]',
        'input[name="pan"]',
        'input[name*="ccnum" i]',
        'input[id*="card-number" i]',
        'input[id*="cardnumber" i]',
        'input[id*="ccnum" i]',
        'input[placeholder*="card number" i]',
    ],
    "expiry": [
        'input[autocomplete="cc-exp"]',
        'input[name*="exp-date" i]',
        'input[name*="expiry" i]',
        'input[name="exp"]',
        'input[placeholder*="MM / YY" i]',
        'input[placeholder*="MM/YY" i]',
    ],
    "month": [
        '[autocomplete="cc-exp-month"]',
        '[name*="exp_month" i]',
        '[name*="exp-month" i]',
        '[name*="expmonth" i]',
        '[name*="expirymonth" i]',
        '[name*="expiry_month" i]',
        '[name="month"]',
        '[id*="expirymonth" i]',
        '[id*="ExpDate_Month" i]',
    ],
    "year": [
        '[autocomplete="cc-exp-year"]',
        '[name*="exp_year" i]',
        '[name*="exp-year" i]',
        '[name*="expyear" i]',
        '[name*="expiryyear" i]',
        '[name*="expiry_year" i]',
        '[name="year"]',
        '[id*="expiryyear" i]',
        '[id*="ExpDate_Year" i]',
    ],
    "code": [
        'input[autocomplete="cc-csc"]',
        'input[name*="cvc" i]',
        'input[name*="cvv" i]',
        'input[name*="csc" i]',
        'input[placeholder*="CVC" i]',
        'input[placeholder*="CVV" i]',
    ],
    "postal": [
        'input[autocomplete="postal-code"]',
        'input[name="postal"]',
        'input[name*="postalcode" i]',
        'input[name*="postal_code" i]',
        'input[name*="postal-code" i]',
        'input[name*="zip" i]',
        'input[placeholder*="ZIP" i]',
        'input[id*="zip" i]',
        'input[id*="postalcode" i]',
        'input[id*="postal_code" i]',
    ],
    "first_name": [
        'input[autocomplete="given-name"]',
        'input[id*="Name_First" i]',
        'input[name*="first_name" i]',
    ],
    "last_name": [
        'input[autocomplete="family-name"]',
        'input[id*="Name_Last" i]',
        'input[name*="last_name" i]',
    ],
    "name": [
        'input[autocomplete="cc-name"]',
        'input[name*="ccname" i]',
        'input[name*="cardholder" i]',
        'input[id*="cardholder" i]',
        'input[placeholder*="name on card" i]',
        'input[placeholder*="cardholder" i]',
        'input[name*="billingName" i]',
        'input[id*="fullName" i]',
        'input[autocomplete="name"]',
        'input[name="name"]',
        'input[placeholder*="full name" i]',
    ],
}
# What a person reads next to the box: a label, aria-label or placeholder. Checked after autocomplete, because
# a box's name is often machine-made, or random per load as at Knit Picks and Wix.
LABELS = {
    "number": re.compile(r"card\s*(?:number|num\b|no\b|#)|^\W*(?:credit |debit )?card\W*$", re.IGNORECASE),
    "expiry": re.compile(
        r"^(?!.*(?:month|year)).*(?:expir|\bexp\b|valid (?:thru|through|until)|mm\s*\/\s*yy)", re.IGNORECASE
    ),
    "month": re.compile(r"exp.*(?:month|\bmm\b)|(?:month|\bmm\b).*exp|^\W*(?:month|mm)\W*$", re.IGNORECASE),
    "year": re.compile(r"exp.*(?:year|\byy)|(?:year|\byy).*exp|^\W*(?:year|yy|yyyy)\W*$", re.IGNORECASE),
    "code": re.compile(
        r"security (?:code|number)|\bcvc\b|\bcvv2?\b|\bcsc\b|verification (?:code|value)", re.IGNORECASE
    ),
    "postal": re.compile(r"\bzip\b|postal|post ?code", re.IGNORECASE),
}
DROPDOWN_ROLES = ("month", "year")
OTHER_CARD = re.compile(
    r"gift|reward|loyalty|member|coupon|voucher|promo|certificate|store credit", re.IGNORECASE
)
# Decoys pass Playwright's is_visible: Braintree hides autofill boxes, and accordions collapse whole sections.
# This reads where the element is without scrolling, since that could move a hidden wizard step into view.
LIVE_JS = """el => {
  const box = el.getBoundingClientRect();
  if (box.width < 2 || box.height < 2 || box.right <= 0) return false;
  const up = n => (n.parentNode instanceof ShadowRoot ? n.parentNode.host : n.parentElement);
  for (let n = el; n && n !== document.body; n = up(n)) {
    const style = getComputedStyle(n);
    if (style.opacity === '0') return false;
    if (n !== el && style.overflow !== 'visible') {
      const edge = n.getBoundingClientRect();
      const shut = edge.width < 2 || edge.height < 2;
      // By axis: a modal is often hidden sideways and scrolls downward, and below its fold is still in reach.
      const cut = /hidden|clip/;
      const outsideDown = cut.test(style.overflowY) && (box.bottom <= edge.top || box.top >= edge.bottom);
      const outsideAcross = cut.test(style.overflowX) && (box.right <= edge.left || box.left >= edge.right);
      if (shut || outsideDown || outsideAcross) return false;
    }
    if (style.position === 'fixed') break;
  }
  return true;
}"""

MOST_OF_A_KIND = 14
NEARBY_ROLES = ("number", "expiry", "code")
BOX_WORDS_JS = """el => [el.name, el.id, el.placeholder, el.getAttribute('aria-label'),
  ...[...(el.labels || [])].map(label => label.innerText)].join(' ')"""
NEW_PASSWORD_BOXES = (
    "input[type=password]:not([autocomplete=current-password]):not(header *):not(nav *):not(aside *)"
)
WORDS_BESIDE_BOXES = (
    "input:not([type]), input[type=text], input[type=tel], input[type=number], input[type=password]"
)
# The words just before a box, looking a few levels up. A long text isn't a label.
NEARBY_WORDS_JS = """els => els.map(el => {
  let at = el;
  for (let up = 0; up < 3 && at; up++, at = at.parentElement) {
    let before = at.previousSibling;
    while (before && !before.textContent.trim()) before = before.previousSibling;
    if (before) {
      const words = (before.innerText || before.textContent).trim();
      return words.length <= 40 ? words : '';
    }
  }
  return '';
})"""
# Only for reading an amount off a button. Which button charges is never assumed: stores word it "Accept" or
# "CREATE ACCOUNT" too.
PAY_WORDS = re.compile(
    r"\b(?:pay|place|complete|buy|order|checkout|confirm|donate|give|submit|purchase|accept|create account"
    r"|finali[sz]e|subscribe)\b",
    re.IGNORECASE,
)
TERMS = re.compile(r"terms|conditions|i agree|i accept|i have read|privacy policy", re.IGNORECASE)
SIGN_UP = re.compile(
    r"newsletter|offers|marketing|promotion|email me|e-?mails? from|text me|sign me up|subscribe",
    re.IGNORECASE,
)
HARMLESS_WHEN_TICKED = re.compile(
    r"same as|billing|shipping|delivery|address|terms|i agree|i accept|remember me|keep me signed",
    re.IGNORECASE,
)
REPEATS = re.compile(r"month|annual|yearly|recurring|renew|subscri|every (?:year|week)", re.IGNORECASE)
LINK_BOX = re.compile(
    r"create a link account|save my (?:info|details).*(?:link|faster)|faster.*\bwith link\b|\bstripe link\b",
    re.IGNORECASE,
)
LINK_NOTE = (
    "Stripe Link boxes are showing. Filling or ticking them can create an account for the person and ask for "
    "a code. Leave its email and mobile boxes empty, and untick its box."
)
EMAIL_IN_FRAME_NOTE = (
    "The email box is inside the payment form and empty. Fill it from buyer_details now: a known email can "
    "open a Stripe Link box asking for a code. If one opens, close it with its own button; never enter it."
)
UNTICK = "Untick it in the browser unless the person asked for it."
RENEWAL_TEXT = re.compile(
    r"[^.\n]{0,70}(?:auto-?renew|\brenews?\b|\brenewal|\brecurring|billed (?:every|annually|monthly|yearly)"
    r"|regular (?:price|rate)s? appl)[^.\n]{0,70}",
    re.IGNORECASE,
)
# Consent to marketing texts, which isn't a charge: frontiercoop.com's "you agree to receive recurring
# autodialed marketing text msgs" was read as renewal terms (2026-12-02). Only the word "recurring" directly
# before texts or SMS, in a sentence that gives consent and says nothing of money or of signing up to pay.
TEXTS_RECURRING = re.compile(
    r"\b(recurring)\s+(?:(?:auto-?dialed|automated|automatic|promotional|personali[sz]ed|marketing|and|&)[\s,]+)"
    r"{0,6}(?:text|texts|sms|mms)\b",
    re.IGNORECASE,
)
TEXTS_CONSENT = re.compile(r"\b(?:agree|consent|opt(?:ing)?[- ]in)\b", re.IGNORECASE)
SPEAKS_OF_CHARGES = re.compile(
    r"[$\u20ac\u00a3]|\b(?:usd|dollars?|cents?)\b|\b(?:charg|bill|invoic|subscri|renew|pric|fees?\b|pay|cost"
    r"|plans?\b|member|trial|debit|deduct|credit|card|month|annual|year|week|daily|amount|deliver|ship"
    r"|re-?order|replenish)|\bauto-?\s?(?:ship|pay|renew|order|deliver)",
    re.IGNORECASE,
)
# A full stop starts a new sentence only before a capital, so "msgs. $5/mo" and "e.g. cart" stay in one.
NEW_SENTENCE = re.compile(r"(?<!\be\.g)(?<!\bi\.e)[.!?]\s+(?=[A-Z])")
# Every visible or collapsed word, not the page's own scripts, and whether it starts a new block of text.
ALL_TEXT_JS = """() => {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const words = [];
  const block = el => {
    const inline = n => /^(inline|contents)/.test(getComputedStyle(n).display);
    while (el !== document.body && inline(el)) el = el.parentElement;
    return el;
  };
  let last = null;
  while (walker.nextNode()) {
    const parent = walker.currentNode.parentElement;
    if (!['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(parent.tagName)) {
      const own = block(parent);
      words.push([walker.currentNode.textContent, own !== last]);
      last = own;
    }
  }
  return words;
}"""
EXTRA_ITEM = re.compile(
    r"\b(?:protection|warranty|insurance|gift wrap|priority support|priority processing|add-?on|backup plan"
    r"|privacy (?:protection|guard)|\btip\b|donation)",
    re.IGNORECASE,
)
LONGEST_EXTRA_LINE = 80
# What says which money "$" means when the page never says. It's also Australia's, Canada's and more.
DOLLAR_COUNTRIES = {
    "au": "AUD",
    "ca": "CAD",
    "nz": "NZD",
    "sg": "SGD",
    "hk": "HKD",
    "mx": "MXN",
    "tw": "TWD",
    "br": "BRL",
    "ar": "ARS",
    "cl": "CLP",
    "co": "COP",
}
COUNTRY_NAMES = {
    "australia": "AUD",
    "canada": "CAD",
    "new zealand": "NZD",
    "singapore": "SGD",
    "hong kong": "HKD",
    "mexico": "MXN",
}
USD_SAID = re.compile(r"US\$\s?\d|\bUSD\s?\$?\s?\d|\d\s?USD\b")
OTHER_DOLLAR_SAID = re.compile(r"\b(AUD|CAD|NZD|SGD|HKD|MXN|TWD)\b|\b(?:AU|CA|NZ|SG|HK)\$")
LONGEST_CURRENCY_LINE = 60
MONEY_WORDS = re.compile(r"\d|price|currenc|dollar|\$", re.IGNORECASE)
# Each answer is a word for the Python to weigh: the store's own markup, its language tag, its pickers.
CURRENCY_HINTS_JS = """async () => {
  const hints = {codes: [], declared: [], lang: document.documentElement.lang || '', countries: []};
  const upper = text => String(text).trim().toUpperCase();
  const add = text => { if (text) hints.codes.push(upper(text)); };
  // The platform's own setting for the money it charges in, apart from markup a theme can get wrong:
  // WooCommerce's block settings, else its Store API's cart (same site, read only), and Shopify's active
  // currency. sheetmusicmarketplace.com (2026-11-10) is <html lang="en-AU"> while its Store API says USD.
  const declare = text => { if (text) hints.declared.push(upper(text)); };
  const woo = 'body.woocommerce-checkout, body.woocommerce-cart, form.woocommerce-checkout';
  if (window.wcSettings && window.wcSettings.currency) declare(window.wcSettings.currency.code);
  else if (document.querySelector(woo)) {
    try {
      const stop = new AbortController(); setTimeout(() => stop.abort(), 3000);
      const options = {credentials: 'same-origin', signal: stop.signal};
      const answer = await fetch('/wp-json/wc/store/v1/cart', options);
      if (answer.ok) { const cart = await answer.json(); declare(cart.totals && cart.totals.currency_code); }
    } catch (error) {}
  }
  for (const el of document.querySelectorAll(
    '[itemprop=priceCurrency], meta[property$="price:currency"], meta[property$="amount:currency"]'
  )) add(el.getAttribute('content') || el.textContent);
  for (const el of document.querySelectorAll('script[type="application/ld+json"]')) {
    for (const found of el.textContent.matchAll(/"priceCurrency"\\s*:\\s*"([A-Za-z]{3})"/g)) add(found[1]);
  }
  if (window.Shopify && window.Shopify.currency) {
    add(window.Shopify.currency.active);
    declare(window.Shopify.currency.active);
  }
  const pickers = 'select[name*=currency i], select[id*=currency i]';
  for (const el of document.querySelectorAll(pickers)) add(el.value);
  for (const el of document.querySelectorAll('select[name*=country i], select[id*=country i]')) {
    const chosen = el.options[el.selectedIndex];
    if (chosen) hints.countries.push(chosen.text.trim().toLowerCase(), el.value.trim().toLowerCase());
  }
  return hints;
}"""
SHIPPING_UNKNOWN = re.compile(
    r"\b(?:shipping|delivery|postage)\b.{0,40}\b(?:to be calculated|calculated (?:at|in|on|during|later|once)"
    r"|to be determined|tbd|not yet calculated|enter (?:your )?address)",
    re.IGNORECASE,
)
ONLY_A_LATER_AMOUNT = re.compile(
    r"^\W*(?:to be calculated|calculated (?:at|in|on|during|later|once)|tbd)", re.I
)
# Runs in every frame. Link text and radio labels only: it reads no input's value except a button's own words.
READ_CONTROLS_JS = (
    """() => {
  const live = """
    + LIVE_JS
    + """;
  const shown = el => { try { return el.checkVisibility() && live(el); } catch { return false; } };
  const clean = text => (text || '').replace(/\\s+/g, ' ').trim();
  const named = el => clean(el.innerText || el.getAttribute('aria-label') || el.title
    || (['submit', 'button'].includes(el.type) ? el.value : ''));
  const all = [];
  const walk = root => {
    for (const el of root.querySelectorAll('*')) {
      all.push(el);
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  };
  walk(document);
  const found = [];
  for (const el of all) {
    const role = el.getAttribute('role');
    if (el.matches('input[type=radio], [role=radio]')) {
      const label = el.labels && el.labels[0];
      const text = (label ? clean(label.innerText) : named(el)).slice(0, 70);
      if (text && (shown(el) || (label && shown(label)))) {
        found.push({kind: 'choice', text,
          selected: !!el.checked || el.getAttribute('aria-checked') === 'true'});
      }
    } else if (el.matches('input[type=checkbox], [role=checkbox]')) {
      const label = el.labels && el.labels[0];
      const words = (label && label.innerText) || el.getAttribute('aria-label')
        || (el.parentElement && el.parentElement.innerText);
      const text = clean(words).slice(0, 110);
      if (text && (shown(el) || (label && shown(label)))) {
        found.push({kind: 'tick', text, selected: !!el.checked || el.getAttribute('aria-checked') === 'true',
          required: !!el.required || el.getAttribute('aria-required') === 'true'});
      }
    } else if (el.matches('button, input[type=submit], input[type=button], [role=button], [role=tab]')
        || (el.matches('a[href]') && !el.closest('nav, header, footer'))) {
      const text = named(el).slice(0, 70);
      if (text && shown(el)) found.push({kind: 'button', text,
        link: el.tagName === 'A' && role !== 'button'});
    } else if (el.matches('h1, h2, [role=alert]')) {
      const text = named(el).slice(0, 70);
      if (text && shown(el)) found.push({kind: 'heading', text});
    }
  }
  return found;
}"""
)

# Stripe's one-line card frame is about 19 pixels tall, so a real frame can be that small. Anything this
# small or faint isn't one, whatever it holds.
TOO_FAINT_JS = """el => {
  const box = el.getBoundingClientRect();
  if (box.width < 20 || box.height < 14) return true;
  let seen = 1;
  for (let n = el; n; n = n.parentElement) seen *= parseFloat(getComputedStyle(n).opacity);
  return seen < 0.1;
}"""

# Long, because stores can be slow: Bandcamp's checkout call outlasted a 25-second wait, then returned 504
# on a purchase that was charged.
OUTCOME_WAIT_S = 90
# A press after which not one request leaves the browser for this long held the order back in the page
# (SentNothing). Past the card wipe (CLEAR_CEILING_S), so the card is off the page before it is said. The
# slowest first call seen after a real press was a few seconds (a reCAPTCHA Enterprise token, Bandcamp).
NOTHING_SENT_S = 20.0
# The same for the press that leads to a review page (Squarespace's Continue): its Stripe call goes at once.
AFTER_CARD_QUIET_S = 10.0
# The card stays on the page until the store answers, or this many seconds. Stores read the fields late:
# Bandcamp waits on reCAPTCHA after its card processor replies. Clearing by 3 seconds is the suspected
# cause of a lost purchase there.
CLEAR_CEILING_S = 15.0
# Time for a store to update its total, such as tax after a ZIP, before the total is trusted.
SETTLE_S = 1.0
MOVED_MESSAGE = "the tab moved to another site after approval; nothing was filled"
GUARD_LONGEST_S = 300.0
# With the CAPTCHA assist on, the tab guard also allows the buyer's time to solve (its SOLVE_S).
ASSIST_EXTRA_S = 180.0
# A solve before the press must leave the page where it was: no navigation and no call that could send the
# order (a store's CAPTCHA callback can submit the form). Else the result is unclear and nothing is pressed.
ORDER_CALL = re.compile(
    r"order|checkout|payment|purchase|submit|complete|place|confirm|charge", re.IGNORECASE
)
CAPTCHA_HOSTS = re.compile(
    r"(?:^|\.)(?:google\.com|gstatic\.com|recaptcha\.net|hcaptcha\.com|cloudflare\.com)$"
)
PAGE_MOVED_DURING_SOLVE = (
    "the page sent something while the CAPTCHA was being solved, so the order button wasn't pressed. "
    "The order may have gone through: check Wallet"
)
LINK_BOX_MESSAGE = (
    "Stripe Link is waiting for a code on this page. Close that box with its own close or pay-without-Link "
    "button; never enter the code"
)
CAPTCHA_MESSAGE = (
    "the store wants a CAPTCHA solved. The buyer must solve it themselves, in this browser if they can reach "
    "it, then you can carry on. If they can't, such as on a server, this store can't be used. Agents never "
    "solve CAPTCHAs"
)
# A CAPTCHA drawn inside a payment processor's own frame (Stripe's hCaptcha challenge after its confirm, at
# abhiman.lemonsqueezy.com on 2026-12-01): the CAPTCHA assist hides every processor frame from its pictures
# (PRD-0029), so it can't show this one, and the result is given at once instead of after the wait.
PROCESSOR_CAPTCHA_NOTE = (
    " (the payment processor's own CAPTCHA, drawn inside its payment frame after the card went to it, which "
    "the live view can't show)"
)
# Hosts that only take analytics, error reports or performance pings: a call to one after the press can't
# place an order or charge a card, so it never counts as "a call went through" (is_telemetry). Wix's
# abridgeclub.com checkout (pur_2702f1164199d771a711abbc, 2026-12-01) refused an empty City and sent only
# frog.wix.com, panorama.wixapps.net and a Sentry report (answered 429) after the press: that ended unclear.
TELEMETRY_HOSTS = {
    "r.stripe.com",
    "m.stripe.com",
    "q.stripe.com",
    "www.google-analytics.com",
    "analytics.google.com",
    "stats.g.doubleclick.net",
    "api.segment.io",
    # Wix's own loggers: frog (its BI log, /bolt-performance too) and panorama's /api/v1/bulklog. Named
    # exactly, since wixapps.net is also Wix's cashier (a processor) and the rest of it still counts.
    "frog.wix.com",
    "panorama.wixapps.net",
    "connect.facebook.net",
    "bat.bing.com",
    "ct.pinterest.com",
    "analytics.tiktok.com",
    "px.ads.linkedin.com",
}
# Whole domains that only collect analytics or session recordings. None of them is a payment processor
# (a test checks against card_frames.PROCESSOR_DOMAINS).
TELEMETRY_DOMAINS = (
    "google-analytics.com",
    "googletagmanager.com",
    "segment.io",
    "hotjar.com",
    "hotjar.io",
    "clarity.ms",
    "mixpanel.com",
    "heapanalytics.com",
    "amplitude.com",
    "nr-data.net",
    "browser-intake-datadoghq.com",
    "fullstory.com",
)
# Sentry's hosted error intake: o<org>.ingest.sentry.io, or a region's (o37417.ingest.us.sentry.io).
SENTRY_INGEST = re.compile(r"(?:^|\.)ingest(?:\.[a-z]{2})?\.sentry\.io$")
# Facebook's pixel is a path on its main host, which serves much else: only /tr counts.
PIXEL_PATHS = {"www.facebook.com": re.compile(r"^/tr/?$")}
CARD_BOXES_NOT_FOUND = "the card fields were not found on this page"
FIELD_REJECTED = "the store rejected a field"
STORE_REFUSED = "the store refused the payment"
NOT_SENT = "not charged: the payment form refused a field before sending anything"
NOT_SENT_TELEMETRY = (
    "not charged: the store refused a field and sent nothing but analytics or error reports, and its order "
    "button is ready again"
)
MIGHT_HAVE_PAID = "A card box was filled or a button pressed, so a charge can't be ruled out"
SESSION_FILES_NOT_LOCKED = (
    "the card wasn't typed: this browser's session-restore files, which can keep a page's form on disk, "
    "couldn't be locked first. Nothing was typed"
)
PASSWORD_WITH_CARD = (
    "this page has a password box as well as card boxes, and going on might create an account, so the card "
    "wasn't typed. Ask the person what they want. If it's only there to sign in, this tool can't tell"
)
GET_FORM = (
    "this form would put the card in the page's address, where the browser keeps it, so it wasn't typed"
)
DIGIT_RUN = re.compile(r"(?:\d[\s-]?){6,}")
CAPTCHA_TEXT = re.compile(r"captcha|verify you are human|security check", re.IGNORECASE)
# Sites mention reCAPTCHA in a footer all the time. That isn't a demand to solve one.
CAPTCHA_NOTICE = re.compile(
    r"protected by|privacy policy|terms of service|^\s*(?:re|h)captcha\s*$", re.IGNORECASE
)
# Open challenge windows only. The checkbox and badge frames stay on the page once solved.
CAPTCHA_FRAME = re.compile(r"recaptcha/[^?]*/bframe|hcaptcha\.com/.*frame=challenge")
# The tick-box kind, in sight on the page. Invisible versions load the same frames, and they stop nobody here.
CAPTCHA_BOX_FRAME = re.compile(
    r"recaptcha/(?:api2|enterprise)/anchor|hcaptcha[^?]*frame=checkbox(?!-invisible)"
    r"|challenge-platform/.*turnstile"
)
SMALLEST_CAPTCHA_BOX = (100, 40)
CAPTCHA_SOLVED_JS = "() => !!document.querySelector('[aria-checked=true]')"
TURNSTILE_SOLVED_JS = """() => {
  if (window.turnstile && window.turnstile.getResponse && window.turnstile.getResponse()) return true;
  const has = root => {
    const token = root.querySelector('[name=cf-turnstile-response]');
    if (token && token.value) return true;
    return [...root.querySelectorAll('*')].some(el => el.shadowRoot && has(el.shadowRoot));
  };
  return has(document);
}"""
SHOWS_SUCCESS_JS = "() => /success/i.test(document.body ? document.body.innerText : '')"
# Whether a form would send its boxes in the address. One with no method does, unless a script runs it, so
# with no sign of that and no scripts on the page it counts. With scripts it's left to FORGET_BOX_JS's catch.
FORM_SENDS_BY_GET_JS = """el => {
  const form = el.form;
  if (!form || !el.name) return false;
  const says = part => (part.getAttribute('formmethod') || '').toLowerCase();
  if ([...form.elements].some(part => says(part) === 'get')) return true;
  const method = form.getAttribute('method');
  if (method) return form.method === 'get';
  const action = (form.getAttribute('action') || '').trim();
  if (form.hasAttribute('onsubmit') || action === '#' || action.startsWith('javascript:')) return false;
  return document.scripts.length === 0;
}"""
# Chrome keeps form values in its session files on disk, and Back brings them back. This box says not to, and
# empties itself as its page goes, for a browser that keeps the whole page for Back. A GET submit nothing else
# stopped is stopped here, so the card can't reach the address.
FORGET_BOX_JS = """el => {
  if (!el.hasAttribute('data-was-autocomplete')) {
    el.setAttribute('data-was-autocomplete', el.getAttribute('autocomplete') || '');
  }
  el.setAttribute('autocomplete', 'off');
  const win = el.ownerDocument.defaultView;
  win.addEventListener('pagehide', () => { el.value = ''; });
  if (win.__agentPayWatching) return;
  win.__agentPayWatching = true;
  win.addEventListener('submit', event => {
    const by = event.submitter && event.submitter.getAttribute('formmethod');
    const method = (by || event.target.method).toLowerCase();
    if (!event.defaultPrevented && method === 'get') event.preventDefault();
  });
}"""
# Aimed at the box itself. Keys or Playwright's fill go to whatever has focus, and a frame can steal focus.
SET_BOX_JS = """(el, value) => {
  const proto = el.tagName === 'SELECT' ? HTMLSelectElement : HTMLInputElement;
  Object.getOwnPropertyDescriptor(proto.prototype, 'value').set.call(el, value);
  for (const name of ['input', 'change', 'blur']) el.dispatchEvent(new Event(name, {bubbles: true}));
  return el.value.length > 0 || value.length === 0;
}"""
# Only what plainly says this card was refused. "Could not process your promo code" isn't that.
REFUSAL_TEXT = re.compile(
    r"card[_ ](?:(?:was|has been|is) )?(?:declined|refused)|declined by|insufficient funds|do not honou?r"
    r"|(?:payment|transaction) (?:was |has been )?declined|try another (?:card|payment method)",
    re.IGNORECASE,
)
FIELD_TEXT = re.compile(
    r"invalid|incorrect|incomplete|required|missing|is not valid|please (?:complete|enter)", re.IGNORECASE
)

# Short visible texts that look like a refusal. Long digit runs are removed before anything is reported.
ERROR_TEXTS_JS = r"""() => {
  const texts = [...document.querySelectorAll('body *')]
    .filter(e => e.children.length === 0 && e.offsetParent && e.textContent.trim().length < 200
      && (/error|declined|incomplete|invalid|incorrect|failed|could not|unable|(?:is|are) required/i
        .test(e.textContent)
        || /captcha|verify you are human|security check|please complete/i.test(e.textContent)))
    .map(e => e.textContent.trim());
  // An invalid box counts only if a person could see it. offsetParent is set for a box under
  // visibility:hidden or opacity:0, a zero-size box, and a box in a collapsed (0-height, overflow hidden)
  // section: a Shopify CVC refusal read four of those as "… is invalid." (2026-11-11).
  const seen = e => {
    const looks = {checkOpacity: true, checkVisibilityCSS: true,
      opacityProperty: true, visibilityProperty: true};
    if (e.checkVisibility && !e.checkVisibility(looks)) return false;
    const box = e.getBoundingClientRect();
    if (!(box.width > 0 && box.height > 0)) return false;
    for (let up = e.parentElement; up; up = up.parentElement) {
      const style = getComputedStyle(up);
      if (!/hidden|clip/.test(style.overflowX + style.overflowY)) continue;
      const area = up.getBoundingClientRect();
      if (!(area.width > 0 && area.height > 0)) return false;
    }
    return true;
  };
  const invalid = [...document.querySelectorAll('input[aria-invalid="true"], select[aria-invalid="true"]')]
    .filter(seen)
    .map(e => ((e.labels && e.labels[0] && e.labels[0].innerText.trim()) || e.name || 'A field')
      + ' is invalid.');
  // A store's own refusal box, whatever its words: Lemon Squeezy's "Something went wrong. Please try again."
  // names no error word, yet it is the store's whole answer (store_pages.py).
  const marked = [...document.querySelectorAll('[dusk="stripe-error"]')].filter(seen)
    .map(e => e.textContent.trim()).filter(t => t && t.length < 200);
  return [...new Set(texts.concat(marked, invalid))].map(t => t.replace(/(?:\d[\s-]?){6,}/g, '...'));
}"""


class CheckoutError(Exception):
    """A plain message that is safe to show the agent. Raised alone, the store has said no or never got it."""


class Declined(CheckoutError):
    """The processor or the page plainly refused the card, and nothing suggests a charge went through."""


class ReceiptRefused(Declined):
    """Shopify's own receipt for this order press names a card refusal and no purchase order exists: a clean
    refusal, nothing charged, even though the page's GraphQL calls answered 200."""


class UnclearResult(CheckoutError):
    """The card may have been charged, so the host must stay blocked until the buyer has checked."""


class ReviewStopped(UnclearResult):
    """Stopped on a review page with its order button unpressed (PRD-0026 R6): the total there wasn't the
    approved one, or couldn't be read. No order was sent, but the button before it had already taken the
    card, and what that press does at the store isn't recorded yet, so it stays unclear (the store stays
    blocked)."""


class FieldRejected(CheckoutError):
    """The store's form refused a field. After a press that alone proves nothing (RejectedBeforeSending)."""


class RejectedBeforeSending(CheckoutError):
    """The form refused a field and provably sent nothing: still on the same page, no taken-order words in
    any frame, no counted request of any method, WebSocket traffic or service worker after the press, and a
    field the press made invalid, all still so after a settle window. Stripe.js checks incomplete fields in
    the browser and sends nothing. A clean failure: no charge, no store block. Anything less certain stays
    UnclearResult."""


class SentNothing(RejectedBeforeSending):
    """The press sent nothing at all: no counted request of any method, WebSocket traffic or service worker
    for NOTHING_SENT_S after it (AFTER_CARD_QUIET_S for a press before a review page), then still nothing a
    settle window after the card boxes were emptied, on the same address with no taken-order words. Seen at
    Gumroad (pur_e4334221539ecbeb7c158c92, pur_dea72a8d5515a54b81b23a15) and Squarespace's Continue
    (pur_26cc72c5c3bdb41a1ac272be): the page held the press back in the browser. A card can't be charged
    without leaving the browser, and the boxes are empty before this is said: a clean failure, no store
    block, ended in seconds rather than after the 90-second wait."""


class StoreRefused(Declined):
    """Lemon Squeezy refused the card in its own words, with proof that no order followed: its refusal box is
    showing, Stripe answered the press 402 or Lemon Squeezy's words are its fixed requires_payment_method
    ones, no success or after-payment failure is drawn, the address is the same, and its Pay button is
    enabled again (Lemon Squeezy keeps it disabled once it has submitted an order). A clean refusal although
    its own validate and authorize calls answered 2xx: those only set the payment up (store_pages.py)."""


class NothingTyped(CheckoutError):
    """A card typer (pay's type_card) failed before putting anything on the page: a clean failure."""


@dataclass
class Checkout:
    url: str
    screenshot: bytes
    total_usd: float
    notes: list[str] = field(default_factory=list)
    block_as: str = ""
    # The page's subtotal_usd, shipping_usd and tax_usd, as far as it shows them (totals.breakdown_from_text).
    breakdown: dict[str, float] = field(default_factory=dict)
    # A CAPTCHA was in sight, let through for the buyer to solve after approving (inspect's captcha_later).
    captcha: bool = False


@dataclass
class _Attempt:
    """What a payment attempt has done so far, kept outside so failures can be told apart."""

    fields: list[Locator] = field(default_factory=list)
    clicked: bool = False
    pressed: bool = False

    @property
    def touched(self) -> bool:
        return bool(self.fields) or self.clicked or self.pressed


def final_outcome(error: CheckoutError, attempt: _Attempt) -> CheckoutError:
    """The one rule for results: once anything was typed or pressed it's unclear, unless the store plainly
    declined or provably nothing was sent. The other signal, the store moving on, isn't an error and never
    gets here."""
    if isinstance(error, (UnclearResult, Declined, RejectedBeforeSending)) or not attempt.touched:
        return error
    return UnclearResult(f"{str(error).rstrip('.')}. {MIGHT_HAVE_PAID}")


def scrub_card(text: str, card: Card) -> str:
    """Long digit runs, and what's on this card however it's written, such as dotted or the last four."""
    if card.number:
        text = re.sub(r"\D{0,3}".join(card.number), "...", text)
    text = DIGIT_RUN.sub("...", text)
    for private in (card.number[-4:], card.security_code):
        if private:
            text = re.sub(rf"(?<!\d){re.escape(private)}(?!\d)", "...", text)
    with contextlib.suppress(CheckoutError):
        month, year = split_expiry(card.expiry)
        # A dot isn't a separator here: "12.29" is far more likely a price.
        return re.sub(rf"(?<!\d)0?{int(month)}\s*[/\-\s]?\s*(?:{year}|{year[2:]})(?!\d)", "...", text)
    return text


def split_expiry(expiry: str) -> tuple[str, str]:
    """('12', '2029') from forms like 12/29, 12 / 2029 or 1229."""
    digits = re.sub(r"\D", "", expiry)
    if len(digits) not in (4, 6):
        raise CheckoutError("the expiry date from the phone was not understood")
    year = digits[2:]
    return digits[:2], year if len(year) == 4 else f"20{year}"


# How long one check of a box may take. A box that's gone mustn't cost Playwright's usual 30 seconds, but a
# checkout page busy with its own scripts can hold its main thread for over a second, and a box that was there
# but slow to answer was taken for one that isn't ("card boxes not found" after the buyer approved) or ended
# the job. CI showed it (2026-11-10): the visible card-number box timed out at 1000 ms on a busy page.
BOX_CHECK_MS = 5000


def _is_live(box: Locator | ElementHandle) -> bool:
    return bool(_live_or_unknown(box))


def _live_or_unknown(box: Locator | ElementHandle) -> bool | None:
    """Whether a person could use the box; None if that couldn't be read (gone meanwhile, or too slow)."""
    limit = {"timeout": BOX_CHECK_MS} if isinstance(box, Locator) else {}
    try:
        return bool(box.is_visible() and box.evaluate(LIVE_JS, **limit))
    except Exception:
        return None


_reads = threading.local()
# quick_reads(): how long a frame's "does it show" answer is kept. Reads of the card form ask it of every
# frame again and again (the number, expiry and code searches, each frame by frame), and one sweep of a
# checkout's frames takes a second or more on the VPS, so half a second kept almost nothing (VPS A/B,
# 2026-12-10). The boxes' own "on view" checks are never kept.
QUICK_READ_S = 3.0


@contextlib.contextmanager
def quick_reads() -> Iterator[None]:
    """Dry runs only (the Checkout API turns it on per walk thread, CHECKOUT_DRY_QUICK_READS=1): a frame's
    _frame_shows answer is reused for QUICK_READ_S instead of asked of the page again (each ask is four calls
    per frame level). Off, every read is made as before; real orders never turn it on."""
    before = getattr(_reads, "cache", None)
    _reads.cache = {}
    try:
        yield
    finally:
        _reads.cache = before


def _frame_shows(frame: Frame) -> bool:
    """False for a frame hidden on its page, or too small or faint for a person to read."""
    cache = getattr(_reads, "cache", None)
    if cache is None:
        return _frame_shows_now(frame)
    kept = cache.get(id(frame))
    if kept is not None and kept[0] is frame and time.monotonic() - kept[1] < QUICK_READ_S:
        return kept[2]
    shows = _frame_shows_now(frame)
    cache[id(frame)] = (frame, time.monotonic(), shows)
    return shows


def _forget_hidden() -> None:
    """quick_reads: drops the kept "doesn't show" answers, so a wait for a frame to appear sees it at once."""
    cache = getattr(_reads, "cache", None)
    if cache:
        for key in [key for key, kept in cache.items() if not kept[2]]:
            del cache[key]


def _frame_shows_now(frame: Frame) -> bool:
    while frame.parent_frame:
        with contextlib.suppress(Exception):
            holder = frame.frame_element()
            if not holder.is_visible() or not holder.evaluate(LIVE_JS) or holder.evaluate(TOO_FAINT_JS):
                return False
        frame = frame.parent_frame
    return True


def _first_live(match: Locator) -> Locator | None:
    for index in range(match.count()):
        if _is_live(match.nth(index)):
            return match.nth(index)
    return None


def _first_on_top(match: Locator) -> Locator | None:
    """The first live button really on top at its centre, as a closed section can hide one in ways the live
    check can't see. If none is, something covers them all, so the first is returned for the check to report.
    """
    live = [match.nth(index) for index in range(match.count()) if _is_live(match.nth(index))]
    for button in live:
        with contextlib.suppress(Exception):
            if not button_is_covered(button):
                return button
    return live[0] if live else None


def _card_frames(frames: list[Frame]) -> list[Frame]:
    """Frames a card may go in. One that can't be read (detached meanwhile) never is."""
    kept = []
    for frame in frames:
        with contextlib.suppress(Exception):
            if _frame_shows(frame) and may_hold_card(frame):
                kept.append(frame)
    return kept


def _find(frames: list[Frame], selectors: list[str]) -> Locator | None:
    for frame in frames:
        if _frame_shows(frame):
            for selector in selectors:
                box = _first_live(frame.locator(selector))
                if box:
                    return box
    return None


def _labelled_boxes(frame: Frame, role: str) -> list[Locator]:
    """By accessible name. A password box has no role of its own, and CVV boxes are often passwords."""
    name = LABELS[role]
    boxes = [
        frame.get_by_role("textbox", name=name),
        frame.get_by_role("spinbutton", name=name),
        frame.locator("input[type=password]").and_(frame.get_by_label(name)),
    ]
    if role in DROPDOWN_ROLES:
        boxes.append(frame.locator("select").and_(frame.get_by_role("combobox", name=name)))
    return boxes


def _box_words(box: Locator) -> str | None:
    """The box's name, id, placeholder and labels; None if they couldn't be read."""
    try:
        return box.evaluate(BOX_WORDS_JS, timeout=BOX_CHECK_MS)
    except Exception:
        return None


def _boxes_by_nearby_words(frame: Frame, role: str) -> list[Locator]:
    """Boxes with nothing on them but words beside them, as Wix's are. Other cards' words rule a box out."""
    match = frame.locator(WORDS_BESIDE_BOXES)
    words = match.evaluate_all(NEARBY_WORDS_JS)
    return [
        match.nth(index)
        for index, text in enumerate(words)
        if LABELS[role].search(text) and not OTHER_CARD.search(text)
    ]


def _card_box_in(
    frame: Frame, role: str, on_view: Callable[[Locator], bool | None] | None = None
) -> Locator | None:
    """The best-ranked box for the role, in ranked order. A box that can't be read (is it on view? is it a
    gift or loyalty card's, which often sit right above the real one with similar names?) ends the search in
    this frame: a lower-ranked box must never stand in for it. A review probe (#199) showed why: with the real
    cc-number box unreadable, "House number" became the card number and a "Verification code" box the CVC."""
    on_view = on_view or _live_or_unknown
    autocomplete, *names = SELECTORS[role]
    # A box told not to be remembered keeps its old word here, as it's still that box.
    told_to_forget = autocomplete.replace("[autocomplete=", "[data-was-autocomplete=")
    for match in (
        frame.locator(f"{autocomplete}, {told_to_forget}"),
        *_labelled_boxes(frame, role),
        *map(frame.locator, names),
    ):
        for index in range(match.count()):
            box = match.nth(index)
            shown = on_view(box)
            words = _box_words(box) if shown else ""
            if shown is None or words is None:
                return None
            if shown and not OTHER_CARD.search(words):
                return box
    for box in _boxes_by_nearby_words(frame, role) if role in NEARBY_ROLES else ():
        shown = on_view(box)
        if shown is None:
            return None
        if shown:
            return box
    return None


def _box_beside(number: Locator, frames: list[Frame], role: str) -> Locator | None:
    """A box in view, or one rendered beside the number though out of view yet: Stripe's one-line card slides
    its expiry and code in once the number is typed. A box not rendered at all belongs to some later step."""
    frame = number.element_handle(timeout=BOX_CHECK_MS).owner_frame()
    return find_card_box(frames, role) or _readable_box_in(frame, role, lambda box: box.is_visible())


def _readable_box_in(
    frame: Frame, role: str, on_view: Callable[[Locator], bool | None] | None = None
) -> Locator | None:
    """_card_box_in, with a frame that can't be read at all skipped: None, never a crash. A Wix checkout
    (www.abridgeclub.com, pur_bdbbf3098bac1cf48c26a409, 2026-12-01) ended the job with Playwright's Error from
    a box count in one frame, most likely a frame detached or reloaded mid-search. The other frames are still
    searched, and no lower-ranked box in the skipped frame can stand in for its best one."""
    try:
        return _card_box_in(frame, role, on_view)
    except Exception:
        return None


def find_card_box(frames: list[Frame], role: str) -> Locator | None:
    """Autocomplete, the standard's own word, first. Then what a person reads, then the known names. Only in a
    frame allowed to hold a card; a frame that can't be read is skipped."""
    for frame in _card_frames(frames):
        box = _readable_box_in(frame, role)
        if box:
            return box
    return None


def _asks_for_a_new_password(frames: list[Frame]) -> bool:
    """A password box among the store's own. A sign-in form in the header isn't one, nor a masked CVV."""
    for frame in frames:
        if on_the_stores_site(frame) and _frame_shows(frame):
            match = frame.locator(NEW_PASSWORD_BOXES)
            for index in range(match.count()):
                box = match.nth(index)
                if _is_live(box) and not LABELS["code"].search(_read_box(box, BOX_WORDS_JS)):
                    return True
    return False


def card_frame_problem(frames: list[Frame]) -> str | None:
    """Card boxes showing only in a frame the card can't go to: this tool can't finish here, so it says so."""
    if find_card_box(frames, "number"):
        return None
    for frame in frames:
        refused = False
        with contextlib.suppress(Exception):  # a frame gone meanwhile shows nothing
            refused = _frame_shows(frame) and not may_hold_card(frame) and bool(_card_box_in(frame, "number"))
        if refused:
            return (
                f"the card boxes here are in a frame from {refused_host(frame)}, which is neither the store "
                "nor a known payment processor, so this tool won't type a card there. Tell the person this "
                "store can't be used"
            )
    return None


def _set_value(box: Locator, values: list[str]) -> None:
    """Into this box and no other, or the first matching option of a dropdown."""
    if box.evaluate("el => el.tagName") != "SELECT":
        # A box's own limit decides the form, as setting it directly doesn't obey one: 2029 or 29.
        limit = box.evaluate("el => el.maxLength")
        value = next((value for value in values if limit <= 0 or len(value) <= limit), values[0])
        if not box.evaluate(SET_BOX_JS, value):
            raise CheckoutError("a box wouldn't keep its value, so this form needs real key presses")
        return
    for value in values:
        for choice in ({"value": value}, {"label": value}):
            try:
                box.select_option(timeout=500, **choice)
                return
            except Exception:
                continue
    raise CheckoutError("a date dropdown had no matching option")


def _boxes_where_no_card_goes(frame: Frame) -> bool:
    """Card-like boxes in a frame the card can't go to. A frame that went away while it was read counts as
    one, so Chrome isn't asked on a guess."""
    try:
        return not may_hold_card(frame) and bool(frame.locator(BOXES).count())
    except Exception:
        return True


def _boxes_chrome_should_try(frames: list[Frame]) -> list[Locator]:
    """One recognised box in each frame, since a frame of another origin needs its own trigger. Chrome also
    fills across frames by rules of its own, so with boxes in a frame the card can't go to, it isn't asked."""
    if any(_boxes_where_no_card_goes(frame) for frame in frames):
        return []
    boxes = []
    for frame in frames:
        for role in ("number", "expiry", "month", "code"):
            box = find_card_box([frame], role)
            if box:
                boxes.append(box.element_handle(timeout=BOX_CHECK_MS))
                break
    return boxes


def _still_approved(frames: list[Frame], approved_url: str) -> None:
    if not same_origin(frames[0].page.url, approved_url):
        raise CheckoutError(MOVED_MESSAGE)


def _type_if_empty(
    frames: list[Frame], box: ElementHandle, values: list[str], filled: list, approved_url: str
) -> None:
    """Fills what Chrome left. A dropdown is always set: it can't look empty, as it may default to January."""
    _still_approved(frames, approved_url)
    if box.evaluate("el => el.tagName === 'SELECT' || !el.value"):
        # The frame can have moved since this box was found, even on the last box's input event.
        if not may_hold_card(box.owner_frame()):
            raise CheckoutError(CARD_BOXES_NOT_FOUND)
        filled.append(box)
        forget_boxes([box])
        _set_value(box, values)


def _card_form(frames: list[Frame]) -> dict[str, Locator] | None:
    """The whole card form by role: number, expiry (or month and year), code; None unless all are here."""
    number = find_card_box(frames, "number")
    if not number:
        return None
    code, expiry = _box_beside(number, frames, "code"), _box_beside(number, frames, "expiry")
    month, year = _box_beside(number, frames, "month"), _box_beside(number, frames, "year")
    if not code or not (expiry or (month and year)):
        return None
    found = {"number": number} | ({"expiry": expiry} if expiry else {"month": month, "year": year})
    return found | {"code": code}


CARD_FORM_READY_MS = 20000
CARD_FORM_POLL_MS = 500
CARD_FORM_NOT_SHOWN = (
    "the card fields were not found: the card number, expiry and security code boxes must all be showing, "
    "and they didn't show within {seconds} s. Nothing was asked or typed. Go to the payment step, and if a "
    'button such as "Pay with Card" opens them, name it in card_step_button'
)


def _wait_for_card_form(page: Page, wait_ms: int) -> bool:
    """Whether the whole card form shows, waiting up to `wait_ms` for it to be drawn. A read that fails (a
    frame detached while Stripe mounts its form) is one more poll, not the end of the wait."""
    deadline = time.monotonic() + wait_ms / 1000
    while True:
        _forget_hidden()  # quick_reads: a frame this wait is waiting to show is asked again each poll
        try:
            ready = bool(_card_form(page.frames))
        except Exception:
            ready = False
        if ready:
            return True
        if time.monotonic() >= deadline:
            return False
        page.wait_for_timeout(CARD_FORM_POLL_MS)


def card_boxes(frames: list[Frame], approved_url: str) -> dict[str, ElementHandle]:
    """The card's boxes by role: number, expiry (or month and year), code. Every check that comes before a
    card goes in is made here, and nothing is returned unless the whole form is here.

    Boxes are held by handle, which dies with its page. A locator would find the same box on any page that
    replaces this one, even mid-fill.
    """
    found = _card_form(frames)
    if not found:
        raise CheckoutError(CARD_BOXES_NOT_FOUND)
    if _asks_for_a_new_password(frames):
        raise CheckoutError(PASSWORD_WITH_CARD)
    if _card_boxes_go_by_get(frames):
        raise CheckoutError(GET_FORM)
    _still_approved(frames, approved_url)
    return {role: box.element_handle(timeout=BOX_CHECK_MS) for role, box in found.items()}


def _fill_card(frames: list[Frame], card: Card, filled: list, approved_url: str) -> bool:
    """Chrome's own autofill first, then whatever it left. Returns whether a ZIP went in, which can change the
    total. Nothing goes in unless the whole form is here. `filled` grows before each box, so a failure clears.
    """
    mm, yyyy = split_expiry(card.expiry)
    values = {
        "number": [card.number],
        "expiry": [f"{mm}/{yyyy[2:]}", f"{mm}{yyyy[2:]}"],
        "month": [mm, str(int(mm))],
        "year": [yyyy, yyyy[2:]],
        "code": [card.security_code],
    }
    pinned = [(box, values[role]) for role, box in card_boxes(frames, approved_url).items()]
    with_chrome = chrome_card(card.name, card.number, mm, yyyy, card.security_code)
    # Not told to forget until Chrome has filled them, as that word also tells Chrome what the box is.
    fill_with_chrome(frames[0].page, _boxes_chrome_should_try(frames), with_chrome, filled)
    forget_boxes(filled)
    for box, values in pinned:
        _type_if_empty(frames, box, values, filled, approved_url)
    typed_zip = _fill_postal(frames, card.postal_code)
    _fill_name(frames, card.name)
    return typed_zip


def _fill_card_elsewhere(
    frames: list[Frame], buyer: Card, filled: list, approved_url: str, type_card: CardTyper
) -> bool:
    """For a separate program that holds the card (the checkout worker's typer): this one only finds the
    boxes, empties them and hands them over, so no digit of the card is ever in this process. `buyer` has no
    card."""
    boxes = card_boxes(frames, approved_url)
    if not all(may_hold_card(box.owner_frame()) for box in boxes.values()):
        raise CheckoutError(CARD_BOXES_NOT_FOUND)
    _clear(list(boxes.values()))
    try:
        type_card(frames[0].page, boxes)
    except NothingTyped:
        raise  # nothing reached the page, so this failure is a clean one
    except BaseException:
        filled += boxes.values()  # some boxes may hold digits: cleared, and the outcome can't be called clean
        raise
    filled += boxes.values()
    forget_boxes(filled)
    _still_approved(frames, approved_url)
    typed_zip = _fill_postal(frames, buyer.postal_code)
    _fill_name(frames, buyer.name)
    return typed_zip


def _visible_postal_fields(frames: list[Frame]) -> list[Locator]:
    fields = []
    for frame in _card_frames(frames):
        match = frame.locator(", ".join(SELECTORS["postal"])).or_(frame.get_by_label(LABELS["postal"]))
        for index in range(match.count()):
            if match.nth(index).is_visible():
                fields.append(match.nth(index))
    return fields


def _fill_name(frames: list[Frame], full_name: str) -> None:
    """Some forms ask for first and last name separately, others for one full name. Only empty boxes: the
    agent may already have filled a billing name that differs from the card's."""
    if not full_name:
        return
    frames = _card_frames(frames)
    first, last = _find(frames, SELECTORS["first_name"]), _find(frames, SELECTORS["last_name"])
    if first and last:
        given, _, family = full_name.partition(" ")
        _fill_if_empty(first, given)
        _fill_if_empty(last, family or given)
        return
    name = _find(frames, SELECTORS["name"])
    if name:
        _fill_if_empty(name, full_name)


def _card_boxes_go_by_get(frames: list[Frame]) -> bool:
    for role in ("number", "expiry", "month", "year", "code"):
        box = find_card_box(frames, role)
        if box and box.evaluate(FORM_SENDS_BY_GET_JS, timeout=BOX_CHECK_MS):
            return True
    return False


def _fill_if_empty(box: Locator, value: str) -> None:
    if not box.input_value():
        _set_value(box, [value])


def _fill_postal(frames: list[Frame], postal_code: str) -> bool:
    """Fill every visible ZIP box: a store can have its own as well as Stripe's, which appears late."""
    deadline = time.monotonic() + 1.5
    fields = _visible_postal_fields(frames)
    while not fields and time.monotonic() < deadline:
        time.sleep(0.1)
        fields = _visible_postal_fields(frames)
    return _type_postal(fields, postal_code)


def _type_postal(fields: list[Locator], postal_code: str) -> bool:
    """Returns whether anything was typed. A box already holding this ZIP is left alone."""
    typed = False
    for box in fields:
        current = box.input_value()
        if not postal_code and not current:
            raise CheckoutError("this store needs a ZIP code and none was given")
        if postal_code and current != postal_code:
            _set_value(box, [postal_code])
            typed = True
    return typed


def _page_lines(frames: list[Frame]) -> list[str]:
    """Visible text of every frame. innerText leaves out hidden elements and what's typed in inputs."""
    lines: list[str] = []
    for frame in frames:
        with contextlib.suppress(Exception):
            lines += split_lines(frame.evaluate("() => document.body ? document.body.innerText : ''"))
    return lines


def _button_text(button: Locator) -> str:
    try:
        return button.evaluate(
            "el => el.innerText || el.value || el.getAttribute('aria-label') || ''", timeout=1000
        )
    except Exception:
        raise CheckoutError("the pay button changed or disappeared; nothing was submitted") from None


# Stripe's own hosted checkout, whose page only Stripe writes: there its order summary's parts name the total
# (totals.stripe_total). Read by host, never by the page's looks: a store's page could copy Stripe's markup.
STRIPE_HOSTED_HOSTS = ("buy.stripe.com", "checkout.stripe.com")
STRIPE_TOTAL_JS = """() => {
  const text = el => el ? (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim() : '';
  const options = [...document.querySelectorAll('button.CurrencyOptionButton')];
  const total = '#ProductSummary-totalAmount, [data-testid="product-summary-total-amount"]';
  return {
    total: text(document.querySelector(total)),
    chosen: text(options.find(option => option.getAttribute('aria-pressed') === 'true')),
    options: options.map(text),
  };
}"""


def _host_of(frame: Frame | None) -> str:
    """The frame's host, lowercased; "" for a frame without a usable address (detached, or none at all)."""
    try:
        return (urlsplit(frame.url).hostname or "").lower()
    except Exception:
        return ""


def _stripe_hosted_total(frames: list[Frame]) -> float | None:
    """The total on Stripe's hosted checkout, or None elsewhere or when its parts don't name one. Raises
    TotalUnknown for a total in another currency."""
    main = frames[0] if frames else None
    if _host_of(main) not in STRIPE_HOSTED_HOSTS:
        return None
    try:
        reading = main.evaluate(STRIPE_TOTAL_JS)
    except Exception:
        return None
    return stripe_total(reading)


def read_total(frames: list[Frame], button: Locator) -> float:
    try:
        stripe = _stripe_hosted_total(frames)
        return stripe if stripe is not None else total_from_text(_page_lines(frames), _button_text(button))
    except TotalUnknown as error:
        raise CheckoutError(str(error)) from None


def _cents(amount: float) -> int:
    return round(amount * 100)


def over_limit_message(total: float, limit: float) -> str:
    return (
        f"the page total is now ${total:.2f}, above the approved ${limit:.2f}. "
        "If a ZIP added tax, fill the ZIP from buyer_details before asking again"
    )


def confirm_total(page: Page, button: Locator, limit_usd: float, settle_s: float) -> None:
    """Keep reading while the page settles. Over the limit stops at once; "unknown" may still pass."""
    deadline = time.monotonic() + settle_s
    while True:
        problem = None
        try:
            total = read_total(page.frames, button)
        except CheckoutError as error:
            problem = error
        else:
            if _cents(total) > _cents(limit_usd):
                raise CheckoutError(over_limit_message(total, limit_usd))
        if time.monotonic() >= deadline:
            if problem:
                raise problem
            return
        page.wait_for_timeout(200)


def captcha_waiting(frames: list[Frame]) -> bool:
    for frame in frames:
        if not CAPTCHA_FRAME.search(frame.url):
            continue
        with contextlib.suppress(Exception):
            if frame.frame_element().is_visible():
                return True
    return False


def captcha_box_unsolved(frames: list[Frame]) -> bool:
    """Peachtree and Bleep: a visible "I'm not a robot" box that fails the order only once it's sent."""
    for frame in frames:
        if not CAPTCHA_BOX_FRAME.search(frame.url) or "size=invisible" in frame.url:
            continue
        with contextlib.suppress(Exception):
            holder = frame.frame_element()
            box = holder.bounding_box()
            wide, tall = SMALLEST_CAPTCHA_BOX
            big_enough = box and box["width"] >= wide and box["height"] >= tall
            solved = (
                frame.evaluate(CAPTCHA_SOLVED_JS)
                or frame.evaluate(SHOWS_SUCCESS_JS)
                or frame.parent_frame.evaluate(TURNSTILE_SOLVED_JS)
            )
            if holder.is_visible() and big_enough and not solved:
                return True
    return False


def _inside_a_processor(frame: Frame) -> bool:
    """Any frame holding this one (not the store's page) is a payment processor's."""
    holder = frame.parent_frame
    while holder is not None and holder.parent_frame is not None:
        if on_a_processor(holder.url):
            return True
        holder = holder.parent_frame
    return False


def captcha_only_in_processor_frames(frames: list[Frame]) -> bool:
    """Every CAPTCHA frame in sight (an open challenge or a tick box) sits inside a payment processor's frame,
    and there is at least one."""
    shown = [
        frame
        for frame in frames
        if (CAPTCHA_FRAME.search(frame.url) or CAPTCHA_BOX_FRAME.search(frame.url))
        and "size=invisible" not in frame.url
        and _frame_drawn(frame)
    ]
    return bool(shown) and all(_inside_a_processor(frame) for frame in shown)


def is_telemetry(url: str, page_url: str = "") -> bool:
    """A call that only reports analytics, errors or performance. Never one to the page's own site: a store
    that sells an analytics product takes its orders on its own domain."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return False
    if page_url and site_of(host) == site_of(urlsplit(page_url).hostname or ""):
        return False
    if host in PIXEL_PATHS:
        return bool(PIXEL_PATHS[host].match(parts.path))
    if host in TELEMETRY_HOSTS or SENTRY_INGEST.search(host):
        return True
    return any(host == domain or host.endswith(f".{domain}") for domain in TELEMETRY_DOMAINS)


def _is_captcha_text(text: str) -> bool:
    return bool(CAPTCHA_TEXT.search(text)) and not CAPTCHA_NOTICE.search(text)


def captcha_in_sight(page: Page) -> bool:
    return captcha_waiting(page.frames) or captcha_box_unsolved(page.frames)


def _sends_the_order(request, page: Page, store_site: str) -> bool:
    """A navigation of the page itself, or a non-GET call that could place the order: any to the store's
    own site or a known processor, or one whose address (path and query, such as Woo's /?wc-ajax=checkout)
    names an order. Not the CAPTCHA's own calls, telemetry, or a page's GETs."""
    parts = urlsplit(request.url)
    host = parts.hostname or ""
    if CAPTCHA_HOSTS.search(host) or is_telemetry(request.url, page.url):
        return False
    if request.is_navigation_request() and request.frame == page.main_frame:
        return True
    if request.method == "GET":
        return False
    named = bool(ORDER_CALL.search(f"{parts.path}?{parts.query}"))
    return named or site_of(host) == store_site or on_a_processor(request.url)


def _solve_before_press(page: Page, assist: CaptchaAssist) -> bool:
    """The buyer's solve, watched: True only if solved, gone from sight, and the page stayed put. An order
    call meanwhile (a store's CAPTCHA callback can submit the form) is unclear, solved or not, so it never
    ends as a clean failure or goes to the phone; so is a solve after which the page moved. Not pressed."""
    sent: list[bool] = []
    where = page.url
    store_site = site_of(urlsplit(where).hostname or "")

    def note(request) -> None:
        with contextlib.suppress(Exception):
            if _sends_the_order(request, page, store_site):
                sent.append(True)

    page.on("request", note)
    try:
        solved = assist(page)
    finally:
        with contextlib.suppress(Exception):
            page.remove_listener("request", note)
    if sent or (solved and page.url != where):
        raise UnclearResult(PAGE_MOVED_DURING_SOLVE)
    return solved and not captcha_in_sight(page)


def check_no_blocker(page: Page, assist: CaptchaAssist | None = None, captcha_later: bool = False) -> None:
    """Things only the buyer can get past. Before the click, none of them cost anything.

    `assist` lets the buyer solve a CAPTCHA in sight; it's checked again after. `captcha_later` lets one
    through, for the assist after approval to handle (the phone is told)."""
    if link_code_box_open(page.frames):
        raise CheckoutError(LINK_BOX_MESSAGE)
    if captcha_later:
        return
    if captcha_in_sight(page) and (assist is None or not _solve_before_press(page, assist)):
        raise CheckoutError(CAPTCHA_MESSAGE)
    if any(_is_captcha_text(text) for text in _error_texts(page)):
        raise CheckoutError(CAPTCHA_MESSAGE)


def _error_texts(page: Page) -> list[str]:
    found: list[str] = []
    for frame in page.frames:
        with contextlib.suppress(Exception):
            found += frame.evaluate(ERROR_TEXTS_JS)
    return found


def name_failure(texts: list[str]) -> CheckoutError:
    """Turn the store's words into a named failure. Only a clear no leaves the host unblocked."""
    words = DIGIT_RUN.sub("...", " ".join(texts))[:300]
    if any(_is_captcha_text(text) for text in texts):
        return UnclearResult(CAPTCHA_MESSAGE)
    if REFUSAL_TEXT.search(words):
        return Declined(f"{STORE_REFUSED}: {words}")
    if FIELD_TEXT.search(words):
        return FieldRejected(f"{FIELD_REJECTED}: {words}")
    return UnclearResult(f"the store showed an error, but the card may still have been charged: {words}")


def _stripe_error(response) -> str:
    """Only the reason fields of a Stripe refusal, never the rest of the body."""
    try:
        error = response.json().get("error", {})
    except Exception:
        return ""
    reason = " ".join(str(error[key]) for key in ("code", "decline_code", "message") if error.get(key))
    return f" ({DIGIT_RUN.sub('...', reason)[:160]})" if reason else ""


def network_summary(responses: list) -> str:
    """What the page sent after the click: method, host, path and status. Never a body."""
    lines, telemetry = [], []
    for response in responses:
        parts = urlsplit(response.url)
        method = response.request.method
        if is_telemetry(response.url):
            telemetry.append(parts.hostname)
            continue
        if method != "POST" and parts.hostname != "api.stripe.com":
            continue
        reason = (
            _stripe_error(response) if parts.hostname == "api.stripe.com" and response.status >= 400 else ""
        )
        path = re.sub(r"[0-9]{6,}", "...", parts.path)
        lines.append(f"{method} {parts.hostname}{path} {response.status}{reason}")
    if lines:
        return "; ".join(lines[-8:])
    if telemetry:
        return f"only analytics or error reports ({', '.join(dict.fromkeys(telemetry))})"[:300]
    return "no request was seen, though a page can pay in ways this tool can't see"


def _page_state(page: Page) -> tuple[str, bool, list[str]] | None:
    """(path, reloaded since the click, error texts), or None while the page is mid-navigation."""
    try:
        path, reloaded = page.evaluate("() => [location.pathname, !window.__agentPayMark]")
    except Exception:
        return None
    return path, reloaded, _error_texts(page)


def _fresh_errors(state: tuple[str, bool, list[str]], before: list[str], cleared: bool) -> list[str]:
    _, reloaded, errors = state
    # After a reload every error is new; without one, only texts that weren't there before count.
    fresh = errors if reloaded else [text for text in errors if text not in before]
    # Emptying the card boxes can itself make a store complain that they're empty.
    return [t for t in fresh if not cleared or _is_captcha_text(t) or not FIELD_TEXT.search(t)]


def _stripe_refusal(responses: list) -> CheckoutError | None:
    for response in responses:
        if urlsplit(response.url).hostname == "api.stripe.com" and response.status == 402:
            return Declined(f"{STORE_REFUSED}{_stripe_error(response)}")
    return None


# Shopify's checkout asks for the order with SubmitForCompletion and then polls PollForReceipt; each answer
# carries a receipt. "Refused, nothing charged" only on exactly the shape seen on 2026-11-11: the latest
# receipt a FailedReceipt whose processingError is a PaymentFailed with code INCORRECT_CVC, no receipt
# processed or holding a purchase order, and the page still on the checkout with no taken-order words.
# Anything else stays unclear.
SHOPIFY_RECEIPT_CALLS = {"SubmitForCompletion", "PollForReceipt"}
SHOPIFY_CHECKOUT_HOSTS = {"checkout.shopify.com"}
SHOPIFY_CARD_REFUSALS = {"INCORRECT_CVC"}
NOTHING_CHARGED = "the card was refused, nothing charged"


def _from_the_checkout(response, page_url: str) -> bool:
    """An xhr or fetch POST to the checkout page's own site or Shopify's checkout host."""
    request = response.request
    host = urlsplit(response.url).hostname or ""
    own = bool(host) and site_of(host) == site_of(urlsplit(page_url).hostname or "")
    asked = request.method == "POST" and request.resource_type in ("xhr", "fetch")
    return asked and (own or host in SHOPIFY_CHECKOUT_HOSTS)


def _shopify_receipt(response, page_url: str) -> dict:
    """{"shopify_receipt": {type, error_type, code, purchase_order}} from a Shopify checkout receipt answer,
    else {}. Only those four are kept; the rest of the body is dropped here."""
    parts = urlsplit(response.url)
    operation = parse_qs(parts.query).get("operationName", [""])[0]
    if operation not in SHOPIFY_RECEIPT_CALLS or "/checkouts/" not in parts.path or response.status >= 400:
        return {}
    if not _from_the_checkout(response, page_url):
        return {}
    with contextlib.suppress(Exception):
        data = response.json().get("data") or {}
        submitted = data.get("submitForCompletion")
        receipt = (submitted.get("receipt") if isinstance(submitted, dict) else None) or data.get("receipt")
        if not isinstance(receipt, dict):
            return {}
        error = receipt.get("processingError") if isinstance(receipt.get("processingError"), dict) else {}
        return {
            "shopify_receipt": {
                "type": str(receipt.get("__typename") or "")[:40],
                "error_type": str(error.get("__typename") or "")[:40],
                "code": str(error.get("code") or "")[:40],
                "purchase_order": bool(receipt.get("purchaseOrder")),
            }
        }
    return {}


def _shopify_refusal(responses: list) -> ReceiptRefused | None:
    """Decided on the latest receipt: a refused card only if it is a FailedReceipt with a PaymentFailed
    INCORRECT_CVC, and no receipt at all was processed or holds a purchase order."""
    receipts = [
        answer.reason["shopify_receipt"] for answer in responses if "shopify_receipt" in answer.reason
    ]
    if not receipts or any(r["purchase_order"] or r["type"] == "ProcessedReceipt" for r in receipts):
        return None
    last = receipts[-1]
    refused = last["type"] == "FailedReceipt" and last["error_type"] == "PaymentFailed"
    if refused and last["code"] in SHOPIFY_CARD_REFUSALS:
        return ReceiptRefused(f"{STORE_REFUSED} (Shopify: {last['code']}): {NOTHING_CHARGED}")
    return None


def _store_server_failure(responses: list, page_url: str = "") -> UnclearResult | None:
    """A server error after the click doesn't mean no charge, so this never counts as a clean decline."""
    for response in responses:
        real = response.request.method == "POST" and not is_telemetry(response.url, page_url)
        if real and response.status >= 500:
            host = urlsplit(response.url).hostname
            return UnclearResult(f"{host} answered {response.status}, but the card may have been charged")
    return None


@dataclass(frozen=True)
class _Sent:
    """A request as its method, address and kind only. Never its body: a card form's POST carries the card."""

    method: str
    url: str
    resource_type: str


@dataclass(frozen=True)
class _Answer:
    """A response as its address and status, plus only the reason fields of a Stripe refusal."""

    url: str
    status: int
    request: _Sent
    reason: dict = field(default_factory=dict)

    def json(self) -> dict:
        return self.reason


def _refusal_reason(response) -> dict:
    if urlsplit(response.url).hostname != "api.stripe.com" or response.status < 400:
        return {}
    with contextlib.suppress(Exception):
        error = response.json().get("error", {})
        return {"error": {key: error[key] for key in ("code", "decline_code", "message") if key in error}}
    return {}


def _origin(url: str) -> str:
    """scheme://host:port of a web address; "extension" for the browser's own extensions; "" otherwise."""
    parts = urlsplit(url)
    if parts.scheme == "chrome-extension":
        return "extension"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    return f"{parts.scheme}://{parts.hostname}:{parts.port or (443 if parts.scheme == 'https' else 80)}"


class _AfterClick:
    """What the page sent after a press. Any yes, or any call still running, rules out calling it failed.

    Holds no Playwright Request or Response: a Request keeps its POST body, which for a card form is the card.
    (The Playwright client still receives each body in its request event; see the checkout worker README.)"""

    def __init__(self, page: Page):
        self.page = page
        self.responses: list[_Answer] = []
        # Weakly keyed by Playwright's own request object: never kept alive here, and no id() reuse.
        self.requests: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
        self.answered: weakref.WeakSet = weakref.WeakSet()
        # Every request that counts, whatever its method, as method, address and kind only: kept apart from
        # the weak map so a finished or failed one is never forgotten.
        self.sent: list[_Sent] = []
        # WebSockets opened and frames sent after the press: counted, never read (a frame could carry
        # the card).
        self.socket_activity = 0
        # Analytics and error reports sent after the press (is_telemetry): never counted as a call, only
        # numbered, so a clean "not charged" can ask for more proof when there were any.
        self.telemetry = 0
        page.on("websocket", self._note_socket)
        page.on("response", self._note_response)
        page.on("request", self._note_request)

    @staticmethod
    def _sent(request) -> _Sent:
        return _Sent(request.method, request.url, request.resource_type)

    def _note_response(self, response) -> None:
        request = response.request
        sent = self.requests.get(request) or self._sent(request)
        self.answered.add(request)
        reason = _refusal_reason(response) or _shopify_receipt(response, self.page.url)
        self.responses.append(_Answer(response.url, response.status, sent, reason))

    def _note_request(self, request) -> None:
        sent = self._sent(request)
        self.requests[request] = sent
        if self._counts(sent):
            self.sent.append(sent)
        elif is_telemetry(sent.url, self._page_url()):
            self.telemetry += 1

    def _note_socket(self, socket) -> None:
        self.socket_activity += 1
        socket.on("framesent", self._note_frame)

    def _note_frame(self, _payload) -> None:
        self.socket_activity += 1

    def stop(self) -> None:
        self.page.remove_listener("response", self._note_response)
        self.page.remove_listener("request", self._note_request)
        self.page.remove_listener("websocket", self._note_socket)

    def _page_url(self) -> str:
        return getattr(self.page, "url", "")

    def _counts(self, request: _Sent) -> bool:
        real = request.method != "GET" or request.resource_type in ("xhr", "fetch", "document")
        return real and not is_telemetry(request.url, self._page_url())

    def a_call_running(self) -> bool:
        return any(
            self._counts(sent) and key not in self.answered for key, sent in list(self.requests.items())
        )

    def nothing_sent(self) -> bool:
        """Nothing at all went out after the press: no counted request of any method, answered, failed or
        running, no WebSocket opened or frame sent, and no service worker that could send unseen."""
        sent = self.sent or any(self._counts(answer.request) for answer in self.responses)
        if self._a_service_worker_could_send():
            return False
        return not sent and not self.socket_activity and not self.a_call_running()

    def _a_service_worker_could_send(self) -> bool:
        """A service worker of the page's own origins or any of its frames' (a worker can only act for pages
        of its own origin). The browser's own extension workers (chrome-extension://, which a headless
        Chromium runs) can't, and counting them made "nothing sent" never true. True if unreadable."""
        try:
            origins = {_origin(frame.url) for frame in self.page.frames}
            workers = {_origin(worker.url) for worker in self.page.context.service_workers}
        except Exception:
            return True
        return any(origin in origins or not origin for origin in workers - {"extension"})

    def a_call_succeeded(self) -> bool:
        return any(self._counts(answer.request) and answer.status < 400 for answer in self.responses)

    def verdict(self) -> CheckoutError | None:
        return _stripe_refusal(self.responses) or _store_server_failure(self.responses, self._page_url())

    def receipt_refusal(self) -> CheckoutError | None:
        """Read before the page's texts: the store's own answer outranks the error texts it then shows. A
        5xx from another store call after the press means a charge can't be ruled out, whatever the receipt
        says."""
        refused = _shopify_refusal(self.responses)
        failure = _store_server_failure(self.responses, self._page_url()) if refused else None
        return UnclearResult(f"{failure} (the receipt said: {refused})") if failure else refused


CARD_FORM_WAIT_MS = 15000
AFTER_CARD_WAIT_MS = 30000


def open_card_form(page: Page, text: str) -> None:
    """Presses the button that reveals the card boxes, if they aren't showing yet. It doesn't judge the
    button: the phone approval is the safeguard, since no card reaches the page before it."""
    if find_card_box(page.frames, "number"):
        return
    button, is_choice = find_step_target(page.frames, text)
    if not button:
        raise CheckoutError(f"no button named {text!r} on this page, and no choice either")
    if not is_choice and button_is_covered(button):
        raise CheckoutError(COVERED_MESSAGE)
    button.click(timeout=10000)
    for _ in range(CARD_FORM_WAIT_MS // 250):
        page.wait_for_timeout(250)
        if find_card_box(page.frames, "number"):
            return
    raise CheckoutError(
        f"pressing {text!r} didn't show the card boxes. Read the page to see what it did before "
        "doing anything else"
    )


def _address_only(url: str) -> str:
    """A store that sends a form by GET would put the card in the query, and this text goes to the agent."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{DIGIT_RUN.sub('...', unquote_plus(parts.path))}"


def _failure_on_page(texts: list[str], moved: bool) -> CheckoutError:
    """Once the page has moved on the card may well have gone through, so its words can't prove a refusal. A
    thank-you page saying "if your payment failed, contact support" must not read as a clean decline."""
    failure = name_failure(texts)
    if moved and not isinstance(failure, UnclearResult):
        return UnclearResult(f"the page moved on but also says: {failure}")
    return failure


def _order_words_shown(page: Page) -> bool:
    for frame in page.frames:
        with contextlib.suppress(Exception):
            if ORDER_TAKEN.search(frame.inner_text("body")):
                return True
    return False


def _wait_for_outcome(
    page: Page,
    start_path: str,
    before: list[str],
    wipe: Callable[[], bool] = lambda: True,
    watch: _AfterClick | None = None,
    answered: Callable[[], bool] = lambda: False,
    assist: CaptchaAssist | None = None,
    pressed: str = "the order button",
) -> str:
    """Only report success if the store moved on, or says in its own marked words that it took the order. A
    refusal or silence is an error, not a success.

    A checkout session passes `answered` for pages that move on with the same address. With `assist`, a
    challenge after the press is the buyer's to solve; the wait doesn't count the time they take. `pressed`
    names the button for a SentNothing message.
    """
    started = time.monotonic()
    deadline = started + OUTCOME_WAIT_S
    cleared = False
    while time.monotonic() < deadline:
        state = _page_state(page)
        refused = watch.receipt_refusal() if watch and state else None
        if refused:
            # The page is read first: one that moved on, or says the order was taken, outranks the receipt.
            if state[0] != start_path or _order_words_shown(page):
                raise UnclearResult(f"the page moved on but the receipt says: {refused}")
            raise refused
        if state:
            done = store_pages.order_done(page)
            if done:
                return f"{DIGIT_RUN.sub('...', done)} ({_address_only(page.url)})"
            failed = store_pages.order_failed_after_payment(page)
            if failed:
                raise UnclearResult(
                    f"the store says the order failed after the payment: {DIGIT_RUN.sub('...', failed)}"
                )
            fresh = _fresh_errors(state, before, cleared)
            if fresh:
                raise _failure_on_page(fresh, moved=state[0] != start_path)
            # An open challenge, or a tick box drawn after the press (Stripe's own hCaptcha, 2026-12-01).
            if captcha_waiting(page.frames) or captcha_box_unsolved(page.frames):
                if captcha_only_in_processor_frames(page.frames):
                    raise UnclearResult(CAPTCHA_MESSAGE + PROCESSOR_CAPTCHA_NOTE)
                solving = time.monotonic()
                # The card wipe keeps its clock while the buyer solves: the card leaves the form on time.
                if assist is None or not assist(page, on_tick=wipe):
                    raise UnclearResult(CAPTCHA_MESSAGE)
                deadline += time.monotonic() - solving
                continue
            if link_code_box_open(page.frames):
                raise UnclearResult(f"{LINK_BOX_MESSAGE}. The card was already submitted")
            if state[0] != start_path or answered():
                return f"{DIGIT_RUN.sub('...', page.title())} ({_address_only(page.url)})"
        refusal = watch.verdict() if watch else None
        if refusal:
            raise _refusal_with_the_pages_words(page, refusal, start_path, before, wipe)
        cleared = wipe()
        if watch and cleared and time.monotonic() - started >= NOTHING_SENT_S:
            silent = _sent_nothing(page, watch, start_path, pressed, NOTHING_SENT_S, before)
            if silent:
                raise silent
        page.wait_for_timeout(500 if cleared else 100)
    raise UnclearResult(f"no confirmation from the store after {OUTCOME_WAIT_S} seconds; check Wallet first")


# How long a processor's refusal waits for the page's own words about it. Stripe's 402 reached the watch a
# moment before the store's page drew "Your card's security code is incorrect" in about 1 of 32 runs of the
# failure recorder's test on CI (#220, #233), and the same refusal came out "failed" instead of "unclear".
# Reproduced every time with the page's text drawn 400 ms after the answer.
REFUSAL_WORDS_WAIT_MS = 1500


def _refusal_with_the_pages_words(
    page: Page, refusal: CheckoutError, start_path: str, before: list[str], wipe: Callable[[], bool]
) -> CheckoutError:
    """A processor's clean refusal is reported only once the page has had its say. The page's words outrank
    it, as they do when they show first: a field named after the press stays unclear (final_outcome), and a
    page that moved on is unclear. Anything that isn't a clean refusal is reported as it is."""
    if not isinstance(refusal, Declined):
        return refusal
    deadline = time.monotonic() + REFUSAL_WORDS_WAIT_MS / 1000
    while time.monotonic() < deadline:
        cleared = wipe()  # the card boxes are still emptied on time meanwhile
        state = _page_state(page)
        if state:
            moved = state[0] != start_path
            fresh = _fresh_errors(state, before, cleared)
            if fresh:
                return _failure_on_page(fresh, moved)
            if moved:
                return UnclearResult(f"the page moved on but the processor said: {refusal}")
        page.wait_for_timeout(100)
    return refusal


def _fill_email_if_empty(frames: list[Frame], email: str) -> None:
    # Only on the store's own page. In a Stripe frame a known email opens Link's code box, so that's left to
    # the agent, before the phone is asked, where a code box can still be seen and closed.
    box = _find(
        [frame for frame in frames if on_the_stores_site(frame)],
        [
            'input[autocomplete="email"]',
            'input[type="email"]',
            'input[name*="email" i]',
            'input[id*="email" i]',
        ],
    )
    if box and email and not box.input_value():
        _set_value(box, [email])


def link_code_box_open(frames: list[Frame]) -> bool:
    """Stripe Link can claim a known email and wait for a code, which holds up the payment."""
    pattern = re.compile(r"enter the code sent to", re.IGNORECASE)
    for frame in frames:
        with contextlib.suppress(Exception):
            match = frame.get_by_text(pattern)
            if any(match.nth(index).is_visible() for index in range(match.count())):
                return True
    return False


def _name_patterns(text: str) -> list[re.Pattern]:
    """An exact name wins, then whole words, then partial, so "Pay" can't pick "PayPal" over "Pay $4"."""
    # Playwright passes these to the page as /source/, where a bare slash would end the expression.
    words = re.escape(text).replace("/", r"\/")
    forms = (rf"^\s*{words}\s*$", rf"(?<!\w){words}(?!\w)", words)
    return [re.compile(form, re.IGNORECASE) for form in forms]


def _pay_button(frames: list[Frame], text: str, exact: bool = False) -> Locator | None:
    """Only a button a person could see. Collapsed accordion ones pass is_visible, as at Knit Picks. With
    `exact`, only a button with exactly these words (a review page's flow, PRD-0026 R4)."""
    for pattern in _name_patterns(text)[:1] if exact else _name_patterns(text):
        for frame in frames:
            if not _frame_shows(frame):
                continue
            for match in (frame.get_by_role("button", name=pattern), frame.get_by_role("link", name=pattern)):
                button = _first_on_top(match)
                if button:
                    return button
    return None if exact else _button_by_text(frames, text)


MAX_TEXT_BUTTONS = 60
# Whether any button on the frame shows exactly these words (lowercased, spaces collapsed): one call, so a
# page without one costs no more than that while a caller polls for its button.
HAS_TEXT_BUTTON_JS = """wanted => [...document.querySelectorAll('button, [role=button], input[type=submit]')]
  .some(el => (el.innerText || el.value || '').replace(/\\s+/g, ' ').trim().toLowerCase() === wanted)"""


def _button_by_text(frames: list[Frame], text: str) -> Locator | None:
    """A button whose shown text, its lines joined, is exactly these words, when no name has them. Stripe's
    hosted submit is named "Pay" but its text reads "Pay\\nProcessing" (its spinner's label, hidden from the
    name), so words read from its text found no button: "no button named 'Pay Processing'" on every
    buy.stripe.com link that reached the phone check (2026-11-10 to 11-30). It finds; it never presses."""
    wanted = " ".join(text.split()).lower()
    for frame in frames:
        if not wanted or not _frame_shows(frame):
            continue
        with contextlib.suppress(Exception):
            if not frame.evaluate(HAS_TEXT_BUTTON_JS, wanted):
                continue
            buttons = frame.get_by_role("button")
            for index in range(min(buttons.count(), MAX_TEXT_BUTTONS)):
                button = buttons.nth(index)
                if " ".join(button.inner_text(timeout=1000).split()).lower() == wanted and _is_live(button):
                    return button
    return None


def _choice(frame: Frame, name: re.Pattern) -> Locator | ElementHandle | None:
    """A radio to press, by its label if it has one: stores hide the real input, and some ignore clicks."""
    radios = frame.get_by_role("radio", name=name, include_hidden=True)
    for index in range(radios.count()):
        radio = radios.nth(index)
        label = radio.evaluate_handle("el => el.labels && el.labels[0]").as_element()
        if label and label.is_visible():
            return label
        if _is_live(radio):
            return radio
    return None


def find_step_target(frames: list[Frame], words: str) -> tuple[Locator | ElementHandle | None, bool]:
    """What the agent named: (a button or link, False), or (a radio or tab, True), which send nothing."""
    for pattern in _name_patterns(words):
        for frame in frames:
            if not _frame_shows(frame):
                continue
            for role in ("button", "link", "tab"):
                button = _first_on_top(frame.get_by_role(role, name=pattern))
                if button:
                    return button, role == "tab"  # a tab only switches view, like a radio
            choice = _choice(frame, pattern)
            if choice:
                return choice, True
    return None, False


def read_controls(frames: list[Frame]) -> list[dict]:
    """What a session reports: the page's live buttons, radios and headings. Never the value of any box."""
    found: list[dict] = []
    for frame in frames:
        # A robot check's own frames hold a checkbox and buttons that aren't the store's.
        if (
            _frame_shows(frame)
            and not CAPTCHA_BOX_FRAME.search(frame.url)
            and not CAPTCHA_FRAME.search(frame.url)
        ):
            with contextlib.suppress(Exception):
                found += frame.evaluate(READ_CONTROLS_JS)
    # Links go last: there can be plenty, and the next step is rarely one.
    found.sort(key=lambda control: control["kind"] == "button" and control["link"])
    return _capped(found)


def _capped(controls: list[dict]) -> list[dict]:
    kept, seen = [], {}
    for control in controls:
        kind = control["kind"]
        seen[kind] = seen.get(kind, 0) + 1
        if seen[kind] <= MOST_OF_A_KIND:
            kept.append(control)
    return kept


def _tick_note(control: dict) -> str | None:
    """A tick box worth a word: one the order needs, or one that signs the buyer up or costs more."""
    text = DIGIT_RUN.sub("...", control["text"])
    if LINK_BOX.search(text):
        return None
    if control["selected"]:
        if REPEATS.search(text):
            return f'A box is already ticked: "{text}". It can charge again. {UNTICK}'
        return None if HARMLESS_WHEN_TICKED.search(text) else f'A box is already ticked: "{text}". {UNTICK}'
    if control["required"] or (TERMS.search(text) and not SIGN_UP.search(text)):
        return (
            f'A box is not ticked: "{text}". The order will probably fail without it. Tick it in the browser '
            "if the person is happy with what it says."
        )
    return None


def _store_frames(frames: list[Frame]) -> list[Frame]:
    return [frame for frame in frames if on_the_stores_site(frame) and _frame_shows(frame)]


def _without_text_message_consent(words: list[list]) -> tuple[str, str]:
    """The page's words, and the same length of text with "recurring" blanked out where it only describes the
    texts someone agrees to get. The sentence is read whole, within its own block of text."""
    text, starts = "", [0]
    for piece, new_block in words:
        if new_block:
            starts.append(len(text))
        text += piece + " "
    starts.append(len(text))
    kept = text
    for found in TEXTS_RECURRING.finditer(text):
        if any(found.start() < at < found.end() for at in starts):
            continue
        start = max(at for at in starts if at <= found.start())
        end = min(at for at in starts if at >= found.end())
        stops = [start + stop.end() for stop in NEW_SENTENCE.finditer(text[start:end])]
        start = max([start, *(at for at in stops if at <= found.start())])
        end = min([end, *(at for at in stops if at >= found.end())])
        sentence = text[start:end]
        if TEXTS_CONSENT.search(sentence) and not SPEAKS_OF_CHARGES.search(sentence):
            kept = kept[: found.start(1)] + " " * len(found[1]) + kept[found.end(1) :]
    return text, kept


def _renewal_note(frames: list[Frame]) -> str | None:
    """From all the page's words, as these terms often sit in a collapsed section the buyer never opens."""
    for frame in _store_frames(frames):
        with contextlib.suppress(Exception):
            text, kept = _without_text_message_consent(frame.evaluate(ALL_TEXT_JS))
            found = RENEWAL_TEXT.search(kept)
            if found:
                words = DIGIT_RUN.sub("...", " ".join(text[found.start() : found.end()].split()))
                return (
                    f'The page has renewal terms: "{words}". The phone only shows today\'s total, so say '
                    "that it renews in your description, and tell the person."
                )
    return None


def _extra_on_the_order(lines: list[str]) -> str | None:
    for line in lines:
        if len(line) <= LONGEST_EXTRA_LINE and EXTRA_ITEM.search(line) and usd_amounts(line):
            words = DIGIT_RUN.sub("...", line)
            return f'The order lists an extra: "{words}". Remove it unless the person asked for it.'
    return None


def _empty_email_in_payment_frame(frames: list[Frame]) -> bool:
    for frame in frames:
        if not on_the_stores_site(frame) and _frame_shows(frame):
            with contextlib.suppress(Exception):
                box = _first_live(frame.locator('input[type="email"], input[autocomplete="email"]'))
                if box and not box.input_value():
                    return True
    return False


def page_notes(frames: list[Frame]) -> list[str]:
    """What would make this purchase fail or cost more, in plain words. It stops nothing by itself."""
    notes = []
    for control in read_controls(frames):
        if control["kind"] == "tick":
            notes.append(_tick_note(control))
        elif control["kind"] == "choice" and control["selected"] and REPEATS.search(control["text"]):
            text = DIGIT_RUN.sub("...", control["text"])
            notes.append(
                f'"{text}" is selected, which can charge again. Choose paying once if it\'s offered.'
            )
    if any(LINK_BOX.search(line) for line in _page_lines(frames)):
        notes.append(LINK_NOTE)
    if _empty_email_in_payment_frame(frames):
        notes.append(EMAIL_IN_FRAME_NOTE)
    notes += [_renewal_note(frames), _extra_on_the_order(_page_lines(frames))]
    return list(dict.fromkeys(note for note in notes if note))


def _other_dollar(frames: list[Frame]) -> str | None:
    """Which money a page's "$" really is, if there's any sign it isn't US dollars and it doesn't say."""
    lines = _page_lines(frames)
    if any(USD_SAID.search(line) for line in lines):
        return None
    for line in lines:
        said = OTHER_DOLLAR_SAID.search(line) if len(line) <= LONGEST_CURRENCY_LINE else None
        # "CAD" alone could be drawing software, so the line must be about money.
        if said and MONEY_WORDS.search(line):
            return said[1] or said[0].rstrip("$")
    host = urlsplit(frames[0].page.main_frame.url).hostname or ""
    domain_ending = host.rsplit(".", 1)[-1]
    # .co is popular with US companies, whatever Colombia's money is.
    if domain_ending != "co" and domain_ending in DOLLAR_COUNTRIES:
        return DOLLAR_COUNTRIES[domain_ending]
    for frame in _store_frames(frames):
        with contextlib.suppress(Exception):
            hints = frame.evaluate(CURRENCY_HINTS_JS)
            declared = [code for code in hints.get("declared", []) if code]
            other = next((code for code in [*hints["codes"], *declared] if code and code != "USD"), None)
            if other:
                return other
            # Only the platform's own setting saying USD (never a theme's markup or a display picker)
            # outweighs this frame's language tag and country pickers. Other frames are still read.
            if declared:
                continue
            region = hints["lang"].lower().partition("-")[2]
            named = next((COUNTRY_NAMES[name] for name in hints["countries"] if name in COUNTRY_NAMES), None)
            picked = next(
                (DOLLAR_COUNTRIES[name] for name in hints["countries"] if name in DOLLAR_COUNTRIES), None
            )
            found = named or picked or DOLLAR_COUNTRIES.get(region)
            if found:
                return found
    return None


def _shipping_not_known(lines: list[str]) -> list[list[str]]:
    """The lines that say shipping comes later: one line, or a label alone and the line after it."""
    found = []
    for index, line in enumerate(lines):
        if SHIPPING_UNKNOWN.search(line):
            found.append([line])
            continue
        label_alone = re.fullmatch(r"\W*(?:shipping|delivery|postage)\W*", line, re.IGNORECASE)
        if label_alone and index + 1 < len(lines) and ONLY_A_LATER_AMOUNT.match(lines[index + 1]):
            found.append([line, lines[index + 1]])
    return found


# Whether every place on the page that says these lines is one the buyer can't see at all: inside a box of no
# size that cuts off what's in it, or in a closed drawer fixed past the window's left or right edge.
# ultrasabers.com (2026-12-02): its closed side cart says "Shipping, taxes, and discounts calculated at
# checkout." innerText already leaves out display:none and visibility:hidden. Scrolling moves nothing that is
# fixed to the window, but it can bring in anything else, so only fixed counts. Any doubt answers false.
LINES_OUT_OF_SIGHT_JS = """found => {
  const over = n => (n.parentNode instanceof ShadowRoot ? n.parentNode.host : n.parentElement);
  const up = n => n.assignedSlot || over(n);
  const lines = el => (el.innerText || '').split('\\n').map(line => line.trim()).filter(Boolean);
  const times = (el, said) => {
    const all = lines(el);
    return all.filter((_, i) => said.every((line, k) => all[i + k] === line)).length;
  };
  const beside = box => box.width > 0 && (box.right <= 0 || box.left >= window.innerWidth);
  const textBeside = el => {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const boxes = [];
    while (walker.nextNode()) {
      if (!walker.currentNode.textContent.trim()) continue;
      const range = document.createRange();
      range.selectNodeContents(walker.currentNode);
      boxes.push(...range.getClientRects());
    }
    return boxes.length > 0 && boxes.every(beside);
  };
  // These make "fixed" follow the element that has them, not the window.
  const movers = ['transform', 'translate', 'rotate', 'scale', 'filter', 'backdropFilter', 'perspective',
    'contain'];
  const holdsFixed = style => movers.some(name => (style[name] || 'none') !== 'none')
    || style.willChange !== 'auto';
  const escapes = el => [...el.querySelectorAll('*')]
    .some(n => ['absolute', 'fixed'].includes(getComputedStyle(n).position));
  const outOfSight = el => {
    let absolute = false;
    for (let n = el; n && n !== document.body; n = up(n)) {
      const style = getComputedStyle(n);
      if (!absolute || style.position !== 'static') {
        const box = n.getBoundingClientRect();
        const cut = /hidden|clip/;
        const noWidth = box.width < 1 && cut.test(style.overflowX);
        const shut = noWidth || (box.height < 1 && cut.test(style.overflowY));
        if (shut && !/^(inline|contents)$/.test(style.display) && !escapes(el)) return true;
        absolute = style.position === 'absolute';
      }
      if (style.position === 'fixed') {
        for (let m = up(n); m; m = up(m)) if (holdsFixed(getComputedStyle(m))) return false;
        return window.innerWidth > 0 && beside(n.getBoundingClientRect()) && textBeside(el);
      }
    }
    return false;
  };
  const unseen = (el, said) => {
    const inside = [...el.children].filter(n => getComputedStyle(n).display !== 'none')
      .map(n => [n, times(n, said)]).filter(([, count]) => count);
    const count = inside.reduce((sum, [, one]) => sum + one, 0);
    return count === times(el, said) ? inside.every(([n]) => unseen(n, said)) : outOfSight(el);
  };
  return found.every(said => times(document.body, said) > 0 && unseen(document.body, said));
}"""


def _shipping_to_come(frames: list[Frame]) -> bool:
    """The page tells the buyer that shipping is still to be added. Words they can't see don't count."""
    seen = [(frame, _shipping_not_known(_page_lines([frame]))) for frame in frames]
    said = _shipping_not_known(_page_lines(frames))
    # A label in one frame and its "later" in the next belong to neither, and a page that changed between the
    # two reads isn't known: both refuse.
    if said != [lines for _, found in seen for lines in found]:
        return True
    try:
        return not all(frame.evaluate(LINES_OUT_OF_SIGHT_JS, found) for frame, found in seen if found)
    except Exception:
        return True


def total_problem(frames: list[Frame]) -> str | None:
    """Why the page's total can't go to the phone. A wrong figure there is worse than asking later."""
    other = _other_dollar(frames)
    if other:
        return (
            f'this page writes "$" but its prices look like {other}, not US dollars, and this tool approves '
            "only USD for now. Tell the person"
        )
    if _shipping_to_come(frames):
        return (
            "the total isn't final: shipping is still to be calculated. Fill in the address, and go on to "
            "the next step if there is one, then ask again"
        )
    return None


def total_before_asking(frames: list[Frame]) -> float:
    """The total for the phone when no button is named. A pay-like button can name it, as Ko-fi's does."""
    words = [
        control["text"]
        for control in read_controls(frames)
        if control["kind"] == "button" and PAY_WORDS.search(control["text"])
    ]
    try:
        stripe = _stripe_hosted_total(frames)
        return stripe if stripe is not None else total_from_text(_page_lines(frames), " ".join(words))
    except TotalUnknown as error:
        raise CheckoutError(str(error)) from None


COVERED_MESSAGE = (
    "something is covering the pay button, probably a cookie or sign-up pop-up. Close it, then ask again"
)
# Measuring and hit-testing in one call, with an instant scroll, so nothing can move in between. A page with
# smooth scrolling would otherwise be read mid-glide. The element counts as on top if the hit is the element,
# is inside it, even through a custom element's shadow root or a slot, or is an ancestor: a disabled button's
# clicks land on its parent, and many pay buttons stay disabled until the card is in.
HIT_TEST_HELPERS = """
  const up = n => n.assignedSlot
    || (n.parentNode instanceof ShadowRoot ? n.parentNode.host : n.parentElement);
  const reaches = (from, to) => {
    for (let n = from; n; n = up(n)) if (n === to) return true;
    return false;
  };
  const onTop = (el, x, y) => {
    let top = document.elementFromPoint(x, y);
    while (top && top.shadowRoot) {
      const inner = top.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === top) break;
      top = inner;
    }
    return !top || reaches(top, el) || reaches(el, top);
  };
  const instant = {block: 'center', inline: 'center', behavior: 'instant'};
"""
HIT_TEST_JS = (
    "el => {"
    + HIT_TEST_HELPERS
    + """
  el.scrollIntoView(instant);
  const box = el.getBoundingClientRect();
  const [x, y] = [box.left + box.width / 2, box.top + box.height / 2];
  return {onTop: onTop(el, x, y), x, y};
}"""
)
# For the iframe holding the element: the same point, in this page's view. The point inside is measured from
# that iframe, so scrolling this page can't make it stale.
HOLDER_HIT_TEST_JS = (
    "(el, [insideX, insideY]) => {"
    + HIT_TEST_HELPERS
    + """
  const point = () => {
    const box = el.getBoundingClientRect();
    return [box.left + el.clientLeft + insideX, box.top + el.clientTop + insideY];
  };
  let [x, y] = point();
  if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) {
    el.scrollIntoView(instant);
    [x, y] = point();
  }
  return {onTop: onTop(el, x, y), x, y};
}"""
)


# The same two hit-tests where the element is now, never scrolling: elementFromPoint finds nothing outside the
# window, which onTop would count as on top, so a point there counts as covered.
IN_VIEW = "const inView = (x, y) => x >= 0 && y >= 0 && x < innerWidth && y < innerHeight;"
HIT_TEST_IN_PLACE_JS = (
    "el => {"
    + HIT_TEST_HELPERS
    + IN_VIEW
    + """
  const box = el.getBoundingClientRect();
  const [x, y] = [box.left + box.width / 2, box.top + box.height / 2];
  return {onTop: inView(x, y) && onTop(el, x, y), x, y};
}"""
)
HOLDER_IN_PLACE_JS = (
    "(el, [insideX, insideY]) => {"
    + HIT_TEST_HELPERS
    + IN_VIEW
    + """
  const box = el.getBoundingClientRect();
  const [x, y] = [box.left + el.clientLeft + insideX, box.top + el.clientTop + insideY];
  return {onTop: inView(x, y) && onTop(el, x, y), x, y};
}"""
)


# Squarespace's checkout column scrolls inside boxes that clip. The covered check centres the button, and with
# little below it the column then ends there, leaving the card frame above the column's top edge, so the card
# boxes count as unseen (shopgocozy.com and nameart.com, VPS no-card runs, 2026-11-13). The button at the
# column's bottom edge keeps the card frame above it in view, as the worker's navigator leaves the page.
BUTTON_AT_THE_BOTTOM_JS = "el => el.scrollIntoView({block: 'end', inline: 'nearest', behavior: 'instant'})"


def _button_at_the_bottom(button: Locator) -> None:
    """Scrolls only. If it fails, the card boxes are looked for as they are: not found, nothing is typed."""
    with contextlib.suppress(Exception):
        button.evaluate(BUTTON_AT_THE_BOTTOM_JS, timeout=5000)


def _covered_where_it_is(button: Locator) -> bool:
    """The covered check where the button now sits, never scrolling it, so a bar fixed at the window's bottom
    edge counts. True if it can't be read."""
    try:
        return button_is_covered(button, in_place=True)
    except Exception:
        return True


def button_is_covered(button: Locator, in_place: bool = False) -> bool:
    """Checks the button, then each iframe holding it, since a pop-up on the page can cover a whole iframe.
    `in_place` checks it where it is, without scrolling: a point outside the window counts as covered."""
    script, holder_script = (
        (HIT_TEST_IN_PLACE_JS, HOLDER_IN_PLACE_JS) if in_place else (HIT_TEST_JS, HOLDER_HIT_TEST_JS)
    )
    hit = button.evaluate(script, timeout=5000)
    if not hit["onTop"]:
        return True
    frame = button.element_handle(timeout=5000).owner_frame()
    while frame and frame.parent_frame:
        hit = frame.frame_element().evaluate(holder_script, [hit["x"], hit["y"]])
        if not hit["onTop"]:
            return True
        frame = frame.parent_frame
    return False


def _read_box(box: Locator | ElementHandle, script: str, value=None):
    """A box that's gone mustn't cost Playwright's usual 30 seconds. Only a locator takes a time limit."""
    limit = {"timeout": 500} if isinstance(box, Locator) else {}
    return box.evaluate(script, value, **limit)


def _empty_box(box: Locator | ElementHandle) -> None:
    if _read_box(box, "el => el.tagName") == "SELECT":
        box.select_option(index=0, timeout=500)
    else:
        _read_box(box, SET_BOX_JS, "")


def _clear(fields: list[Locator | ElementHandle]) -> None:
    """Empty the card fields if they're still there, so nothing later can read them off the page."""
    for box in fields:
        with contextlib.suppress(Exception):
            _empty_box(box)


def still_filled(fields: list[Locator | ElementHandle]) -> bool:
    """A dropdown can't be empty, so only text boxes are checked. A box that's gone holds nothing."""
    for box in fields:
        with contextlib.suppress(Exception):
            if _read_box(box, "el => el.tagName !== 'SELECT' && !!el.value"):
                return True
    return False


def forget_boxes(fields: list[Locator | ElementHandle]) -> None:
    for box in fields:
        with contextlib.suppress(Exception):
            _read_box(box, FORGET_BOX_JS)


class _CardWipe:
    """Clears the card at the ceiling, if the store hasn't answered before then."""

    def __init__(self, fields: list[Locator]):
        self.fields, self.done = fields, False
        self.deadline = math.inf

    def start_ceiling(self) -> None:
        self.deadline = time.monotonic() + CLEAR_CEILING_S

    def step(self) -> bool:
        if not self.done and time.monotonic() >= self.deadline:
            self.clear()
        return self.done

    def clear(self) -> None:
        if not self.done:
            _clear(self.fields)
            self.done = True


def same_origin(url: str, approved: str) -> bool:
    here, there = urlsplit(url), urlsplit(approved)
    return (here.scheme, here.hostname, here.port) == (there.scheme, there.hostname, there.port)


def _press_after_card(
    page: Page,
    button: Locator,
    text: str,
    pay_button: str,
    limit_usd: float,
    attempt: _Attempt,
    review_page: bool = False,
    approved_url: str = "",
    assist: CaptchaAssist | None = None,
    before_press: Callable[[], None] | None = None,
) -> Locator:
    """Some stores show the order button only once the card is saved. Returns that button, total checked.

    With `review_page` (Squarespace, PRD-0026) the order button counts only on a review page: its exact name,
    live, and no card box showing. Its total must then equal the approved one to the cent, or nothing more is
    pressed (ReviewStopped). Right before that press the page must still be on `approved_url`'s site with the
    button uncovered. The button that saved the card is pressed once, here, whatever happens next.

    If that press sends nothing at all for AFTER_CARD_QUIET_S (Stripe held it back in the browser, as Link's
    re-ticked sign-up did at shopgocozy.com on 2026-11-30 and 2026-12-01), the card boxes are emptied and,
    once nothing has left a settle window later either, SentNothing ends it clean."""
    _last_check(before_press, lambda: confirm_total(page, button, limit_usd, 0))
    before = _error_texts(page)
    start_path = page.evaluate("() => location.pathname")
    _mark_invalid_before(page)
    watch = _AfterClick(page)
    started = time.monotonic()
    # From here the card has left the form, so no failure can be called clean but a provable SentNothing.
    attempt.clicked = True
    try:
        button.click(timeout=10000)
        for _ in range(AFTER_CARD_WAIT_MS // 250):
            page.wait_for_timeout(250)
            check_no_blocker(page, assist)
            if review_page:
                order_button = _review_order_button(page, pay_button)
                if order_button:
                    _confirm_review_total(page, order_button, limit_usd)
                    _check_review_press(page, order_button, approved_url)
                    return order_button
            else:
                order_button = _pay_button(page.frames, pay_button)
                if order_button:
                    confirm_total(page, order_button, limit_usd, SETTLE_S)
                    return order_button
            if time.monotonic() - started >= AFTER_CARD_QUIET_S and _nothing_left(page, watch, start_path):
                _stop_if_sent_nothing(page, watch, start_path, text, attempt, before)
    finally:
        watch.stop()
    raise UnclearResult(
        f"pressing {text!r} didn't lead to a button named {pay_button!r}. No order was seen, but check Wallet"
    )


def _last_check(before_press: Callable[[], None] | None, recheck: Callable[[], None]) -> None:
    """The caller's last word before a press that can send the order (the checkout worker asks its relay
    whether the job is still open, PRD-0035 R7), then the page's own checks again, so that no wait on the
    network sits between the last total check and the click. What either raises stops the press: it's never
    suppressed, and nothing is pressed again. Without a hook, nothing changes."""
    if before_press is None:
        return
    before_press()
    recheck()


def _stop_if_sent_nothing(
    page: Page, watch: _AfterClick, start_path: str, text: str, attempt: _Attempt, before: list[str]
) -> None:
    """Empties the card boxes, then raises SentNothing if nothing has left the page a settle window later and
    the boxes stayed empty. Returns if something was sent after all: the usual wait goes on."""
    _clear(attempt.fields)
    if still_filled(attempt.fields):
        raise UnclearResult(BOXES_NOT_EMPTIED.format(pressed=text))
    silent = _sent_nothing(page, watch, start_path, text, AFTER_CARD_QUIET_S, before)
    if silent:
        raise silent


# A card-number box drawn on the page (PRD-0026 R5). A box this tool typed into has had its autocomplete
# word moved to data-was-autocomplete (FORGET_BOX_JS), so both are read.
CARD_NUMBER_DRAWN_JS = """() => [...document.querySelectorAll('input')].some(el => {
  const named = el.autocomplete === 'cc-number' || el.getAttribute('data-was-autocomplete') === 'cc-number'
    || el.name === 'number' || /card[-_]?number|ccnum/i.test(`${el.name} ${el.id}`);
  const box = el.getBoundingClientRect();
  return named && box.width > 1 && box.height > 1;
})"""
# How long a review page's total gets to settle (a late tax line) before it's read, and the gap between the
# two reads that must both equal the approved total.
REVIEW_SETTLE_MS = 1500
REVIEW_REREAD_MS = 500


def _frame_drawn(frame: Frame) -> bool:
    """Every iframe holding this frame is drawn at all. Unlike _frame_shows it ignores scrolling and clipping:
    a card frame scrolled out of view still counts. One that can't be read counts as drawn."""
    while frame.parent_frame:
        try:
            if not frame.frame_element().is_visible():
                return False
        except Exception:
            return True
        frame = frame.parent_frame
    return True


def _card_box_may_show(frames: list[Frame]) -> bool:
    """A card-number box drawn in any drawn frame, even scrolled out of view. A frame that can't be read
    counts as showing one: the order button is never pressed beside a card box."""
    for frame in frames:
        try:
            if not _frame_drawn(frame):
                continue
            if frame.evaluate(CARD_NUMBER_DRAWN_JS):
                return True
        except Exception:
            return True
    return False


def _review_order_button(page: Page, text: str) -> Locator | None:
    """The review page's order button: exactly these words, live, in the store's own page (never a button in
    an iframe, which an ad or widget can draw), with no card box showing in any frame. A partial match
    ("Review & Purchase") or a button still beside the card boxes is never it. A drawn one below the fold of
    a scrolling checkout column is scrolled to first, as a person would."""
    if _card_box_may_show(page.frames):
        return None
    with contextlib.suppress(Exception):
        match = page.main_frame.get_by_role("button", name=_name_patterns(text)[0])
        for index in range(match.count()):
            button = match.nth(index)
            if button.is_visible():
                button.scroll_into_view_if_needed(timeout=5000)
                if _is_live(button):
                    return button
    return None


# The card went to the store with the press before the review page, and what that press does there isn't
# recorded yet (PRD-0026 R6), so the buyer is told to check, never that nothing was charged.
AFTER_REVIEW_STOP = (
    "No order was sent, but the card had already gone to the store, so check Wallet for a hold"
)


def review_total_message(total: float, approved: float) -> str:
    return (
        f"the review page's total is ${total:.2f}, not the approved ${approved:.2f}, so its order button "
        f"wasn't pressed. {AFTER_REVIEW_STOP}"
    )


REVIEW_TOTAL_UNKNOWN = (
    f"the review page's total couldn't be read, so its order button wasn't pressed. {AFTER_REVIEW_STOP}"
)
REVIEW_CHANGED = (
    "the review page changed while its total was read (a card box or the order button came and went), so "
    f"its order button wasn't pressed. {AFTER_REVIEW_STOP}"
)
REVIEW_MOVED = (
    f"the review page wasn't on the approved site, so its order button wasn't pressed. {AFTER_REVIEW_STOP}"
)
REVIEW_COVERED = (
    "something was covering the review page's order button, probably a pop-up, so it wasn't pressed. "
    f"{AFTER_REVIEW_STOP}"
)


def _review_total(page: Page, button: Locator) -> float:
    try:
        return read_total(page.frames, button)
    except CheckoutError:
        raise ReviewStopped(REVIEW_TOTAL_UNKNOWN) from None


def _confirm_review_total(page: Page, button: Locator, approved_usd: float) -> None:
    """Two reads, after the page settled, each exactly the approved total: higher or lower stops (R5, R6).
    In the worker `approved_usd` is pay()'s limit, which is the approved total itself (its Approvals' max_usd
    is the total, and the relay refuses a worker limit that differs)."""
    page.wait_for_timeout(REVIEW_SETTLE_MS)
    for wait_ms in (0, REVIEW_REREAD_MS):
        page.wait_for_timeout(wait_ms)
        total = _review_total(page, button)
        if _cents(total) != _cents(approved_usd):
            raise ReviewStopped(review_total_message(total, approved_usd))
    # Still a review page after the reads: no card box drawn and the button still live.
    if _card_box_may_show(page.frames) or not _is_live(button):
        raise ReviewStopped(REVIEW_CHANGED)


def _covered_or_unknown(button: Locator) -> bool:
    try:
        return button_is_covered(button)
    except Exception:
        return True  # couldn't be hit-tested: never pressed blind


def _check_review_press(page: Page, button: Locator, approved_url: str) -> None:
    """Last, right before the press (R5, R8): still on the approved site, and nothing covering the button."""
    if not same_origin(page.url, approved_url):
        raise ReviewStopped(REVIEW_MOVED)
    if _covered_or_unknown(button):
        raise ReviewStopped(REVIEW_COVERED)


# Words of a page that took the order, even at the same address.
ORDER_TAKEN = re.compile(
    r"thank you|thanks for your (?:order|purchase)|order (?:is )?(?:confirmed|received|placed|complete)"
    r"|order (?:number|no\.?|#)|payment (?:successful|received|complete)",
    re.IGNORECASE,
)
# Before the press, in every frame: fields already invalid are marked, so only a field the press made invalid
# counts; and WebSockets are counted from the page's side too (opened, or a frame sent), since the browser's
# own socket events can miss some. Counts only: nothing a socket sends is read.
MARK_INVALID_JS = """() => {
  document.querySelectorAll('[aria-invalid="true"]')
    .forEach(el => el.setAttribute('data-agent-pay-was-invalid', ''));
  if (window.__agentPaySockets === undefined && window.WebSocket) {
    window.__agentPaySockets = 0;
    const send = WebSocket.prototype.send;
    WebSocket.prototype.send = function (...args) {
      window.__agentPaySockets++;
      return send.apply(this, args);
    };
    const Original = window.WebSocket;
    window.WebSocket = function (...args) { window.__agentPaySockets++; return new Original(...args); };
    window.WebSocket.prototype = Original.prototype;
    Object.assign(window.WebSocket, {CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3});
  }
}"""
SOCKETS_USED_JS = "() => window.__agentPaySockets || 0"
NEWLY_INVALID_JS = (
    """() => !!document.querySelector('[aria-invalid="true"]:not([data-agent-pay-was-invalid])')"""
)
# How long the page is watched after the refusal, events still arriving, before everything is checked again.
REJECTED_SETTLE_MS = 3000


def _mark_invalid_before(page: Page) -> None:
    for frame in page.frames:
        with contextlib.suppress(Exception):
            frame.evaluate(MARK_INVALID_JS)


def _nothing_left(page: Page, watch: _AfterClick, start_path: str) -> bool:
    """Nothing sent of any kind since the press (no counted request, WebSocket traffic or service worker),
    the same address, and no taken-order words in any frame."""
    if not watch.nothing_sent():
        return False
    with contextlib.suppress(Exception):
        if page.evaluate("() => location.pathname") != start_path:
            return False
    for frame in page.frames:
        with contextlib.suppress(Exception):
            if frame.evaluate(SOCKETS_USED_JS):
                return False
        with contextlib.suppress(Exception):
            if ORDER_TAKEN.search(frame.inner_text("body")):
                return False
    return True


def _refusal_holds(page: Page, watch: _AfterClick, start_path: str) -> bool:
    """Nothing sent, same address, a field the press made invalid, and no taken-order words in any frame."""
    if not _nothing_left(page, watch, start_path):
        return False
    newly_invalid = False
    for frame in page.frames:
        with contextlib.suppress(Exception):
            newly_invalid = newly_invalid or bool(frame.evaluate(NEWLY_INVALID_JS))
    return newly_invalid


# Stripe Link's sign-up section in a processor's frame: its mobile-number box drawn and empty. Stripe holds a
# press back in the browser while it is (shopgocozy.com's Continue, 2026-11-30 and 2026-12-01).
LINK_PHONE_EMPTY_JS = r"""() => [...document.querySelectorAll('input')].some(el => {
  if (!/linkmobilephone/i.test(`${el.name} ${el.id}`) || el.value) return false;
  const b = el.getBoundingClientRect();
  return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden';
})"""
LINK_HELD_IT = (
    'Stripe Link had ticked its "save my info" box again and wanted a mobile number, so Stripe\'s form held '
    "the press back"
)
PAGE_HELD_IT = (
    "The store's page didn't act on it, which is what a silent bot check against a browser on a server does"
)


BOXES_NOT_EMPTIED = (
    "pressing {pressed!r} sent nothing from the browser, but the card boxes couldn't be emptied, so a later "
    "send can't be ruled out"
)


def _pressed_words(button: Locator) -> str:
    """The button's words for a message, digit runs masked; a stand-in if they can't be read."""
    with contextlib.suppress(Exception):
        words = " ".join(_button_text(button).split())
        if words:
            return DIGIT_RUN.sub("...", words)[:60]
    return "the order button"


def _link_wants_a_phone(frames: list[Frame]) -> bool:
    for frame in frames:
        if frame.parent_frame is None or not on_a_processor(frame.url):
            continue
        with contextlib.suppress(Exception):
            if frame.evaluate(LINK_PHONE_EMPTY_JS):
                return True
    return False


def sent_nothing_message(pressed: str, quiet_s: float, link: bool, shown: list[str]) -> str:
    """Never "bot check" when Link held it back: the relay files a bot check as the store's wall."""
    why = LINK_HELD_IT if link else PAGE_HELD_IT
    said = f' The page showed: "{DIGIT_RUN.sub("...", " ".join(shown))[:160]}".' if shown else ""
    return (
        f"not sent: pressing {pressed!r} sent nothing from the browser for {quiet_s:.0f} seconds, not one "
        f"request, so nothing was charged. {why}.{said} The card boxes were emptied. The AI can send this "
        "purchase to the person's phone instead (mode phone_checkout)"
    )


def _sent_nothing(
    page: Page, watch: _AfterClick, start_path: str, pressed: str, quiet_s: float, before: list[str] = ()
) -> SentNothing | None:
    """SentNothing if nothing has left the page since the press, and still nothing a settle window later;
    else None. The caller has emptied the card boxes first, and checks they stayed empty."""
    if not _nothing_left(page, watch, start_path):
        return None
    page.wait_for_timeout(REJECTED_SETTLE_MS)
    if not _nothing_left(page, watch, start_path):
        return None
    shown = [text for text in _error_texts(page) if text not in before]
    return SentNothing(sent_nothing_message(pressed, quiet_s, _link_wants_a_phone(page.frames), shown))


def _ls_refusal_words(page: Page, watch: _AfterClick, start_path: str) -> str | None:
    """Lemon Squeezy's refusal words, if every StoreRefused condition holds now."""
    words = store_pages.refusal_words(page)
    if not words or store_pages.order_done(page) or store_pages.order_failed_after_payment(page):
        return None
    with contextlib.suppress(Exception):
        if page.evaluate("() => location.pathname") != start_path:
            return None
    if not (_stripe_refusal(watch.responses) or store_pages.says_payment_failed(words)):
        return None
    return words if store_pages.pay_button_enabled(page) else None


def _ls_refusal(page: Page, error: CheckoutError, watch: _AfterClick, start_path: str) -> StoreRefused | None:
    """A Lemon Squeezy refusal made certain: every condition, twice, a settle window apart."""
    if not isinstance(error, Declined) or not _ls_refusal_words(page, watch, start_path):
        return None
    page.wait_for_timeout(REJECTED_SETTLE_MS)
    words = _ls_refusal_words(page, watch, start_path)
    if not words:
        return None
    stripe = _stripe_refusal(watch.responses)
    detail = str(stripe)[len(STORE_REFUSED) :] if stripe else ""
    said = DIGIT_RUN.sub("...", words)
    return StoreRefused(f'{STORE_REFUSED}{detail}: the store said "{said}"; {NOTHING_CHARGED}')


def _rejected_before_sending(
    page: Page, error: CheckoutError, watch: _AfterClick, start_path: str, button: Locator | None = None
) -> bool:
    """Every condition, twice, a settle window apart: a refused field still showing, a field the press made
    invalid, nothing sent of any kind, the same address, no words of a taken order. Else not.

    Analytics and error reports don't count as sent (is_telemetry), but when any went out, the pressed order
    button must also be showing and enabled again: the store is waiting for the field, not for an answer.
    abridgeclub.com (Wix, 2026-12-01) sent only frog.wix.com, panorama.wixapps.net and a Sentry report after
    the press and said "City* is invalid"; that ended unclear."""

    def holds() -> bool:
        ready = not watch.telemetry or (button is not None and _button_ready_again(button))
        return ready and _refusal_holds(page, watch, start_path)

    if not isinstance(error, FieldRejected) or not holds():
        return False
    page.wait_for_timeout(REJECTED_SETTLE_MS)
    still_refused = isinstance(name_failure(_error_texts(page)), FieldRejected)
    return still_refused and holds()


def _button_ready_again(button: Locator) -> bool:
    with contextlib.suppress(Exception):
        return button.is_visible() and button.is_enabled()
    return False


def _click_and_wait(
    page: Page,
    button: Locator,
    attempt: _Attempt,
    answered: Callable[[], bool] = lambda: False,
    on_pressed: Callable[[Page], None] | None = None,
    assist: CaptchaAssist | None = None,
    before_press: Callable[[], None] | None = None,
    recheck: Callable[[], None] = lambda: None,
) -> str:
    """`on_pressed` (the checkout worker's failure recorder) sees the page right after the press. It can't
    change the outcome: anything it raises is dropped, and the card wipe's clock is already running.
    `before_press`, then `recheck` (the page's last checks), run before the press: see _last_check."""
    _last_check(before_press, recheck)
    before = _error_texts(page)
    start_path = page.evaluate("() => location.pathname")
    pressed = _pressed_words(button)
    page.evaluate("() => { window.__agentPayMark = true; }")
    _mark_invalid_before(page)
    watch = _AfterClick(page)
    wipe = _CardWipe(attempt.fields)
    attempt.clicked = True
    button.click(timeout=10000)
    wipe.start_ceiling()
    if on_pressed is not None:
        with contextlib.suppress(Exception):
            on_pressed(page)
    try:
        return _wait_for_outcome(page, start_path, before, wipe.step, watch, answered, assist, pressed)
    except CheckoutError as error:
        if isinstance(error, SentNothing) and still_filled(attempt.fields):
            error = UnclearResult(BOXES_NOT_EMPTIED.format(pressed=pressed))
        error = _ls_refusal(page, error, watch, start_path) or error
        words = f"{str(error).rstrip('.')}. After the click: {network_summary(watch.responses)}"
        if _rejected_before_sending(page, error, watch, start_path, button):
            if watch.telemetry:
                said = f"{str(error).rstrip('.')}; after the press: {network_summary(watch.responses)}"
                raise RejectedBeforeSending(f"{NOT_SENT_TELEMETRY} ({said})") from None
            raise RejectedBeforeSending(f"{NOT_SENT} ({str(error).rstrip('.')})") from None
        # A call that answered 200 can't rule out a charge, except the store's own receipt or marked words
        # saying it refused (Shopify's receipt, Lemon Squeezy's refusal box).
        sure = isinstance(error, (UnclearResult, ReceiptRefused, StoreRefused))
        if not sure and (watch.a_call_running() or watch.a_call_succeeded()):
            raise UnclearResult(f"a call went through or is still running, and then: {words}") from None
        raise type(error)(words) from None
    finally:
        watch.stop()
        wipe.clear()


def _order_recheck(
    page: Page, button: Locator, limit_usd: float, approved_url: str, review_page: bool
) -> Callable[[], None]:
    """The order button's checks again, for after a before_press hook: on a review page its exact total, its
    site and nothing covering it; elsewhere the total within the limit."""
    if review_page:

        def review() -> None:
            _confirm_review_total(page, button, limit_usd)
            _check_review_press(page, button, approved_url)

        return review
    return lambda: confirm_total(page, button, limit_usd, 0)


def _unexpected_failure(error: Exception, attempt: _Attempt) -> CheckoutError:
    """Its text is dropped: Playwright errors can quote typed values."""
    return final_outcome(CheckoutError(f"it stopped working partway ({type(error).__name__})"), attempt)


def store_behind(page: Page) -> str:
    """On a processor's own checkout page, the store that sent the buyer there: a block is against that store,
    not everyone using the processor. Empty if the page is the store's, or doesn't say."""
    if not on_a_processor(page.url):
        return ""
    with contextlib.suppress(Exception):
        return urlsplit(page.evaluate("document.referrer")).hostname or ""
    return ""


def tab_id(page: Page) -> str:
    session = page.context.new_cdp_session(page)
    target_id = session.send("Target.getTargetInfo")["targetInfo"]["targetId"]
    session.detach()
    return target_id


def start_tab_guard(page: Page, cdp_url: str, longest_s: float) -> subprocess.Popen | None:
    """So a killed program can't leave the card on the page. Not being able to start it stops nothing. Runs
    before any card goes in, so it's also when Chrome's session files are blocked (browser_memory): if the
    profile can't be found or its session folders can't be locked, the card isn't typed (fail closed)."""
    try:
        found = profile_folder(page)
        if not found:
            raise LookupError("no --user-data-dir on the browser's command line")
        block_session_files(found)
    except Exception:
        raise CheckoutError(SESSION_FILES_NOT_LOCKED) from None
    try:
        return tab_guard.spawn(cdp_url, tab_id(page), longest_s, str(found))
    except Exception:
        return None


def stop_tab_guard(guard: subprocess.Popen | None) -> None:
    if guard:
        guard.terminate()
        guard.wait()
