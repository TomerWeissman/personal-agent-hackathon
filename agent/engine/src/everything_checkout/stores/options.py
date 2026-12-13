"""The first available choice for every required option on a product page, shared by every rung that presses the
store's own Add button (generic, Squarespace, Ecwid's form, Wix, BigCommerce).

Why (rotations 2026-12-13): a link without a chosen option stopped on "Please specify your options" (Ecwid) and
"Please select the Size option" (Squarespace). Options the lookup knows are chosen before any rung runs
(Order.first_choice); this covers the ones only the page shows: dropdowns and radio or swatch groups inside the
product form, a variant block or an option block, never shipping, payment or subscription choices."""

import contextlib
import re

# Bumped with every change to how options, delivery choices or Ecwid forms are handled; the runner logs it at
# each rung's start, so a run log shows which code ran.
VERSION = "options-9 2026-12-13"

FIRST_CHOICE_JS = r"""() => { let chosen = 0;
  const AREA = 'form, [class*=product], [class*=variant], [class*=option], [data-product-option-change]';
  const BAD = /choose|select|pick|please|sold out|unavailable|out of stock/i;
  const NOT_ITEM = /ship|deliver|payment|method|subscri|frequency|plan|country|region|state/i;
  for (const sel of document.querySelectorAll('select')) {
    if (!sel.closest(AREA) || sel.closest('footer, header, nav') || sel.disabled) continue;
    if (NOT_ITEM.test(sel.name || sel.id || '')) continue;
    if (sel.value && !/^(|0|-1)$/.test(sel.value) && !BAD.test(sel.options[sel.selectedIndex]?.text || '')) continue;
    const opt = [...sel.options].find(o => o.value && !o.disabled && !BAD.test(o.text));
    if (!opt) continue;
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(sel, opt.value);
    sel.dispatchEvent(new Event('input', {bubbles: true}));
    sel.dispatchEvent(new Event('change', {bubbles: true})); chosen++; }
  const radios = [...document.querySelectorAll('input[type=radio]')].filter(r => r.closest(AREA) && !r.closest('footer, header, nav'));
  for (const group of new Set(radios.map(r => r.name).filter(Boolean))) {
    const same = radios.filter(r => r.name === group);
    if (same.some(r => r.checked) || NOT_ITEM.test(group)) continue;
    const r = same.find(r => !r.disabled && !BAD.test(r.value) && !BAD.test((r.closest('label') || {}).innerText || ''));
    if (r) { (r.labels && r.labels[0] ? r.labels[0] : r).click(); chosen++; } }
  return chosen; }"""
OPTIONS_WANTED = re.compile(
    r"please (?:specify|choose|select)(?: (?:your|an|the))?(?: \w+)? options?|select (?:an|the) option", re.I
)


async def choose_first_options(page) -> int:
    """How many option groups got their first available choice (0 when none needed one)."""
    with contextlib.suppress(Exception):
        return int(await page.evaluate(FIRST_CHOICE_JS) or 0)
    return 0


async def still_wants_options(page) -> str:
    """The store's own words when it still asks for an option after the add, else ""."""
    with contextlib.suppress(Exception):
        words = await page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 6000)")
        if found := OPTIONS_WANTED.search(words or ""):
            return found.group(0)
    return ""
