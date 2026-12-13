import math
import pytest
from nf.guard import budget_for, check_price, assert_not_pay_button, PayButtonBlocked, is_pay_button
from nf.types import Budget


@pytest.mark.parametrize("days,target", [(0, 40), (1, 45), (2, 50), (4, 60), (5, 60), (30, 60), (-3, 40), (None, 40)])
def test_budget_for(days, target):
    b = budget_for(days)
    assert b.target == target and b.cap == 75


def test_check_price_within():
    v = check_price(32.0, budget_for(0))
    assert v.allowed and v.price == 32.0 and v.target == 40 and v.cap == 75


def test_check_price_boundary():
    assert check_price(40.0, budget_for(0)).allowed
    assert not check_price(40.01, budget_for(0)).allowed


def test_check_price_over_target():
    v = check_price(55, budget_for(0))
    assert not v.allowed and "budget" in v.reason


def test_hard_cap_never_exceeded_even_if_budget_lies():
    v = check_price(80, Budget(target=100, cap=200))
    assert not v.allowed and v.cap == 75 and v.target == 75
    assert check_price(75, Budget(target=100, cap=200)).allowed


@pytest.mark.parametrize("bad", [None, "abc", -1, float("nan")])
def test_unreadable_price_blocked(bad):
    assert not check_price(bad, budget_for(0)).allowed


def test_string_price_ok():
    assert check_price("39.99", budget_for(0)).allowed


@pytest.mark.parametrize("label", ["Pay", "Pay now", "PAY $32.00", "Place order", "Place your order", "Complete purchase",
                                   "Buy now", "Confirm and pay", "Submit order", "Pay with PayPal", " pay  "])
def test_pay_buttons_blocked(label):
    with pytest.raises(PayButtonBlocked):
        assert_not_pay_button(label)


@pytest.mark.parametrize("label", ["Continue to payment", "Continue to shipping", "Add to cart", "Checkout",
                                   "Continue", "Payment method", "Apply"])
def test_safe_buttons_allowed(label):
    assert not is_pay_button(label)
    assert_not_pay_button(label)
