# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/seller_answers.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
# ruff: noqa: E501 - the page-filling JavaScript is kept whole.
"""The caller's answers to a store's own questions (Job.checkout_answers).

milkbarstore.com's checkout asks a required "Occasion" (customer sample, 2026-12-08), and the walk ended
there, as only the buyer can answer it. A gifting agent knows the occasion, so it can send it:
{"Occasion": "Birthday"}. Each answer goes into the store's shown, empty box or select whose label holds the
question's words; nothing is guessed. A select takes the option whose words match the answer, else nothing.
Legal, money, identity and age questions are never answered (jobs.NOT_OURS_TO_ANSWER), whatever is sent;
neither are the buyer's own details (forms.py's, tagged data-agent-pay-role) or a card box."""

import contextlib
import logging
import re

from everything_checkout.legacy.agent_pay.card_frames import on_the_stores_site
from playwright.sync_api import Page

from everything_checkout.legacy.jobs import NOT_OURS_TO_ANSWER

log = logging.getLogger(__name__)

# [[question, answer], ...] -> the questions answered.
ANSWER_JS = r"""([pairs, never]) => {
  const NOT_OURS = new RegExp(never, 'i');
  const shown = el => { const b = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return b.width > 2 && b.height > 2 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const flat = text => String(text || '').toLowerCase().replace(/[*:]/g, ' ').replace(/\s+/g, ' ').trim();
  const labelOf = el => flat((el.labels && el.labels[0] && el.labels[0].innerText)
    || el.getAttribute('aria-label') || el.placeholder || el.name || '');
  const boxes = [...document.querySelectorAll('textarea, select, input:not([type]), input[type=text]')]
    .filter(el => shown(el) && !el.disabled && !el.readOnly && !el.hasAttribute('data-agent-pay-role')
      && !/card|cvv|cvc|expir|password|coupon|discount|promo|search/i.test(`${el.name} ${el.id} ${el.autocomplete}`)
      && !String(el.value || '').trim());
  const setValue = (el, value) => {
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype
      : el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
    for (const kind of ['input', 'change', 'blur']) el.dispatchEvent(new Event(kind, {bubbles: true}));
  };
  const done = [];
  for (const [question, answer] of pairs) {
    const q = flat(question);
    if (!q || NOT_OURS.test(q)) continue;
    const box = boxes.find(el => !done.includes(el) && labelOf(el).includes(q) && !NOT_OURS.test(labelOf(el)));
    if (!box) continue;
    if (box.tagName === 'SELECT') {
      const a = flat(answer);
      const options = [...box.options].filter(o => !o.disabled && o.value);
      const option = options.find(o => flat(o.text) === a) || options.find(o => flat(o.text).startsWith(a));
      if (!option) continue;
      setValue(box, option.value);
    } else {
      setValue(box, answer);
    }
    if (String(box.value || '').trim()) { done.push(box); box.setAttribute('data-agent-pay-answered', question); }
  }
  return done.map(el => el.getAttribute('data-agent-pay-answered'));
}"""


def answer_seller_questions(page: Page, answers: tuple[tuple[str, str], ...]) -> list[str]:
    """Types the caller's answers into the store's own question boxes. The questions answered."""
    pairs = [[question, answer] for question, answer in answers if not NOT_OURS_TO_ANSWER.search(question)]
    if not pairs:
        return []
    answered: list[str] = []
    for frame in page.frames:
        if on_the_stores_site(frame):
            with contextlib.suppress(Exception):
                answered += frame.evaluate(ANSWER_JS, [pairs, NOT_OURS_TO_ANSWER.pattern])
    if answered:
        log.info("answered the store's own questions: %s", ", ".join(answered))
    return answered


# --- Dry runs only: a simulated answer (milkbarstore.com, option C, 2026-12-08) ---------------------------------
# A Checkout API dry run with no answer for a store's own required pick-one question gets a neutral one, so the
# walk can reach the pay step; the result says which question was simulated and that a real order needs the
# real answer in checkout_answers. A real order never gets here (Job.simulate_store_answers is set only by the
# Checkout API's runner, for dry runs). Only selects: a free-text question is never typed for the buyer.
NEUTRAL = re.compile(
    r"^(?:other|none|no occasion|not applicable|n/?a|no preference|prefer not to say|just because)\b",
    re.IGNORECASE,
)
PLACEHOLDER = re.compile(r"^\W*(?:choose|select|pick|please|--)|^\W*$", re.IGNORECASE)
# The buyer's own details and the item's options are never a store question: a dry run leaves them alone.
NOT_A_STORE_QUESTION = re.compile(
    r"country|state|province|region|county|city|zip|postal|address|phone|e-?mail|name|quantity|\bqty\b|size"
    r"|colou?r|variant|delivery|ship|date|time|method|title|salutation",
    re.IGNORECASE,
)

# -> [[label, options], ...] for the shown, required, empty selects that are none of the buyer's details.
EMPTY_PICKS_JS = r"""() => {
  const shown = el => { const b = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return b.width > 2 && b.height > 2 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const labelOf = el => ((el.labels && el.labels[0] && el.labels[0].innerText)
    || el.getAttribute('aria-label') || el.name || '').replace(/[*:"]/g, ' ').replace(/\s+/g, ' ').trim();
  return [...document.querySelectorAll('select')]
    .filter(el => (el.required || el.getAttribute('aria-required') === 'true') && !el.disabled
      && !el.hasAttribute('data-agent-pay-role') && !String(el.value || '').trim() && shown(el))
    .map(el => [labelOf(el).slice(0, 60), [...el.options].filter(o => !o.disabled && o.value)
      .map(o => o.text.replace(/\s+/g, ' ').trim())]);
}"""


def neutral_option(options: list[str]) -> str:
    """The option a dry run simulates: a neutral one ("Other", "None", "No occasion"...), else the first real
    one; "" when there is none."""
    real = [o for o in options if o and not PLACEHOLDER.search(o)]
    return next((o for o in real if NEUTRAL.search(o)), real[0] if real else "")


def simulate_seller_answers(page: Page) -> list[tuple[str, str]]:
    """Dry runs only: a neutral answer in each of the store's own required, empty pick-one questions. Returns
    the (question, answer) pairs simulated, for the dry run's result."""
    done: list[tuple[str, str]] = []
    for frame in page.frames:
        if not on_the_stores_site(frame):
            continue
        with contextlib.suppress(Exception):
            for label, options in frame.evaluate(EMPTY_PICKS_JS):
                if not label or NOT_OURS_TO_ANSWER.search(label) or NOT_A_STORE_QUESTION.search(label):
                    continue
                answer = neutral_option(options)
                if answer and frame.evaluate(ANSWER_JS, [[[label, answer]], NOT_OURS_TO_ANSWER.pattern]):
                    done.append((label, answer))
    if done:
        log.info("dry run: simulated the store's own questions: %s", done)
    return done
