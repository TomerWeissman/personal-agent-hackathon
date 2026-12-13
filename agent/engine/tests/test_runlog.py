"""The demo's run log, problem reports and bin/demo_bugs.py: every run's end is one JSON line with no buyer data;
reports need the session and owner mode. No browser, no store."""

import importlib.util
import json
from pathlib import Path

from fastapi.testclient import TestClient

from everything_checkout.widget.app import WidgetConfig, create_widget_app
from everything_checkout.widget.runlog import RunLog
from tests.test_demo_widget import BASE, OptionEngine

SECRETS = ["ana@shop.co", "Ana Buyer", "100 N Main St", "62701"]


def _feed(log, events):
    return [line for line in (log.feed(e) for e in events) if line]


def test_a_failed_and_a_good_run_are_logged_without_buyer_data(tmp_path):
    log = RunLog(tmp_path / "runs.jsonl")
    log.frames_seen = lambda: True
    log.begin(
        "shop.example-store.com",
        "shopify",
        "https://shop.example-store.com/products/mug?ref=x&email=a",
        SECRETS,
    )
    lines = _feed(log, [
        {"type": "phase", "phase": "staging", "run": "r1"},
        {"type": "stage", "name": "open checkout", "status": "done", "ms": 2100, "run": "r1"},
        {"type": "prices", "run": "r1", "method": "shopify", "prices": {}},
        {"type": "stage", "name": "card fields ready", "status": "failed", "ms": 12000, "run": "r1"},
        {"type": "error", "run": "r1", "where": "prestage",
         "message": "the card fields didn't load for Ana Buyer at 100 N Main St, ana@shop.co"},
        {"type": "phase", "phase": "staging", "run": "r2"},
        {"type": "ready", "run": "r2", "method": "shopify"},
        {"type": "phase", "phase": "paying", "run": "r3"},
        {"type": "stage", "name": "type card", "status": "done", "ms": 850, "run": "r3"},
        {"type": "outcome", "status": "dry_run_ok", "message": "Dry run: stopped right before Place order"},
    ])  # fmt: skip
    assert [(line["run"], line["kind"], line["result"]) for line in lines] == [
        ("r1", "prestage", "failed"), ("r2", "prestage", "ok"), ("r3", "pay", "ok")]  # fmt: skip
    first = lines[0]
    assert first["method"] == "shopify" and first["stage"] == "card fields ready"
    assert first["stages_ms"] == {"open checkout": 2100, "card fields ready": 12000}
    assert first["link"] == "shop.example-store.com/products/mug" and first["live_view_frames"] is True
    written = (tmp_path / "runs.jsonl").read_text()
    assert len(written.splitlines()) == 3
    for secret in SECRETS + ["?ref", "email=a", "4242"]:
        assert secret not in written


def _owner_client(tmp_path, owner="1"):
    env = {"EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "demo",
           "EC_WIDGET_PORT": "8898", "EC_WIDGET_PUBLIC_URL": BASE, "EC_WIDGET_TRUST_FORWARDED": "0",
           "EC_DEMO_OWNER": owner}  # fmt: skip
    app = create_widget_app(WidgetConfig.from_env(env), engine=OptionEngine())
    return TestClient(app, base_url=BASE, client=("127.0.0.1", 50000))


def _headers(client):
    page = client.get("/")
    token = page.text.split('name="ec-csrf" content="', 1)[1].split('"', 1)[0]
    return page, {"X-EC-CSRF": token, "Origin": BASE}


def test_report_a_problem_owner_only_with_the_session(tmp_path):
    client = _owner_client(tmp_path)
    page, headers = _headers(client)
    assert '<div id="report" >' in page.text  # shown to the owner
    assert client.post("/api/report", json={"note": "x"}, headers={"Origin": BASE}).status_code == 403
    ok = client.post("/api/report", json={"note": "the price  never  came for ana@shop.co"}, headers=headers)
    assert ok.status_code == 200
    saved = json.loads((tmp_path / "reports.jsonl").read_text().splitlines()[0])
    assert saved["note"].startswith("the price never came") and set(saved) == {"at", "run", "store", "note"}
    public = _owner_client(tmp_path / "p", owner="0")
    page, headers = _headers(public)
    assert '<div id="report" hidden>' in page.text
    assert public.post("/api/report", json={"note": "x"}, headers=headers).status_code == 404


def test_demo_bugs_groups_failures_and_reports(tmp_path, capsys):
    (tmp_path / "runs.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"at": "t1", "store": "a.com", "kind": "prestage", "result": "failed", "reason": "no total", "stage": "x"},
        {"at": "t2", "store": "a.com", "kind": "prestage", "result": "failed", "reason": "no total", "stage": "x"},
        {"at": "t3", "store": "b.com", "kind": "pay", "result": "ok", "reason": ""},
    ]) + "\n")  # fmt: skip
    (tmp_path / "reports.jsonl").write_text(
        json.dumps({"at": "t4", "store": "a.com", "run": "r1", "note": "slow"}) + "\n"
    )
    path = Path(__file__).parents[1] / "bin" / "demo_bugs.py"
    spec = importlib.util.spec_from_file_location("demo_bugs", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    text = module.summary(tmp_path, 10)
    assert (
        "3 runs logged, 1 ok" in text
        and "    2  no total" in text
        and "    2  a.com" in text
        and "slow" in text
    )
