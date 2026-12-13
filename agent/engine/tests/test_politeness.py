"""The machine-wide politeness budget: one lookup per store per 10 min, one new store per 30 s when pacing."""

import asyncio

from everything_checkout.politeness import LOOKUP_GAP_S, STORE_GAP_S, VisitBudget


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def test_one_lookup_per_store_per_ten_minutes_shared_across_processes(tmp_path):
    clock = Clock()
    path = tmp_path / "visits.json"
    one, other = VisitBudget(path, clock=clock), VisitBudget(path, clock=clock)  # two processes, one file
    assert one.lookup_allowed("a.com") == (True, 0)
    one.record_lookup("a.com")
    allowed, left = other.lookup_allowed("a.com")
    assert not allowed and 0 < left <= LOOKUP_GAP_S
    assert other.lookup_allowed("b.com")[0]
    clock.now += LOOKUP_GAP_S + 1
    assert other.lookup_allowed("a.com")[0]


def test_new_store_pacing_machine_wide(tmp_path):
    clock = Clock()
    budget = VisitBudget(tmp_path / "visits.json", pacing=True, clock=clock)
    assert budget._new_store_wait("a.com") == 0  # first new store: the slot is taken
    budget.record_lookup("a.com")
    assert 0 < budget._new_store_wait("b.com") <= STORE_GAP_S  # another new store must wait
    assert budget._new_store_wait("a.com") == 0  # a store visited lately isn't new
    clock.now += STORE_GAP_S + 1
    assert budget._new_store_wait("b.com") == 0


def test_no_pacing_for_people(tmp_path):
    budget = VisitBudget(tmp_path / "visits.json", pacing=False)
    budget.record_lookup("a.com")
    assert asyncio.run(budget.pace_new_store("b.com")) == 0


def test_demo_paces_checkouts_but_not_lookups(tmp_path, monkeypatch):
    monkeypatch.setenv("EC_VISIT_PACING", "checkout")
    clock = Clock()
    path = tmp_path / "visits.json"
    demo, other = VisitBudget(path, clock=clock), VisitBudget(path, clock=clock)
    assert not demo.pacing and demo.pace_checkouts
    demo.record_lookup("a.com")
    assert demo._new_store_wait("b.com") == 0  # the price after a paste never waits
    assert demo._checkout_wait("a.com") == 0  # first new store checkout takes the slot
    assert 0 < other._checkout_wait("b.com") <= STORE_GAP_S  # machine-wide: another store's checkout waits
    assert demo._checkout_wait("a.com") == 0  # the same store again (option or address change) never waits
    clock.now += STORE_GAP_S + 1
    assert other._checkout_wait("b.com") == 0


def test_test_drivers_pace_both(monkeypatch, tmp_path):
    monkeypatch.setenv("EC_VISIT_PACING", "1")
    budget = VisitBudget(tmp_path / "visits.json")
    assert budget.pacing and budget.pace_checkouts
    monkeypatch.setenv("EC_VISIT_PACING", "0")
    people = VisitBudget(tmp_path / "visits.json")
    assert not people.pacing and not people.pace_checkouts
    assert asyncio.run(people.pace_checkout("z.com")) == 0


def test_two_shopify_stores_answering_429_put_all_shopify_at_rest(tmp_path):
    from everything_checkout.politeness import PLATFORM_REST_S, platform_rest_left, record_rate_limit

    clock = Clock()
    path = tmp_path / "visits.json"
    one, other = VisitBudget(path, clock=clock), VisitBudget(path, clock=clock)  # two processes
    assert record_rate_limit(one, "shopify", "darla.com") is False  # one store: that store only
    assert platform_rest_left(other, "shopify") == 0
    clock.now += 300
    assert record_rate_limit(other, "shopify", "sightglasscoffee.com") is True  # a second within 10 min
    assert platform_rest_left(one, "shopify") == PLATFORM_REST_S
    assert platform_rest_left(one, "woocommerce") == 0
    clock.now += PLATFORM_REST_S + 1
    assert platform_rest_left(one, "shopify") == 0


def test_two_429s_far_apart_are_not_ip_level(tmp_path):
    from everything_checkout.politeness import record_rate_limit

    clock = Clock()
    budget = VisitBudget(tmp_path / "visits.json", clock=clock)
    record_rate_limit(budget, "shopify", "a.com")
    clock.now += 900
    assert record_rate_limit(budget, "shopify", "b.com") is False


def test_the_budget_file_is_swapped_in_whole_and_pruned(tmp_path, monkeypatch):
    """Review round 2, A9: the shared file was written in place (a crash left half a file) and its 429 notes,
    rests and public new-store counts were never pruned."""
    import json
    import os as os_mod

    from everything_checkout import politeness as pol

    clock = [10_000.0]
    budget = pol.VisitBudget(tmp_path / "v.json", clock=lambda: clock[0])
    pol.record_rate_limit(budget, "shopify", "a.com")
    pol.public_new_store(budget, "shopify", "b.com", 5)
    with budget._state() as state:
        state["platform_rest"]["shopify"] = clock[0] + 10
    replaced = []
    real_replace = os_mod.replace
    monkeypatch.setattr(pol.os, "replace", lambda a, b: (replaced.append(b), real_replace(a, b)))
    clock[0] += 4000  # past the 10 min window, the hour and the rest
    budget.record_visit("c.com")
    data = json.loads((tmp_path / "v.json").read_text())
    assert replaced and not (tmp_path / "v.json.tmp").exists()
    assert data["rate_limited"] == {} and data["platform_rest"] == {} and data["public_new"] == {}
