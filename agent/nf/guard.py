"""Money and safety guard. Every check is a traceroot span with its inputs and verdict.

budget_for(days_late) -> Budget
check_price(price, budget) -> Verdict(allowed, reason, price, target, cap)
assert_not_pay_button(label)  raises PayButtonBlocked for Pay / Place order / ...
"""
from __future__ import annotations
import re
from functools import lru_cache
from pathlib import Path

import yaml

from nf.types import Budget, Verdict
from nf import tracing

RULES_PATH = Path(__file__).with_name("rules.yaml")


class PayButtonBlocked(RuntimeError):
    pass


# Money values saved from the /rules page override nf/rules.yaml (kept outside the repo so a redeploy keeps them).
OVERRIDE_PATH = Path.home() / "hack-settings" / "rules.yaml"


def _mtimes():
    return tuple(p.stat().st_mtime if p.exists() else 0 for p in (RULES_PATH, OVERRIDE_PATH))


@lru_cache(maxsize=4)
def _load(_mt) -> dict:
    r = yaml.safe_load(RULES_PATH.read_text())
    if OVERRIDE_PATH.exists():
        o = yaml.safe_load(OVERRIDE_PATH.read_text()) or {}
        r["money"].update({k: v for k, v in (o.get("money") or {}).items() if k in r["money"]})
    return r


def rules() -> dict:
    """Reloaded whenever nf/rules.yaml or the saved override changes."""
    return _load(_mtimes())


def _money() -> dict:
    return rules()["money"]


def budget_for(days_late: int) -> Budget:
    m = _money()
    d = max(0, int(days_late or 0))
    with tracing.span("guard.budget_for", days_late=d, rules=m) as sp:
        target = float(m["target_on_time"]) if d == 0 else min(
            float(m["target_on_time"]) + float(m["late_step_per_day"]) * d, float(m["late_max"]))
        cap = float(m["hard_cap"])
        target = min(target, cap)  # the target can never exceed the hard cap
        b = Budget(target=target, cap=cap)
        sp.output({"target": b.target, "cap": b.cap})
        return b


def check_price(price, budget: Budget, what: str = "item") -> Verdict:
    """allowed iff price <= budget.target (and never above hard cap). `what` labels the check in the trace
    (e.g. 'search_result', 'checkout_total')."""
    hard_cap = float(_money()["hard_cap"])
    cap = min(float(budget.cap), hard_cap)
    target = min(float(budget.target), cap)
    with tracing.span("guard.check_price", kind="tool", price=price, target=target, cap=cap, what=what) as sp:
        try:
            p = float(price)
        except (TypeError, ValueError):
            p = None
        if p is None or p != p or p < 0:
            v = Verdict(False, f"unreadable price {price!r}: blocked", float("nan") if p is None else p, target, cap)
        elif p > cap:
            v = Verdict(False, f"${p:.2f} is over the hard cap ${cap:.2f}: blocked", p, target, cap)
        elif p > target:
            v = Verdict(False, f"${p:.2f} is over the budget ${target:.2f}: blocked", p, target, cap)
        else:
            v = Verdict(True, f"${p:.2f} is within the budget ${target:.2f} (hard cap ${cap:.2f})", p, target, cap)
        sp.output({"allowed": v.allowed, "reason": v.reason, "price": v.price, "target": target, "cap": cap})
        return v


def is_pay_button(label: str) -> bool:
    text = " ".join((label or "").split()).lower()
    return any(re.search(p, text, re.I) for p in rules()["forbidden_button_patterns"])


def assert_not_pay_button(label: str) -> None:
    """Raise PayButtonBlocked if the label is a Pay / Place order / Complete purchase style button."""
    blocked = is_pay_button(label)
    with tracing.span("guard.assert_not_pay_button", kind="tool", label=label) as sp:
        sp.output({"blocked": blocked})
        if blocked:
            raise PayButtonBlocked(f"refused to press {label!r}: never press Pay (rules.yaml never.press_pay)")
