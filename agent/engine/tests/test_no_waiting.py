"""Tomer, 2026-12-11: a visitor never waits on our per-store lookup budget. Lookups are cached on disk (10 min,
survives a restart); the owner's own tests have no per-store lookup budget or store spacing; public visitors get
3 lookups per store per 10 min; the random store skips stores that would make anyone wait or that another
process is visiting; a 403/429 back-off says so plainly. No browser, no store."""

import asyncio
import time

import pytest

from everything_checkout.config import Config
from everything_checkout.engine import runner as runner_mod
from everything_checkout.engine.models import Product, Variant
from everything_checkout.engine.runner import Engine, Refused
from everything_checkout.politeness import VisitBudget
from everything_checkout.widget import demo_pool

STORE = "s.example-store.com"


def _engine(tmp_path, calls):
    engine = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), store_gap_s=0)
    engine.budget = VisitBudget(tmp_path.parent / f"{tmp_path.name}-visits.json", pacing=False)

    def fake_lookup(url, recipe):
        calls.append(url)
        return Product(url, "shopify", "Mug", STORE, 1500, variants=[Variant("1", "D", 1500, True, {})],
                       image="https://cdn.example/mug.jpg")  # fmt: skip

    engine._lookup_sync = fake_lookup
    return engine


def test_lookups_are_cached_on_disk_across_a_restart(tmp_path):
    calls = []
    url = f"https://{STORE}/products/mug"
    first = asyncio.run(_engine(tmp_path, calls).lookup(url))
    again = asyncio.run(_engine(tmp_path, calls).lookup(url))  # a new engine: the service restarted
    assert calls == [url] and again.name == first.name and again.variants[0].id == "1"
    assert again.image == "https://cdn.example/mug.jpg"


def test_owner_lookups_have_no_per_store_budget(tmp_path):
    calls = []
    engine = _engine(tmp_path, calls)
    for n in range(6):
        asyncio.run(engine.lookup(f"https://{STORE}/products/item-{n}", unlimited=True))
    assert len(calls) == 6


def test_public_visitors_get_three_lookups_per_store_then_a_short_wait_or_the_wait_named(
    tmp_path, monkeypatch
):
    calls = []
    engine = _engine(tmp_path, calls)
    engine.lookup_limit = 3
    for n in range(3):
        asyncio.run(engine.lookup(f"https://{STORE}/products/item-{n}"))
    with pytest.raises(Refused, match=r"try again in \d+ min"):
        asyncio.run(engine.lookup(f"https://{STORE}/products/item-9"))  # 10 min away: not a short wait
    assert len(calls) == 3


def test_test_drivers_keep_one_lookup_per_store(tmp_path):
    calls = []
    engine = _engine(tmp_path, calls)
    asyncio.run(engine.lookup(f"https://{STORE}/products/a"))
    with pytest.raises(Refused, match="looked up a few minutes ago"):
        asyncio.run(engine.lookup(f"https://{STORE}/products/b"))


def test_back_off_is_said_plainly(tmp_path):
    engine = _engine(tmp_path, [])
    engine.recipes.back_off(STORE, 900, "429 on the lookup")
    with pytest.raises(Refused, match=r"^This store asked us to slow down; try again in 15 min$"):
        asyncio.run(engine.lookup(f"https://{STORE}/products/a"))


def test_owner_prestage_never_waits_on_store_spacing(tmp_path, monkeypatch):
    from tests.test_ladder import BUYER, fake

    engine = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}), store_gap_s=60)
    engine.browser = type("B", (), {"running": True, "forget_session": lambda self: asyncio.sleep(0),
                                    "start": lambda self: asyncio.sleep(0), "close": lambda self: asyncio.sleep(0)})()  # fmt: skip
    url = f"https://{STORE}/products/mug"
    engine._products[url] = (
        9e18,
        Product(url, "shopify", "Mug", STORE, 1500, variants=[Variant("1", "D", 1500)]),
    )
    monkeypatch.setattr(runner_mod, "METHODS", {"shopify": fake("shopify"), "legacy": fake("legacy")})
    engine._last_visit[STORE] = time.monotonic()  # just visited: a 60 s spacing would apply
    engine.no_store_spacing = True
    order = runner_mod.order_from(engine, {"url": url, "buyer": BUYER})
    started = time.monotonic()
    assert asyncio.run(engine._prestage(order)) is not None
    assert time.monotonic() - started < 5


def test_random_store_skips_stores_another_process_is_visiting(tmp_path):
    class Fake:
        recipes = None
        _last_visit: dict = {}
        store_gap_s = 10
        lookup_limit = 3
        budget = VisitBudget(tmp_path / "visits.json", pacing=False)

    engine = Fake()
    busy = demo_pool.domain(demo_pool.POOL[0])
    engine.budget.record_visit(busy)  # e.g. the regression run is on this store right now
    assert not demo_pool.usable(engine, demo_pool.POOL[0])
    assert demo_pool.usable(engine, demo_pool.POOL[1])
    assert demo_pool.domain(demo_pool.pick(engine)) != busy


def test_test_drivers_share_an_hour_long_lookup_cache(tmp_path, monkeypatch):
    """Shopify answered 429 to darla and sightglasscoffee after a day of tests (2026-12-11): test drivers keep
    lookup answers an hour, in one cache every process on the machine shares."""
    monkeypatch.setenv("EC_VISIT_PACING", "1")
    monkeypatch.setenv("EC_LOOKUP_CACHE_DIR", str(tmp_path / "shared"))
    calls = []
    url = f"https://{STORE}/products/mug"

    def driver(data_dir):
        engine = _engine(tmp_path / data_dir, calls)
        engine.budget = VisitBudget(tmp_path / "visits.json", pacing=True)
        engine.lookup_cache_s, engine.lookup_cache_dir = runner_mod.DRIVER_LOOKUP_CACHE_S, tmp_path / "shared"
        return engine

    first = driver("a")
    assert first.lookup_cache_s == 3600
    asyncio.run(first.lookup(url))
    second = driver("b")  # another process, another data dir: the same shared cache
    import json as json_mod

    path = second._cache_file(url)
    data = json_mod.loads(path.read_text())
    data["at"] -= 1800  # half an hour old: still fresh for a driver
    path.write_text(json_mod.dumps(data))
    asyncio.run(second.lookup(url))
    assert calls == [url]


def test_people_keep_ten_minutes(tmp_path):
    engine = _engine(tmp_path, [])
    assert engine.lookup_cache_s == 600 and engine.lookup_cache_dir is None
