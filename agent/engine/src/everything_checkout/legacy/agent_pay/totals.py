# Forked verbatim (imports rewritten) from products/agent_card/prototype/src/agent_pay/totals.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Works out the amount to be charged from a checkout page's visible text. Pure text, no browser.

The rule: a labelled total, else an amount on the pay button, else the only distinct amount on the page.
Anything less certain raises, because a total we can't name must never be approved or paid.
"""

import re

# The lookahead skips only the dots and commas: "[\d,.]*\d" re-scanned the whole digit run on every backtrack,
# so one long run of digits took minutes (VPS hang, 2026-12-02). Same meaning: no digit later in the run.
NUMBER = r"(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?(?![.,]*\d)"
# "CA$12" and "A$12" are not dollars we can approve, so a letter right before the $ doesn't match.
USD_AMOUNT = re.compile(
    rf"(?<![A-Za-z$])(?:US\s?)?\$\s?{NUMBER}|\bUSD\s?{NUMBER}|(?<![\d.,]){NUMBER}\s?USD\b"
)
CODES = "EUR|GBP|CAD|AUD|NZD|JPY|CHF|MXN|ILS|INR|SEK|NOK|DKK|BRL|ARS"
OTHER_CURRENCY = re.compile(
    rf"[€£¥₹₪]\s?\d|\d\s?[€£¥₹₪]|(?<![A-Za-z])(?!US\$)[A-Z]{{1,3}}\$\s?\d|\b(?:{CODES})\s?\d|\d\s?(?:{CODES})\b"
)
TOTAL_LABEL = re.compile(r"\b(?:total|amount due|balance due|you pay|due today|pay today)\b", re.IGNORECASE)
NOT_A_TOTAL = re.compile(
    r"sub[\s-]?total|total\s+(?:savings?|discount|tax|shipping|items?|weight|quantity|qty|before)"
    r"|(?:tax|shipping|discount|savings?|items?)\s+total|before\s+tax|excl",
    re.IGNORECASE,
)
# Possessive runs of non-letters: three greedy ones in a row backtracked cubically on a long line that fails.
ONLY_AN_AMOUNT = re.compile(r"[^A-Za-z]*+(?:[A-Z]{1,3}[^A-Za-z]*+)?(?:[A-Z]{3}[^A-Za-z]*+)?")
CURRENCY_CODE_ALONE = re.compile(r"[A-Z]{3}")
LONGEST_LABEL_LINE = 80
# What the buyer will really pay, where a store says it, wins over a "total" that can leave out fees.
CHARGED_LABEL = re.compile(
    r"\b(?:you'?ll be charged|you will be charged|amount to be charged)\b", re.IGNORECASE
)


class TotalUnknown(Exception):
    """A plain message saying why no total could be named."""


def usd_amounts(text: str) -> list[float]:
    """Every US dollar amount in the text, without zeros: a $0.00 tax line tells us nothing."""
    amounts = []
    for match in USD_AMOUNT.finditer(text):
        whole, cents = next((match[i], match[i + 1]) for i in (1, 3, 5) if match[i])
        amount = float(whole.replace(",", "") + (cents or ""))
        if amount > 0:
            amounts.append(amount)
    return amounts


def _has_money(line: str) -> bool:
    return bool(usd_amounts(line) or OTHER_CURRENCY.search(line))


def _amount_after(lines: list[str], index: int) -> str | None:
    for below in lines[index + 1 : index + 3]:
        if _has_money(below) and ONLY_AN_AMOUNT.fullmatch(below):
            return below
        if not CURRENCY_CODE_ALONE.fullmatch(below):
            break
    return None


def _amount_before(lines: list[str], index: int) -> str | None:
    """An amount shown above its label, unless the line above that is the amount's own label."""
    if index == 0 or not _has_money(lines[index - 1]) or not ONLY_AN_AMOUNT.fullmatch(lines[index - 1]):
        return None
    # Value then label all down the list reads differently: "$15, SHIPPING, $292, ORDER TOTAL".
    pairs_read_upward = index >= 3 and _has_money(lines[index - 3])
    has_own_label = index >= 2 and not _has_money(lines[index - 2]) and not pairs_read_upward
    return None if has_own_label else lines[index - 1]


def _labelled_lines(lines: list[str], label: re.Pattern = TOTAL_LABEL) -> list[str]:
    """The text holding each labelled total: the label's own line, or an amount right below or above it."""
    found = []
    for index, line in enumerate(lines):
        if len(line) > LONGEST_LABEL_LINE or not label.search(line) or NOT_A_TOTAL.search(line):
            continue
        if _has_money(line):
            found.append(line)
            continue
        amount = _amount_after(lines, index) or _amount_before(lines, index)
        if amount:
            found.append(amount)
    return found


def _largest_usd(lines: list[str]) -> float | None:
    """The largest amount, the safe pick for a limit: "Total $20 $15" is compared as $20."""
    if any(OTHER_CURRENCY.search(line) for line in lines):
        raise TotalUnknown(
            "the total on this page is not in US dollars, and this tool approves only USD for now"
        )
    return max((amount for line in lines for amount in usd_amounts(line)), default=None)


def named_total(lines: list[str], button_text: str) -> float | None:
    """A total the page or the button says outright, or None. An amount merely on the page doesn't count."""
    total = _largest_usd(_labelled_lines(lines, CHARGED_LABEL))
    if total is None:
        total = _largest_usd(_labelled_lines(lines))
    return _largest_usd([button_text]) if total is None else total


def total_from_text(lines: list[str], button_text: str) -> float:
    """The page total by the rule above, or TotalUnknown. `lines` are the page's visible text lines."""
    total = named_total(lines, button_text)
    if total is not None:
        return total
    distinct = set(usd_amounts("\n".join(lines)))
    if any(OTHER_CURRENCY.search(line) for line in lines):
        raise TotalUnknown(
            "this page shows amounts in other currencies and no labelled US dollar total, and this tool "
            "approves only USD for now"
        )
    if len(distinct) == 1:
        return distinct.pop()
    raise TotalUnknown(
        f"could not tell the total: no labelled total, no amount on the pay button, "
        f"and {len(distinct)} different amounts on the page"
    )


# Stripe's own hosted checkout (buy.stripe.com, checkout.stripe.com) shows its total in its order summary, not
# beside a "Total" label. With Stripe's adaptive pricing a "Choose currency" switch stands in for it: the
# chosen option is the total in that currency, and the other ("CA$5.95" beside "$4.34") is no amount to pay.
# Read as page text, every buy.stripe.com link ended short of the phone: "amounts in other currencies and no
# labelled US dollar total", or "3 different amounts on the page" (VPS matrix, 2026-12-01).
STRIPE_NOT_USD = (
    "the total on this Stripe checkout is not in US dollars: it is set to pay {chosen}. Choose its US dollar "
    'amount ({usd}) under "Choose currency", then ask again'
)


def _is_usd(text: str) -> bool:
    return bool(usd_amounts(text)) and not OTHER_CURRENCY.search(text)


def stripe_total(reading: dict) -> float | None:
    """The total on Stripe's hosted checkout from its own page parts: `total` (the summary's amount), `chosen`
    (the currency switch's chosen option) and `options` (all of the switch's options), each as shown. None
    when they don't name one US dollar amount, and the page text rule applies. A total in another currency
    raises: it's never approved."""
    options = [option for option in reading.get("options") or [] if option]
    chosen, total = reading.get("chosen") or "", reading.get("total") or ""
    if options and not _is_usd(chosen):
        usd = next((option for option in options if _is_usd(option)), "")
        if not usd:
            raise TotalUnknown(
                "the total on this page is not in US dollars, and this tool approves only USD for now"
            )
        raise TotalUnknown(STRIPE_NOT_USD.format(chosen=chosen or "none chosen", usd=usd))
    figure = total or chosen
    if OTHER_CURRENCY.search(figure):
        raise TotalUnknown(
            "the total on this page is not in US dollars, and this tool approves only USD for now"
        )
    amounts = usd_amounts(figure)
    return amounts[0] if len(amounts) == 1 else None


# The lines before a total. Each label must start its line, so "Free shipping on orders over $50" is no
# shipping line. They are shown to the person and checked against the item budget; the total is what's paid.
BREAKDOWN_LABELS = {
    "subtotal_usd": re.compile(
        r"(?:items?\s*(?:\(\d+\)\s*)?)?sub[\s-]?total\b|items?\s+total\b|merchandise\b", re.I
    ),
    "shipping_usd": re.compile(r"(?:standard\s+|estimated\s+)?(?:shipping|delivery)\b", re.I),
    "tax_usd": re.compile(r"(?:estimated\s+|sales\s+)?tax(?:es)?\b", re.I),
}
LONGEST_BREAKDOWN_LINE = 40
FREE = re.compile(r"\bfree\b", re.I)


def _below(lines: list[str], index: int) -> str:
    return lines[index + 1] if index + 1 < len(lines) else ""


def _part_amount(lines: list[str], index: int, name: str) -> float | None:
    """The amount on a breakdown label's line, or right below it. Free shipping is $0.00."""
    line = lines[index]
    nearby = line if _has_money(line) else _amount_after(lines, index)
    if nearby is None:
        free = FREE.search(line) or FREE.fullmatch(_below(lines, index))
        return 0.0 if name == "shipping_usd" and free else None
    if OTHER_CURRENCY.search(nearby):
        return None
    amounts = usd_amounts(nearby)
    return max(amounts) if amounts else None


def _is_label(line: str) -> bool:
    if len(line) > LONGEST_BREAKDOWN_LINE:
        return False
    total = TOTAL_LABEL.search(line) and not NOT_A_TOTAL.search(line)
    return bool(total or any(label.match(line) for label in BREAKDOWN_LABELS.values()))


def _values_above_labels(lines: list[str]) -> bool:
    """A page that puts each amount above its label ("$80.00, Subtotal, $5.00, Shipping, $85.00, Total"): read
    downwards, every label would take the next label's amount. Seen as a label with no amount on its line or
    below it, but an amount alone right above it."""
    for index, line in enumerate(lines):
        if not _is_label(line) or _has_money(line) or _amount_after(lines, index):
            continue
        if FREE.fullmatch(_below(lines, index)):
            continue
        above = lines[index - 1] if index else ""
        if _has_money(above) and ONLY_AN_AMOUNT.fullmatch(above):
            return True
    return False


def _labelled_parts(lines: list[str]) -> dict[str, float]:
    """When a label appears more than once the largest amount wins: the safe pick for an item budget."""
    found: dict[str, float] = {}
    for index, line in enumerate(lines):
        if len(line) > LONGEST_BREAKDOWN_LINE:
            continue
        name = next((name for name, label in BREAKDOWN_LABELS.items() if label.match(line)), None)
        amount = _part_amount(lines, index, name) if name else None
        if amount is not None:
            found[name] = max(amount, found.get(name, 0.0))
    return found


def breakdown_from_text(lines: list[str], total_usd: float) -> dict[str, float]:
    """The items' subtotal, shipping and tax a checkout page shows, or {} when they can't be trusted. They
    count only when the subtotal is read and subtotal + shipping + tax (a missing one is $0) is the page's
    total to the cent; otherwise a misread line could pass an item budget or show the person a false price."""
    if _values_above_labels(lines):
        return {}
    found = _labelled_parts(lines)
    if "subtotal_usd" not in found:
        return {}
    if round(sum(found.values()) * 100) != round(total_usd * 100):
        return {}
    return found


def split_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]
