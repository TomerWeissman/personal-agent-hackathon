# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/navigator.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Drives a store from the product page to its payment step, as a guest, with no AI in the loop.

Heuristics only: a Shopify fast path (its cart permalink), else "Add to cart", then "Check out", a guest
choice, the buyer's details and "Continue" presses, until card boxes and an order button show. It never
presses a button that could send the order: that is done once, after approval, by agent_pay's pay().
A wall at any point ends the job.

With a Learner (learning/session.py), each press is recorded as training data, and when the heuristics find
no way on, the learner records a sanitized stuck event and tries learned rules, then the configured helpers,
for one restricted action. Without one, or when they have nothing, the job ends as it always did.
"""

import contextlib
import json
import logging
import os
import re
import threading
import time
import weakref
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import date
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urljoin, urlsplit

from everything_checkout.legacy.agent_pay.browser import (
    _first_on_top,
    _frame_shows,
    _is_live,
    _name_patterns,
    _page_lines,
    _pay_button,
    button_is_covered,
    find_card_box,
)
from everything_checkout.legacy.agent_pay.card_frames import PROCESSOR_DOMAINS, on_a_processor, on_the_stores_site, site_of
from everything_checkout.legacy.agent_pay.totals import OTHER_CURRENCY, TotalUnknown, named_total, usd_amounts
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Frame, Locator, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from everything_checkout.legacy import fast_walk, polite, stage_clock
from everything_checkout.legacy.address_check import keep_typed_address
from everything_checkout.legacy.departures import Departures, pressed
from everything_checkout.legacy.forms import BUSY_JS, fill_buyer, form_gaps, no_us_country, wait_until_idle
from everything_checkout.legacy.jobs import Job
from everything_checkout.legacy.payment_choice import choose_card_method, open_stripe_card_row
from everything_checkout.legacy.preorder import PREORDER_BUTTON, preorder_title, says_preorder
from everything_checkout.legacy.seller_answers import answer_seller_questions, simulate_seller_answers
from everything_checkout.legacy.shop_optin import creates_account, turn_off_shop_save
from everything_checkout.legacy.step_choices import make_step_choices
from everything_checkout.legacy.stripe_link import keep_link_away
from everything_checkout.legacy.stuck_reasons import (
    PAID_ELSEWHERE,
    bot_check_refused,
    card_after_order,
    no_card_way,
    unanswered_question,
)
from everything_checkout.legacy.walls import (
    LOGIN_WALL,
    WALL_STATUSES,
    Wall,
    needs_login,
    stop_at_walls,
    wall_on_page,
)

if TYPE_CHECKING:
    from everything_checkout.legacy.learning.session import Learner
    from everything_checkout.legacy.robots import RobotsGuard

log = logging.getLogger(__name__)
MAX_STEPS = 8
SETTLE_MS = 800
CLICK_MS = 20000
# Square Online's (Weebly's) lead-form pop-up, open ("is-popup"), and its × (a div with no role or label).
LEAD_FORM_CLOSE = ".leadform-popup-widget.is-popup .leadform-popup-close"
# Global-e's "WE SHIP TO UNITED STATES" welcome over the whole page on international brands (kuoe-en.com's
# "Add to Cart", 2026-12-08). Its own "Continue to shop" keeps the country it detected; never "change country".  # noqa: E501
GLOBALE_CONTINUE = "#globalePopupWrapper .backToShop"
POPUP_FADE_MS = 600
LATE_DRAW_MS = 2500
# How long a payment frame's Link code box gets to open after the email went in.
LINK_APPEAR_MS = 2500
# What a product page's "put it in the cart" control says: "Add to cart", "Buy now", Gumroad's "I want this!",
# "Purchase", "Order now". Pressing one can't charge anything: a fresh guest browser has no card to charge.
# tecovas.com's button reads "ADD TO CART" but is named by its aria-label, "Add Bison Sticker Multi in N/A to
# your cart. Price $5." (VPS walk, 2026-11-13), so the name says the item between "Add" and "to your cart".
ADD_TO_CART = re.compile(
    # hem.com says "Add to shopping bag" (customer sample, 2026-12-08).
    r"\badd to (?:(?:my |your )?shopping |my )?(?:cart|bag|basket|order)\b"
    r"|^\W*add\b[^.]{1,80}\bto (?:your |the )?(?:shopping )?(?:cart|bag|basket)\b"
    r"|^\W*(?:buy|purchase|order|get)(?: (?:it|this|one))?(?: now)?\W*$"
    r"|^\W*i want (?:this|it|one)\W*$"
    # A pre-order is the item's own add: jugssports.com's (BigCommerce) only button was "Pre-Order Now"
    # (VPS batch 2, 2026-12-02), and the walk then took the quantity stepper for the add.
    r"|^\W*pre-?order(?: (?:it|this|one))?(?: now)?\W*$",
    re.IGNORECASE,
)
# Add buttons that aren't the item's own: another item's, in a related, up-sell or recently-viewed block
# (itpi.3dcartstores.com's item sells only to signed-in customers, so the only "Add To Cart" buttons on its
# page were its related items', and the walk added one of those; VPS run 2026-12-01), and a link in the
# site's header or menu (honeybearbakeshop.com's header "ORDER" link to /this-week, pressed as the add while
# the item's own button said "Sold Out", Squarespace, 2026-12-01). Marked on the page, then skipped.
OTHER_ITEM = "data-agent-pay-other-item"
NOT_THE_ITEM = f"[{OTHER_ITEM}]"
# A block is named so by a whole class or id ("related", "relatedBlock", "upsells",
# "product-recommendations"), never by a part of one: GeneratePress puts "wc-related-upsell-columns-4" on
# Woo's whole product (beautyheaven.com.au, read-only look 2026-12-01), and a substring match set the item's
# own button aside.
OTHER_ITEMS_JS = r"""(mark) => {
  const BLOCK = new RegExp('^(?:products?[-_]?)?(?:related|up-?sells?|cross-?sells?' +
    '|recommend(?:ed|ations?)?|also[-_]?(?:like|bought)|recently[-_]?viewed|browsing[-_]?history)' +
    '(?:[-_]?(?:products?|items?|block|section|wrapper|container|list|grid|carousel|slider|0|1))?$', 'i');
  const inBlock = el => { for (let n = el; n && n !== document.body; n = n.parentElement)
    if ([...n.classList, n.id].some(word => word && BLOCK.test(word))) return true; return false; };
  // A form that says "cart" only in its host is no cart form: expandcart.com's blog search posts to
  // expandcart.com/en/, and its icon-only submit was pressed as the add (VPS batch 7, 2026-12-02).
  const notACartForm = el => {
    const action = el.form && el.form.getAttribute('action');
    if (!action || !/cart/i.test(action)) return false;
    const target = new URL(action, location.href);
    return !/cart/i.test(target.pathname + target.search);
  };
  let marked = 0;
  for (const el of document.querySelectorAll('button, a, input, [role=button], [role=link]')) {
    el.removeAttribute(mark);
    // A footer's links, and WordPress menus kept as plain lists (li.menu-item) outside any header or nav,
    // are menus too: rugdoctor.com's footer "BUY" link was pressed as the item's "Buy" while a sign-up pop-up
    // covered "Add to Cart" (VPS dry-run runner and a local look, 2026-12-09).
    const menuLink = el.closest('a[href]') && el.closest(
      'header, nav, footer, [role=banner], [role=navigation], [role=contentinfo], li.menu-item');
    if (menuLink || inBlock(el) || notACartForm(el)) { el.setAttribute(mark, '1'); marked++; }
  }
  return marked;
}"""
# A cart form's own submit button, for icon-only buttons with no words. Wix's product page names its add
# button by data-hook whatever the shop writes on it: thespicesuite.com's says "IN THE BAG" (VPS batch 6,
# 2026-12-02). Exactly that hook, and never inside a related-items block (NOT_THE_ITEM). Woo's own add button
# by its class, whatever a plugin renamed it to: lifeconnectionmission.org's says "Subscribe" (WooCustomizer,
# a one-off gift with options; VPS batch 7, 2026-12-02, filed as "no Add to cart").
CART_FORM_SUBMIT = (
    'form[action*="cart" i] button[type="submit"], form[action*="cart" i] button:not([type]), '
    'form[action*="cart" i] input[type="submit"], button[data-hook="add-to-cart"], '
    "form.cart button.single_add_to_cart_button"
)
# A cart form's quantity stepper ("Decrease Quantity of ...", "+", "-"), never its add button.
QUANTITY_STEP = re.compile(r"quantity|\bqty\b|increase|decrease|^\W*[-+−]\W*$", re.IGNORECASE)
# An <a> with no address, worked by script: OpenCart's <a id="button-cart">Add to Cart</a> has no link role,
# so no role search finds it (tinyosshop.com, 2026-11-13).
SCRIPT_LINKS = "a:not([href])"
# A product page with its own order form: payment fields, card boxes, or a pay-later, invoice or cash on
# delivery choice. Its button could place the order with no phone approval, so nothing there is pressed.
INLINE_ORDER_JS = """() => {
  const shown = el => { if (!el) return false; const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const fields = 'input[name*="payment" i], select[name*="payment" i], input[autocomplete^="cc-"], ' +
    'input[name*="cardnumber" i], input[name*="card_number" i], input[name*="card[number]" i]';
  if ([...document.querySelectorAll(fields)].some(shown)) return true;
  const later =
    /pay later|pay on delivery|cash on delivery|invoice|bank transfer|klarna|afterpay|affirm|sezzle/i;
  const choices = [...document.querySelectorAll('input[type=radio], input[type=checkbox]')].some(el => {
    const label = el.labels && el.labels[0];
    return (shown(el) || shown(label)) && later.test(`${label ? label.innerText : ''} ${el.value}`);
  });
  const picked = [...document.querySelectorAll('select')].some(el => shown(el) && el.selectedIndex >= 0
    && later.test(el.options[el.selectedIndex].text));
  return choices || picked;
}"""
INLINE_ORDER = (
    "the product page has its own order form with a payment choice, so its button could place the order "
    "without your phone's approval. Nothing was pressed; finish this one on the phone"
)
# The title or main heading of a store's 404 page. A product named "Model 404" doesn't match.
NOT_FOUND = re.compile(
    r"page (?:was )?not found|page (?:doesn.t|does not) exist|page can.?t be found|^\W*(?:error )?404\b"
    # Persian's "page not found" (babybossshoes.com's Woo 404 title "برگه پیدا نشد", VPS batch 2, 2026-12-02),
    # Arabic's, and a few more languages'.
    r"|(?:برگه|صفحه) (?:مورد نظر )?(?:پیدا نشد|یافت نشد)|الصفحة غير موجودة|لم يتم العثور على الصفحة"
    r"|página no encontrada|seite nicht gefunden|page introuvable|pagina non trovata",
    re.IGNORECASE,
)
# A link the server can't read or that is gone for good: eshraghbook.com's item link, cut off in the middle
# of an escaped letter, answered 400 Bad Request (VPS batch 2, 2026-12-02).
NOT_FOUND_STATUSES = {400, 404, 410}
NOT_FOUND_JS = """() => {
  const og = document.querySelector('meta[property="og:url"]');
  const headings = [...document.querySelectorAll('h1, h2')].slice(0, 3).map(h => h.innerText.trim());
  return {texts: [document.title, ...headings], og: og ? og.content : ''};
}"""
# Hosted shops whose checkout lives on the platform's own domain, never on the seller's subdomain.
PARENT_CHECKOUT = ("gumroad.com",)
# Hosts a walk may move to before the pay step besides the store's own site and the payment processors:
# platforms whose checkout lives on their own domain.
CHECKOUT_HOSTS = (
    "gumroad.com", "lemonsqueezy.com", "checkout.stripe.com", "checkout.shopify.com", "shop.app",
    "squarespace.com", "mybigcommerce.com", "bigcartel.com", "square.site", "ecwid.com", "payhip.com",
    "sellfy.store", "ko-fi.com", "wixsite.com", "myshopify.com", "mykajabi.com", "teachable.com",
    "onfastspring.com",
)  # fmt: skip
STORE_SENT_AWAY = (
    "the store's own script sent the browser away to {host} before the cart (a bot blocker: {script}), so "
    "this store can't be used from here"
)
# The page went away by its own script but the other site shows no block or challenge: not the store's wall.
WANDERED_OFF = (
    "the worker couldn't find its way to the payment step on this store: the store's page sent the browser "
    "to {host} ({script})"
)
LEFT_THE_STORE = (
    "the worker couldn't find its way to the payment step on this store: a press led to another site "
    "({host}) again after going back, so it stopped there. Nothing was paid"
)
# A free item's order button ("Get" on Gumroad), on a checkout whose total is $0.
FREE_GET = re.compile(
    r"^\s*(?:get|get it|get (?:it )?(?:now|for free)|claim(?: it)?|download)\s*$", re.IGNORECASE
)
ZERO_TOTAL = re.compile(r"\btotal\b\W*(?:US)?\$\s?0(?:\.00)?(?![\d.,])", re.IGNORECASE)
FREE_ITEM = (
    "the item is free here (a $0 order with only an email), so there's nothing for Agent Pay to pay. "
    "The person can get it themselves from the store's page"
)
# Card boxes with only "Continue" under them, still so after pressing it twice: the order button is on a later
# review page (Squarespace). pay() presses one button once after approval, so this can't finish here yet.
CARD_BEFORE_REVIEW = (
    "the worker couldn't find its way to the payment step on this store: the card goes in before a separate "
    "review page, and the worker presses only one button after approval"
)
CARD_CONTINUES_ALLOWED = 2
# The same shape on Shopify: card boxes, then only "Review order", whose page holds "Pay now"
# (glistencosmetics.com, VPS batch 5 and a read-only look, 2026-12-02). Said so instead of the lost way. Its
# card frames load again once the address is in, so their boxes can still be grey bars when the walk ends:
# the processor's card-number frame counts too.
# Its name carries the total too: "Review order $31.00".
REVIEW_ORDER = re.compile(r"^\W*review (?:your |my )?order\b", re.IGNORECASE)
CARD_NUMBER_FRAME = re.compile(r"card-fields-number|/number-ltr\.html", re.IGNORECASE)
# Squarespace's checkout (PRD-0026), as stored runs show it on its payment step: Static.SQUARESPACE_CONTEXT,
# one visible CONTINUE under the Stripe card frame, and a submit named exactly "Purchase" already in the DOM
# but hidden in the collapsed "Review & Purchase" section. Read only; nothing here is pressed.
SQUARESPACE_PAY_STEP_JS = r"""() => {
  const ctx = (window.Static && window.Static.SQUARESPACE_CONTEXT) || window.SQUARESPACE_CONTEXT;
  const shown = el => { const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const words = el => (el.textContent || el.value || '').replace(/\s+/g, ' ').trim();
  const buttons = [...document.querySelectorAll('button, input[type=submit]')];
  const go = buttons.filter(b => shown(b) && /^continue$/i.test(words(b)));
  const order = buttons.filter(b => /^purchase$/i.test(words(b)));
  return {squarespace: !!ctx, go: go.length === 1 ? words(go[0]) : '',
    order: order.length === 1 && !shown(order[0]) ? words(order[0]) : ''};
}"""
# "Billing address same as shipping" (name useShippingAddress), seen unticked on 20-20-20.com and
# chatwinbooks.com. Ticked, the billing address is the shipping address the worker typed (PRD-0026 R2).
SAME_AS_SHIPPING = re.compile(
    r"billing (?:address )?(?:is )?(?:the )?same as shipping|use shipping address", re.IGNORECASE
)
SAME_AS_SHIPPING_BOX = 'input[type=checkbox][name="useShippingAddress"]'
BILLING_NOT_SET = (
    "the checkout's \"Billing address same as shipping\" box wouldn't tick, so the billing address may be "
    "empty and your phone wasn't asked. Nothing was typed"
)
SQUARESPACE_NOT_BOTH = (
    "the card boxes and the checkout's Continue button couldn't both be seen on the screen, so your phone "
    "wasn't asked. Nothing was typed"
)
# A Squarespace page with card boxes but not exactly one Continue and one hidden Purchase (PRD-0026 R1): its
# Continue is never pressed beside the card, so the walk stops here.
SQUARESPACE_UNCLEAR = (
    "this Squarespace checkout's payment step didn't show exactly one Continue button and one Purchase "
    "button, so your phone wasn't asked. Nothing was typed"
)
# _squarespace_pay_step's answer when the page must be read again: it was taken back, or it was moving.
READ_AGAIN = "read the page again"
# The box, or its label, drawn on the page: a box in a collapsed section is never ticked.
SHOWN_OR_LABEL_JS = """el => [el, ...(el.labels || [])].some(n => { const b = n.getBoundingClientRect();
  return b.width > 0 && b.height > 0 && getComputedStyle(n).visibility !== 'hidden'; })"""
VARIANT_NOT_FOUND = (
    "the variant in the link isn't on this product page any more, so nothing was carted (never a different "
    "variant). Check the item's options and send its link again"
)
SHOP_SAVE_BEFORE = (
    "Shopify's \"save my information\" couldn't be turned off, and paying would create a Shop account for "
    "the person, so the phone wasn't asked. Finish this one on the phone"
)
# A request that changes the cart: Woo's ?wc-ajax=add_to_cart or ?add-to-cart=, Shopify's /cart/add(.js),
# BigCommerce's /remote/v1/cart/add, a GraphQL cart mutation's path.
CART_CALL = re.compile(r"add[-_]?to[-_]?cart|/cart/add|cart[-_/]?(?:items|lines)|/carts?\b", re.IGNORECASE)
# A GET counts only when its address says it adds: a mini-cart polling /cart or the Store API is a read.
CART_ADD = re.compile(r"add[-_]?to[-_]?cart|/cart/add|add[-_]item", re.IGNORECASE)
# The cart's own quantity words, on a checkout's order summary or mini-cart: Woo's "× 2", "2 × $1.25",
# Shopify's quantity badge, "Qty: 2". Only the store's own markup is read, never a box the worker typed into.
QUANTITIES_JS = r"""() => {
  const found = [];
  const read = text => {
    const t = (text || '').replace(/\s+/g, ' ').trim();
    const m = t.match(/^(?:[×x]\s*)?(\d{1,3})$/i) || t.match(/^[×x]\s*(\d{1,3})\b/i)
      || t.match(/^(\d{1,3})\s*[×x]\s/i) || t.match(/\b(?:qty|quantity)\s*:?\s*(\d{1,3})\b/i);
    if (m) found.push(Number(m[1]));
  };
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const places = '.product-quantity, .woocommerce-mini-cart-item .quantity, .cart_item .quantity, '
    + '.wc-block-components-order-summary-item__quantity, .product-thumbnail__quantity, '
    + '[data-order-summary-section="line-items"] [class*="quantity" i], '
    // Wix's badge on the item's picture. abridgeclub.com's checkout showed "3" there after three jobs in a
    // kept profile (pur_2702f1164199d771a711abbc, 2026-12-01), and nothing here read it.
    + '[data-hook="LineItemDataHooks.QuantityBadge"]';
  // Woo Blocks' badge: <span aria-hidden>2</span> then a screen-reader "2 items". Read the visible one.
  for (const el of document.querySelectorAll(places))
    if (shown(el)) read((el.querySelector('[aria-hidden="true"]') || el).innerText);
  for (const el of document.querySelectorAll('input.qty, input[name^="cart["][name$="[qty]"]'))
    if (shown(el)) read(el.value);
  return found;
}"""
# Words the relay files as a wall or a lost way ("block", "couldn't find its way") stay out of this.
FORM_GAPS = (
    "the store's checkout form still had a box it would refuse ({fields}) after it was filled again, so your "
    "phone wasn't asked. Nothing was paid"
)
# forms.no_us_country: the refused box follows from a country picker with no United States in it.
NO_US_COUNTRY = (
    "the store doesn't ship this item to the buyer's US address (its \"{label}\" list has no United States), "
    "so your phone wasn't asked. Nothing was paid"
)
MORE_THAN_ASKED = (
    "the cart holds {found} of the item but this job asked for {asked}, so your phone wasn't asked. Nothing "
    "was paid"
)
# An "Add to cart" the store has turned off. taooftea.com (Woo variable product, 2026-11-10, read-only): the
# preselected option was out of stock, the button carried "disabled wc-variation-is-unavailable", the worker
# pressed it anyway, waited 20 s, and the job ended as "the store's pages took too long", losing the reason.
# Woo marks a missing choice "wc-variation-selection-needed"; other stores disable the button.
# The button's own form, also one it names by form= from outside it: fabricwarehouse.com's (BigCommerce) "ADD
# TO CART" sits after its form, whose required "Select A Length" radios were unchosen; the press added nothing
# and the walk ended as a lost way (VPS batch 7, 2026-12-02, a $0.00 total until a length is picked).
ADD_BLOCKED_JS = r"""el => {
  const form = el.form || el.closest('form');
  const cls = ` ${el.className || ''} `;
  const empty = form ? [...form.querySelectorAll('table.variations select, select[name^="attribute_"]')]
    .filter(s => !s.value) : [];
  const option = s => (s.name || '').replace(/^attribute_(?:pa_)?/, '').replace(/[-_]+/g, ' ').slice(0, 30);
  if (empty.length) return {why: 'options', options: empty.map(option).filter(Boolean)};
  // A required choice the browser itself won't let the form go without: swingsetmall.com's (BigCommerce)
  // "Size" <select required> showed "Please select an item in the list", nothing was posted, and the walk
  // went on to an empty cart (VPS run 2026-11-15, read-only press 2026-11-30). Named by its label.
  const unchosen = form ? [...form.querySelectorAll('select[required], input[type=radio][required]')]
    .filter(s => !s.disabled && !s.checkValidity()) : [];
  // A radio group named by aria-labelledby is named by that, not by its first choice's label.
  const groupLabel = s => {
    const group = s.type === 'radio' ? s.closest('[role=radiogroup][aria-labelledby]') : null;
    return group ? document.getElementById(group.getAttribute('aria-labelledby').split(' ')[0]) : null;
  };
  const labelled = s => {
    const field = s.type === 'radio' ? s.closest('fieldset, .form-field') : null;
    const label = groupLabel(s) || (field ? field.querySelector('legend, label') : (s.labels && s.labels[0]));
    return ((label && label.innerText) || s.getAttribute('aria-label') || '')
      .replace(/\(?required\)?|[:*]/gi, '').replace(/\s+/g, ' ').trim().slice(0, 30);
  };
  if (unchosen.length) return {why: 'options', options: [...new Set(unchosen.map(labelled).filter(Boolean))]};
  // A cart form's submit can say it: supremebeauty.com's read "Sold out" and was pressed (2026-11-13).
  const said = (el.innerText || el.value || '').replace(/\s+/g, ' ').trim();
  if (/^(?:sold ?out|out of stock|unavailable)\b/i.test(said)) return {why: 'sold_out'};
  if (/ wc-variation-is-unavailable /.test(cls) || / out-of-stock /.test(cls)) return {why: 'unavailable'};
  if (el.disabled || el.getAttribute('aria-disabled') === 'true' || / disabled /.test(cls)
    || / wc-variation-selection-needed /.test(cls))
    return {why: 'disabled'};
  return null;
}"""
# The store's own errors after an add press (Woo's notices, a form's alert). A notice with a way on to the
# cart ("You cannot add another "X" to your cart. View cart") says the item is already there: not an error.
ADD_ERROR_JS = """() => {
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const toCart = el => el.querySelector('a.wc-forward') || /view (?:cart|basket|bag)/i.test(el.innerText);
  return [...document.querySelectorAll('.woocommerce-error, ul.woocommerce-error li, .cart-error')]
    .filter(el => shown(el) && !toCart(el)).map(el => el.innerText.replace(/\\s+/g, ' ').trim().slice(0, 300))
    .filter(Boolean);
}"""
ACCOUNT_WORDS = re.compile(r"log ?in|sign ?in|register|create an account|verify your e-?mail", re.IGNORECASE)
ACCOUNT_BEFORE_CART = (
    "the store needs an account sign-in before anything goes in the cart, which the worker can't do, so this "
    "store can't be used from here"
)
BLOCKED_WAIT_S = 5.0
BLOCKED_POLL_MS = 250
OPTIONS_NEEDED = (
    "the item has options to choose ({names}) and the link doesn't pick one, so nothing was added. Send the "
    "link to the exact option"
)
SOLD_OUT = "the chosen option of this item is out of stock or unavailable at the store, so nothing was added"
ADD_TURNED_OFF = (
    "the store has turned its Add to cart button off (the item may be sold out or need an option chosen), so "
    "nothing was added"
)
# After a payment method is chosen, how long Woo gets to redraw its payment section and load Stripe.
CARD_METHOD_WAIT_MS = 2500
PAGE_NOT_FOUND = (
    'the product page wasn\'t found: the store showed its "page not found" page. Check the link to the item'
)
# The item's page answered with a server error: onlysportplus.com's "502 Bad Gateway" page (VPS batch 5 and a
# read-only look, 2026-12-02), filed as "no Add to cart". The store's site is down; nothing to read on it.
SERVER_ERROR_STATUSES = range(500, 600)
SITE_DOWN = (
    "the store's site is down: the item's page answered {status} (a server error), so nothing was added. "
    "Try again later"
)
# A link to a file, not a page: idwholesaler.com's buyer's guide PDF was walked as a product page and ended as
# "no Add to cart button" (our bug, internal) on the VPS runner, 2026-12-09. Filed as page_not_found.
NOT_A_WEB_PAGE = "the link is not one item's page: it opens a {kind} file, not a store page"
FILE_TYPES = ("image/", "video/", "audio/")
# A Wix Bookings service ("/service-page/<name>", "/book-online"): an appointment, booked on a calendar, not
# an item to cart and ship. luzsantomauro.com's was walked as a product and ended as a lost way (VPS runner,
# 2026-12-09). Filed as page_not_found, with the reason.
WIX_BOOKING = re.compile(
    r"^/(?:[a-z]{2}/)?(?:service-page|book-online|booking-calendar)(?:/|$)", re.IGNORECASE
)
NOT_AN_ITEM_BOOKING = (
    "the link is not one item's page: it's the store's booking page for an appointment or class (Wix "
    "Bookings), which is booked on a calendar, not carted and shipped"
)


def _not_a_web_page(response) -> str:
    """The file's kind ("PDF", "image/png") when the landing answered with a file, else ""."""
    kind = ""
    with contextlib.suppress(Exception):
        kind = response.headers.get("content-type") or ""
    if not isinstance(kind, str):
        return ""
    kind = kind.split(";")[0].strip().lower()
    if kind == "application/pdf":
        return "PDF"
    if kind.startswith(FILE_TYPES) or kind in ("application/zip", "application/octet-stream"):
        return kind
    return ""


# An icon font's glyph before (or after) a control's words. OpenCart's header link is named " Checkout":
# Font Awesome draws its icons as private-use characters, which count in the accessible name, so "^\s*check
# ?out" never matched it and both OpenCart stores with the item in the cart ended as a lost way
# (store.mesanet.com, cbmstuff.com, VPS runs 2026-11-15; read-only look 2026-11-30). Spaces or such glyphs.
ICONS = r"[\s-]*"
# Not a link that recommends something: sweetforkindergarten.com's "Check out the CVC Word Puzzles" (another
# product, Woo, VPS run 2026-11-15) was pressed as the way on 8 times until the steps ran out.
CHECKOUT = re.compile(
    rf"^{ICONS}(?:proceed to |go to |secure )?check ?out\b"
    r"(?!\s+(?:the|our|these|this|that|those|more|all|other|some|new|related|similar|latest|my)\b)"
    rf"|^{ICONS}continue to checkout",
    re.IGNORECASE,
)
# A mini-cart's way on to the cart page: Square Online's "Continue to cart $7.00", "View cart", "Go to bag".
VIEW_CART = re.compile(
    rf"^{ICONS}(?:continue to|view|go to|see) (?:my |your )?(?:cart|bag|basket)\b", re.IGNORECASE
)
# A store's address check, after the address went in: BigCommerce's "Is this address correct?" with "It Is
# Correct" and "Change Info" (carsondellosa.com, boatzincs.com, precision-camera.com, starwest-botanicals.com,
# 2026-11-12): the walk pressed CONTINUE under it until the click timed out. The address the buyer gave is
# kept, never a suggested one.
ADDRESS_AS_TYPED = re.compile(
    r"^\s*(?:it is correct|(?:use|keep) (?:the |my )?address (?:as entered|i entered|as typed)"
    r"|use (?:the )?(?:original|entered) address|(?:yes,? )?(?:this|my) address is correct)\s*$",
    re.IGNORECASE,
)
# A guest choice's own words, from the start of its name: "Checkout as Guest", "CONTINUE AS GUEST", "Guest
# Checkout", "Proceed to checkout as a guest". Never "guest" anywhere in a name: bethbryan.com (Ecwid on a
# WordPress blog) pressed its post links "... Tips & Tricks for 5-Star Guest Reviews" and "... Guide for a
# 5-Star Guest Experience" as the way on until the steps ran out, in every run on w-2dddc96451d4 to
# w-3df3e1d3af51 (VPS matrix, 2026-11-30 to 12-01).
GUEST = re.compile(
    rf"^{ICONS}(?:(?:continue|check ?out|proceed|shop|buy|order|pay|go on)(?: to check ?out)?"
    r" as (?:a )?guest\b"
    r"|guest(?: check ?out| purchase| order)?\W*$)"
    r"|continue without|without (?:an )?account|i want to proceed without|skip sign",
    re.IGNORECASE,
)
TRAILING_ARROW = r"[→➜➔›»>]?"
CONTINUE = re.compile(
    rf"^{ICONS}(?:continue|next|proceed)(?: to (?:shipping|delivery|payment|billing|review)"
    # Big Cartel's "Next" is named "Continue to Shipping address" (leafpdx.bigcartel.com, 2026-11-13).
    # A drawn arrow can end the name: ftd.com's delivery step is "CONTINUE TO PAYMENT →", and the walk filled
    # the address and stopped there as a lost way (autofix, 2026-12-09).
    rf"(?: (?:method|address|details|info(?:rmation)?))?)?{ICONS}{TRAILING_ARROW}{ICONS}$",
    re.IGNORECASE,
)
# The button that sends the order. Only ever read here, never pressed. An icon glyph can come first (ICONS):
# CheckoutWC's Woo checkout names its button " Place order now $3.99" (a lock drawn by an icon font), so
# shop.anikasdiylife.com reached its card boxes and ended as a lost way (VPS runs 2026-12-01, every worker).
# Shopify's English for some stores is "Confirm my order" (joheela-shop.com at /en-us, 2026-12-02).
ORDER = re.compile(
    rf"^{ICONS}(?:pay(?: now)?|place (?:my |your )?order|complete (?:order|purchase|checkout)"
    r"|submit (?:my )?order|confirm (?:and pay|(?:my |your )?order|purchase)|purchase|finali[sz]e order"
    r"|pay \$[\d.,]+)\b",
    re.IGNORECASE,
)
# Wallets, financing and express checkouts: never a checkout step or the order button. leisurearts.com
# (BigCommerce, 2026-11-10): PayPal's "Pay in 4 interest-free payments…" banner was taken for the pay button;
# sanjosestickers.bigcartel.com: Stripe Link's express "Pay securely with Pay with 0000" was.
NOT_A_STEP = re.compile(
    r"\bpay in \d|interest[- ]free|instal(?:l)?ments?|\bpay later\b|\blearn more\b|express checkout"
    r"|pay (?:securely )?with\b(?![\w\s/-]{0,25}\bcards?\b)"
    r"|\b(?:paypal|venmo|klarna|afterpay|affirm|sezzle|apple pay|google pay|g ?pay|shop ?pay|amazon pay)\b"
    r"|\blink\b"
    # A gift card is another way to pay, not the order: "Pay with gift card" read as a card button. Only when
    # no other card is named: "Pay with a card or gift card" is the order button.
    r"|^(?!.*\b(?<!gift )(?<!gift)cards?\b).*\bgift ?cards?\b",
    re.IGNORECASE,
)
# Amasty's Magento cookie bar says "Decline Cookies" and "Close Cookie Bar": it sat over trainworld.com's
# "ADD TO CART" once Klaviyo's pop-up was closed, and the add ended as out of reach (VPS batch 6, 2026-12-02).
FEWEST_COOKIES = re.compile(
    r"^\s*(?:(?:reject|decline)(?: all)?(?: (?:optional |non-essential )?cookies)?|necessary only"
    r"|only necessary"
    # gymshark.com's "Accept only essential cookies" sat over its "Add to bag", compartes.com's "Do not sell
    # or share" bar under its sign-up (customer sample, 2026-12-08). The fewest cookies, never "Accept all".
    r"|accept (?:only )?(?:essential|necessary)(?: cookies)?(?: only)?"
    r"|(?:essential|necessary) (?:cookies )?only|only (?:essential|necessary) cookies"
    r"|do not sell or share(?: my (?:personal )?(?:info|information|data))?)\s*$",
    re.IGNORECASE,
)
# A sign-up pop-up's "No thanks" drawn as a link, not a button: compartes.com's "A chocolate bar, on us." over
# "ADD TO BAG · $68" (customer sample, 2026-12-08). Only these words, only inside a dialog or a fixed layer.
NO_THANKS_LINK = re.compile(r"^\s*no,? thanks?(?:,? i'?m good)?\.?\s*$", re.IGNORECASE)
# A pop-up's own close button, also by what it closes: petbucket.com's "Close site preferences" modal over
# "Add to cart", lapolicegear.com's "Close popup" spin-to-win, dryftfishing.com's "Dismiss cookie banner"
# (2026-11-13). Each covered the walk's next control and the job ended "took too long". Never a cart's,
# menu's or search's close, which can hold the way on. "关闭" is Chinese for "close": joytoy.com's cookie
# notice names its × so, and its full-screen mask took every click, "ADD TO CART"'s and the other pop-ups'
# closes too (VPS batch 7, 2026-12-02).
CLOSE_POPUP = re.compile(
    r"^\s*(?:(?:close|dismiss)(?: (?:this )?(?:dialog|pop-?up|modal|banner|overlay|window|newsletter|offer"
    r"|announcement|notification|message|form|site preferences|cookie (?:banner|bar|notice|consent)"
    r"|sign[- ]?up(?: form)?))?|no,? thanks|关闭|關閉)\s*$",
    re.IGNORECASE,
)
# A push-notification prompt's own "Later": OneSignal's slidedown is a full-width band across the top at the
# highest z-index. On beachrc.com it came with Klaviyo's sign-up, whose modal kept "Add to Cart" covered for
# 20 s, and then Klaviyo's "Close dialog" itself couldn't be pressed (VPS batch 7, 2026-12-02; a read-only
# look showed the band taking clicks). Pressed before any other pop-up's close, since it sits over them all.
# Only inside OneSignal's own prompt and never a submit button: a "Not now" elsewhere can be Shop's save
# opt-in or a checkout form's submit, which must never be pressed (test_shopify_variant_and_shop_optin.py).
PUSH_PROMPT_LATER = re.compile(r"^\s*(?:(?:maybe )?later|not now)\s*$", re.IGNORECASE)
PUSH_PROMPT = "#onesignal-slidedown-container, #onesignal-popover-container"
# OneSignal's own "Later" has no type, so a button with none counts only outside any form.
NOT_A_SUBMIT = 'button[type="button"], button:not([type]):not(form *)'
SHOPIFY_PRODUCT_JS = """async () => {
  if (!(window.Shopify && window.Shopify.shop) || !/\\/products\\//.test(location.pathname)) return null;
  const answer = await fetch(location.pathname.replace(/\\/$/, '') + '.js', {credentials: 'same-origin'});
  if (!answer.ok) return null;
  const product = await answer.json();
  const plan = !!product.requires_selling_plan;
  return product.variants.map(v => ({id: v.id, available: v.available, plan}));
}"""


LOST_WAY = "the worker couldn't find its way to the payment step on this store"
# A checkout that broke on the store's side: Wix's "We couldn't load the checkout. There was a technical issue
# on our end" with only "Refresh Page" (bellaandbloom.com, jennxbbq.com and 4 more, 2026-11-12/13).
# Shopify's "There was a problem with our checkout" (nepacrafts.com, VPS batch 7, 2026-12-02).
STORE_ERROR = re.compile(
    r"couldn.t load the checkout|technical issue on our end|internal server error"
    r"|^\W*something went wrong\W*$|there was a problem with our checkout",
    re.IGNORECASE,
)
STORE_ERROR_PAGE = (
    "the store's checkout showed its own error (\"{words}\") and went no further, so your phone wasn't "
    "asked. Nothing was paid"
)
# A Woo checkout whose only way to pay is PayPal's own page: its order button says so and no card method is
# offered (sewingpatternheaven.com, naturalbeachliving.com, 2026-11-12). Card choices are tried first
# (payment_choice.py); only a walk that still found no way on ends here.
PAYPAL_ONLY = re.compile(r"^\s*proceed to paypal\s*$", re.IGNORECASE)
PAYPAL_ONLY_HERE = (
    'this checkout takes PayPal only here (its button says "Proceed to PayPal" and no card choice shows), '
    "so there are no card boxes for Agent Pay. Nothing was paid"
)


# A checkout that won't ship to the buyer's US address: Shopify's "The product in your cart is not available
# for delivery: your location" and "Shipping not available", in German on jacks-beautyline.com and
# schattenfreude.shop (de-us checkouts, 2026-11-15), which ended as "couldn't find its way". Wix's "Sorry,
# our items are not currently available in your region." with its Continue turned off (grandholland.com,
# 2026-12-02).
NO_SHIPPING = re.compile(
    r"not available for delivery|shipping not available|can(?:no|')t be shipped to the selected address"
    r"|not (?:currently )?available in your region"
    r"|nicht für die lieferung verfügbar|versand nicht verfügbar",
    re.IGNORECASE,
)
NO_SHIPPING_HERE = (
    "the store doesn't ship this item to the buyer's US address (its checkout says \"{words}\"), so your "
    "phone wasn't asked. Nothing was paid"
)
# A checkout whose every delivery choice is a pickup: cabinfeveralaska.com's Ecwid checkout offered only
# "Pick up at Cabin Fever" (and a pickup date), and the walk ended as a lost way (VPS runner, 2026-12-08/09;
# read-only look, 2026-12-09). Read only once the walk is lost.
PICKUP_ONLY = (
    "the store doesn't ship this item: its checkout offers only pickup (\"{words}\"), not delivery to the "
    "buyer's address. Nothing was paid"
)
PICKUP_CHOICES_JS = r"""() => {
  const shown = el => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
  const label = el => ((el.labels && el.labels[0] && el.labels[0].innerText)
    || (el.closest('label') && el.closest('label').innerText) || '').trim().replace(/\s+/g, ' ');
  const DELIVERY = /ship|deliver|fulfil|pick-?up|method/i;
  const choices = [...document.querySelectorAll('input[type=radio]')]
    .filter(el => !el.disabled && DELIVERY.test(`${el.name} ${el.id}`))
    .filter(el => shown(el) || (el.labels && el.labels[0] && shown(el.labels[0])))
    .map(label).filter(Boolean);
  const PICKUP = /\bpick ?-?up\b|\bcollect(?:ion)? (?:in|at|from)\b|click (?:&|and) collect|in-store/i;
  return choices.length && choices.every(words => PICKUP.test(words)) ? choices[0].slice(0, 60) : '';
}"""


def _pickup_only(page: Page) -> str:
    """The first pickup choice's words when every delivery choice on the store's checkout is a pickup."""
    for frame in page.frames:
        if not on_the_stores_site(frame):
            continue
        with contextlib.suppress(Exception):
            said = frame.evaluate(PICKUP_CHOICES_JS)
            if said:
                return said
    return ""


SLOW_STEP_S = 5.0


@contextlib.contextmanager
def _took(name: str) -> Iterator[None]:
    """Logs a part of the walk that took longer than SLOW_STEP_S, so a slow job's log says where the time
    went (pur_322cae4a283a75af60ee990d, 2026-11-30: 8.5 minutes before the first form fill, cause unknown)."""
    started = time.monotonic()
    try:
        yield
    finally:
        took = time.monotonic() - started
        if took > SLOW_STEP_S:
            log.info("slow step: %s took %.0f s", name, took)


def _unstick(learner: "Learner", *args, **kwargs):
    """The learner's rules and helpers (an AI call can take its full timeout), timed."""
    with _took("helpers"), stage_clock.part("model"):
        return learner.unstick(*args, **kwargs)


_progress = threading.local()
# The walk's milestones, by the timed step that passes them (the step returned without raising).
MILESTONES = {
    "add_to_cart": "added to cart",
    "go_to_cart": "opened the cart",
    "shopify_cart": "reached checkout",
    "hosted_checkout": "reached checkout",
    "fill_buyer": "filled the address",
}


@contextlib.contextmanager
def on_progress(callback: Callable[[str], None]) -> Iterator[None]:
    """Calls callback(milestone) as this thread's walk passes each one, for a caller that shows progress."""
    before = getattr(_progress, "callback", None)
    _progress.callback = callback
    try:
        yield
    finally:
        _progress.callback = before


def simulated_words(question: str, answer: str) -> str:
    """A dry run's progress line for a simulated answer (the Checkout API reads it back: keep its shape)."""
    return (
        f'simulated "{question}": "{answer}" (dry run only: a real order needs the buyer\'s answer in '
        "checkout_answers)"
    )


def _mark(milestone: str) -> None:
    callback = getattr(_progress, "callback", None)
    if callback is not None:
        with contextlib.suppress(Exception):  # progress reports never change the walk
            callback(milestone)


def _timed(function: Callable) -> Callable:
    name = function.__name__.strip("_")

    def timed(*args, **kwargs):
        since = stage_clock.mark() if name == "fill_buyer" else None
        with _took(name):
            result = function(*args, **kwargs)
        if since is not None and result:
            # Shipping and contact start at the first fill that typed something (a cart page fills nothing).
            stage_clock.enter("shipping_contact", since)
        # Adding returns whether the item ships later; the rest return whether they did anything.
        if name in MILESTONES and (result or name == "add_to_cart"):
            _mark(MILESTONES[name])
        return result

    return timed


class NavigationError(Exception):
    """The payment step couldn't be reached. Not a wall, but the job still ends with this reason."""


class OutOfReach(NavigationError):
    """A control stayed covered with nothing the worker could close. Whoever pressed it reads the store's
    walls before letting this out: a Cloudflare or CAPTCHA check drawn over "Add to cart" after landing is
    the store's wall, not a pop-up."""


@dataclass(frozen=True)
class PayStep:
    url: str
    pay_button: str
    # The worker ticked the store's "I agree to the terms" box (forms.py); the phone is told so.
    agreed_terms: bool = False
    # Pressed once after the card is typed, before pay_button, which then shows on a review page (PRD-0026).
    after_card_button: str = ""
    # The store's own words for this item call it a pre-order (preorder.py); the phone is told so.
    ships_later: bool = False


class StoreUnreachable(NavigationError):
    """The store's server dropped or refused the connection for a page, so Chrome showed its own error page.
    The job ends with the store's words ("stopped responding": store_error), not "stopped partway (Error)"."""


# Chrome's connection-level failures for a page: no answer from the store's server at all. tractorsupply.com
# answered every page with net::ERR_HTTP2_PROTOCOL_ERROR and precision-camera.com's cart.php ended on
# Chrome's error page; each job ended as our crash, "the worker stopped partway (Error)" (VPS runner,
# 2026-12-08/09; read-only goto from the VPS, 2026-12-09).
UNREACHABLE = re.compile(
    r"net::ERR_(HTTP2_PROTOCOL_ERROR|QUIC_PROTOCOL_ERROR|CONNECTION_(RESET|CLOSED|REFUSED|FAILED|TIMED_OUT)|"
    r"EMPTY_RESPONSE|TIMED_OUT|NAME_NOT_RESOLVED|ADDRESS_UNREACHABLE|SSL_PROTOCOL_ERROR|TOO_MANY_REDIRECTS)"
)
CHROME_ERROR_PAGE = "chrome-error://"
STORE_UNREACHABLE = (
    "the store's site stopped responding: opening {host} failed ({reason}), so the walk couldn't go on. "
    "Try again later"
)


def unreachable(url: str, reason: str) -> StoreUnreachable:
    return StoreUnreachable(STORE_UNREACHABLE.format(host=urlsplit(url).hostname or "its page", reason=reason))


def _open(page: Page, url: str):
    """page.goto that waits for the document, not for every image and tracker: on the VPS a store's "load"
    event could come later than Playwright's 30 s, and the job ended as "took too long" with the page ready.
    settle() then gives the page its time. With pacing on (polite.py), a short person-like gap first. A
    connection-level failure (UNREACHABLE) is the store's: StoreUnreachable, with Chrome's code only."""
    polite.pace(page)
    try:
        return page.goto(url, wait_until="domcontentloaded")
    except PlaywrightError as error:
        failed = UNREACHABLE.search(str(error))
        if failed:
            raise unreachable(url, failed.group(0)) from None
        raise


def settle(page: Page) -> None:
    with contextlib.suppress(Exception):
        page.wait_for_load_state("domcontentloaded", timeout=30000)
    if fast_walk.enabled():
        fast_walk.quiet(page)  # a dry run: a short idle wait, then the DOM still (fast_walk.py), 3 s at most
    else:
        with contextlib.suppress(Exception):
            page.wait_for_load_state("networkidle", timeout=3000)
    if fast_walk.enabled():
        fast_walk.still(page, SETTLE_MS)  # a dry run: the DOM still for 0.3 s, at most the same 0.8 s
    else:
        page.wait_for_timeout(SETTLE_MS)


def find_control(
    page: Page, name: re.Pattern, roles: tuple[str, ...] = ("button", "link"), skip: str = ""
) -> Locator | None:
    """A control a person could see and press, on the store's own frames only. `skip`: a selector for
    controls never to offer."""
    for frame in page.frames:
        if not (on_the_stores_site(frame) and _frame_shows(frame)):
            continue
        for role in roles:
            with contextlib.suppress(Exception):
                match = frame.get_by_role(role, name=name)
                if skip:
                    match = match.and_(frame.locator(f":not({skip})"))
                found = _first_on_top(match) or _scrolled_into_view(match)
                # A control set aside as out of reach (_out_of_reach) isn't offered again: an unpressable
                # guest button was retried every step until the steps ran out.
                if found and not _is_stuck(found):
                    return found
    return None


def _scrolled_into_view(match: Locator) -> Locator | None:
    """A control the live check calls cut off, though a person sees it: below the fold of a scrolling panel
    (Squarespace's checkout column), or in a pop-over placed outside a zero-height clipping box (Square
    Online's mini-cart). The first visible one is scrolled to; it counts if it is then on top at its centre,
    which is what a person would click."""
    for index in range(match.count()):
        control = match.nth(index)
        if control.is_visible() and control.is_enabled():
            control.scroll_into_view_if_needed(timeout=5000)
            found = _first_on_top(match)
            if found:
                return found
            with contextlib.suppress(Exception):
                if not button_is_covered(control):
                    return control
            return None
    return None


def _shot(learner: "Learner | None", page: Page, step: str, fields: bool = False) -> None:
    """Evidence for the failure recorder: a masked screenshot of the page before this step."""
    if learner is not None:
        learner.shot(page, step, fields)


def _detect(learner: "Learner | None", page: Page) -> None:
    """The platform as this page loads, for the learning records (learning/platform.py)."""
    if learner is not None:
        learner.detect(page)


def _still_shown(control: Locator) -> bool:
    with contextlib.suppress(Exception):
        return control.count() > 0 and control.is_visible()
    return False


GONE_FAST = "CHECKOUT_GONE_FAST"


def gone_fast() -> bool:
    return os.environ.get(GONE_FAST, "0") == "1"


def _gone(control: Locator) -> bool:
    """Not in the page at all now (not merely hidden or covered, which the click still waits out)."""
    with contextlib.suppress(Exception):
        return control.count() == 0
    return False


def _press(
    page: Page, control: Locator, learner: "Learner | None" = None, step: str = "", uncover: bool = True
) -> None:
    """`uncover`: if something covers the control, close pop-ups once and try again (never for a pop-up's own
    close button, which would loop)."""
    if gone_fast() and _gone(control):
        # CHECKOUT_GONE_FAST: a control no longer in the page at all (Ecwid's Continue, once its step moved
        # on by itself) is looked for again at once, as the click's timeout below ends for it after CLICK_MS
        # (and the learner's read of it after the page's 30 s). Nothing was pressed either way.
        log.info("the %s control closed before it could be pressed; looking again", step or "next")
        return
    if step:
        _shot(learner, page, step)
    decision = learner.decision(page, step, control) if learner and step else None
    polite.pace(page)  # pacing on (polite.py): a short person-like gap since the last load or press
    pressed(page)  # what the page does next is this press's, not the page's own (departures.py)
    try:
        control.click(timeout=CLICK_MS)
    except PlaywrightTimeout:
        # A click that timed out pressed nothing: Playwright clicks only once the control is on top.
        if not _still_shown(control):
            # Square Online's mini-cart ("Continue to cart $5.00") closes itself about 5 s after the add,
            # often before the walk gets to it: the click waited for a button that was gone and the job
            # ended "took too long" (redlands-soap-co.square.site, 2026-11-11). The walk looks again.
            log.info("the %s control closed before it could be pressed; looking again", step or "next")
            return
        if not uncover:
            raise
        # Covered, often by a pop-up that opened after the page loaded: closed once, then one more try.
        if not (_clear_popups(page) and _clicked(control)):
            _out_of_reach(control, step)
            return
    settle(page)
    if decision is not None:
        learner.after(page, decision)


def _clicked(control: Locator) -> bool:
    try:
        control.click(timeout=CLICK_MS)
        return True
    except PlaywrightTimeout:
        return False


STUCK_ATTRIBUTE = "data-agent-pay-stuck"
STUCK_PER_PAGE = 2
PAGE_OUT_OF_REACH = (
    "the store's buttons on this page stayed covered or out of reach for 20 s each (something the worker "
    "couldn't close sits over them), so your phone wasn't asked. Nothing was paid"
)
ADD_OUT_OF_REACH = (
    'the "{words}" button stayed covered or out of reach for 20 s (a pop-up or banner the worker couldn\'t '
    "close), so nothing was added. Nothing was paid"
)


def _out_of_reach(control: Locator, step: str) -> None:
    """A control that still shows but can't be pressed, with nothing left to close: cotopaxi.com's cart
    drawer "CHECK OUT" behind its own page's "CONTINUE TO CHECKOUT", dryftfishing.com's header "Checkout"
    (2026-11-13). The job used to end "took too long"; now the control is marked and the walk looks for
    another way on (_candidates and find_control skip it). Without the item in the cart there is no other
    way: that's said. Callers read the store's walls before an OutOfReach goes further."""
    stuck = 0
    with contextlib.suppress(Exception):
        stuck = control.evaluate(
            f"el => {{ el.setAttribute('{STUCK_ATTRIBUTE}', '1'); "
            f"return document.querySelectorAll('[{STUCK_ATTRIBUTE}]').length; }}"
        )
    if step == "add_to_cart":
        raise OutOfReach(ADD_OUT_OF_REACH.format(words=_words(control)[:60] or "Add to cart"))
    # Two on one page: nothing on it can be pressed (dryftfishing.com's cart, 2026-11-13); 20 s per control
    # more would only spend the job's time.
    if stuck >= STUCK_PER_PAGE:
        raise OutOfReach(PAGE_OUT_OF_REACH)
    log.info("the %s control can't be pressed; looking for another way on", step or "next")


def _is_stuck(control: Locator) -> bool:
    with contextlib.suppress(Exception):
        return control.get_attribute(STUCK_ATTRIBUTE, timeout=1000) is not None
    return False


def _close_globale_welcome(page: Page) -> bool:
    """Global-e's welcome pop-up, by its own "Continue to shop" (an input, so no role search names it)."""
    with contextlib.suppress(Exception):
        control = page.main_frame.locator(GLOBALE_CONTINUE).first
        if control.count() and control.is_visible():
            _press_popup(page, control)
            return True
    return False


def _close_lead_form(page: Page) -> bool:
    """Square Online's (Weebly's) "20% off" sign-up pop-up, by its own ×: a bare div no role finds."""
    for frame in page.frames:
        if not on_the_stores_site(frame):
            continue
        with contextlib.suppress(Exception):
            close = frame.locator(LEAD_FORM_CLOSE).first
            if close.count() and close.is_visible():
                close.click(timeout=POPUP_WAIT_MS)
                _fade(page, close)
                return True
    return False


POPUP_ROUNDS = 3


# Pop-up handling has a budget: quince.com's took 66 s in one call (2026-12-08), each look and press waiting
# out Playwright's 30 s default. Inside it every wait is short, and it stops when the budget is spent; a
# pop-up still left is closed later, only if it covers a control the walk presses (_press's uncover).
POPUP_BUDGET_S = 10.0
POPUP_WAIT_MS = 1500
PAGE_TIMEOUT_MS = 30000  # runner.py's page default, put back after pop-up handling
_popups = threading.local()


def _popup_time_left() -> float:
    deadline = getattr(_popups, "deadline", None)
    return float("inf") if deadline is None else deadline - time.monotonic()


def _clear_popups(page: Page, budget_s: float = POPUP_BUDGET_S) -> bool:
    """True if anything was closed. One pop-up can sit over another's buttons: Klaviyo's sign-up covered the
    cookie bar's "Decline Cookies" on trainworld.com, and the bar then stayed over "ADD TO CART" (VPS batch
    6, 2026-12-02). So each round closes what is on top, and the next reaches what that uncovered. All of it
    within budget_s, with short waits."""
    outer = getattr(_popups, "deadline", None)
    _popups.deadline = time.monotonic() + budget_s if outer is None else outer
    with contextlib.suppress(Exception):
        page.set_default_timeout(POPUP_WAIT_MS)
    try:
        closed = _close_error_dialog(page)
        if _popup_time_left() > 0:
            closed = _close_lead_form(page) or closed
        if _popup_time_left() > 0:
            closed = _close_globale_welcome(page) or closed
        for _ in range(POPUP_ROUNDS):
            if _popup_time_left() <= 0 or not _close_popup_buttons(page):
                break
            closed = True
        if _popup_time_left() > 0:
            closed = _close_popup_frames(page) or closed
        if _popup_time_left() <= 0:
            log.info("pop-up handling stopped at its %.0f s budget", budget_s)
        return closed
    finally:
        if outer is None:
            _popups.deadline = None
            with contextlib.suppress(Exception):
                page.set_default_timeout(PAGE_TIMEOUT_MS)


# Something drawn over the page: a modal or dialog, a large fixed layer over a point a person would click, or
# a sign-up vendor's frame. Only then does a walk step spend time on pop-ups (the landing always looks).
OVERLAY_JS = r"""() => {
  const w = innerWidth, h = innerHeight;
  const shown = el => { const b = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return b.width > 0 && b.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity !== 0; };
  for (const el of document.querySelectorAll('[aria-modal="true"], dialog[open], [role="dialog"], [role="alertdialog"]'))
    if (shown(el)) return true;
  for (const [x, y] of [[w / 2, h / 2], [w / 2, h * 0.85], [w * 0.75, h * 0.4], [w * 0.25, h * 0.6]]) {
    for (let n = document.elementFromPoint(x, y); n && n !== document.body && n !== document.documentElement; n = n.parentElement) {
      const s = getComputedStyle(n);
      if (s.position === 'fixed') { const b = n.getBoundingClientRect(); if (b.width * b.height >= 0.2 * w * h) return true; }
    }
  }
  return false;
}"""  # noqa: E501


def _overlay_shown(page: Page) -> bool:
    try:
        return _overlay_seen(page)
    except Exception:  # a page that can't be read is looked at the full way
        return True


def _overlay_seen(page: Page) -> bool:
    if any(
        (urlsplit(frame.url).hostname or "").endswith(POPUP_FRAME_HOSTS) for frame in page.frames if frame.url
    ):
        return True
    for frame in page.frames:
        if frame is page.main_frame or (on_the_stores_site(frame) and _frame_shows(frame)):
            with contextlib.suppress(Exception):
                if frame.evaluate(OVERLAY_JS):
                    return True
    return False


def _popups_if_any(page: Page) -> bool:
    """A walk step's pop-up check: the store's error dialog always, the rest only when something is drawn over
    the page."""
    if _overlay_shown(page):
        return _clear_popups(page)
    return _close_error_dialog(page)


def _press_popup(page: Page, control: Locator) -> None:
    """A pop-up's own close: a short click, a moment for it to fade, and no wait for the page to load."""
    pressed(page)
    control.click(timeout=POPUP_WAIT_MS)
    _fade(page, control)


def _fade(page: Page, control: Locator) -> None:
    """A moment for a closed pop-up to fade: in a dry run only until its close control is gone (same cap)."""
    if fast_walk.enabled():
        fast_walk.faded(control, POPUP_FADE_MS)
    else:
        page.wait_for_timeout(POPUP_FADE_MS)


def _close_popup_buttons(page: Page) -> bool:
    """Presses the cookie and pop-up buttons on top; a covered one only if none is, as before (its press waits
    for whatever covers it). One that went away with an earlier press is left alone."""
    found = []
    for look in (
        lambda: _push_prompt_later(page),
        lambda: find_control(page, FEWEST_COOKIES, ("button",)),
        lambda: find_control(page, CLOSE_POPUP, ("button",)),
        lambda: _no_thanks_link(page),
        lambda: _icon_close(page),
    ):
        if _popup_time_left() <= 0:
            break
        found.append(look())
    found = [control for control in found if control]
    closed = False
    for control in [control for control in found if _on_top(control)] or found:
        if _popup_time_left() <= 0:
            break
        if not _still_shown(control):
            continue
        with contextlib.suppress(Exception):
            _press_popup(page, control)
            closed = True
    return closed


# A modal's close drawn only as an icon, with no name for a role search: joytoy.com's "CHANGE LOCATION"
# overlay over "ADD TO CART" has <button class="close-btn"><svg>…</svg></button>, so the walk closed the
# announcement bar instead and the add stayed covered (VPS batch 7, 2026-12-02). Only a wordless button named
# "close" by its class or id, inside a fixed overlay over most of the screen, never in a cart, menu, drawer
# or search (their close can hold the way on). Marked, then pressed only while on top.
ICON_CLOSE = "data-agent-pay-icon-close"
ICON_CLOSE_JS = r"""(mark) => {
  const CLOSE = /(?:^|[-_\s])(?:close|dismiss)(?:[-_\s]?(?:btn|button|icon|modal|dialog))?(?:$|[-_\s])/i;
  const KEEP = /cart|drawer|menu|search|nav/i;
  const named = el => `${el.getAttribute('class') || ''} ${el.id}`;
  const wordless = el => !(el.innerText || '').trim() && !el.getAttribute('aria-label') && !el.title;
  const overlay = el => {
    for (let n = el; n && n !== document.body; n = n.parentElement) {
      if (KEEP.test(named(n))) return false;
      const b = n.getBoundingClientRect();
      if (getComputedStyle(n).position === 'fixed' && b.width * b.height >= 0.5 * innerWidth * innerHeight)
        return true;
    }
    return false;
  };
  let marked = 0;
  for (const el of document.querySelectorAll('button, [role=button]')) {
    el.removeAttribute(mark);
    const b = el.getBoundingClientRect();
    // Never a form's submit: it would send the form, whatever it looks like.
    const submits = el.form && el.type === 'submit';
    if (b.width > 0 && b.height > 0 && !submits && wordless(el) && CLOSE.test(named(el)) && overlay(el)) {
      el.setAttribute(mark, '1'); marked++;
    }
  }
  return marked;
}"""


IN_A_POPUP_JS = r"""el => {
  for (let n = el; n && n !== document.body; n = n.parentElement) {
    if (n.matches('[aria-modal="true"], dialog[open], [role="dialog"], [role="alertdialog"]')) return true;
    if (/cart|drawer|menu|search|nav/i.test(`${n.getAttribute('class') || ''} ${n.id}`)) return false;
    if (getComputedStyle(n).position === 'fixed') return true;
  }
  return false;
}"""


def _no_thanks_link(page: Page) -> Locator | None:
    """A sign-up pop-up's "No thanks" link (NO_THANKS_LINK), only inside a dialog or a fixed layer."""
    link = find_control(page, NO_THANKS_LINK, ("link",))
    if link is None:
        return None
    with contextlib.suppress(Exception):
        if link.evaluate(IN_A_POPUP_JS):
            return link
    return None


def _push_prompt_later(page: Page) -> Locator | None:
    """OneSignal's own "Later", a type=button inside its prompt, on top; None otherwise."""
    for frame in page.frames:
        if on_the_stores_site(frame) and _frame_shows(frame):
            with contextlib.suppress(Exception):
                later = frame.locator(PUSH_PROMPT).locator(NOT_A_SUBMIT).filter(has_text=PUSH_PROMPT_LATER)
                found = _first_on_top(later)
                if found:
                    return found
    return None


def _icon_close(page: Page) -> Locator | None:
    for frame in page.frames:
        if on_the_stores_site(frame) and _frame_shows(frame):
            with contextlib.suppress(Exception):
                if frame.evaluate(ICON_CLOSE_JS, ICON_CLOSE):
                    found = _first_on_top(frame.locator(f"[{ICON_CLOSE}]"))
                    if found:
                        return found
    return None


def _on_top(control: Locator) -> bool:
    with contextlib.suppress(Exception):
        return not button_is_covered(control)
    return False


# Sign-up pop-ups drawn in their vendor's own frame over the whole page: Attentive's (creatives.attn.tv) hid
# stuffedsafari.com's "Add To Cart" and lapolicegear.com's (2026-11-13). Only its own close button is pressed.
POPUP_FRAME_HOSTS = ("attn.tv",)


def _close_popup_frames(page: Page) -> bool:
    closed = False
    for frame in page.frames:
        host = urlsplit(frame.url).hostname or ""
        if not any(host == name or host.endswith(f".{name}") for name in POPUP_FRAME_HOSTS):
            continue
        with contextlib.suppress(Exception):
            control = _first_on_top(frame.get_by_role("button", name=CLOSE_POPUP))
            if control:
                _press_popup(page, control)
                closed = True
    return closed


def asked_variant(url: str) -> str:
    return parse_qs(urlsplit(url).query).get("variant", [""])[0]


# A WooCommerce variable product's form: its variations (when the page carries them; a product with many loads
# them later) and each option box with its values.
WOO_FORM_JS = """() => {
  const form = document.querySelector('form.variations_form');
  if (!form) return null;
  let variations = null;
  try { variations = JSON.parse(form.getAttribute('data-product_variations') || 'null'); } catch (e) {}
  return {
    variations: Array.isArray(variations)
      ? variations.map(v => ({id: String(v.variation_id), attributes: v.attributes || {}})) : null,
    boxes: [...form.querySelectorAll('select[name^="attribute_"]')]
      .map(s => ({name: s.name, values: [...s.options].map(o => o.value).filter(Boolean)})),
  };
}"""


def woo_choice(url: str, form: dict) -> dict[str, str]:
    """The option to pick in each of a Woo product's boxes: the named variation's own (?variant=<id>), and the
    attribute_* values the relay put in the link (Woo's own preselect query) for any it leaves open. Raises
    VARIANT_NOT_FOUND when the variation or an option isn't on the page: never a different one."""
    query = parse_qs(urlsplit(url).query)
    wanted = {name: given[0] for name, given in query.items() if name.startswith("attribute_") and given[0]}
    asked = query.get("variant", [""])[0]
    if asked and form.get("variations") is not None:
        chosen = next((v for v in form["variations"] if v["id"] == asked), None)
        if chosen is None:
            raise NavigationError(VARIANT_NOT_FOUND)
        wanted |= {name: value for name, value in chosen["attributes"].items() if value}
    boxes = {box["name"]: box["values"] for box in form.get("boxes", [])}
    picks = {}
    for name, value in wanted.items():
        found = next((v for v in boxes.get(name, []) if v.casefold() == value.casefold()), None)
        if found is None:
            raise NavigationError(VARIANT_NOT_FOUND)
        picks[name] = found
    return picks


def _choose_woo_options(page: Page, url: str) -> None:
    """Picks the variation the job names in the product's option boxes, as a person would, before the add.
    pur_3c27e22e32905028570c79c8 (foreverbesure.com, 2026-12-01) ended at "options to choose" though the
    variation was named."""
    form = None
    with contextlib.suppress(Exception):
        form = page.evaluate(WOO_FORM_JS)
    if not form:
        return
    for name, value in woo_choice(url, form).items():
        box = page.locator(f"form.variations_form select[name={json.dumps(name, ensure_ascii=False)}]").first
        # Swatch plugins hide the box and draw buttons over it; the box is still what Woo's script reads.
        box.select_option(value=value, force=True, timeout=5000)


# The currency Shopify itself prices this visitor in (Shopify.currency.active, set from the store's markets
# for a US visitor on the VPS). Not a guess from a "$": the store's own setting.
SHOPIFY_CURRENCY_JS = """() => (window.Shopify && window.Shopify.shop && window.Shopify.currency
  && typeof window.Shopify.currency.active === 'string') ? window.Shopify.currency.active : ''"""
SHOPIFY_NOT_USD = (
    "the store prices this item in {code} for a US buyer (Shopify's own currency setting), not in US "
    "dollars, and this tool approves only USD for now, so nothing was added"
)


def _refuse_shopify_currency(page: Page) -> None:
    """A Shopify store that doesn't sell in US dollars to a US buyer: its checkout was in the same currency
    in every run (36 stores on w-71cc3874fa87, 10 of them ending as "couldn't find its way" or "the card
    fields were not found" because "kr", "RM", "Rs" or "₡" aren't read as currencies, and 7 as agent_pay's
    "$ looks like AUD/CAD" guess)."""
    code = ""
    with contextlib.suppress(Exception):
        code = page.evaluate(SHOPIFY_CURRENCY_JS)
    if re.fullmatch(r"[A-Z]{3}", code or "") and code != "USD":
        raise NavigationError(SHOPIFY_NOT_USD.format(code=code))


# A Shopify checkout reached by the cart link that sends the buyer back to the cart for its delivery details:
# milkbarstore.com's "You have not selected an arrival date. You must go back to the cart." (its cart asks
# for the delivery ZIP and a shipping method first). The walk filled the address, answered "Occasion" and
# ended as a lost way (VPS runner, 2026-12-08/09; read-only look, 2026-12-09).
CART_DETAILS_FIRST = re.compile(
    r"(?:not selected|haven.t selected|select) an? (?:arrival|delivery) date.{0,40}back to (?:the|your) cart"
    r"|must go back to (?:the|your) cart",
    re.IGNORECASE,
)
SUMMARY_DRAWN_JS = "() => /\\bTotal\\b/i.test(document.body ? document.body.innerText : '')"
SUMMARY_WAIT_MS = 4000


def _shopify_cart(page: Page, job: Job, url: str) -> bool:
    """Shopify's cart permalink adds exactly this variant and quantity and opens the checkout. The variant is
    the one in the link the job opened (the store may drop ?variant= from the address it lands on); if that
    isn't on the page, nothing is carted: never a different variant."""
    _refuse_shopify_currency(page)
    variants = None
    with contextlib.suppress(Exception):
        variants = page.evaluate(SHOPIFY_PRODUCT_JS)
    if not variants:
        return False
    asked = asked_variant(url) or asked_variant(page.url)
    if asked:
        chosen = next((v for v in variants if str(v["id"]) == asked), None)
        if chosen is None:
            raise NavigationError(VARIANT_NOT_FOUND)
    else:
        chosen = next((v for v in variants if v["available"]), None)
    if not chosen or not chosen["available"]:
        raise NavigationError("the item is sold out")
    if chosen.get("plan"):
        raise NavigationError(SHOPIFY_SUBSCRIPTION_ONLY)
    parts = urlsplit(page.url)
    stage_clock.enter("add_to_cart")
    # The cart link lands straight on Shopify's one-page checkout, which never asks for its pictures again:
    # a dry run turns images back on first, so the final screenshot shows the logo and the item.
    fast_walk.images_back(page)
    _open(page, f"{parts.scheme}://{parts.netloc}/cart/{int(chosen['id'])}:{job.quantity}")
    settle(page)
    if urlsplit(page.url).path in ("", "/"):
        raise NavigationError(SHOPIFY_CART_HOME)
    _back_to_the_cart_if_asked(page, job)
    return True


def _back_to_the_cart_if_asked(page: Page, job: Job) -> bool:
    """A checkout opened by a cart link (ours, or the job's own cart_ready link) that sends the buyer back to
    the cart (CART_DETAILS_FIRST): /cart, the buyer's ZIP and the store's default method there, then the walk
    presses its Checkout as any cart's. True if it went back."""
    if not ON_A_CHECKOUT.search(urlsplit(page.url).path):
        return False
    # The order summary (where milkbarstore.com draws its warning) comes after the form: a dry run's short
    # settle read the page before it, so wait for the summary's "Total", 4 s at most.
    with contextlib.suppress(Exception):
        page.wait_for_function(SUMMARY_DRAWN_JS, timeout=SUMMARY_WAIT_MS)
    if not _said_on_page(page, CART_DETAILS_FIRST):
        return False
    parts = urlsplit(page.url)
    log.info("the checkout asks for the cart's delivery details first: back to the cart")
    _open(page, f"{parts.scheme}://{parts.netloc}/cart")
    settle(page)
    _delivery_first(page, job)
    return True


def _store_api_cart(page: Page, job: Job) -> bool:
    """STORE_API_CART on (polite.py): a Woo item carted through the store's own Store API, then its checkout
    opened. Never for a page whose buttons must say something first (its own order form, an item the buyer
    must personalize): those go by the buttons, which stop the walk in their own words."""
    if not polite.store_api() or _inline_order_form(page):
        return False
    button = _add_button(page)
    if button is None or any(BUYER_MADE.search(name) for name in _names(button)):
        return False

    def open_page(target: str) -> None:
        fast_walk.images_back(page)  # a dry run: the checkout's pictures load, for the final screenshot
        _open(page, target)
        settle(page)

    stage_clock.enter("add_to_cart")
    carted = polite.woo_cart(page, job, open_page)
    if carted is None:
        return False
    if not carted.opened:  # the page named no checkout or cart: the store's cart link, then the usual ones
        _go_to_cart(page, set())
    return True


# Shopify answers a cart link for a variant it won't sell that way with its home page and an empty cart:
# store.compassrecords.com's MP3 variant of "Rise" (listed as available; its theme switches the page to the
# CD), VPS runs 2026-12-01, then guessed cart addresses until the walk ended as a lost way. Never another
# variant instead.
SHOPIFY_CART_HOME = (
    "the store's cart link for this item redirects to the home page with nothing in the cart (the store "
    "won't sell this variant that way), so nothing was added. Never a different variant"
)


# A Shopify item sold only on a subscription ("requires_selling_plan" in its own .js): its cart link adds
# nothing and lands on an empty /cart, where the walk pressed a slideshow's "Next" to the home page
# (forestinkclothing.com's "Quarterly Subscription Box", VPS batch 7 and a read-only look, 2026-12-02).
SHOPIFY_SUBSCRIPTION_ONLY = (
    "the item is sold only as a subscription (the store's own product data says it needs a selling plan), so "
    "the checkout would charge again later, which this job didn't ask for. Nothing was added"
)


def _set_quantity(page: Page, quantity: int) -> None:
    if quantity == 1:
        return
    box = None
    for frame in page.frames:
        if on_the_stores_site(frame):
            with contextlib.suppress(Exception):
                box = _first_on_top(frame.locator('input[name="quantity"], input[name*="qty" i]'))
            if box:
                break
    if not box:
        raise NavigationError(f"no quantity box for {quantity} items was found on the product page")
    box.fill(str(quantity))


def _cart_form_button(page: Page) -> Locator | None:
    for frame in page.frames:
        if on_the_stores_site(frame) and _frame_shows(frame):
            with contextlib.suppress(Exception):
                mine = frame.locator(f":not({NOT_THE_ITEM})")
                submits = frame.locator(CART_FORM_SUBMIT).and_(mine).filter(has_not_text=QUANTITY_STEP)
                found = _first_on_top(submits) or _first_on_top(
                    frame.locator(SCRIPT_LINKS).filter(has_text=ADD_TO_CART).and_(mine)
                )
                if found:
                    return found
    return None


def _is_not_found(page: Page, status: int | None = None) -> bool:
    """The store's 404 page, which some builders (GoDaddy's, for one) serve with a 200."""
    if status in NOT_FOUND_STATUSES:
        return True
    with contextlib.suppress(Exception):
        found = page.evaluate(NOT_FOUND_JS)
        return urlsplit(found["og"]).path.rstrip("/").endswith("/404") or any(
            NOT_FOUND.search(text) for text in found["texts"]
        )
    return False


def _inline_order_form(page: Page) -> bool:
    if find_card_box(page.frames, "number"):
        return True
    for frame in page.frames:
        if on_the_stores_site(frame) and _frame_shows(frame):
            with contextlib.suppress(Exception):
                if frame.evaluate(INLINE_ORDER_JS):
                    return True
    return False


def _same_site(url: str, other: str) -> bool:
    """seller.gumroad.com and gumroad.com: the last two labels of the host match."""
    ends = [(urlsplit(u).hostname or "").split(".")[-2:] for u in (url, other)]
    return ends[0] == ends[1] and len(ends[0]) == 2


def _cart_call(request, before: str) -> bool:
    """A request that changes the store's cart: Woo's ?wc-ajax=add_to_cart, Shopify's /cart/add.js..."""
    if not _same_site(request.url, before):
        return False
    if request.method != "GET":
        return bool(CART_CALL.search(request.url))
    return request.resource_type in ("xhr", "fetch") and bool(CART_ADD.search(request.url))


# The store's answer to the add itself, a block: Big Cartel answered its own cart.js POST with 403 on
# melonshop.bigcartel.com (2026-11-30, read-only press), the cart stayed empty, and every Big Cartel run ended
# as "couldn't find its way" (7 stores, none working).
CART_ADD_REFUSED = (
    "the store refused to put the item in the cart (it answered {status} to the add, a block), so this store "
    "can't be used from here"
)


def _press_add(page: Page, button: Locator, learner: "Learner | None") -> bool:
    """Presses "Add to cart". True if the press itself sent a cart request. A cart request the store answered
    with a block status is its wall."""
    before, seen, refused = page.url, [], []

    def note(request) -> None:
        with contextlib.suppress(Exception):
            if _cart_call(request, before):
                seen.append(True)

    def answered(response) -> None:
        with contextlib.suppress(Exception):
            if response.status in WALL_STATUSES and _cart_call(response.request, before):
                refused.append(response.status)

    page.on("request", note)
    page.on("response", answered)
    try:
        _press(page, button, learner, "add_to_cart")
    finally:
        page.remove_listener("request", note)
        page.remove_listener("response", answered)
    # Only a refusal that left the cart empty is the store's wall. 3delights.bigcartel.com's form posted /cart
    # (302 to its cart page, the item in it, the header's cart link "1"), and only a script on that page got
    # 403 from /cart.js: filed as a wall though the item was in the cart (VPS run 2026-12-01; read-only look).
    if refused and not _cart_holds_items(page):
        raise Wall(CART_ADD_REFUSED.format(status=refused[0]))
    return bool(seen or refused)


# A cart link's count: "1", "Cart (2)", "3 items", "Shopping Bag1".
CART_COUNT = re.compile(r"(?<!\d)(\d{1,3})(?!\d)")
CART_LINK_WORDS_JS = """() => [...document.querySelectorAll('a[href]')].filter(a => {
  const b = a.getBoundingClientRect(); return b.width > 0 && b.height > 0; })
  .map(a => [a.href, (a.innerText || a.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim()])"""


def _cart_holds_items(page: Page) -> bool:
    """The store's page shows something in the cart: a quantity in its order summary or mini-cart, or a count
    on a link to its cart page."""
    if any(quantity > 0 for quantity in cart_quantities(page)):
        return True
    with contextlib.suppress(Exception):
        here = urlsplit(page.url).netloc
        for href, words in page.main_frame.evaluate(CART_LINK_WORDS_JS):
            parts = urlsplit(href)
            to_the_cart = parts.netloc == here and CART_PAGE.search(parts.path) and not parts.query
            if to_the_cart and any(int(count) > 0 for count in CART_COUNT.findall(words)):
                return True
    return False


def _follow_link(page: Page, href: str | None, before: str) -> None:
    """A link whose press left the page where it was (a script swallowed the click, or the page wasn't
    ready): its own https address on the same site, opened directly. Gumroad's "I want this!" goes to
    gumroad.com from the seller's subdomain."""
    if page.url != before or not href:
        return
    target = urljoin(before, href)
    if urlsplit(target).scheme == "https" and _same_site(target, before) and target != before:
        # Past Chrome's own error page, as a cart guess is: precision-camera.com's cart link was "interrupted
        # by another navigation to chrome-error://chromewebdata/" (VPS runner, 2026-12-08). Still on that
        # error page after the tries: the store didn't answer.
        try:
            _open_past_an_error_page(page, target)
        except PlaywrightError as error:
            if CHROME_ERROR_PAGE not in str(error):
                raise
        if page.url.startswith(CHROME_ERROR_PAGE):
            raise unreachable(target, "Chrome's error page")
        settle(page)


def _href(control: Locator) -> str | None:
    with contextlib.suppress(Exception):
        return control.get_attribute("href", timeout=2000)
    return None


def _blocked(button: Locator) -> dict | None:
    with contextlib.suppress(Exception):
        return button.evaluate(ADD_BLOCKED_JS)
    return None


def _refuse_a_blocked_add(button: Locator) -> None:
    """An "Add to cart" the store has turned off ends the job with the store's reason, before any press. A
    button can turn on late (a script still loading, Woo's ajax look-up for a product with many options), so
    it gets BLOCKED_WAIT_S. The worker never picks an option for the buyer: another one is another item."""
    deadline = time.monotonic() + BLOCKED_WAIT_S
    blocked = _blocked(button)
    while blocked and time.monotonic() < deadline:
        button.page.wait_for_timeout(BLOCKED_POLL_MS)
        blocked = _blocked(button)
    if not blocked:
        return
    if blocked["why"] == "sold_out":
        raise NavigationError(SOLD_OUT)
    if blocked["why"] == "options":
        names = ", ".join(blocked["options"]) or "an option"
        raise NavigationError(OPTIONS_NEEDED.format(names=names))
    raise NavigationError(SOLD_OUT if blocked["why"] == "unavailable" else ADD_TURNED_OFF)


# An add button that says options come first: instrumart.com's "Select Options and Add to Cart" only scrolled
# to its option boxes, the cart stayed empty and the walk ended as a lost way (VPS runs 2026-12-01).
CHOOSE_FIRST_BUTTON = re.compile(r"^\W*(?:select|choose|pick) (?:your |the )?options?\b", re.IGNORECASE)


def _refuse_choose_first(button: Locator) -> None:
    """The worker never picks an option for the buyer: another option is another item."""
    words = _words(button)
    if CHOOSE_FIRST_BUTTON.search(words):
        raise NavigationError(OPTIONS_NEEDED.format(names=f'the store\'s button says "{words[:60]}"'))


# A product form's own "choose first" message after the add press: Square Online's "This field is required"
# under an unchosen option, "Choose Type to continue" (makyo-ink, mothdotmonster-shop, riverside-refuge,
# vietcuongmusic .square.site, 2026-11-12). Nothing was added, and the walk then ran out of ways on. Only a
# message the press brought counts: a "Please select a size" hint shown all along isn't one.
OPTION_NEEDED_JS = r"""() => {
  const shown = el => { const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  // Ecwid (Lightspeed) writes "Please specify your options" under "Add to Bag" (cakesafe.com, babysnacktime,
  // nationaldaycalendar.ecwid.com, 2026-11-30): the cart stayed empty and the walk ended as a lost way.
  const asks = new RegExp('^(?:this field is required|choose .{1,40} to continue'
    + '|please (?:select|choose|pick|specify)\\b.{0,40}'
    + '|select an? (?:option|size|colou?r|variant|style)\\b.{0,20})\\W*$', 'i');
  const found = [];
  for (const el of document.querySelectorAll('body *')) {
    if (el.children.length || !shown(el)) continue;
    const text = el.textContent.replace(/\s+/g, ' ').trim();
    if (text.length < 120 && asks.test(text)) found.push(text);
  }
  // Wix: the add press marks an unchosen option's dropdown as in error and writes "Select Size" in a wrapper
  // beside an icon, so no leaf holds it. 14 Wix runs pressed on, reached an empty /checkout and ended as
  // "We couldn't load the checkout" (weirdohbirds.com, tachclothing.com, 2026-11-30).
  // Wix's option buttons (a fieldset of boxes, not a dropdown) write theirs in a "fieldset-error":
  // "Select Blaque Butterfly Novel" (mellbtheauthor.online), "Select Size" (haircomesthebride), 2026-11-30.
  const wixErrors = '[data-hook="errormessagewrapper-message"], [data-hook="fieldset-error"]';
  for (const el of document.querySelectorAll(wixErrors)) {
    const text = el.textContent.replace(/\s+/g, ' ').trim();
    if (shown(el) && text.length < 60 && /^(?:select|choose|please)\b/i.test(text)) found.push(text);
  }
  for (const el of document.querySelectorAll('[data-hook="dropdown-base"][data-dropdown-base-error="true"]'))
    if (shown(el)) found.push(`Select ${el.getAttribute('aria-label') || 'an option'}`);
  return [...new Set(found)].slice(0, 10);
}"""


def _option_messages(page: Page) -> list[str]:
    with contextlib.suppress(Exception):
        return page.evaluate(OPTION_NEEDED_JS)
    return []


# The store's own error dialog, whose only button acknowledges it. BigCommerce's themes answer a refused add
# in "#alert-modal" ("We don't have enough <item> stock on hand for the quantity you selected. Please try
# again." / OK: lapolicegear.com, read-only press 2026-11-30); the cart stayed empty and the walk ended as a
# lost way. Its checkout's ErrorModal (".modal--error", "OK") sat over CONTINUE at the billing step on
# carsondellosa.com (VPS runs 2026-11-12 and 11-30), so CONTINUE timed out, as "took too long" or a lost way.
ERROR_DIALOG = "#alert-modal, .modal--alert, .modal--error, .swal2-popup.swal2-icon-error"
ERROR_DIALOG_JS = r"""(selector) => {
  const shown = el => { const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const box = [...document.querySelectorAll(selector)].find(shown);
  if (!box) return '';
  const body = box.querySelector('.modal-body, .modal-content, .alert-message, .swal2-html-container');
  const said = el => (el ? el.innerText : '').replace(/\s+/g, ' ').trim();
  return (said(body) || said(box).replace(/\s*\b(?:ok|okay|close)\s*$/i, '')).slice(0, 200) || 'an error';
}"""
ACKNOWLEDGE = re.compile(r"^\s*(?:ok|okay|close|dismiss|got it)\s*$", re.IGNORECASE)
NOT_ENOUGH_STOCK = re.compile(r"\bstock\b|sold ?out|unavailable|not available", re.IGNORECASE)
CHOOSE_FIRST = re.compile(r"\b(?:select|choose|pick|specify)\b|\brequired\b|\boptions?\b", re.IGNORECASE)
ADD_OUT_OF_STOCK = (
    'the item is out of stock at the store for this quantity (it said "{words}"), so nothing was added'
)
ADD_NOT_TAKEN = 'the store didn\'t put the item in the cart (it said "{words}"), so nothing was added'
CHECKOUT_ERROR_AGAIN = (
    'the checkout showed its own error again after it was closed ("{words}"), so your phone wasn\'t asked. '
    "Nothing was paid"
)


def _error_dialog(page: Page) -> tuple[str, Frame | None]:
    """(what the store's error dialog says, the frame it's in), or ("", None)."""
    for frame in page.frames:
        if on_the_stores_site(frame):
            with contextlib.suppress(Exception):
                said = frame.evaluate(ERROR_DIALOG_JS, ERROR_DIALOG)
                if said:
                    return said, frame
    return "", None


def _add_refused_by_dialog(page: Page) -> None:
    said, _ = _error_dialog(page)
    if not said:
        return
    if NOT_ENOUGH_STOCK.search(said):
        raise NavigationError(ADD_OUT_OF_STOCK.format(words=said[:120]))
    if CHOOSE_FIRST.search(said):
        raise NavigationError(OPTIONS_NEEDED.format(names=f'the store says "{said[:60]}"'))
    raise NavigationError(ADD_NOT_TAKEN.format(words=said[:120]))


# What each page's error dialogs said, and how often they were closed: a second time is the reason.
_ERRORS_CLOSED: weakref.WeakKeyDictionary[Page, Counter] = weakref.WeakKeyDictionary()


def _close_error_dialog(page: Page) -> bool:
    """Closes the store's error dialog by its own OK, once per message: a passing error (the store's address
    or fraud check timing out) lets the walk go on. If the same message shows again, it ends the walk."""
    said, frame = _error_dialog(page)
    if not said:
        return False
    closed = _ERRORS_CLOSED.setdefault(page, Counter())
    if closed[said]:
        raise NavigationError(CHECKOUT_ERROR_AGAIN.format(words=said[:120]))
    closed[said] += 1
    log.info("the store showed an error dialog (%s); closing it", said[:120])
    with contextlib.suppress(Exception):
        ok = _first_on_top(frame.locator(ERROR_DIALOG).get_by_role("button", name=ACKNOWLEDGE))
        if ok:
            _press(page, ok, uncover=False)
            return True
    return False


def _refused_add(page: Page, shown_before: list[str] | None = None) -> None:
    """A store error after the add press that wants an account is the store's wall: embroiderygarden.com
    (Woo, 2026-11-10, read-only) answered "You need to either login to your account or register and verify
    your email before adding products to the cart." and the cart stayed empty, so the job used to end as
    "couldn't find its way". Any other notice is left for the walk, which may still reach the cart."""
    said: list[str] = []
    with contextlib.suppress(Exception):
        said = page.evaluate(ADD_ERROR_JS)
    if any(ACCOUNT_WORDS.search(notice) for notice in said):
        raise Wall(ACCOUNT_BEFORE_CART)
    _add_refused_by_dialog(page)
    asked = [text for text in _option_messages(page) if text not in (shown_before or [])]
    if asked:
        raise NavigationError(OPTIONS_NEEDED.format(names=f'the store says "{asked[0][:60]}"'))


NO_ADD_BUTTON = 'no "Add to cart" button was found on the product page'
# The product page replaced itself with a blank page right after it loaded: buydirectny.com (Shopify) answered
# 200, then its own script left for about:blank, on the VPS and on a read-only look (2026-12-01), while the
# phone's own browser reached its pay button. A script that turns automated browsers away.
PAGE_BLANKED = (
    "the store's page replaced itself with a blank page right after it loaded (a script that turns automated "
    "browsers away), so this store can't be used from here"
)
SOLD_ELSEWHERE = (
    'the store doesn\'t sell this item on its own site: its "{words}" button goes to another site ({host}), '
    "so nothing was added. Send the link to the item on that site"
)
# What a page with no add button shows instead (stored runs of w-4403ef1c00bd, 2026-11-13; 173 of the 240
# "no Add to cart" runs were one of these): its controls' words, visible ones only, on the store's frames.
PAGE_CONTROLS_JS = r"""() => {
  const shown = el => { const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const said = el => (el.innerText || el.value || el.getAttribute('aria-label') || '')
    .replace(/\s+/g, ' ').trim();
  return [...document.querySelectorAll('button, a, input[type=submit], input[type=button], [role=button]')]
    .filter(shown).map(said).filter(Boolean).slice(0, 400);
}"""
# figboss.com (Wix) "Notify When Available", Square Online's disabled "Out of stock $5.00".
SOLD_OUT_WORDS = re.compile(
    r"\bsold ?out\b|\bout of stock\b|notify (?:me )?when (?:it.?s )?(?:available|back|in stock)|back in stock"
    r"|currently unavailable|unable to add",
    re.IGNORECASE,
)
# sietefoods.com "BUY IN STORE", nantucketsinksusa.com "Where to Buy", watcho.co.uk "Book an Appointment".
OFFLINE_WORDS = re.compile(
    r"^\W*(?:buy in (?:a )?store|where to buy|find a (?:store|retailer|dealer)|request a quote"
    r"|book an appointment)\W*$",
    re.IGNORECASE,
)
# A shop or category page: an add button per item ("Add to cart: “Club De Nuit”", Woo's "Select options"),
# or a "Quick view" per item.
PER_ITEM_WORDS = re.compile(
    r"^(?:add to (?:cart|basket|bag)|in den warenkorb)\s*:|^(?:select|choose) options\b|^wähle optionen"
    r"|^read more about\b|^quick view\b",
    re.IGNORECASE,
)
SOLD_OUT_PAGE = (
    'the item is sold out or unavailable at the store (its page shows "{words}"), so nothing was added'
)
NOT_SOLD_ONLINE = (
    'the item is not sold online here: its page has no add button, only "{words}". Nothing was added'
)
A_LIST_OF_ITEMS = (
    "the link is a shop, category or information page, not one item's page, so nothing was added. Send the "
    "link to the item itself"
)
# A walk from such a link that got lost anyway (bluewaterphotostore.com/products/, BigCommerce, 2026-12-01:
# one listed item's "ADD TO CART" left the cart empty) ends with the link's reason, not as our lost way.
LOST_FROM_A_LIST = (
    "the link is a shop, category or information page, not one item's page, and the worker couldn't find its "
    "way to a checkout from it. Send the link to the item itself"
)
# Such a page's own address: the home page, /shop/, /products/, /collections/best-sellers, /pages/buy-list,
# /product-category/themes/ (66 of the 240 "no Add to cart" runs; no run that reached the phone had one).
LISTING_PATH = re.compile(
    r"^/(?:[a-z]{2}(?:-[a-z]{2})?/)?(?:shop|store|products|collections|catalog|category|categories"
    r"|product-category|brands?|pages|blog|search)?/?$"
    r"|^/(?:[a-z]{2}(?:-[a-z]{2})?/)?(?:collections|product-category|category|categories|brands?|pages|blog"
    r"|search|product-features|buying-advice|agreement|catalog)/(?!.*/products?/)",
    re.IGNORECASE,
)
# Gumroad's versions: one button per tier ("$2.99+ Buy MACRO", "$5.99+ ... BUNDLE") and no "I want this!".
GUMROAD_TIER = re.compile(r"^\$\s?\d[\d.,]*\+?\s+\S")
PRICES_NOT_USD = (
    "the item's prices on this page are not in US dollars, and this tool approves only USD for now, so "
    "nothing was added"
)
# A walk that got lost from a page priced only in another currency ends with that reason, not as our lost
# way: gstarcad.shop's link lands on gstarcad.uk, priced in £ GBP, whose "Buy now" only scrolls the page
# (Woo, VPS run 2026-12-01). Any total there would have been refused anyway.
LOST_FROM_OTHER_CURRENCY = (
    "the item's prices on this page are not in US dollars, and this tool approves only USD for now; the "
    "worker found no way to a checkout from it either. Nothing was added"
)
LINK_LEADS_ELSEWHERE = (
    "the item's link now leads to another page ({where}) with no price on it, not one item's page, and the "
    "worker found no way to a checkout from it. Send the link to the item itself"
)
GUMROAD_TIERS = (
    "the item has options to choose (its versions: {names}) and the link doesn't pick one, so nothing was "
    "added. Send the link to the exact option"
)


# Square Online's closed store (boiler3.square.site, cannoncandles.square.site, VPS walk 2026-11-13): no add
# button, and "Our store is not currently accepting orders." on the page. Shopify's page for a closed shop:
# "Store unavailable", "This store is currently unavailable." (furniturebysleepquarters.com, VPS batch 5,
# 2026-12-02, filed as "no Add to cart").
STORE_CLOSED = re.compile(
    r"not (?:currently )?accepting (?:online )?orders|store is (?:currently |temporarily )?closed"
    r"|not taking (?:any )?orders|orders are (?:currently )?paused"
    r"|^\W*this (?:store|shop) is (?:currently |temporarily )?unavailable\b",
    re.IGNORECASE,
)
STORE_CLOSED_PAGE = (
    'the store isn\'t taking orders right now (its page says "{words}"), so the item is not sold online at '
    "the moment. Nothing was added"
)


# A product page that says so in its text, not on a control: Volusion's "Availability: Sold Out" and "This
# item is Sold Out" in place of its add button (timewalkertoys.com, VPS runs 2026-12-01). Only such a
# statement counts, never a "Sold Out" badge or a menu's "New In Stock".
SOLD_OUT_STATEMENT = re.compile(
    r"^\W*(?:availability|stock(?: status)?|status)\s*:?\s*(?:sold ?out|out of stock|unavailable)\W*$"
    r"|^\W*this (?:item|product) is (?:currently |now )?(?:sold ?out|out of stock|unavailable)\b"
    # Ecwid's sold-out item: a "Sold out" badge, then "Get notified by email when this product becomes
    # available" and "Notify Me" in place of its add button (jdgymequipped.com, VPS run 2026-12-01).
    # Squarespace's restock form says "Get notified by email when this product is in stock." (lucienne.coffee,
    # VPS batch 6, 2026-12-02).
    r"|^\W*get notified (?:by e-?mail )?when (?:this|the) (?:product|item) (?:becomes|is) (?:available|back"
    r"|in stock)"
    # Ecwid's (Lightspeed's) page for an item it no longer sells: "Sorry, the requested product is not
    # available" and no add button (neighborsmercantile.com, VPS batch 2, 2026-12-02).
    r"|^\W*(?:sorry,? )?the requested (?:product|item) is (?:no longer |not |currently not )available\b"
    # A crowdfunded run that closed: weargustin.com's "Campaign sold out" over "GET NOTIFIED" in place of its
    # add button (VPS batch 7, 2026-12-02).
    r"|^\W*(?:the |this )?campaign (?:is |has )?(?:sold ?out|ended|closed)\W*$",
    re.IGNORECASE,
)
# An item sold by auction, not at a set price: kortingoutlet.com's (Woo) "Bidding has ended." and "This
# auction has ended." under "Current Bid $5.50", with "Bid Now" on its other lots and no add button (VPS batch
# 7, 2026-12-02, filed as "no Add to cart"). Read only once no add button was found.
AUCTION_STATEMENT = re.compile(
    r"^\W*(?:this auction (?:has )?(?:ended|closed)|bidding (?:has )?(?:ended|closed)|auction (?:has )?ended"
    r"|(?:current|starting|opening) bid)\W*:?\W*$",
    re.IGNORECASE,
)
AUCTION_ONLY = (
    'the item is sold by auction here, not at a set price (its page says "{words}"), so there is no add '
    "button and nothing was added"
)
# The platform's own mark on the item, where its add button would be (VPS batch 6, 2026-12-02): Ecwid's "Sold
# out" in place of "Add to Bag" (theprimroseshop.com, whose page starts on a sold-out size while another is in
# stock), and Woo's external (affiliate) product, whose page only links to another store (quiltblox.com's
# "Check the Price" image, no price, no add). Woo gives related items the same classes, so the item's own
# block is the one with the page's post id.
ITEM_MARK_JS = r"""() => {
  const id = (document.body.className.match(/\bpostid-(\d+)\b/) || [])[1];
  const item = id ? document.querySelector(`.type-product.post-${id}`) : null;
  if (item && item.classList.contains('product-type-external')) return {why: 'elsewhere'};
  const shown = el => { const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const ecwid = [...document.querySelectorAll('.details-product-purchase__sold-out')].find(shown);
  if (!ecwid) return null;
  const options = document.querySelector('.details-product-options input, .details-product-options select');
  const words = ecwid.innerText.replace(/\s+/g, ' ').trim().slice(0, 60);
  return {why: options ? 'option_sold_out' : 'sold_out', words};
}"""
OPTION_SOLD_OUT = (
    'the item has options and the one its page starts on is sold out (it shows "{words}"); the link doesn\'t '
    "pick another, so nothing was added. Send the link to the exact option"
)
AFFILIATE_LISTING = (
    "the store doesn't sell this item on its own site: its page only links to another store to buy it (an "
    "affiliate listing, no price or add button here), so nothing was added. Send the link to the item on "
    "that store"
)
# Sold only to signed-in customers: Shift4Shop's "You need to be a registered customer to order this product.
# Please Login to your account or click here to Register." (mongos-stainedglass.com, VPS runs 2026-12-01).
ORDER_NEEDS_ACCOUNT = re.compile(
    r"need to be (?:a )?(?:registered|logged[- ]in|signed[- ]in) (?:customer|member|user)"
    r"|(?:log ?in|sign ?in|register) to (?:order|purchase|buy|add (?:this|it|items?) to (?:your |the )?cart)"
    r"|must (?:be logged in|log ?in|sign ?in) to (?:order|purchase|buy)",
    re.IGNORECASE,
)
ACCOUNT_TO_ORDER = (
    'the store sells this item only to signed-in customers (its page says "{words}"), which needs an account '
    "sign-in the worker can't do, so nothing was added"
)
# Prices written in a currency word after the amount, which agent_pay's symbols and codes don't read: Iran's
# toman and rial (argshoping.com, bakhshi.shop: "969,000 تومان", VPS runs 2026-12-01), and a few more.
# Thai baht too, and ISO codes agent_pay doesn't list: driedsquidathome.com's "410 THB - 820 THB" and
# "820 บาท" (VPS batch 2, 2026-12-02). Kenyan shillings written "1,240 KSh" (nunuza.shop, VPS batch 5).
MORE_CODES = r"THB|IDR|MYR|PHP|VND|KRW|TRY|ZAR|PLN|CZK|HUF|RON|AED|SAR|EGP|PKR|BDT|NGN|KES|CNY|HKD|SGD|TWD"
# The gap between the number and its word is capped: unbounded, a long line of digits and spaces backtracked
# from every digit and hung the worker past its deadline (wilkerdos.com and 4 more, VPS batch 3, 2026-12-02).
CURRENCY_WORDS = re.compile(
    r"\d[\d.,\s]{0,24}(?:تومان|ریال|﷼|₽|руб\b|₺|₴|₫|₩|₦|₱|zł|kč|kr\b|lei\b|лв|บาท|฿|ksh\b)"
    r"|\bksh\.?\s?\d"
    # The codes in capitals only: "try 2" is a word, "TRY 2" a price.
    rf"|฿\s?\d|\d\s?(?-i:{MORE_CODES})\b|\b(?-i:{MORE_CODES})\s?\d",
    re.IGNORECASE,
)


# A membership sold only with "Subscribe" and a price per month (xms.gumroad.com/l/monthly: "$40 a month",
# VPS batch 2, 2026-12-02). The checkout would charge again later, which the runner refuses anyway
# (_refuse_repeat_charges), so the walk ends here with that reason. A newsletter's "Subscribe" alone isn't
# one, and a financing line ("As low as $11 / month") isn't a short price line.
# lovevery.com's play kits: only "Get Started", "$80 every 2 months" (customer sample, 2026-12-08).
SUBSCRIBE_BUTTON = re.compile(r"^\W*(?:subscribe(?: now)?|get started)\W*$", re.IGNORECASE)
RECURRING_PRICE = re.compile(
    r"^\W*(?:US)?\$\s?\d[\d.,]*\s*(?:a|per|/|every)\s*(?:\d+\s*)?(?:months?|mo|years?|yr|weeks?)\b",
    re.IGNORECASE,
)
# The same price inside a sentence: ndbooks.com's book club, "For $175 a year, New Classics members will ..."
# over its only "Subscribe" (VPS batch 7, 2026-12-02, filed as "no Add to cart"). Never a financing line.
RECURRING_PRICE_IN_WORDS = re.compile(
    r"(?:US)?\$\s?\d[\d.,]*\s*(?:a|per|every)\s*(?:month|year|week)\b", re.IGNORECASE
)
FINANCING_WORDS = re.compile(
    r"as low as|install?ments?|payments? of|pay over|\b(?:affirm|klarna|afterpay|sezzle|shop ?pay)\b",
    re.IGNORECASE,
)
SENTENCE_LINE = 400
SUBSCRIPTION = (
    'the item is sold as a subscription (priced "{price}"), so the checkout would '
    "charge again later, which this job didn't ask for. Nothing was added"
)
# An item the buyer makes before it can be added: personalizationmall.com's only "Personalize", papier.com's
# "Personalise & add to basket", artifactuprising.com's photo books (customer sample, 2026-12-08). The name,
# photo or design is the buyer's to give; the worker never makes one up.
BUYER_MADE = re.compile(
    r"^\W*personali[sz]e\b|^\W*customi[sz]e (?:it|this|now|yours?)\W*$"
    r"|^\W*(?:add|upload) (?:a |your )?photos?\b"
    r"|^\W*(?:start|begin) (?:designing|creating|(?:your |a )?(?:book|design|project))\b",
    re.IGNORECASE,
)
BUYER_MUST_PERSONALIZE = (
    'the item has to be personalized by the buyer before it can be added (its page asks to "{words}": a '
    "name, photo or design only the buyer can give), so nothing was added. Nothing was paid"
)
# A store's page for an item it no longer offers, in a longer sentence than SOLD_OUT_STATEMENT reads:
# harryanddavid.com's "We are sorry, the product you have selected is not available. Below is a selection of
# top trending products..." (customer sample, 2026-12-08).
ITEM_GONE = re.compile(
    r"^\W*(?:we(?: a|')re )?sorry,? (?:but )?the (?:product|item) you (?:have )?"
    r"(?:selected|requested|are looking for) is (?:no longer |not |currently not |currently un)available\b",
    re.IGNORECASE,
)
# The item's own add button, turned off and with no words: Squarespace's sold-out "Add to cart" is a
# disabled button.sqs-add-to-cart-button whose text is empty, its "SOLD OUT" drawn by the theme
# (shopnotworkrelated.com, VPS batch 2, 2026-12-02). Named by its class, id or name.
DISABLED_ADD_JS = r"""(mark) => {
  const ADD = /add[-_ ]?to[-_ ]?(?:cart|bag|basket)|addtocart|product-form__submit/i;
  return [...document.querySelectorAll('button, input[type=submit], input[type=button], [role=button]')]
    .some(el => {
      const b = el.getBoundingClientRect();
      const shown = b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden';
      const named = ADD.test(`${el.getAttribute('class') || ''} ${el.id} ${el.getAttribute('name') || ''}`);
      const off = el.disabled || el.getAttribute('aria-disabled') === 'true';
      return shown && named && off && !el.hasAttribute(mark);
    });
}"""
SOLD_OUT_LINE = re.compile(r"^\W*(?:sold ?out|out of stock)\W*$", re.IGNORECASE)
# WooCommerce's own stock note for the item, <p class="stock out-of-stock">Out of stock</p>, drawn in place of
# its add form (planetnatural.com's Elementor page, VPS batch 5, 2026-12-02, filed as "no Add to cart"). The
# note of a listed item (a related or up-sell grid's li.product, an Elementor loop's slide) isn't the item's.
WOO_OUT_OF_STOCK_JS = r"""() => {
  const note = [...document.querySelectorAll('.stock.out-of-stock')].find(el => {
    const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0
      && !el.closest('li.product, ul.products, .e-loop-item, .related, .upsells, .cross-sells');
  });
  return note ? note.innerText.replace(/\s+/g, ' ').trim() : '';
}"""
# A page with no add button and no price at all, on the link's own address: a parts finder
# (drbikes.co.uk/found-parts/), a category of Square Online with no prices (ochre-planet.square.site/shop/
# prints-and-cards/3), a "where to buy" landing page (daggerheart.com/buy/). VPS batch 2, 2026-12-02.
NO_PRICE_PAGE = (
    "the link's page shows no price and no add button, so it is not one item's page for sale here, and "
    "nothing was added. Send the link to the item itself"
)


def _add_turned_off(page: Page) -> bool:
    for frame in page.frames:
        if on_the_stores_site(frame) and _frame_shows(frame):
            with contextlib.suppress(Exception):
                if frame.evaluate(DISABLED_ADD_JS, OTHER_ITEM):
                    return True
    return False


def _woo_out_of_stock(page: Page) -> str:
    for frame in page.frames:
        if on_the_stores_site(frame) and _frame_shows(frame):
            with contextlib.suppress(Exception):
                said = frame.evaluate(WOO_OUT_OF_STOCK_JS)
                if said:
                    return said
    return ""


def _page_controls(page: Page) -> list[str]:
    words: list[str] = []
    for frame in page.frames:
        if on_the_stores_site(frame) and _frame_shows(frame):
            with contextlib.suppress(Exception):
                words += frame.evaluate(PAGE_CONTROLS_JS)
    return words


def why_nothing_to_add(page: Page, url: str = "") -> str | None:
    """Why a product page has no add button, from what the page shows instead, or None if it doesn't say.
    Only read once the walk has already failed, so it can't stop a walk that would have gone on. `url` is
    the job's link, to tell a redirect from the link's own page."""
    lines: list[str] = []
    with contextlib.suppress(Exception):
        lines = _page_lines(page.frames)
    return _what_the_page_says(page, lines) or _what_the_page_lacks(page, lines, url)


def _what_the_page_says(page: Page, lines: list[str]) -> str | None:
    said = next((line for line in lines if len(line) < 160 and STORE_CLOSED.search(line)), "")
    if said:
        return STORE_CLOSED_PAGE.format(words=said[:80])
    marked = _item_mark(page)
    if marked:
        return marked
    said = next((line for line in lines if len(line) < 80 and SOLD_OUT_STATEMENT.search(line)), "")
    said = said or next((line for line in lines if len(line) < 240 and ITEM_GONE.search(line)), "")
    said = said or _woo_out_of_stock(page)
    if said:
        return SOLD_OUT_PAGE.format(words=said[:60])
    said = next((line for line in lines if len(line) < 200 and ORDER_NEEDS_ACCOUNT.search(line)), "")
    if said:
        return ACCOUNT_TO_ORDER.format(words=said[:80])
    said = _auction_line(lines)
    if said:
        return AUCTION_ONLY.format(words=said[:60])
    words = _page_controls(page)
    said = next((w for w in words if SOLD_OUT_WORDS.search(w)), "")
    if said:
        return SOLD_OUT_PAGE.format(words=said[:60])
    said = next((w for w in words if OFFLINE_WORDS.search(w)), "")
    if said:
        return NOT_SOLD_ONLINE.format(words=said[:60])
    tiers = [w for w in words if GUMROAD_TIER.search(w)]
    if len(tiers) > 1 and (urlsplit(page.url).hostname or "").endswith("gumroad.com"):
        names = ", ".join(w.split(" ", 1)[0] for w in tiers[:4])
        return GUMROAD_TIERS.format(names=names)
    price = _recurring_price(lines)
    if price and any(SUBSCRIBE_BUTTON.search(w) for w in words):
        return SUBSCRIPTION.format(price=price)
    said = next((w for w in words if BUYER_MADE.search(w)), "")
    if said:
        return BUYER_MUST_PERSONALIZE.format(words=said[:60])
    if sum(1 for w in words if PER_ITEM_WORDS.search(w)) >= 2 or LISTING_PATH.search(urlsplit(page.url).path):
        return A_LIST_OF_ITEMS
    return None


def _auction_line(lines: list[str]) -> str:
    """The page's auction line, one saying the auction ended first ("This auction has ended." over "Current
    Bid"); "" if none."""
    found = [line.strip() for line in lines if len(line) < 80 and AUCTION_STATEMENT.search(line)]
    return next((line for line in found if re.search(r"ended|closed", line, re.IGNORECASE)), "") or next(
        iter(found), ""
    )


def _recurring_price(lines: list[str]) -> str:
    """A price per month, year or week: a short price line ("$40 a month"), else one inside a sentence that
    isn't a financing offer ("For $175 a year, ..."). "" if none."""
    line = next((line for line in lines if len(line) < 40 and RECURRING_PRICE.search(line)), "")
    if line:
        return line.strip()
    for line in lines:
        found = RECURRING_PRICE_IN_WORDS.search(line) if len(line) < SENTENCE_LINE else None
        if found and not FINANCING_WORDS.search(line):
            return found[0]
    return ""


def _item_mark(page: Page) -> str | None:
    """The reason the platform's own mark on the item gives, or None."""
    for frame in page.frames:
        if on_the_stores_site(frame) and _frame_shows(frame):
            with contextlib.suppress(Exception):
                mark = frame.evaluate(ITEM_MARK_JS)
                if mark and mark["why"] == "elsewhere":
                    return AFFILIATE_LISTING
                if mark:
                    template = OPTION_SOLD_OUT if mark["why"] == "option_sold_out" else SOLD_OUT_PAGE
                    return template.format(words=mark["words"] or "Sold out")
    return None


def _what_the_page_lacks(page: Page, lines: list[str], url: str) -> str | None:
    """A page priced only in another currency (whatever its buttons do), the item's own add button turned off,
    or a page with no price at all."""
    if _prices_not_in_usd(page):
        return PRICES_NOT_USD
    if _add_turned_off(page):
        said = next((line for line in lines if SOLD_OUT_LINE.search(line)), "")
        return SOLD_OUT_PAGE.format(words=said.strip()) if said else ADD_TURNED_OFF
    if not lines or any(_a_price(line) for line in lines):
        return None
    where = _unpriced_redirect(page, url) if url else ""
    return LINK_LEADS_ELSEWHERE.format(where=where) if where else NO_PRICE_PAGE


def _unpriced_redirect(page: Page, url: str) -> str:
    """Host and path of the page the link redirected to, if that page is another one and shows no price at
    all; "" otherwise. gstarcad.shop's item link leads to www.gstarcad.uk/cadprofi/, a page with no price
    whose "Buy now" only scrolls it (VPS run 2026-12-01): read only once the walk is lost."""
    landed, asked = urlsplit(page.url), urlsplit(url)
    # drbikes.co.uk to www.drbikes.co.uk, same path, is the link's own page.
    if (_bare_host(landed), landed.path.rstrip("/")) == (_bare_host(asked), asked.path.rstrip("/")):
        return ""
    with contextlib.suppress(Exception):
        priced = any(_a_price(line) for line in _page_lines(page.frames))
        return "" if priced else f"{landed.hostname}{landed.path}"
    return ""


def _site_down(page: Page, status: int | None) -> bool:
    """A server error with no price on the page. A store whose page answers 500 but still shows the item is
    walked as usual."""
    if status not in SERVER_ERROR_STATUSES:
        return False
    with contextlib.suppress(Exception):
        return not any(_a_price(line) for line in _page_lines(page.frames))
    return True


def _bare_host(parts) -> str:
    return (parts.hostname or "").removeprefix("www.")


def _a_price(line: str) -> bool:
    return bool(OTHER_CURRENCY.search(line) or CURRENCY_WORDS.search(line) or usd_amounts(line))


def _prices_not_in_usd(page: Page) -> bool:
    """Prices in another currency (€, ₹, "29,00 EUR") and none in US dollars: a product page has no total."""
    with contextlib.suppress(Exception):
        lines = _page_lines(page.frames)
        other = any(OTHER_CURRENCY.search(line) or CURRENCY_WORDS.search(line) for line in lines)
        return (other or _split_prices_in_words(lines)) and not any(map(usd_amounts, lines))
    return False


SPLIT_PRICE_LINE = 40


def _split_prices_in_words(lines: list[str]) -> bool:
    """An amount and its currency word drawn as two lines: nunuza.shop's "1,240" then "KSh" (two spans the
    browser lays out apart, VPS batch 5, 2026-12-02)."""
    pairs = zip(lines, lines[1:], strict=False)
    return any(
        max(len(amount), len(word)) < SPLIT_PRICE_LINE and CURRENCY_WORDS.search(f"{amount} {word}")
        for amount, word in pairs
    )


# Flower and gift stores ask where and when before the item can be added: 1800flowers.com's "Pick A Delivery
# Date", ftd.com's and proflowers.com's "CHOOSE A DELIVERY DATE", bloomsybox.com's "Select delivery date" over
# its "ADD TO CART", teleflora.com's and bloomnation.com's ZIP box (customer sample, 2026-12-08). The ZIP is
# the buyer's own shipping ZIP; the date is the job's requested one, else the first day the store offers.
DELIVERY_DATE_FIRST = re.compile(
    r"^\W*(?:pick|choose|select|set|check) (?:an? |the |your )?(?:delivery|arrival|ship(?:ping)?) date\b",
    re.IGNORECASE,
)
DELIVERY_BUDGET_S = 15.0
# The product page's own ZIP box: shown, empty, named for a ZIP or postal code, not a checkout's address form
# (there is none on a product page) and never a search box.
DELIVERY_ZIP_JS = r"""() => {
  const shown = el => { const b = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return b.width > 2 && b.height > 2 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const words = el => [el.name, el.id, el.placeholder, el.getAttribute('aria-label'), el.autocomplete,
    ...[...(el.labels || [])].map(l => l.innerText)].join(' ');
  // Or a class that says delivery ZIP: milkbarstore.com's cart names its box only by class
  // ("cart-delivery__zip", 2026-12-09). Not a bare "zip" class (Zip is also a pay-later brand).
  const zipClass = el => /zip[-_]?code|deliver\w*[-_]+zip|postal/i.test(String(el.className || ''));
  const kinds = 'input:not([type]), input[type=text], input[type=tel], input[type=number]';
  // Not the site's own ZIP finder: rugdoctor.com's header "Find a Rental Location" box (a GET form to
  // /rent-location/) took the ZIP, and its Enter left the item for the locator page (local look, 2026-12-09).
  const elsewhere = el => !!el.closest('header, nav, footer, [role=banner], [role=navigation], [role=search], '
    + '[role=contentinfo]') || (() => { const form = el.form; const action = form && form.getAttribute('action');
      if (!action || (form.method || 'get').toLowerCase() !== 'get') return false;
      return new URL(action, location.href).pathname !== location.pathname; })();
  return [...document.querySelectorAll(kinds)]
    .findIndex(el => shown(el) && !el.disabled && !el.readOnly && !String(el.value || '').trim()
      && (/zip|postal/i.test(words(el)) || zipClass(el)) && !/search|email|card|coupon/i.test(words(el))
      && !elsewhere(el));
}"""
DELIVERY_ZIP_BOXES = "input:not([type]), input[type=text], input[type=tel], input[type=number]"
# A calendar's day to pick: the asked ISO date when a day names it (data-date, aria-label, datetime), else the
# first shown, enabled day cell. Marked for the click; returns what was marked or "".
DELIVERY_DAY_JS = r"""([mark, iso, label, short]) => {
  const shown = el => { const b = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return b.width > 2 && b.height > 2 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const OFF = /disabled|unavailable|blocked|past|sold-?out|inactive|outside/i;
  const classes = el => `${el.className} ${el.parentElement ? el.parentElement.className : ''}`;
  const off = el => el.disabled || el.getAttribute('aria-disabled') === 'true' || OFF.test(classes(el));
  document.querySelectorAll(`[${mark}]`).forEach(el => el.removeAttribute(mark));
  const cells = '[role=gridcell] button, [role=gridcell], td button, td a, td[data-date], button[data-date], '
    + '[data-day], .day, button[aria-label], [role=dialog] button, [aria-modal=true] button';
  // "9", or a day named in full as ftd.com's are: "Wed Dec 9" over "+ $1.99" (customer sample, 2026-12-08).
  const WEEKDAY = '(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\\.?,?\\s+)?';
  const MONTH = '(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\\.?\\s+)?';
  const DAY = new RegExp(`^\\s*${WEEKDAY}${MONTH}\\d{1,2}\\s*(?:$|\\n)`, 'i');
  const text = el => (el.innerText || '').trim();
  const attr = (el, name) => el.getAttribute(name) || '';
  // Never the header's cart or account badge: bloomsybox.com's "Open cart with 0 items" button shows "0" and
  // was picked as the day, so its cart drawer opened over the add (customer sample, 2026-12-08).
  // A day is 1-31.
  const NOT_A_DAY = /cart|bag|basket|item|wish|account|menu|search|notification/i;
  const badge = el => !!el.closest('header, nav, [role=banner], [role=navigation]')
    || NOT_A_DAY.test(attr(el, 'aria-label')) || /^\s*0+\s*$/.test(text(el));
  const days = [...new Set(document.querySelectorAll(cells))]
    .filter(el => shown(el) && !off(el) && text(el).length < 40 && DAY.test(text(el)) && !badge(el));
  const named = el => ['data-date', 'aria-label', 'datetime'].map(name => attr(el, name)).join(' ')
    + ` ${text(el)}`;
  const quote = words => words.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const says = (el, words) => !!words && new RegExp(`(?:^|\\b)${quote(words)}(?!\\d)`, 'i')
    .test(named(el).replace(/\s+/g, ' '));
  const asked = iso ? days.find(el => says(el, iso) || says(el, label) || says(el, short)) : null;
  // The first day with no surcharge of its own ("+ $4.99" for today), else the first day.
  const day = asked || (iso ? null : days.find(el => !/\$/.test(text(el))) || days[0]);
  if (!day) return '';
  day.setAttribute(mark, '1');
  return named(day).trim() || day.innerText.trim();
}"""
DELIVERY_DAY = "data-agent-pay-delivery-day"
DAY_CONFIRM = re.compile(r"^\W*(?:confirm|done|apply|continue|select(?: (?:this )?date)?|save|ok)\W*$", re.I)


def _delivery_first(page: Page, job: Job) -> bool:
    """The buyer's ZIP and a delivery date, where the product page asks for them before its add button.
    True if anything was set. Time-boxed to DELIVERY_BUDGET_S; anything it can't do is left for the add."""
    deadline = time.monotonic() + DELIVERY_BUDGET_S
    done = False
    if job.buyer.zip:
        for frame in page.frames:
            if not on_the_stores_site(frame):
                continue
            with contextlib.suppress(Exception):
                index = frame.evaluate(DELIVERY_ZIP_JS)
                if index is not None and index >= 0:
                    box = frame.locator(DELIVERY_ZIP_BOXES).nth(index)
                    box.fill(job.buyer.zip[:5], timeout=POPUP_WAIT_MS)
                    box.press("Enter", timeout=POPUP_WAIT_MS)
                    page.wait_for_timeout(POPUP_FADE_MS)
                    log.info("typed the shipping ZIP into the product page's delivery box")
                    done = True
                    break
    opener = find_control(page, DELIVERY_DATE_FIRST, ("button", "link", "combobox", "textbox"))
    if opener is None or time.monotonic() > deadline:
        return done
    with contextlib.suppress(Exception):
        opener.click(timeout=CLICK_MS)
        page.wait_for_timeout(POPUP_FADE_MS * 2)
    iso = job.delivery_date
    label = short = ""
    if iso:
        with contextlib.suppress(ValueError):
            asked = date.fromisoformat(iso)
            label, short = f"{asked.strftime('%B')} {asked.day}", f"{asked.strftime('%b')} {asked.day}"
    for frame in page.frames:
        if time.monotonic() > deadline or not on_the_stores_site(frame):
            continue
        picked = ""
        with contextlib.suppress(Exception):
            picked = frame.evaluate(DELIVERY_DAY_JS, [DELIVERY_DAY, iso, label, short])
        if not picked:
            continue
        with contextlib.suppress(Exception):
            frame.locator(f"[{DELIVERY_DAY}]").first.click(timeout=CLICK_MS)
            page.wait_for_timeout(POPUP_FADE_MS)
            log.info("picked the delivery day %s", picked[:40])
            done = True
            confirm = find_control(page, DAY_CONFIRM, ("button",))
            if confirm is not None and time.monotonic() < deadline:
                with contextlib.suppress(Exception):
                    if confirm.evaluate(IN_A_POPUP_JS):
                        confirm.click(timeout=POPUP_WAIT_MS)
                        page.wait_for_timeout(POPUP_FADE_MS)
        break
    return done


def _add_to_cart(
    page: Page, job: Job, learner: "Learner | None" = None, walls: Callable[[], None] | None = None
) -> bool:
    """`walls` reads the store's walls, only while the page is on the store (a press can lead away). Returns
    whether the pressed button called the item a pre-order."""
    # Checked before any press here, a learned rule's or a helper's too: "Order now" or "Buy now" on such a
    # page may be the order itself.
    if _inline_order_form(page):
        raise NavigationError(INLINE_ORDER)
    _choose_woo_options(page, job.url)
    _set_quantity(page, job.quantity)
    _mark_other_items(page)
    if _delivery_first(page, job):
        settle(page)
        _mark_other_items(page)
    # A sign-up pop-up that opened after the landing's look covers the item's own button, and a covered
    # button isn't offered (rugdoctor.com's Klaviyo form over "Add to Cart", 2026-12-09).
    _popups_if_any(page)
    button = _add_button(page)
    if not button:
        # A store widget can draw the item late (Ecwid's "the requested product is not available" came after
        # settle() on one of two reads of neighborsmercantile.com, 2026-12-02): one more look, then give up.
        page.wait_for_timeout(LATE_DRAW_MS)
        _mark_other_items(page)
        button = _add_button(page)
    shown_before: list[str] = []
    preorder = False
    if button:
        preorder = says_preorder(_names(button))
        made = next((name for name in _names(button) if BUYER_MADE.search(name)), "")
        if made:
            raise NavigationError(BUYER_MUST_PERSONALIZE.format(words=made.strip()[:60]))
        _refuse_a_blocked_add(button)
        _refuse_choose_first(button)
        _refuse_another_sites_add(page, button)
        shown_before = _option_messages(page)
        before, href = page.url, button.get_attribute("href")
        # Woo's "Add to cart" is a link to ?add-to-cart=ID that its script answers with an ajax add and no
        # page change. Opening the link as well added the item a second time (mrsrichardsonsclass.com,
        # 2026-11-10: 2 x $1.25), so a press that already reached the cart is never followed.
        stage_clock.enter("add_to_cart")
        try:
            added = _press_add(page, button, learner)
        except OutOfReach:
            (walls or (lambda: stop_at_walls(page)))()
            raise
        if not added and not href and _pressed_too_early(page, button, before):
            log.info("the add press sent nothing and the item's page was still loading; pressing once more")
            added = _press_add(page, button, learner)
        if not added:
            _follow_link(page, href, before)
    elif learner and _unstick(learner, page, before_cart=True, tried=["add to cart", "buy now"]):
        settle(page)
    else:
        # A block page drawn after landing (a "No VPNs Allowed" redirect) is the reason, then what the
        # page itself says: sold out, not sold online, a list of items, another currency.
        (walls or (lambda: stop_at_walls(page)))()
        if page.url == "about:blank":
            raise Wall(PAGE_BLANKED)
        raise NavigationError(why_nothing_to_add(page, job.url) or NO_ADD_BUTTON)
    # The store check first: an add press that left the store is taken back (or stops the job) before
    # anything on the other site is read, its notices included.
    (walls or (lambda: stop_at_walls(page)))()
    _refused_add(page, shown_before)
    return preorder


# A press before the page's own script was ready: Wix draws "Add to Cart" from its server render and wires it
# up only once its scripts have loaded, so a press before then does nothing at all (no cart request, nothing
# drawn, the cart page "Cart is empty"). The walk then guessed Wix's bare /checkout, which always says "We
# couldn't load the checkout", and the run was filed as the store's own error (communitygarden.org,
# evolvelab.io, fieldstoneoutdoors.com, VPS dry-run runner and a local look, 2026-12-09). One more press, once
# the page has loaded, only when the first sent no cart request, the page stayed put, the button is still there
# and the cart shows nothing: it can't add the item twice.
# Wix only: elsewhere a press that sent nothing has its own handling (a link followed, an option asked for).
EARLY_PRESS_WAIT_MS = 8000
WIX_PAGE_JS = """() => !!document.querySelector('meta[name="generator"][content^="Wix" i]')
  || [...document.scripts].some(s => /static\\.parastorage\\.com/.test(s.src || ''))"""


def _wix_page(page: Page) -> bool:
    with contextlib.suppress(Exception):
        return bool(page.evaluate(WIX_PAGE_JS))
    return False


def _pressed_too_early(page: Page, button: Locator, before: str) -> bool:
    if page.url != before or not _wix_page(page) or not _still_shown(button) or _cart_holds_items(page):
        return False
    with contextlib.suppress(Exception):
        page.wait_for_load_state("networkidle", timeout=EARLY_PRESS_WAIT_MS)
    return page.url == before and _still_shown(button) and not _cart_holds_items(page)


def _preorder_button(page: Page, url: str) -> bool:
    """The item's own button on the page as it landed. Only where the page shows the asked variant: a Shopify
    cart link can add another one than the page's."""
    asked = asked_variant(url)
    if asked and asked_variant(page.url) != asked:
        return False
    _mark_other_items(page)
    return find_control(page, PREORDER_BUTTON, ("button",), NOT_THE_ITEM) is not None


def _add_button(page: Page) -> Locator | None:
    return find_control(page, ADD_TO_CART, ("button", "link"), NOT_THE_ITEM) or _cart_form_button(page)


def _mark_other_items(page: Page) -> None:
    for frame in page.frames:
        if on_the_stores_site(frame):
            with contextlib.suppress(Exception):
                frame.evaluate(OTHER_ITEMS_JS, OTHER_ITEM)


def _other_site(url: str, store_url: str, processors: bool = True) -> str:
    """The host of an http(s) address on neither the store's site nor a known checkout host, nor (with
    `processors`) a payment processor's."""
    parts = urlsplit(url)
    host, store = (parts.hostname or "").lower(), (urlsplit(store_url).hostname or "").lower()
    # Square's payment links (square.link/u/...) redirect to its checkout on square.site.
    allowed = (*CHECKOUT_HOSTS, *HOSTED_CHECKOUT_HOSTS, "square.link")
    allowed += tuple(PROCESSOR_DOMAINS) if processors else ()
    if parts.scheme not in ("http", "https") or not host or site_of(host) == site_of(store):
        return ""
    return "" if any(host == name or host.endswith(f".{name}") for name in allowed) else host


def _refuse_another_sites_add(page: Page, button: Locator) -> None:
    """An add link to another site: austinpetsalive.org's "Purchase Now" opens a Square gift card order on
    squareup.com in a new tab, beautyheaven.com.au's "Buy Now" the brand's own shop, www.esmi.com.au (VPS runs
    2026-12-01; the latter then spent the job's 3 minutes). The store doesn't sell the item on its own site. A
    press of a button that leaves once is still taken back, as before (_stay_on_the_store). A
    processor's own page counts too (squareup.com, paypal.com): only a known hosted checkout is the item's
    checkout."""
    href = ""
    with contextlib.suppress(Exception):
        href = button.evaluate("el => { const a = el.closest('a[href]'); return a ? a.href : ''; }")
    host = _other_site(href, page.url, processors=False) if href else ""
    if host:
        raise NavigationError(SOLD_ELSEWHERE.format(words=_words(button)[:60] or "Buy", host=host))


def _names(control: Locator) -> list[str]:
    """Each name a control shows: its text, a submit input's value, its aria-label."""
    reads = (
        lambda: control.inner_text(timeout=2000),
        lambda: control.get_attribute("value", timeout=2000),
        lambda: control.get_attribute("aria-label", timeout=2000),
    )
    found = []
    for read in reads:
        with contextlib.suppress(Exception):
            words = " ".join((read() or "").split())
            if words:
                found.append(words)
    return found


def _words(control: Locator) -> str:
    names = _names(control)
    return names[0] if names else ""


def not_a_step(control: Locator) -> bool:
    """A wallet, financing or express control by any of its names: Amazon Pay's text can say "Pay now" while
    its aria-label says "Pay with Amazon"."""
    return any(NOT_A_STEP.search(name) for name in _names(control))


def _order_button(page: Page) -> str | None:
    """The words of a visible order button, on any frame: some sit in a processor's frame. A wallet,
    financing or express button (NOT_A_STEP) or one without words never is one. Of the rest, the first really
    on top at its centre wins; if something covers them all, the first, for the pay step to report."""
    return _first_order_button(page, _order_buttons(page, ORDER) or _script_order_links(page))


def _order_buttons(page: Page, name: re.Pattern) -> list[Locator]:
    eligible = []
    for frame in page.frames:
        if not _frame_shows(frame):
            continue
        with contextlib.suppress(Exception):
            match = frame.get_by_role("button", name=name)
            for index in range(min(match.count(), MAX_CANDIDATES)):
                button = match.nth(index)
                if _live_once_in_view(button) and _words(button) and not not_a_step(button):
                    eligible.append(button)
    return eligible


# A link worked by script that is the order button: Webflow's <a href="#" class="w-commerce-commercecheckout
# placeorderbutton">Place order</a> (shop.webflow.com, VPS runs 2026-12-01: card boxes showing, no button
# named so, a lost way). Only an address that goes nowhere counts, never a link to another page ("Purchase
# history"). pay() finds links by the same words (agent_pay's _pay_button).
SCRIPT_LINK_JS = """el => { const href = (el.getAttribute('href') || '').trim();
  return !href || href === '#' || /^javascript:/i.test(href); }"""


def _script_order_links(page: Page) -> list[Locator]:
    found = []
    for frame in page.frames:
        if not (on_the_stores_site(frame) and _frame_shows(frame)):
            continue
        with contextlib.suppress(Exception):
            match = frame.get_by_role("link", name=ORDER)
            for index in range(min(match.count(), MAX_CANDIDATES)):
                link = match.nth(index)
                if link.evaluate(SCRIPT_LINK_JS) and _live_once_in_view(link) and not not_a_step(link):
                    found.append(link)
    return found


def _first_order_button(page: Page, eligible: list[Locator]) -> str | None:
    for button in eligible:
        with contextlib.suppress(Exception):
            if not button_is_covered(button):
                return _order_words(page, button)
    return _order_words(page, eligible[0]) if eligible else None


def _order_words(page: Page, button: Locator) -> str:
    """The words agent_pay finds this button by (_pay_button), which are its accessible name, not always its
    text. Stripe's Payment Link submit reads "Pay\\nProcessing", its spinner's label in the text but hidden
    from the name, so the phone check found "no button named 'Pay Processing'" on every buy.stripe.com link
    that reached it (2026-11-10 to 11-30). Its accessible name first: what stays the same while the button
    changes its text (a spinner's label coming and going), and what pay() matches first. Then the first of
    its other names, then of its text's lines, that finds this very button; its plain words if none does."""
    lines: list[str] = []
    with contextlib.suppress(Exception):
        lines = [line.strip() for line in button.inner_text(timeout=2000).splitlines() if line.strip()]
    for words in dict.fromkeys([*_accessible_name(button), *_names(button), *lines]):
        found = _pay_button(page.frames, words) if ORDER.search(words) else None
        if found is not None and _same_control(found, button):
            return words
    return _words(button)


# Playwright's own reading of a control's role and accessible name: `- button "Pay"`.
ARIA_NAME = re.compile(r'^- \w+ "((?:[^"\\]|\\.)+)"')


def _accessible_name(control: Locator) -> list[str]:
    """The control's accessible name, the one get_by_role matches, as a list of one (none if unread)."""
    with contextlib.suppress(Exception):
        found = ARIA_NAME.match(control.aria_snapshot(timeout=2000))
        if found:
            return [" ".join(found.group(1).replace('\\"', '"').split())]
    return []


def _same_control(one: Locator, other: Locator) -> bool:
    with contextlib.suppress(Exception):
        return bool(one.evaluate("(el, other) => el === other", other.element_handle(timeout=2000)))
    return False


def _live_once_in_view(button: Locator) -> bool:
    """Live where it is, or once scrolled to as a person would. Wix's checkout scrolls inside a box the
    height of the window that clips what's below it, so "Place Order & Pay" under the card form read as
    out of reach and the walk ended as a lost way with card boxes showing (jennxbbq.com, bellaandbloom.com,
    VPS walk 2026-11-30: scrolled to, the phone was asked). Scrolling presses nothing."""
    if _is_live(button):
        return True
    with contextlib.suppress(Exception):
        if button.is_visible():
            button.scroll_into_view_if_needed(timeout=3000)
            return _is_live(button)
    return False


# Stripe's one-line card field fades its number box in: Sellfy's payment step (restart-round.sellfy.store,
# 2026-12-01) drew it at opacity 0 for a moment after the page settled, so the walk read no card boxes, found
# no way on and ended as a lost way, while the phone check would have found them (its frame can also still be
# loading). A checkout, or a page with a processor's frame, that would end the walk gets a few seconds for its
# card boxes first, once per address.
CARD_FADE_WAIT_S = 5.0


def _busy(page: Page) -> bool:
    with contextlib.suppress(Exception):
        return bool(page.main_frame.evaluate(BUSY_JS))
    return False


def _card_box_soon(page: Page, walk: "_Walk") -> bool:
    if page.url in walk.faded:
        return False
    walk.faded.add(page.url)
    checkout = ON_A_CHECKOUT.search(urlsplit(page.url).path)
    if not (checkout or any(on_a_processor(frame.url) for frame in page.frames)):
        return False
    deadline = time.monotonic() + CARD_FADE_WAIT_S
    while time.monotonic() < deadline:
        _card_number_to_the_middle(page)
        page.wait_for_timeout(BLOCKED_POLL_MS * 2)
        if find_card_box(page.frames, "number"):
            return True
    return False


CARD_NUMBER_INPUT = 'input[autocomplete="cc-number"], input[name="cardnumber"]'


CENTRE_JS = "el => el.scrollIntoView({block: 'center', inline: 'nearest'})"


def _card_number_to_the_middle(page: Page) -> None:
    """Stripe keeps the one-line field's number box at opacity 0 until the field is well in view: Sellfy's
    sat just below the fold, and only scrolling its frame to the middle of the window showed it (read-only
    look, 2026-12-01). The frame that holds the box is scrolled, in the page around it; nothing is pressed."""
    for frame in page.frames:
        with contextlib.suppress(Exception):
            box = frame.locator(CARD_NUMBER_INPUT).first
            if not box.count():
                continue
            holder = frame.frame_element() if frame.parent_frame else box
            holder.evaluate(CENTRE_JS)
            return


# "Buy now" sends the order only where the card boxes show: Sellfy's payment step names its order button so
# (restart-round.sellfy.store, 2026-12-01). Elsewhere it is a product page's add button (ADD_TO_CART), so it
# is read as the order button only beside card boxes.
BUY_NOW = re.compile(rf"^{ICONS}buy(?: it)? now\b", re.IGNORECASE)


def _buy_now_button(page: Page) -> str | None:
    return _first_order_button(page, _order_buttons(page, BUY_NOW))


def _show_card_boxes(page: Page) -> bool:
    """The store's card method chosen over a default PayPal, then Stripe's folded Card option opened. True if
    either changed the page."""
    changed = choose_card_method(page)
    if changed:
        settle(page)
        page.wait_for_timeout(CARD_METHOD_WAIT_MS)  # Woo redraws the payment section and loads Stripe
    if open_stripe_card_row(page):
        settle(page)
        changed = True
    return changed


# A link to the page the worker is on (the header's "CHECKOUT" on /checkout/): pressing it only reloads,
# and a reload empties what Woo doesn't keep (the email and the name).
# A link with a fragment ("#", "/checkout#", Ecwid's "#!/~/") never reloads: a script acts on it instead.
SAME_PAGE_JS = """el => { const link = el.closest('a[href]'); if (!link) return false;
  if ((link.getAttribute('href') || '').includes('#')) return false;
  const target = new URL(link.href, location.href);
  return target.origin === location.origin && target.pathname.replace(/\\/$/, '') ===
    location.pathname.replace(/\\/$/, '') && target.search === location.search; }"""
MAX_CANDIDATES = 8


def _reloads_the_page(control: Locator) -> bool:
    with contextlib.suppress(Exception):
        return bool(control.evaluate(SAME_PAGE_JS))
    return False


def _candidates(page: Page, name: re.Pattern) -> Iterator[Locator]:
    """Each control a person could see and press with these words, on the store's own frames, in order."""
    for frame in page.frames:
        if not (on_the_stores_site(frame) and _frame_shows(frame)):
            continue
        for role in ("button", "link"):
            with contextlib.suppress(Exception):
                match = frame.get_by_role(role, name=name)
                for index in range(min(match.count(), MAX_CANDIDATES)):
                    one = match.nth(index)
                    found = _first_on_top(one) or _scrolled_into_view(one)
                    if found and not not_a_step(found) and not _is_stuck(found) and _enabled(found):
                        yield found


def _enabled(control: Locator) -> bool:
    """A turned-off step button isn't the way on yet. BigCommerce keeps its shipping "Continue" disabled while
    its rates load: pressed then, the click waited 20 s, the button was set aside as out of reach, and once a
    rate was chosen and it was on again the walk passed it by and ended as a lost way
    (starwest-botanicals.com, VPS batch 5 and a read-only look, 2026-12-02). Read again later instead
    (_waited_for_a_turned_off_step, then step choices)."""
    with contextlib.suppress(Exception):
        return control.is_enabled(timeout=1000)
    return True


TURNED_OFF_WAIT_S = 10.0


def _waited_for_a_turned_off_step(page: Page, walk: "_Walk") -> bool:
    """A step button that is there but turned off (_enabled), once per address: up to TURNED_OFF_WAIT_S for it
    to come on, then the step is read again (its choices made). True if it waited."""
    if page.url in walk.turned_off_waited:
        return False
    control = find_control(page, CONTINUE, ("button",))
    if not control or _enabled(control):
        return False
    walk.turned_off_waited.add(page.url)
    deadline = time.monotonic() + TURNED_OFF_WAIT_S
    while time.monotonic() < deadline and not _enabled(control):
        page.wait_for_timeout(BLOCKED_POLL_MS)
    return True


def _next_control(page: Page) -> tuple[Locator, str] | None:
    # On a checkout, the header's cart link only goes back: catclaws.com (PrestaShop, /order, 2026-11-13)
    # went between its cart and its checkout until the steps ran out, never pressing the form's Continue.
    on_a_checkout = bool(ON_A_CHECKOUT.search(urlsplit(page.url).path))
    for pattern, step in (
        (ADDRESS_AS_TYPED, "continue"),
        (GUEST, "checkout"),
        (CHECKOUT, "checkout"),
        (VIEW_CART, "checkout"),
        (CONTINUE, "continue"),
    ):
        if pattern is VIEW_CART and on_a_checkout:
            continue
        for control in _candidates(page, pattern):
            if _reloads_the_page(control) or (step == "continue" and _leaves_the_item(control)):
                continue
            if pattern is GUEST and _pressed_in_place(control):
                continue
            return control, step
    return None


# A "Guest" press that left the page where it was, with the same control still there, is a toggle, not the
# way on: analuisa.com's cart drawer has a "Member | Guest" price switch beside its "Secure Checkout", and
# the walk pressed "Guest" every step until the steps ran out (customer sample, 2026-12-08). Pressed once (a
# checkout's own "Guest" tab opens its guest form that way); after that the next way on is taken.
PRESSED_IN_PLACE = "data-agent-pay-pressed-in-place"


def _mark_if_pressed_in_place(page: Page, control: Locator, before: str) -> None:
    if page.url != before or not _still_shown(control):
        return
    with contextlib.suppress(Exception):
        control.evaluate(f"el => el.setAttribute('{PRESSED_IN_PLACE}', '1')")


def _pressed_in_place(control: Locator) -> bool:
    with contextlib.suppress(Exception):
        return control.get_attribute(PRESSED_IN_PLACE, timeout=1000) is not None
    return False


# A "Next" that pages a product gallery, carousel or slider, or a link to another product or listing: it never
# moves a checkout on (Big Cartel: 7 gallery "Next" presses ended on another product, 2026-11-10).
LEAVES_THE_ITEM_JS = r"""el => {
  const gallery = el.closest('[class*="carousel" i], [class*="slider" i], [class*="gallery" i], ' +
    '[class*="swiper" i], [class*="slick" i], [class*="flickity" i], [class*="splide" i], ' +
    '[class*="pagination" i], [aria-roledescription="carousel"], [aria-roledescription="slide"]');
  // Not the page itself: Avada sites carry "avada-has-rev-slider-styles" on <body>, which made every
  // control a gallery's (kyletack.com's checkout "Continue", 2026-11-13).
  if (gallery && gallery !== document.body && gallery !== document.documentElement) return true;
  // A pager's own link: jewelrysupply.com's <a title="Next" href="#" rel="next"> (Shift4Shop, 2026-12-01) was
  // pressed as the way on after the add, twice, until the page counted as out of reach.
  if (el.closest('a[rel~="next" i], a[rel~="prev" i]')) return true;
  const link = el.closest('a[href]');
  if (!link) return false;
  const target = new URL(link.href, location.href);
  return target.pathname !== location.pathname && /\/(?:products?|shop|collections?|category|catalog)\b/i
    .test(target.pathname) && !/cart|checkout|basket|bag/i.test(target.pathname);
}"""


def _leaves_the_item(control: Locator) -> bool:
    with contextlib.suppress(Exception):
        return bool(control.evaluate(LEAVES_THE_ITEM_JS))
    return False


# Chrome's own failure for an error status with no page at all: nunuza.shop answers /cart with an empty 404,
# and the guess raised Playwright's Error, ending the job "partway" (VPS batch 5, 2026-12-02).
EMPTY_ERROR_PAGE = "net::ERR_HTTP_RESPONSE_CODE_FAILURE"
INTERRUPTED = "is interrupted by another navigation"
OPEN_ATTEMPTS = 3


def _go_to_cart(page: Page, tried: set[str], walls: Callable[[], None] | None = None) -> bool:
    """When "Add to cart" left no way on, the usual addresses, each tried once. Never on a seller's
    subdomain of a platform whose checkout is elsewhere, and never from a checkout, which is past the cart
    (cotopaxi.com's Shopify checkout, 2026-11-13, was left for its cart). If every guess is a 404, the page
    the walk was on is opened again. Not by going back: a page Chrome restores from its back-forward cache
    fires no "load" event, and go_back's wait for one ran out at 30 s on every Square Online and Wix store
    whose /cart is a 404 (1730soap.square.site, knork.net), so the job ended "took too long"."""
    parts = urlsplit(page.url)
    host = parts.hostname or ""
    # Not from the browser's own error page (chrome-error://chromewebdata/): itpi.3dcartstores.com's walk
    # guessed chrome-error://chromewebdata/cart there and ended with Playwright's Error (VPS run 2026-12-01).
    if parts.scheme not in ("http", "https"):
        return False
    if any(host.endswith(f".{parent}") for parent in PARENT_CHECKOUT) or ON_A_CHECKOUT.search(parts.path):
        return False
    start, guessed = page.url, False
    # The store's own cart link first, then the usual addresses. Square Online's cart is /s/cart; its /cart
    # and /checkout are 404 (redlands-soap-co.square.site). Wix's cart is /cart-page, and its bare /checkout
    # (no checkout id) always shows "We couldn't load the checkout": a Wix store whose add opened no side
    # cart was walked there and ended as the store's own error (communitygarden.org, evolvelab.io, VPS
    # dry-run runner, 2026-12-09), so on a Wix page /cart-page is tried before /checkout.
    wix_cart = "/cart-page" if _wix_page(page) else ""
    for path in (_cart_link(page), "/cart", wix_cart, "/checkout", "/s/cart"):
        if not path or path in tried:
            continue
        tried.add(path)
        guessed = True
        try:
            response = _open_past_an_error_page(page, f"{parts.scheme}://{parts.netloc}{path}")
        except PlaywrightError as error:
            if EMPTY_ERROR_PAGE not in str(error):
                raise
            continue  # not its cart
        settle(page)
        if _is_not_found(page, response.status if response else None):
            continue
        (walls or (lambda: stop_at_walls(page)))()
        return True
    # Never back to an address that adds to the cart (Woo's ?add-to-cart=ID): it would add again, as
    # _stay_on_the_store refuses too.
    if guessed and not CART_ADD.search(start):
        _open_past_an_error_page(page, start)
        settle(page)
    return False


def _open_past_an_error_page(page: Page, url: str):
    """_open, again if Chrome's own error page for the guess before cut it off: it loads after the failed
    goto has already returned (nunuza.shop's way back to the item, 2026-12-02)."""
    for attempt in range(OPEN_ATTEMPTS):
        try:
            return _open(page, url)
        except PlaywrightError as error:
            # Cut off by a navigation to this same address: it is on its way there.
            arriving = f'{INTERRUPTED} to "{url}"' in str(error)
            if INTERRUPTED not in str(error) or (attempt == OPEN_ATTEMPTS - 1 and not arriving):
                raise
        with contextlib.suppress(Exception):
            page.wait_for_load_state("load", timeout=5000)
        if arriving:
            return None
    return None


# The store's own link to its cart page, by its address: Shift4Shop's header "Shopping Bag1" goes to
# /view_cart.asp, which no word pattern and no guessed address reached (jewelrysupply.com, 2026-12-01).
CART_PAGE = re.compile(
    r"^/(?:view_?cart(?:\.aspx?|\.php)?|(?:shopping[-_]?)?(?:cart|basket|bag)(?:\.php|\.aspx?)?|checkout/cart"
    r"|cart-page)/?$",
    re.IGNORECASE,
)
CART_LINKS_JS = """() => [...document.querySelectorAll('a[href]')].filter(a => {
  const b = a.getBoundingClientRect(); return b.width > 0 && b.height > 0; }).map(a => a.href)"""


def _cart_link(page: Page) -> str:
    """The path of a visible link to the store's cart page on this site, or ""."""
    with contextlib.suppress(Exception):
        here = urlsplit(page.url)
        for href in page.main_frame.evaluate(CART_LINKS_JS):
            parts = urlsplit(href)
            if parts.netloc == here.netloc and CART_PAGE.search(parts.path):
                return parts.path
    return ""


# A checkout's own address: Shopify's /checkouts/cn/<token>, /checkout, Woo's /checkout/, BigCommerce's
# /checkout, Big Cartel's /checkout/<token>, PrestaShop's /order.
ON_A_CHECKOUT = re.compile(r"/(?:checkouts?|order)(?:/|$)", re.IGNORECASE)


def _free_order(page: Page) -> bool:
    """A $0 checkout whose button is "Get", or an order button with no card boxes (the caller's check):
    nothing to pay, and pressing it would place the order. diannesews.com's free pattern reached Woo's "Place
    order" with "Total $0.00" and no payment section, and the phone check then found no card boxes (VPS run
    2026-12-01)."""
    if not (find_control(page, FREE_GET, ("button",)) or _order_button(page)):
        return False
    with contextlib.suppress(Exception):
        return bool(ZERO_TOTAL.search(" ".join(page.inner_text("body").split())))
    return False


def cart_quantities(page: Page) -> list[int]:
    """The quantities the store's own order summary or mini-cart shows, on its own frames."""
    found: list[int] = []
    for frame in page.frames:
        if on_the_stores_site(frame):
            with contextlib.suppress(Exception):
                found += frame.evaluate(QUANTITIES_JS)
    return found


def not_in_usd(page: Page, words: str = "") -> str | None:
    """agent_pay's own "not US dollars" reason for this page's labelled total, read before the phone would
    be: a total in rupees, euros, pounds or "A$". Shopify stores in India and Egypt (ayurkart.com: "Pay now
    ₹195.00", a Razorpay checkout with no card boxes) ended as "the card fields were not found", and
    checkouts in Spanish or German as "couldn't find its way": neither could be paid in USD whatever the
    worker did. Only a currency the page writes counts here, never agent_pay's guess that a plain "$" is
    another dollar (on the VPS it called cakesafe.com's US prices AUD, 2026-11-13). None when the page says
    nothing against USD."""
    try:
        named_total(_page_lines(page.frames), words)
    except TotalUnknown as error:
        if "US dollars" in str(error):
            return str(error)
    except Exception:
        return None
    return None


def _refuse_other_currency(page: Page, words: str = "") -> None:
    reason = not_in_usd(page, words)
    if reason:
        raise NavigationError(reason)


def _read_pay_step(page: Page) -> dict | None:
    """SQUARESPACE_PAY_STEP_JS's reading of the page, or None if it couldn't be read (mid-navigation)."""
    try:
        return page.main_frame.evaluate(SQUARESPACE_PAY_STEP_JS)
    except Exception:
        return None


def _one_order_button(page: Page, words: str) -> bool:
    """Exactly one button in the main frame, hidden ones too, whose accessible name is the order button's
    words: what pay() later presses by (its exact name pattern), not only what textContent says."""
    try:
        named = page.main_frame.get_by_role("button", name=_name_patterns(words)[0], include_hidden=True)
        return named.count() == 1
    except Exception:
        return False


def _squarespace_buttons(page: Page, found: dict) -> tuple[str, str]:
    """(CONTINUE's words, the order button's words) on a Squarespace payment step. Any other shape stops
    the walk (R1): falling through would press CONTINUE beside the card boxes."""
    if not (found["go"] and found["order"] and _one_order_button(page, found["order"])):
        raise NavigationError(SQUARESPACE_UNCLEAR)
    return found["go"], found["order"]


def _continue_at_the_bottom(page: Page, words: str) -> None:
    """Scrolls CONTINUE to the bottom of Squarespace's checkout column, so the card frame above it stays in
    view too. The column scrolls inside boxes that clip, so the engine counts a box past its edge as unseen:
    on shopgocozy.com (read-only probe, 2026-11-11) the card frame sits 994 px above CONTINUE's bottom edge
    in an 871 px column, and centring CONTINUE once left the card boxes out of view."""
    exact = re.compile(rf"^\s*{re.escape(words)}\s*$", re.IGNORECASE)
    with contextlib.suppress(Exception):
        page.main_frame.get_by_role("button", name=exact).first.evaluate(
            "el => el.scrollIntoView({block: 'end', inline: 'nearest'})"
        )
        page.wait_for_timeout(SETTLE_MS)


def tick_same_as_shipping(page: Page) -> bool:
    """Ticks Squarespace's "Billing address same as shipping" when it shows unticked. False only if it shows
    and stayed unticked. A box styled over its own input is clicked by script, which fires the same events a
    person's click does."""
    boxes = page.main_frame.locator(SAME_AS_SHIPPING_BOX).or_(
        page.main_frame.get_by_role("checkbox", name=SAME_AS_SHIPPING)
    )
    try:
        box = boxes.first
        if not boxes.count() or box.is_checked() or not box.evaluate(SHOWN_OR_LABEL_JS):
            return True
    except Exception:
        return True  # gone meanwhile: nothing shows to tick
    with contextlib.suppress(Exception):
        try:
            box.check(timeout=5000)
        except Exception:
            box.evaluate("el => el.click()")
        settle(page)
        if box.is_checked():
            log.info("ticked billing address same as shipping")
            return True
    return False


def _squarespace_pay_step(
    page: Page, job: Job, walk: "_Walk", learner: "Learner | None"
) -> PayStep | str | None:
    """Squarespace's payment step: the card, then one CONTINUE to the review page, then its order button,
    both pressed by pay() after approval (PRD-0026). None if the page isn't Squarespace; READ_AGAIN if it
    couldn't be read or was taken back. Nothing is pressed here."""
    found = _read_pay_step(page)
    if found is None:
        return READ_AGAIN
    if not found["squarespace"]:
        return None
    buttons = _squarespace_buttons(page, found)
    # Left unticked, the billing address may be empty: Continue would refuse it after approval, card typed.
    if not tick_same_as_shipping(page):
        raise NavigationError(BILLING_NOT_SET)
    keep_link_away(page, LINK_APPEAR_MS)
    # CONTINUE sat below the fold of the checkout's scrolling column on nameart.com (read-only probe,
    # 2026-11-11), where the engine's live check called it cut off, so the phone couldn't have been asked.
    _continue_at_the_bottom(page, buttons[0])
    if not _pay_button(page.frames, buttons[0]):
        raise NavigationError(SQUARESPACE_NOT_BOTH)
    # _pay_button's covered check centres CONTINUE. Where little follows it, the column is then scrolled to
    # its end and the card frame sits above the column's top edge: shopgocozy.com and nameart.com (VPS no-card
    # runs, 2026-11-13), whose phone check then waited 20 s for card boxes it counted as unseen.
    _continue_at_the_bottom(page, buttons[0])
    if not find_card_box(page.frames, "number"):
        raise NavigationError(SQUARESPACE_NOT_BOTH)
    log.info("reached the payment step (card, then a review page)")
    _mark("reached the pay step")
    _shot(learner, page, "pay_step", fields=True)
    step = _pay_step(page, job, buttons[1], walk)
    return replace(step, after_card_button=buttons[0]) if step else READ_AGAIN


def _pay_step(page: Page, job: Job, words: str, walk: "_Walk") -> PayStep | None:
    """The pay step, only on the store's site (a slow navigation can land after the order button was read)
    and only if the cart holds no more than the job asked for. More stops the job before the phone: a double
    add, or a cart left over from an earlier visit in a kept profile. None if the page had to be taken back:
    the walk goes on from there."""
    left = len(walk.taken_back)
    _stay_on_the_store(page, walk)
    if len(walk.taken_back) > left:
        return None
    found = max(cart_quantities(page), default=0)
    if found > job.quantity:
        raise NavigationError(MORE_THAN_ASKED.format(found=found, asked=job.quantity))
    if _form_ready(page, job):
        words = _order_words_after_refill(page, words)
    return PayStep(page.url, words, ships_later=walk.ships_later)


# An amount in an order button's words: "Pay now $73.91".
BUTTON_AMOUNT = re.compile(r"[$€£]\s?\d[\d,]*(?:\.\d{1,2})?")


def _order_words_after_refill(page: Page, words: str) -> str:
    """The order button's words again after the last fill, when they carried an amount: the fill sets the
    shipping address, the store prices shipping and tax, and "Pay now $73.91" becomes "Pay now $80.12".
    The old words then named no button, and the job stopped before the phone (bloomsybox.com and
    blueland.com, Shopify, customer sample 2026-12-08). Only the same words with another amount are taken;
    the phone is asked with the total read after this, so it approves what the button now says."""
    if not BUTTON_AMOUNT.search(words):
        return words
    now = _order_button(page) or ""
    same = BUTTON_AMOUNT.sub("", now).split() == BUTTON_AMOUNT.sub("", words).split()
    if now and now != words and same and BUTTON_AMOUNT.search(now):
        log.info("the order button's amount changed after the last fill")
        return now
    return words


def _form_ready(page: Page, job: Job) -> bool:
    """The last look before the phone: a buyer box the store would refuse gets one more fill; if it still
    would, the job stops here, so a refused field never reaches the card. abridgeclub.com (Wix, 2026-12-01)
    reached the pay step through a helper with City empty (no fill ran on that pass) and its press was
    refused with "City* is invalid", after the card was typed."""
    gaps = form_gaps(page, job.buyer)
    if not gaps:
        return False
    log.info("before the phone, filling again: %s", ", ".join(gaps))
    fill_buyer(page, job.buyer)
    settle(page)
    gaps = form_gaps(page, job.buyer)
    if gaps:
        country = no_us_country(page)
        if country:
            raise NavigationError(NO_US_COUNTRY.format(label=country))
        raise NavigationError(FORM_GAPS.format(fields=", ".join(gaps)))
    return True


TRIED = ["guest", "check out", "continue"]


def _off_the_store(page: Page, store_url: str) -> str:
    """The host the page is on, if it's neither the store's site nor a known checkout or processor host."""
    host = (urlsplit(page.url).hostname or "").lower()
    if not host or urlsplit(page.url).scheme not in ("http", "https"):
        return ""
    store = (urlsplit(store_url).hostname or "").lower()
    allowed = (*CHECKOUT_HOSTS, *PROCESSOR_DOMAINS)
    if site_of(host) == site_of(store) or any(host == name or host.endswith(f".{name}") for name in allowed):
        return ""
    return host


@dataclass
class _Walk:
    """Where the walk is allowed to be, and what it has already taken back (_stay_on_the_store)."""

    store_url: str
    departures: Departures
    step_started: float
    back_to: str
    taken_back: set[str] = field(default_factory=set)
    # The product page showed its prices only in another currency (_prices_not_in_usd), read at landing.
    prices_not_usd: bool = False
    # Where the link's redirects led, when that is another page with no price on it (_unpriced_redirect).
    unpriced_redirect: str = ""
    # Addresses where the walk already waited for card boxes (_card_box_soon), or for a busy page.
    faded: set[str] = field(default_factory=set)
    busy_waited: set[str] = field(default_factory=set)
    turned_off_waited: set[str] = field(default_factory=set)
    # Shopify checkouts already reopened in English (_shopify_checkout_in_english), by their path.
    in_english: set[str] = field(default_factory=set)
    # The item is a pre-order in the store's own words, read before and as it was carted (preorder.py).
    ships_later: bool = False


def _stay_on_the_store(page: Page, walk: _Walk, landing: bool = False) -> None:
    """Before the pay step the walk stays on the store's site (departures.py).

    The page left by its own script, with no press of ours since the step began: if the other site shows a
    block or challenge (pentel.com's bot blocker, which sent us to Google's CAPTCHA), it's the store's wall,
    its script named; if not, the job ends as a lost way (a day, and the phone can still try). At landing only
    that is checked: a server's redirect to another domain (old-brand.com to new-brand.com) is the store's
    address. A press of ours that led away is taken back once per host, never to an add-to-cart address (it
    would add again); a second time, the job stops."""
    host = _off_the_store(page, walk.store_url)
    if not host:
        return
    since = walk.departures.loaded_at(walk.back_to, walk.step_started)
    by_the_page = walk.departures.by_the_page(min(since, walk.step_started))
    if by_the_page is not None:
        script = " ".join(filter(None, (by_the_page.script, by_the_page.function))) or "a page script"
        log.info("the store's page sent the browser to %s (%s)", host, script)
        if wall_on_page(page):
            raise Wall(STORE_SENT_AWAY.format(host=host, script=script))
        raise NavigationError(WANDERED_OFF.format(host=host, script=script))
    if landing:
        return
    if host in walk.taken_back or CART_ADD.search(walk.back_to):
        raise NavigationError(LEFT_THE_STORE.format(host=host))
    walk.taken_back.add(host)
    log.info("a press left the store's site for %s before the pay step; going back", host)
    with contextlib.suppress(Exception):
        _open(page, walk.back_to)
        settle(page)
    if _off_the_store(page, walk.store_url):
        raise NavigationError(LEFT_THE_STORE.format(host=host))


def _walls_on_the_store(page: Page, walk: _Walk, status: int | None = None, landing: bool = False) -> None:
    """The store's walls, read only while the page is on its site. A slow navigation can land between the
    stay check and the read; a wall on the other site is then the departure's to judge (_stay_on_the_store),
    and the store's own page is read again once it's back."""
    _stay_on_the_store(page, walk, landing)
    try:
        stop_at_walls(page, status)
    except Wall:
        if not _off_the_store(page, walk.store_url):
            raise
        _stay_on_the_store(page, walk, landing)
        if landing:
            raise  # a server's own redirect at landing: where it went is the store's address
        stop_at_walls(page)


def _press_on_the_store(
    page: Page, walk: _Walk, control: Locator, learner: "Learner | None", step: str
) -> None:
    """_press, with the store's walls read before an out-of-reach control ends the walk."""
    try:
        _press(page, control, learner, step)
    except OutOfReach:
        _walls_on_the_store(page, walk)
        raise


# A processor's own hosted checkout, which a link can open directly: the page is the checkout, with no cart.
# Its card form draws a few seconds after the page is ready, later than settle() waits on the VPS: 8
# buy.stripe.com links ended as 'no "Add to cart" button was found' with the form not drawn yet, and none of
# the 13 stored Payment Links worked (2026-11-16 to 11-30).
HOSTED_CHECKOUT_HOSTS = ("buy.stripe.com", "checkout.stripe.com")
HOSTED_FORM_WAIT_S = 15.0


def _hosted_checkout(page: Page) -> bool:
    """True on a processor's hosted checkout, once its card boxes show or HOSTED_FORM_WAIT_S has passed (the
    walk then reads the page as any checkout: a folded Card row is opened there). Nothing is pressed here."""
    if (urlsplit(page.url).hostname or "").lower() not in HOSTED_CHECKOUT_HOSTS:
        return False
    deadline, opened = time.monotonic() + HOSTED_FORM_WAIT_S, False
    while not find_card_box(page.frames, "number") and time.monotonic() < deadline:
        # A folded Card row draws no card boxes however long it's waited for (payment_choice.py).
        opened = opened or open_stripe_card_row(page)
        page.wait_for_timeout(BLOCKED_POLL_MS * 2)
    _choose_usd_on_stripe(page)
    return True


# Stripe's "Choose currency" switch (adaptive pricing): one button per currency, the chosen one pressed.
STRIPE_CURRENCY_OPTIONS = "button.CurrencyOptionButton"


def _is_usd(words: str) -> bool:
    return bool(usd_amounts(words)) and not OTHER_CURRENCY.search(words)


def _choose_usd_on_stripe(page: Page) -> None:
    """Picks the US dollar option in Stripe's own currency switch when another is chosen: Stripe prices a
    visitor in their local currency, and only USD is approved. It changes the currency shown and charged,
    nothing else; with no USD option, the phone check refuses the page's total."""
    options = page.main_frame.locator(STRIPE_CURRENCY_OPTIONS)
    with contextlib.suppress(Exception):
        shown = [(options.nth(i), options.nth(i).inner_text(timeout=2000)) for i in range(options.count())]
        chosen = [words for option, words in shown if option.get_attribute("aria-pressed") == "true"]
        if any(_is_usd(words) for words in chosen):
            return
        usd = next((option for option, words in shown if _is_usd(words)), None)
        if usd is not None:
            log.info("chose US dollars in Stripe's currency switch")
            usd.click(timeout=5000)
            settle(page)


# The checkout's own save of the buyer's details, turned away before the page could read an answer: Big
# Cartel's checkout POSTs them to api.bigcartel.com/store/<id>/carts/<token>, and Cloudflare answered its
# CORS check with 403 "Attention Required!", so the browser failed the request (net::ERR_FAILED), the page
# said "Something isn't working right. Please wait a bit and try again." and its "Next" spun for good
# (sanjosestickers and emdt .bigcartel.com, VPS batch 5 and a read-only look, 2026-12-02). The same block
# the other Big Cartel stores answer their add with (CART_ADD_REFUSED). Read only once the walk is lost.
SAVE_REFUSED = (
    "the store's checkout couldn't save the buyer's details: its own server turned the request away "
    "(a block), so this store can't be used from here"
)
REFUSED_FAILURE = "net::ERR_FAILED"


def _refused_save(request, store_url: str) -> bool:
    return (
        request.method != "GET"
        and request.resource_type in ("xhr", "fetch")
        and request.failure == REFUSED_FAILURE
        and _same_site(request.url, store_url)
    )


# A Shopify checkout in the store's own language: its address ends in the locale (".../checkouts/cn/<token>/
# fr-us"). joheela-shop.com's French checkout named its order button "Valider ma commande" and showed
# "122,00 $", so the walk found no order button and ended as a lost way (VPS batch 6, 2026-12-02); the same
# checkout at ".../en-us" says "Confirm my order $122.00" (read-only look the same day). Reopened once in
# English, the region kept; a store without English shows its own language again, and the walk reads that.
SHOPIFY_CHECKOUT_LOCALE = re.compile(r"^(/checkouts/(?:cn|c)/[^/]+/)([a-z]{2})(-[a-z]{2})?/?$", re.IGNORECASE)


def _shopify_checkout_in_english(page: Page, walk: "_Walk") -> None:
    parts = urlsplit(page.url)
    found = SHOPIFY_CHECKOUT_LOCALE.match(parts.path)
    if not found or found[2].lower() == "en" or parts.path in walk.in_english:
        return
    walk.in_english.add(parts.path)
    english = parts._replace(path=f"{found[1]}en{found[3] or '-us'}").geturl()
    log.info("reopened the store's Shopify checkout in English (it was %s)", found[2].lower())
    with contextlib.suppress(Exception):
        _open(page, english)
        settle(page)


def reach_pay_step(
    page: Page, job: Job, url: str, learner: "Learner | None" = None, robots: "RobotsGuard | None" = None
) -> PayStep:
    """`robots` checks every page the walk lands on (a platform's own checkout path can be forbidden)."""
    refused: list[str] = []

    def note(request) -> None:
        with contextlib.suppress(Exception):
            if _refused_save(request, page.url):
                refused.append(request.url)

    page.on("requestfailed", note)
    try:
        return _walk_to_pay_step(page, job, url, learner, robots, refused)
    finally:
        with contextlib.suppress(Exception):
            page.remove_listener("requestfailed", note)


def _walk_to_pay_step(
    page: Page,
    job: Job,
    url: str,
    learner: "Learner | None",
    robots: "RobotsGuard | None",
    refused: list[str],
) -> PayStep:
    """`refused`: the store's own requests the browser failed (_refused_save), filled as the walk goes."""

    def check_robots_here() -> None:
        if robots is not None:
            robots.check(page.url)

    # A cart link (Shopify's permalink, a checkout_url) adds the item as it opens: no product page.
    stage_clock.enter("add_to_cart" if job.cart_ready else "load_product_page")
    walk = _Walk(url, Departures(page), time.monotonic(), url)
    if job.cart_ready:  # a cart link opens the checkout itself: a dry run's pictures load there (fast_walk)
        fast_walk.images_back(page)
    response = _open(page, url)
    settle(page)
    # The store's address is where the server's own redirects led (brand.myshopify.com to brand.example).
    walk.store_url = response.url if response else url
    status = response.status if response else None
    _walls_on_the_store(page, walk, status, landing=True)
    check_robots_here()
    if _is_not_found(page, status):
        raise NavigationError(PAGE_NOT_FOUND)
    if _site_down(page, status):
        raise NavigationError(SITE_DOWN.format(status=status))
    file_kind = _not_a_web_page(response)
    if file_kind:
        raise NavigationError(NOT_A_WEB_PAGE.format(kind=file_kind))
    if WIX_BOOKING.search(urlsplit(page.url).path) and _wix_page(page):
        raise NavigationError(NOT_AN_ITEM_BOOKING)
    _clear_popups(page)
    _shot(learner, page, "landing")
    _detect(learner, page)
    walk.prices_not_usd = _prices_not_in_usd(page)
    walk.unpriced_redirect = _unpriced_redirect(page, url)
    # A link straight to the checkout (Gumroad's "?wanted=true", a Stripe Payment Link) lands on the card
    # boxes: nothing to add.
    already_there = _hosted_checkout(page) or bool(find_card_box(page.frames, "number"))
    if job.cart_ready:  # the dry run's own cart link: a checkout that may send the buyer back to the cart
        _back_to_the_cart_if_asked(page, job)
    walk.back_to, walk.step_started = page.url, time.monotonic()
    if not already_there and not job.cart_ready:
        stage_clock.enter("choose_options")
        walk.ships_later = preorder_title(page)
        preorder_shown = _preorder_button(page, url)
        if _shopify_cart(page, job, url) or _store_api_cart(page, job):
            walk.ships_later |= preorder_shown
        else:
            # Read off the button as it's pressed: choosing options can change its words.
            walk.ships_later |= _add_to_cart(page, job, learner, lambda: _walls_on_the_store(page, walk))
    check_robots_here()
    stage_clock.enter("go_to_checkout")
    fast_walk.images_back(page)  # a dry run: the checkout's pictures load, for the final screenshot
    tried: set[str] = set()
    card_continues = 0
    for _ in range(MAX_STEPS):
        _stay_on_the_store(page, walk)
        _shopify_checkout_in_english(page, walk)
        walk.back_to, walk.step_started = page.url, time.monotonic()
        _walls_on_the_store(page, walk)
        check_robots_here()
        _popups_if_any(page)
        _detect(learner, page)
        if needs_login(page):
            guest = find_control(page, GUEST)
            if not guest:
                raise Wall(LOGIN_WALL)
            _press_on_the_store(page, walk, guest, learner, "checkout")
            continue
        fill_buyer(page, job.buyer)
        if job.checkout_answers:
            answer_seller_questions(page, job.checkout_answers)
        if job.simulate_store_answers:  # dry runs only (jobs.Job)
            for question, answer in simulate_seller_answers(page):
                _mark(simulated_words(question, answer))
        settle(page)
        if make_step_choices(page):
            settle(page)
        # A slow navigation from the step before can land now; nothing is read on another site.
        _stay_on_the_store(page, walk)
        card_box = find_card_box(page.frames, "number")
        if not card_box and _show_card_boxes(page):
            card_box = find_card_box(page.frames, "number")
        button = _order_button(page) or (_buy_now_button(page) if card_box else None)
        # An address check that opened as the card method was chosen sits over the order button
        # (address_check.py): answered, then the page is read again.
        if keep_typed_address(page):
            settle(page)
            card_box = find_card_box(page.frames, "number")
            # The check can open before the card method is chosen, and then covers it: frontiercoop.com's
            # Avalara modal took the "Credit Card Payment" press (5 s, then nothing), so the walk ended with
            # neither radio chosen and no PLACE ORDER (VPS batch 7, local walk 2026-12-02). Chosen now.
            if not card_box and _show_card_boxes(page):
                card_box = find_card_box(page.frames, "number")
            button = _order_button(page) or (_buy_now_button(page) if card_box else None)
        if button and card_box:
            # Link looks the email up after it's typed, so its code box can open a moment later.
            keep_link_away(page, LINK_APPEAR_MS)
            # Before the phone is asked: paying mustn't create a Shop account for the person.
            if creates_account(page) and not turn_off_shop_save(page):
                raise NavigationError(SHOP_SAVE_BEFORE)
            log.info("reached the payment step")
            _mark("reached the pay step")
            _shot(learner, page, "pay_step", fields=True)
            step = _pay_step(page, job, button, walk)
            if step:
                return step
            continue
        if card_box and not button:
            step = _squarespace_pay_step(page, job, walk, learner)
            if isinstance(step, PayStep):
                return step
            if step == READ_AGAIN:
                continue  # never on to _next_control: its CONTINUE could be beside the card boxes
        if not card_box and _free_order(page):
            raise NavigationError(FREE_ITEM)
        found = _next_control(page)
        if found:
            control, step = found
            card_continues = card_continues + 1 if card_box and step == "continue" else 0
            if card_continues > CARD_CONTINUES_ALLOWED:
                raise NavigationError(CARD_BEFORE_REVIEW)
            before, href = page.url, _href(control)
            guest = step == "checkout" and any(GUEST.search(name) for name in _names(control))
            _press_on_the_store(page, walk, control, learner, step)
            if guest:
                _mark_if_pressed_in_place(page, control, before)
            if step == "checkout" and not CART_ADD.search(href or ""):
                # Magento's header "View Cart" (a link to /checkout/cart/) only opens its mini-cart: pressed
                # 7 times on frontiercoop.com with the mini-cart's CHECKOUT covered, until the steps ran out
                # (VPS runs 2026-12-01). A cart or checkout link whose press stayed put is opened instead.
                _follow_link(page, href, before)
            continue
        # A step still loading (Magento's spinner over its shipping rates, its Next hidden until they come)
        # is read again once it's done, once per address.
        if page.url not in walk.busy_waited and _busy(page):
            walk.busy_waited.add(page.url)
            wait_until_idle(page.main_frame)
            continue
        if _waited_for_a_turned_off_step(page, walk):
            continue
        if not card_box and _card_box_soon(page, walk):
            continue
        # A wall that drew itself after this step's check (Cloudflare at Square Online's /s/checkout lands
        # mid-navigation) ends the walk here: guessing cart addresses would be another route past it.
        left = len(walk.taken_back)
        _walls_on_the_store(page, walk)
        # A slow departure of ours that landed while this step read the page was just taken back: what was
        # read was the other site, so the store's page is read again. Without this the walk gave up on a
        # checkout as a lost way (#233's CI, 1600-button, 2 of 4 runs), since a checkout no longer guesses
        # cart addresses that used to land it back by chance.
        if len(walk.taken_back) > left:
            continue
        if not button and _go_to_cart(page, tried, lambda: _walls_on_the_store(page, walk)):
            continue
        # Plain code has nothing left: learned rules, then helpers, for one restricted action.
        unstuck = (
            _unstick(learner, page, False, TRIED + sorted(tried), bool(card_box), bool(button))
            if learner
            else None
        )
        if unstuck and unstuck.step == "final_button":
            if not card_box:
                _refuse_other_currency(page, unstuck.words)
            _shot(learner, page, "pay_step", fields=True)
            step = _pay_step(page, job, unstuck.words, walk)
            if step:
                return step
            continue
        if unstuck:
            continue
        if button:
            # No card boxes: the phone would be asked only for the card form not to show. A total that
            # can't be in US dollars is the reason, said now, and so is a card taken on another site after
            # the order button (stuck_reasons.py).
            _refuse_other_currency(page, button)
            said = _said_on_page(page, PAID_ELSEWHERE)
            if said:
                raise NavigationError(card_after_order(button, said))
            # A checkout with no card way at all (PayPal only, a manual method only), and its own error page.
            said = _no_card_way(page)
            if said:
                raise NavigationError(said)
            _shot(learner, page, "pay_step", fields=True)
            step = _pay_step(page, job, button, walk)
            if step:
                return step
            continue
        break
    # A wall drawn after this step's check (Cloudflare's "Performing security verification" at Square Online's
    # /s/checkout, 2026-11-11) is the real reason, not a lost way.
    _walls_on_the_store(page, walk)
    if refused:
        log.info("the store turned away %s", refused[0][:120])
        raise Wall(SAVE_REFUSED)
    # A checkout in another currency couldn't be paid whichever button was found (a Shopify checkout in
    # German, "Bestellung überprüfen", 2026-11-13): that is the reason, not the lost way.
    _refuse_other_currency(page)
    # Before the store's error words: another frame (Shop's sign-in) can hold "Something went wrong".
    if _card_form_here(page) and _review_button_shown(page):
        raise NavigationError(CARD_BEFORE_REVIEW)
    if find_control(page, PAYPAL_ONLY, ("button",)):
        raise NavigationError(PAYPAL_ONLY_HERE)
    if _paypal_buttons_only(page):
        raise NavigationError(PAYPAL_BUTTONS_ONLY)
    said = _store_error(page)
    if said:
        raise NavigationError(STORE_ERROR_PAGE.format(words=said))
    said = _said_on_page(page, NO_SHIPPING)
    if said:
        raise NavigationError(NO_SHIPPING_HERE.format(words=said))
    said = _pickup_only(page)
    if said:
        raise NavigationError(PICKUP_ONLY.format(words=said))
    if LISTING_PATH.search(urlsplit(url).path):
        raise NavigationError(LOST_FROM_A_LIST)
    if walk.prices_not_usd:
        raise NavigationError(LOST_FROM_OTHER_CURRENCY)
    if walk.unpriced_redirect:
        raise NavigationError(LINK_LEADS_ELSEWHERE.format(where=walk.unpriced_redirect))
    said = _said_on_page(page, CART_EMPTY)
    if said:
        raise NavigationError(CART_LEFT_EMPTY.format(words=said.strip()[:60]))
    # What the page the walk is stuck on says about why (stuck_reasons.py): a seller's own required question
    # first, as it is what a person would see; then a bot check judging the step's press.
    said = unanswered_question(page)
    if said:
        raise NavigationError(said)
    said = bot_check_refused(page)
    if said:
        raise Wall(said)
    raise NavigationError(LOST_WAY)


# A walk that ended lost on the store's empty cart: the add press left nothing in it and the store said
# nothing. helloyumi.com's (Woo) "Add to Bag" posted the item and came back with no notice and an empty cart
# (its Store API answers the same add with "is not available for purchase"; read-only look, VPS batch 7,
# 2026-12-02). Not the store's refusal in its own words, so not filed as one: the honest form of a lost way.
CART_EMPTY = re.compile(
    r"^\W*(?:your |the )?(?:shopping )?(?:cart|bag|basket) is (?:currently )?empty\b"
    r"|^\W*your (?:shopping )?(?:cart|bag|basket) \(0 items?\)"
    r"|^\W*(?:you have|there are) no items in your (?:shopping )?(?:cart|bag|basket)\b",
    re.IGNORECASE,
)
CART_LEFT_EMPTY = (
    'the add press left the store\'s cart empty (its cart says "{words}") and the store gave no reason, so '
    "nothing was added"
)


# A payment step whose only way to pay is PayPal's own buttons, drawn in PayPal's frame: Sellfy's
# /checkout/payment/ on creativeryan and radiancehouse .sellfy.store (read-only look, 2026-12-01). Read only
# once the walk has found no card boxes and no way on.
PAYPAL_BUTTONS_FRAME = re.compile(r"^https://(?:www\.)?paypal\.com/smart/buttons\b", re.IGNORECASE)
PAYPAL_BUTTONS_ONLY = (
    "this checkout takes PayPal only here (its only way to pay is PayPal's own buttons, with no card boxes), "
    "so there are no card boxes for Agent Pay. Nothing was paid"
)


def _paypal_buttons_only(page: Page) -> bool:
    shown = any(PAYPAL_BUTTONS_FRAME.search(frame.url) and _frame_shows(frame) for frame in page.frames)
    return shown and not find_card_box(page.frames, "number")


def _review_button_shown(page: Page) -> bool:
    """Shown, even turned off or below the fold: Shopify greys "Review order" until its card form is ready."""
    for frame in page.frames:
        if on_the_stores_site(frame):
            with contextlib.suppress(Exception):
                if frame.get_by_role("button", name=REVIEW_ORDER).locator("visible=true").count():
                    return True
    return False


def _card_form_here(page: Page) -> bool:
    if find_card_box(page.frames, "number"):
        return True
    for frame in page.frames:
        with contextlib.suppress(Exception):
            if on_a_processor(frame.url) and CARD_NUMBER_FRAME.search(f"{frame.url} {frame.name}"):
                return True
    return False


def _said_on_page(page: Page, words: re.Pattern) -> str:
    with contextlib.suppress(Exception):
        return next((line[:80] for line in _page_lines(page.frames) if words.search(line)), "")
    return ""


def _store_error(page: Page) -> str:
    with contextlib.suppress(Exception):
        return next((line[:80] for line in _page_lines(page.frames) if STORE_ERROR.search(line)), "")
    return ""


def _no_card_way(page: Page) -> str | None:
    """stuck_reasons.no_card_way, or the store's own error page (nepacrafts.com's Shopify checkout said "There
    was a problem with our checkout" on the VPS beside its "Pay now")."""
    said = _store_error(page)
    if said:
        return STORE_ERROR_PAGE.format(words=said)
    with contextlib.suppress(Exception):
        return no_card_way(page, _page_lines(page.frames))
    return None


# The walk's parts that can wait, each logged when slow (_took). Rebound here, after their definitions, so
# every call in this module goes through the timer.
_open = _timed(_open)
settle = _timed(settle)
_shot = _timed(_shot)
_press = _timed(_press)
_add_to_cart = _timed(_add_to_cart)
_walls_on_the_store = _timed(_walls_on_the_store)
_clear_popups = _timed(_clear_popups)
_shopify_cart = _timed(_shopify_cart)
_hosted_checkout = _timed(_hosted_checkout)
_next_control = _timed(_next_control)
_go_to_cart = _timed(_go_to_cart)
_show_card_boxes = _timed(_show_card_boxes)
fill_buyer = _timed(fill_buyer)
