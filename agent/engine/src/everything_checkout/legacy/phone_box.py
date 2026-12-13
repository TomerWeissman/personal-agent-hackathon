# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/phone_box.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""The buyer's mobile in a checkout's phone box, in a form the store keeps.

The relay saves mobiles in E.164 (+972501234567); older ones are 10 US digits. Beside a dial-code picker
(Wix's flag button, Stripe's country list) the picker is set to the number's own country and the national
digits are typed. With no picker, a US number goes in as 10 digits and any other as +<code><digits>. A box
that only takes US numbers (a (555) 555-5555 mask, a 14-character limit, or the value not kept) is left empty
if it's optional; if it's required the job stops with a clear reason, as the order couldn't go through.
"""

import contextlib
import logging
import re
from dataclasses import dataclass

from everything_checkout.legacy.agent_pay.browser import CheckoutError
from playwright.sync_api import Frame, Locator

from everything_checkout.legacy.box_typing import is_empty, type_in

log = logging.getLogger(__name__)
US_PHONE_STOP = (
    "the store needs a US phone number, and the saved mobile isn't a US one. Nothing was paid; finish "
    "this one on the phone"
)
# The relay's mobile countries (relay_app/countries.py). +1 is read as the US.
COUNTRIES = (
    ("US", "United States", "1"), ("GB", "United Kingdom", "44"), ("IL", "Israel", "972"),
    ("MX", "Mexico", "52"), ("DE", "Germany", "49"), ("FR", "France", "33"), ("ES", "Spain", "34"),
    ("IT", "Italy", "39"), ("IN", "India", "91"), ("AU", "Australia", "61"), ("BR", "Brazil", "55"),
    ("JP", "Japan", "81"), ("NL", "Netherlands", "31"), ("IE", "Ireland", "353"), ("AR", "Argentina", "54"),
)  # fmt: skip
DIAL_ATTRIBUTE = "data-agent-pay-dial"
# A dial-code picker beside the box: a <select> listing "+NN" codes, or a button showing "+NN" or a country.
# It's looked for in the box's own wrappers only, up to the first one that also holds another text box.
FIND_PICKER_JS = r"""(el) => {
  const MARK = 'data-agent-pay-dial';
  for (const old of document.querySelectorAll(`[${MARK}]`)) old.removeAttribute(MARK);
  const DIAL = /\+\s?\d{1,4}\b/;
  const boxes = node => [...node.querySelectorAll('input')].filter(input =>
    input !== el && ['text', 'tel', 'email', ''].includes((input.getAttribute('type') || '').toLowerCase()));
  let node = el.parentElement;
  for (let depth = 0; depth < 4 && node && !boxes(node).length; depth++, node = node.parentElement) {
    for (const select of node.querySelectorAll('select')) {
      if ([...select.options].some(o => DIAL.test(o.text) || /^\+\d{1,4}$/.test(o.value))) {
        select.setAttribute('data-agent-pay-dial', '1');
        return 'select';
      }
    }
    for (const button of node.querySelectorAll('button, [role=combobox], [role=button], [aria-haspopup]')) {
      if (button === el || button.contains(el)) continue;
      const words = [button.innerText, button.getAttribute('aria-label'), button.title, button.className]
        .join(' ');
      if (DIAL.test(words) || /country|dial|calling code|flag/i.test(words)) {
        button.setAttribute('data-agent-pay-dial', '1');
        return 'button';
      }
    }
  }
  return '';
}"""
# The <select> option for this country: its ISO code as the value, or its name or "+code" in the text.
SELECT_OPTION_JS = r"""(select, [iso, name, dial]) => {
  const plus = new RegExp('\\+\\s?' + dial + '(?!\\d)');
  let best = -1, bestScore = 0;
  [...select.options].forEach((option, index) => {
    const score = (option.value.toUpperCase() === iso ? 4 : 0) + (option.text.includes(name) ? 2 : 0)
      + (plus.test(option.text) || option.value === '+' + dial ? 1 : 0);
    if (score > bestScore) { best = index; bestScore = score; }
  });
  return best;
}"""
# Only US numbers fit: a US-shaped placeholder or mask, a limit too short for +<code>, or a failed pattern.
US_ONLY_JS = r"""(el) => {
  const us = /^\s*(?:\+?1\s*)?\(?[\d_]{3}\)?[\s.-]?[\d_]{3}[\s.-]?[\d_]{4}\s*$/;
  const limit = el.maxLength > 0 && el.maxLength <= 14;
  return us.test(el.placeholder || '') || limit || (el.validity && el.validity.patternMismatch)
    || el.getAttribute('aria-invalid') === 'true';
}"""
REQUIRED_JS = r"""(el) => {
  const label = el.labels && el.labels[0] ? el.labels[0].innerText : '';
  return el.required || el.getAttribute('aria-required') === 'true'
    || /\*|required/i.test(label + ' ' + (el.getAttribute('aria-label') || ''));
}"""


class PhoneNeedsUS(CheckoutError):
    """The store only takes a US phone number, the box is required, and the saved mobile isn't one."""


@dataclass(frozen=True)
class Number:
    iso: str  # "" when the code isn't one the relay lists
    name: str
    dial: str
    national: str

    @property
    def international(self) -> str:
        return f"+{self.dial}{self.national}"


def parse(mobile: str) -> Number | None:
    digits = re.sub(r"\D", "", mobile)
    if not digits:
        return None
    text = mobile.strip()
    if text.startswith("+") or text.startswith("00"):
        digits = digits[2:] if text.startswith("00") else digits
        for iso, name, dial in sorted(COUNTRIES, key=lambda country: -len(country[2])):
            if digits.startswith(dial):
                return Number(iso, name, dial, digits[len(dial) :])
        return Number("", "", "", digits)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    # Saved before the relay kept E.164: a US number, as the details form then assumed.
    return Number("US", "United States", "1", digits)


def same_number(value: str, typed: str) -> bool:
    """Exactly the typed digits, once a mask has formatted them, with at most a dial code added in front
    ("+1 4155550142"). Anything more (the number twice) isn't the number."""
    kept, wanted = re.sub(r"\D", "", value), re.sub(r"\D", "", typed)
    return bool(wanted) and kept.endswith(wanted) and len(kept) - len(wanted) <= 3


def _type(box: Locator, text: str) -> bool:
    """Into a box holding nothing but a dial code; see box_typing.type_in. True if it stuck."""
    return type_in(box, text, same_number, prefix_ok=True)


def _pick_in_list(frame: Frame, picker: Locator, number: Number) -> bool:
    """A button picker: opened, then the option with the country's name (or "+code" for an unlisted one)."""
    picker.click(timeout=5000)
    frame.page.wait_for_timeout(300)
    words = re.escape(number.name) if number.name else rf"\+\s?{number.dial}(?!\d)"
    options = frame.get_by_role("option", name=re.compile(words, re.IGNORECASE))
    for index in range(options.count()):
        option = options.nth(index)
        if option.is_visible():
            option.click(timeout=5000)
            return True
    picker.press("Escape")
    return False


def _pick_country(frame: Frame, kind: str, number: Number) -> bool:
    picker = frame.locator(f"[{DIAL_ATTRIBUTE}]").first
    if kind == "button":
        return _pick_in_list(frame, picker, number)
    index = picker.evaluate(SELECT_OPTION_JS, [number.iso, number.name or "\x00", number.dial])
    if index < 0:
        return False
    picker.select_option(index=index, timeout=5000, force=True)
    return True


def _already_there(current: str, number: Number) -> bool:
    return same_number(current, number.national) and len(re.sub(r"\D", "", current)) >= 7


def fill_phone(frame: Frame, box: Locator, mobile: str, read_ms: int | None = None) -> bool:
    """True if the mobile went in and stuck. Raises PhoneNeedsUS for a required US-only box. `read_ms`: how
    long the box gets to be read at all (forms' batch fill: a box the page redrew away), else the page's own
    default."""
    number = parse(mobile)
    current = box.input_value(**({"timeout": read_ms} if read_ms else {}))
    # Already the number: never typed again. Something else in it: left alone. A dial code alone ("+1 ")
    # counts as empty.
    if not number or _already_there(current, number) or not is_empty(current, prefix_ok=True):
        return False
    kind = ""
    with contextlib.suppress(Exception):
        kind = box.evaluate(FIND_PICKER_JS)
    if kind and number.dial:
        picked = False
        with contextlib.suppress(Exception):
            picked = _pick_country(frame, kind, number)
        if picked and _type(box, number.national):
            return True
    if number.dial == "1":
        return _type(box, number.national)
    if _type(box, number.international) and not box.evaluate(US_ONLY_JS):
        return True
    box.fill("", timeout=5000)
    if box.evaluate(REQUIRED_JS):
        raise PhoneNeedsUS(US_PHONE_STOP)
    log.info("left an optional US-only phone box empty")
    return False
