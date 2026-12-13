"""Fraud, velocity and politeness limits for the widget (PRD-widget R6, R9). In memory for the local build.

Checked before a purchase starts (`check_purchase`) and before a pre-stage (`check_prestage`); outcomes are
recorded with `record`. Keys: card = the vault's keyed fingerprint (never the number), device = widget
session id plus IP, host = host key. "Unclear" outcomes count as failures and are never retried.
"""

import time
from collections import defaultdict

from everything_checkout.guard.limits import Window

DAY, HOUR = 86_400, 3_600
DEFAULTS = {
    "card_per_day": 3, "card_declines_to_block": 3, "card_block_s": DAY,
    "device_per_day": 5, "device_failures_to_block": 3, "device_cards_to_block": 3, "device_block_s": HOUR,
    "host_per_day": 50, "host_cents_per_day": 250_000,
    "prestage_per_device_10min": 10, "prestage_per_host_10min": 200, "prestage_per_store_10min": 6,
}  # fmt: skip
# Public site (findings 19, 2026-12-13): at most 3 background checkouts per store per 10 minutes, across all
# visitors; the owner's own tests keep their higher limits (app.py OWNER_FRAUD).
SUCCESS, DECLINED, FAILED, UNCLEAR = "success", "declined", "failed", "unclear"


def wait_words(seconds: int) -> str:
    """ "40 s", "4 min"."""
    seconds = max(1, int(seconds))
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 2 * 3600:
        return f"{(seconds + 59) // 60} min"
    return f"{(seconds + 3599) // 3600} h"


class LimitHit(Exception):
    """Why this purchase or pre-stage may not go ahead. Safe to show; says nothing about the card."""


class Fraud:
    def __init__(self, clock=time.time, limits: dict | None = None):
        self.clock = clock
        self.base = {**DEFAULTS, **(limits or {})}
        self._purchases: dict[str, list[float]] = defaultdict(list)
        self._amounts: dict[str, list[tuple[float, int]]] = defaultdict(list)
        self._failures: dict[str, list[float]] = defaultdict(list)
        self._cards_seen: dict[str, dict[str, float]] = defaultdict(dict)
        self._blocked: dict[str, float] = {}
        self._prestage: dict[str, Window] = {}

    def _limits(self, host_limits: dict | None) -> dict:
        return {**self.base, **(host_limits or {})}

    def _recent(self, events: list[float], seconds: float) -> list[float]:
        cutoff = self.clock() - seconds
        events[:] = [t for t in events if t > cutoff]
        return events

    def _blocked_now(self, key: str) -> bool:
        until = self._blocked.get(key, 0)
        if until and until <= self.clock():
            self._blocked.pop(key, None)
        return self._blocked.get(key, 0) > self.clock()

    def check_purchase(self, card: str, device: str, host: str, amount_cents: int, host_limits=None) -> None:
        """Every refusal names the limit and the wait (Tomer, 2026-12-11)."""
        lim = self._limits(host_limits)
        now = self.clock()
        for key in ("card:" + card, "device:" + device):
            if self._blocked_now(key):
                wait = wait_words(self._blocked[key] - now)
                raise LimitHit(
                    f"This {key.split(':')[0]} is paused after repeated failures; try again in {wait}"
                )
        for kind, key, limit in (
            ("card", "card:" + card, lim["card_per_day"]),
            ("device", "device:" + device, lim["device_per_day"]),
            ("site", "host:" + host, lim["host_per_day"]),
        ):
            recent = self._recent(self._purchases[key], DAY)
            if len(recent) >= limit:
                wait = wait_words(min(recent) + DAY - now)
                raise LimitHit(
                    f"This {kind} reached its limit of {limit} runs in 24 hours; try again in {wait}"
                )
        amounts = [(t, c) for t, c in self._amounts["host:" + host] if t > now - DAY]
        if sum(c for _t, c in amounts) + amount_cents > lim["host_cents_per_day"]:
            wait = wait_words(min(t for t, _c in amounts) + DAY - now) if amounts else "24 h"
            raise LimitHit(
                f"This site reached its spending limit of ${lim['host_cents_per_day'] / 100:,.0f} in 24 hours; try again in {wait}"
            )
        seen = self._cards_seen["device:" + device]
        for old in [c for c, t in seen.items() if t <= now - HOUR]:
            del seen[old]
        seen[card] = now
        if len(seen) >= lim["device_cards_to_block"]:  # card testing: the 3rd different card in an hour
            self._blocked["device:" + device] = now + lim["device_block_s"]
            raise LimitHit(
                f"Too many different cards from this device ({lim['device_cards_to_block']} in an hour); "
                f"paused, try again in {wait_words(lim['device_block_s'])}"
            )

    def record(
        self, outcome: str, card: str, device: str, host: str, amount_cents: int, host_limits=None
    ) -> None:
        lim = self._limits(host_limits)
        now = self.clock()
        if outcome == SUCCESS:
            for key in ("card:" + card, "device:" + device, "host:" + host):
                self._purchases[key].append(now)
            self._amounts["host:" + host].append((now, amount_cents))
            return
        if outcome not in (DECLINED, FAILED, UNCLEAR):
            return
        card_failures = self._recent(self._failures["card:" + card], DAY)
        card_failures.append(now)
        if len(card_failures) >= lim["card_declines_to_block"]:
            self._blocked["card:" + card] = now + lim["card_block_s"]
        device_failures = self._recent(self._failures["device:" + device], HOUR)
        device_failures.append(now)
        if len(device_failures) >= lim["device_failures_to_block"]:
            self._blocked["device:" + device] = now + lim["device_block_s"]

    def check_prestage(self, device: str, host: str, store: str, host_limits=None) -> None:
        """R9: background checkouts are limited per device, per host and per store across all hosts."""
        lim = self._limits(host_limits)
        for kind, key, count in (
            ("device", device, lim["prestage_per_device_10min"]),
            ("host", host, lim["prestage_per_host_10min"]),
            ("store", store, lim["prestage_per_store_10min"]),
        ):
            window = self._prestage.setdefault(f"{kind}:{count}", Window(count, 600, clock=self.clock))
            if not window.allow(key):
                wait = wait_words(window.retry_after(key))
                raise LimitHit(
                    f"Too many shipping and tax checks for this {kind} in 10 minutes; try again in {wait}"
                )
