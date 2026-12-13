"""The reliability gate's politeness and report logic (tools/reliability/gate.py). No browser, no network."""

import importlib.util
import json
from pathlib import Path

import pytest

GATE_PATH = Path(__file__).resolve().parents[1] / "tools" / "reliability" / "gate.py"
spec = importlib.util.spec_from_file_location("reliability_gate", GATE_PATH)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def test_same_store_waits_ten_minutes_and_any_store_waits_the_gap(tmp_path):
    now = [1000.0]
    waited = []
    visits = gate.Visits(tmp_path / "visits.json")
    visits.mark("a.com", clock=lambda: now[0])

    def sleep(seconds):
        waited.append(seconds)
        now[0] += seconds

    visits.wait_for("b.com", 45, say=lambda _: None, clock=lambda: now[0], sleep=sleep)
    assert sum(waited) == pytest.approx(45)
    waited.clear()
    visits.wait_for("a.com", 45, say=lambda _: None, clock=lambda: now[0], sleep=sleep)
    assert now[0] >= 1000 + gate.MIN_SAME_STORE_S


def test_visits_survive_a_new_round(tmp_path):
    gate.Visits(tmp_path / "v.json").mark("a.com", clock=lambda: 5.0)
    again = gate.Visits(tmp_path / "v.json")
    assert again.seen == {"a.com": 5.0} and again.last_any == 5.0


def test_store_list_from_markdown_and_json(tmp_path):
    md = tmp_path / "s.md"
    md.write_text(
        "| Store | Platform | Product link | Source |\n|---|---|---|---|\n"
        "| shopa | shopify | https://a.com/products/x?variant=1 | gate |\n| no link | x | none | y |\n"
    )
    assert gate.read_stores(md) == [
        {"name": "shopa", "platform": "shopify", "url": "https://a.com/products/x?variant=1", "note": "gate"}
    ]
    js = tmp_path / "s.json"
    js.write_text(json.dumps({"stores": [{"name": "b", "url": "https://b.com/p"}]}))
    assert gate.read_stores(js)[0]["name"] == "b"


def test_the_regression_list_parses_and_never_holds_the_milestone_store():
    stores = gate.read_stores(Path(__file__).resolve().parents[1] / "docs" / "regression-stores.md")
    assert len(stores) >= 10
    assert all(gate.host_of(s["url"]) not in gate.NEVER_VISIT for s in stores)


def test_blocked_reads_walls_but_not_passes():
    assert gate.blocked({"passed": False, "reason": "the store answered 429 to products.json"})
    assert gate.blocked({"passed": False, "reason": "Cloudflare security verification"})
    assert not gate.blocked({"passed": True, "reason": ""})
    assert not gate.blocked({"passed": False, "reason": "no card boxes"})


def test_reserved_ports_are_refused():
    for port in (8787, 8788, 8790, 8890):
        with pytest.raises(SystemExit):
            gate.NewPage(port)


def _r(engine, store, passed, total=None, card=None, reason=""):
    return {"engine": engine, "store": store, "platform": "shopify", "passed": passed, "total_ms": total,
            "card_ms": card, "reason": reason, "round": "2026-12-11 03:00 UTC", "blocked": False}  # fmt: skip


def test_side_by_side_report_names_old_passes_the_new_engine_misses():
    old = [
        _r("old", "a", True, 30000, 40000),
        _r("old", "b", True, 20000, 25000),
        _r("old", "c", False, reason="x"),
    ]
    new = [
        _r("new", "a", True, 6000, 9000),
        _r("new", "b", False, reason="no boxes"),
        _r("new", "c", True, 5000, 7000),
    ]
    text = gate.render("Gate", old, new)
    assert "| old | 3 | 2 | 67% | 25.0 s | 32.5 s |" in text
    assert "| new | 3 | 2 | 67% | 5.5 s | 8.0 s |" in text
    assert "Old passes, new fails (port the missing handling): b." in text
    assert "The new engine passed 1 of them." in text


def test_report_is_appended_with_its_date(tmp_path):
    path = tmp_path / "r.md"
    path.write_text("# Reliability\n")
    gate.append_report(gate.render("Regression: new engine", [], [_r("new", "a", True, 6000, 9000)]), path)
    text = path.read_text()
    assert text.startswith("# Reliability\n\n## Regression: new engine (2026-12-11 03:00 UTC)")
    assert "Runs 1, passed 1 (100%)" in text


def test_method_and_verdict_per_store():
    new = _r("new", "a", True, 6000, 9000) | {"methods": ["tier1", "generic"]}
    assert gate.method(new) == "generic (after tier1)"
    assert gate.verdict(_r("old", "a", True, 30000, 40000), new) == "beats (4.4x faster)"
    assert gate.verdict(_r("old", "a", True, 3000, 4000), new) == "matches"
    assert gate.verdict(_r("old", "a", True, 3000, 4000), _r("new", "a", False)) == "not yet"
    assert gate.verdict(_r("old", "a", False), new) == "beats (old fails)"


def test_a_store_that_blocked_rests_for_a_day(tmp_path):
    path = tmp_path / "results.jsonl"
    rows = [
        {"url": "https://www.a.com/p", "at": "2026-12-11T02:00:00+00:00", "passed": False, "reason": "429"},
        {"url": "https://b.com/p", "at": "2026-12-11T02:00:00+00:00", "passed": True, "reason": ""},
        {"url": "https://c.com/p", "at": "2026-12-09T02:00:00+00:00", "passed": False, "reason": "403"},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows))
    now = gate.dt.datetime.fromisoformat("2026-12-11T03:00:00+00:00").timestamp()
    assert gate.recently_blocked(path, now) == {"a.com"}


def test_a_store_with_a_403_or_429_in_its_recipe_is_skipped(tmp_path):
    (tmp_path / "popchart.co.json").write_text(
        '{"blocked_until": 2000, "blocked_why": "429", "updated": 1000}'
    )
    (tmp_path / "old.com.json").write_text('{"blocked_until": 1100, "blocked_why": "429", "updated": 1000}')
    (tmp_path / "www.a.com.json").write_text('{"lookup": "products.json", "updated": 1000}')
    (tmp_path / "www.b.com.json").write_text('{"last_status": 403, "updated": 1000}')
    assert gate.recipe_blocked([tmp_path], now=1500) == {"popchart.co", "b.com"}
    assert gate.recipe_blocked([tmp_path], now=1000 + 25 * 3600) == set()


def test_section_rows_and_missing_links(tmp_path):
    md = tmp_path / "s.md"
    md.write_text(
        "| Store | Platform | Product link | Note |\n|---|---|---|---|\n| a | shopify | https://a.com/p | x |\n\n"
        "## Confirmation set\n\n| Store | Platform | Product link | Note |\n|---|---|---|---|\n"
        "| b | wix | https://b.com/product-page/p | fresh |\n| a2 | shopify | https://a.com/p | dup |\n"
        "| c | woocommerce | | needs a link |\n\n## Other\n\n| d | x | https://d.com/p | y |\n"
    )
    assert [s["name"] for s in gate.read_stores(md, "Confirmation set")] == ["b", "a2"]
    assert [s["name"] for s in gate.read_stores(md)] == ["a", "b", "d"]  # one row per store
    assert gate.missing_links(md, "Confirmation set") == [
        {"name": "c", "platform": "woocommerce", "note": "needs a link"}
    ]


def test_plan_spaces_visits_and_skips_resting_stores(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "DATA", tmp_path)
    monkeypatch.setattr(gate, "RECIPE_DIRS", ())
    monkeypatch.setattr(gate, "recipe_blocked", lambda dirs=(), now=None: set())
    monkeypatch.setenv("EC_POLITENESS_FILE", str(tmp_path / "budget.json"))
    (tmp_path / "results.jsonl").write_text(
        json.dumps(
            {"url": "https://c.com/p", "at": "2026-12-11T02:00:00+00:00", "passed": False, "reason": "429"}
        )
    )
    stores = [{"name": n, "platform": "shopify", "url": f"https://{n}.com/p"} for n in ("a", "b", "c")]
    now = gate.dt.datetime.fromisoformat("2026-12-11T03:00:00+00:00").timestamp()
    steps = gate.plan(["old", "new"], stores, 60, now=now)
    runs = [s for s in steps if "skip" not in s]
    assert [s["store"] for s in steps if "skip" in s] == ["c", "c"]
    assert all(b["start"] - a["start"] >= 60 for a, b in zip(runs, runs[1:], strict=False))
    a_old, a_new = runs[0], runs[2]
    assert a_new["start"] - a_old["start"] >= gate.MIN_SAME_STORE_S


def test_shared_checkout_hosts_keep_each_sellers_link(tmp_path):
    md = tmp_path / "s.md"
    md.write_text(
        "| Store | Platform | Product link | Note |\n|---|---|---|---|\n"
        "| a | stripe-hosted | https://buy.stripe.com/aaa | x |\n| b | stripe-hosted | https://buy.stripe.com/bbb | y |\n"
        "| c | shopify | https://c.com/products/1 | z |\n| c2 | shopify | https://c.com/products/2 | dup |\n"
    )
    assert [s["name"] for s in gate.read_stores(md)] == ["a", "b", "c"]


def test_times_are_also_shown_without_the_engines_pacing():
    paced = _r("new", "a", True, 20000, 30000) | {"pacing_ms": 15000}
    assert gate._row(paced)[1:3] == ["20.0 s (5.0 s excl. pacing)", "30.0 s (15.0 s excl. pacing)"]
    text = gate.render("Regression", [], [paced, _r("new", "b", True, 6000, 8000)])
    assert "Without the engine's politeness waits: median full price 5.5 s, median card in 11.5 s." in text


def test_driver_reads_the_engines_pacing_notes():
    import importlib.util

    path = GATE_PATH.parent / "new_engine_dry.py"
    spec = importlib.util.spec_from_file_location("new_engine_dry", path)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    events = [
        {"type": "pacing", "seconds": 4},
        {"type": "note", "text": "waiting 2.5 s so the store isn't asked too often"},
        {"type": "pacing", "run": "r", "seconds": 20},
        {"type": "note", "text": "waited 20 s: stores are spaced out on this machine"},
        {"type": "note", "text": "prefill missed country"},
    ]
    assert driver.pacing_ms(events) == 26500


def test_a_store_still_spaced_is_passed_over_for_a_ready_one_and_every_rule_holds(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "DATA", tmp_path)
    monkeypatch.setattr(gate, "recipe_blocked", lambda dirs=(), now=None: set())
    monkeypatch.setenv("EC_POLITENESS_FILE", str(tmp_path / "budget.json"))
    now = 1_000_000.0
    # a.com was visited 5 minutes ago (25 more to wait); b.com and c.com are ready.
    (tmp_path / "visits.json").write_text(json.dumps({"a.com": now - 300}))
    stores = [{"name": n, "platform": "shopify", "url": f"https://{n}.com/p"} for n in ("a", "b", "c")]
    steps = gate.plan(["new"], stores, 60, now=now)
    assert [s["store"] for s in steps] == ["b", "c", "a"]  # a comes back when its 30 minutes are up
    starts = [s["start"] for s in steps]
    assert all(b - a >= 60 for a, b in zip(starts, starts[1:], strict=False))
    assert steps[-1]["start"] >= now - 300 + gate.MIN_SAME_STORE_S


def test_pick_next_keeps_the_list_order_when_all_are_ready_and_honours_the_lookup_budget():
    stores = [{"url": f"https://{n}.com/p"} for n in ("a", "b")]
    assert gate.pick_next(stores, {}, 0.0, 60, {}, 1000.0) == (0, 1000.0)
    index, start = gate.pick_next(stores, {}, 0.0, 60, {"a.com": 900.0}, 1000.0)  # a was looked up 100 s ago
    assert index == 1 and start == 1000.0


def _stores(platform, n, prefix):
    return [
        {"name": f"{prefix}{i}", "platform": platform, "url": f"https://{prefix}{i}.com/p"} for i in range(n)
    ]


def test_rotation_quotas_follow_the_list_and_skip_stores_seen_this_week(monkeypatch):
    monkeypatch.setattr(
        gate, "SHOPIFY_PER_BATCH", 1000
    )  # the proportions themselves (the cap has its own test)
    stores = _stores("shopify", 80, "s") + _stores("woocommerce", 40, "w") + _stores("wix", 15, "x")
    now = 1_000_000_000.0
    seen = {"s0.com": now - 3 * 86400, "s1.com": now - 8 * 86400}  # s0 this week; s1 last visited 8 days ago
    picked = gate.rotation_pick(stores, 40, seen, now)
    by = {}
    for store in picked:
        by[store["platform"]] = by.get(store["platform"], 0) + 1
    assert len(picked) == 40 and by == {"shopify": 24, "woocommerce": 12, "wix": 4}
    names = [s["name"] for s in picked]
    assert "s0" not in names  # visited 3 days ago
    assert "s1" not in names and "s24" in names  # never-visited stores come before the one seen 8 days ago


def test_rotation_tops_up_from_platforms_that_still_have_stores(monkeypatch):
    monkeypatch.setattr(gate, "SHOPIFY_PER_BATCH", 1000)
    stores = _stores("shopify", 10, "s") + _stores("ecwid", 10, "e")
    now = 1_000_000_000.0
    seen = {f"e{i}.com": now - 86400 for i in range(9)}  # 9 of 10 ecwid stores seen yesterday
    picked = gate.rotation_pick(stores, 10, seen, now)
    assert len(picked) == 10 and sum(s["platform"] == "ecwid" for s in picked) == 1


def test_rotation_cap_limits_a_platform_and_gives_its_slots_to_the_others():
    stores = _stores("shopify", 110, "s") + _stores("bigcommerce", 20, "b") + _stores("wix", 17, "x")
    now = 1_000_000_000.0
    picked = gate.rotation_pick(stores, 10, {}, now, caps=gate.parse_caps(["shopify=4", "wix=3"]))
    by = {}
    for store in picked:
        by[store["platform"]] = by.get(store["platform"], 0) + 1
    # Shopify never more than SHOPIFY_PER_BATCH (2), even when asked for 4 (rotation 2026-12-13: two 429s in
    # one batch); wix held at 3; the rest goes to bigcommerce
    assert len(picked) == 10 and by == {"shopify": 2, "bigcommerce": 5, "wix": 3}
    default = gate.rotation_pick(stores, 10, {}, now)
    assert sum(s["platform"] == "shopify" for s in default) == 2  # the default cap
    assert len(gate.rotation_pick(stores, 10, {}, now, caps={"shopify": 1})) == 10
    only_shopify = gate.rotation_pick(_stores("shopify", 20, "s"), 10, {}, now)
    assert len(only_shopify) == 2  # nothing else to fill with: a smaller run, never more Shopify


def test_shopify_stores_in_a_batch_are_spaced_further_apart():
    shop, other = (
        {"url": "https://s.com/p", "platform": "shopify"},
        {"url": "https://w.com/p", "platform": "wix"},
    )
    now = 1_000_000_000.0
    assert (
        gate.ready_at(shop, {}, now - 100, 60, {}, now, last_shopify=now - 60)
        == now - 60 + gate.SHOPIFY_GAP_S
    )
    assert (
        gate.ready_at(other, {}, now - 100, 60, {}, now, last_shopify=now - 60) == now
    )  # others: --gap only
    assert gate.SHOPIFY_GAP_S >= 600  # wider than Shopify's 10-minute window for two 429s
    index, _start = gate.pick_next([shop, other], {}, now - 100, 60, {}, now, last_shopify=now - 60)
    assert index == 1  # the ready wix store goes first; the Shopify one waits its turn


def test_parse_caps():
    assert gate.parse_caps(["Shopify=4", "wix=2,ecwid=1"]) == {"shopify": 4, "wix": 2, "ecwid": 1}
    assert gate.parse_caps([]) == {}
    for bad in (["shopify"], ["shopify=x"], ["=3"]):
        with pytest.raises(ValueError):
            gate.parse_caps(bad)


def test_a_week_of_rotations_never_repeats_a_store_within_seven_days():
    stores = _stores("shopify", 80, "s") + _stores("woocommerce", 40, "w") + _stores("bigcommerce", 20, "b")
    seen, now, days_seen = {}, 1_000_000_000.0, {}
    for day in range(10):
        for store in gate.rotation_pick(stores, 40, seen, now + day * 86400):
            host = gate.host_of(store["url"])
            assert host not in days_seen or day - days_seen[host] >= 7
            days_seen[host], seen[host] = day, now + day * 86400


def test_pass_rates_last_run_per_store_by_platform(tmp_path):
    path = tmp_path / "r.jsonl"
    rows = [
        {"engine": "new", "label": "rotation", "url": "https://a.com/p", "platform": "shopify", "passed": False, "at": "2026-12-10T01:00:00+00:00"},
        {"engine": "new", "label": "rotation", "url": "https://a.com/p", "platform": "shopify", "passed": True, "at": "2026-12-11T01:00:00+00:00"},
        {"engine": "new", "label": "rotation", "url": "https://b.com/p", "platform": "wix", "passed": False, "at": "2026-12-11T01:00:00+00:00"},
        {"engine": "old", "label": "rotation", "url": "https://c.com/p", "platform": "wix", "passed": True, "at": "2026-12-11T01:00:00+00:00"},
        {"engine": "new", "label": "rotation", "url": "https://d.com/p", "platform": "wix", "passed": True, "at": "2026-11-01T01:00:00+00:00"},
    ]  # fmt: skip
    path.write_text("\n".join(json.dumps(r) for r in rows))
    since = gate.dt.datetime.fromisoformat("2026-12-05T00:00:00+00:00").timestamp()
    rates = gate.pass_rates("rotation", since, path)
    assert rates == {"shopify": (1, 1), "wix": (1, 0)}
    text = gate.render_rates(rates)
    assert "| shopify | 1 | 1 | 100% |" in text and "| all | 2 | 1 | 50% |" in text


def test_sold_out_is_store_side_and_left_out_of_pass_rates(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "new_engine_dry_sold", GATE_PATH.parent / "new_engine_dry.py"
    )
    dry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dry)
    assert dry.sold_out({"variants": [{"available": False}, {"available": False}]})
    assert not dry.sold_out({"variants": [{"available": False}, {"available": True}]})
    assert not dry.sold_out({"variants": []})
    path = tmp_path / "r.jsonl"
    rows = [
        {"engine": "new", "label": "rotation", "url": "https://a.com/p", "platform": "shopify", "passed": False,
         "store_side": True, "reason": dry.SOLD_OUT, "at": "2026-12-13T01:00:00+00:00"},
        {"engine": "new", "label": "rotation", "url": "https://b.com/p", "platform": "shopify", "passed": True,
         "at": "2026-12-13T01:00:00+00:00"},
    ]  # fmt: skip
    path.write_text("\n".join(json.dumps(r) for r in rows))
    since = gate.dt.datetime.fromisoformat("2026-12-12T00:00:00+00:00").timestamp()
    assert gate.pass_rates("rotation", since, path) == {"shopify": (1, 1)}


def test_one_gate_run_at_a_time(tmp_path):
    first = gate.run_lock(tmp_path / "gate.lock")
    assert first is not None and gate.run_lock(tmp_path / "gate.lock") is None  # a second run skips
    first.close()
    assert gate.run_lock(tmp_path / "gate.lock") is not None


def test_the_gate_page_imports_its_own_tree_not_the_shared_install(monkeypatch):
    """A rotation from wt-run must test wt-run's code: its src first on PYTHONPATH, whatever the shell had."""
    monkeypatch.setenv("PYTHONPATH", "/home/someone/ec/repo/products/everything_checkout/src")
    env = gate.NewPage().page_env()
    first = env["PYTHONPATH"].split(":")[0]
    assert first == str(gate.PRODUCT / "src") and env["EC_PORT"] == str(gate.NEW_PORT)
    assert gate.own_code_env({"PYTHONPATH": ""}, gate.Path("/tmp/wt"))["PYTHONPATH"] == "/tmp/wt/src"


def test_a_stopped_gate_cleans_up_its_page_server():
    import inspect

    source = inspect.getsource(gate.main)
    assert "signal.SIGTERM" in source and "sys.exit" in source  # finally blocks (NewPage.__exit__) run
