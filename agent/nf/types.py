"""Shared types for Never Forget (contract: nf/INTERFACES.md)."""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from datetime import date


@dataclass
class Trigger:
    friend_name: str
    source: str            # "dm" | "group" | "real" | "panel"
    text: str
    birthday: date
    days_late: int
    chat_id: int | None = None


@dataclass
class Evidence:
    quote: str
    date: str
    sender: str
    kind: str
    msg_id: int
    gift_angle: str

    @classmethod
    def from_dict(cls, d: dict) -> "Evidence":
        return cls(quote=d.get("quote", ""), date=str(d.get("date", "")), sender=d.get("sender", ""),
                   kind=d.get("kind", ""), msg_id=int(d.get("msg_id") or 0), gift_angle=d.get("gift_angle", ""))


@dataclass
class Budget:
    target: float
    cap: float


@dataclass
class Option:
    title: str
    price: float
    currency: str
    store: str
    url: str
    image: str
    evidence: Evidence
    notte_session_id: str | None = None


@dataclass
class Receipt:
    option: Option
    total: float
    shipping: float
    tax: float
    status: str            # "paid_test_mode" | "held_over_budget" | "skipped"
    proof: dict = field(default_factory=dict)


@dataclass
class Verdict:
    allowed: bool
    reason: str
    price: float
    target: float
    cap: float


def to_dict(obj) -> dict:
    return asdict(obj)
