"""Our own Web Bot Auth key tool, the directory server and the gate's signing measurement. A throwaway key in a
temp folder; no network, no store."""

import importlib.util
import json
import stat
from pathlib import Path

import pytest

BIN = Path(__file__).parents[1] / "bin"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_create_then_directory(tmp_path):
    tool = _load("wba_key", BIN / "wba_key.py")
    home = tmp_path / "web-bot-auth"
    said = tool.create(home)
    key = home / "key.pem"
    assert "key id" in said and stat.S_IMODE(key.stat().st_mode) == 0o600
    assert stat.S_IMODE(home.stat().st_mode) == 0o700
    with pytest.raises(SystemExit, match="not overwritten"):
        tool.create(home)
    tool.directory(home, "https://everything.dativon.com", 30, now=1_800_000_000)
    _, body_file, headers_file = tool.paths(home)
    body = json.loads(body_file.read_text())
    assert body["keys"][0]["kty"] == "OKP" and "d" not in body["keys"][0]
    signed = json.loads(headers_file.read_text())
    assert (
        signed["Signature-Input"].startswith("binding=") and signed["expires"] == 1_800_000_000 + 30 * 86400
    )
    assert 'tag="http-message-signatures-directory"' in signed["Signature-Input"]


def test_the_site_serves_only_the_directory(tmp_path):
    """The key directory is served by the landing instance (8900) from ~/ec/web-bot-auth/public; the old
    standalone server (bin/wba_dir_server.py, 8899) was removed on 2026-12-13."""
    from tests.test_landing import _site

    tool = _load("wba_key", BIN / "wba_key.py")
    home = tmp_path / "web-bot-auth"
    tool.create(home)
    tool.directory(home, "https://everything.dativon.com", 30)
    client, _ = _site(tmp_path / "site", EC_WELL_KNOWN_DIR=str(home / "public"))
    answer = client.get("/.well-known/http-message-signatures-directory")
    assert answer.status_code == 200
    assert answer.headers["content-type"] == "application/http-message-signatures-directory+json"
    assert answer.headers["cache-control"].startswith("public, max-age=")
    assert answer.headers["signature"].startswith("binding=:") and b'"d"' not in answer.content
    for other in (
        "/key.pem",
        "/.well-known/key.pem",
        "/.well-known/http-message-signatures-directory.headers.json",
    ):
        assert client.get(other).status_code == 404
    (home / "public" / ".well-known" / "http-message-signatures-directory").write_text('{"keys":[{"d":"x"}]}')
    assert (
        client.get("/.well-known/http-message-signatures-directory").status_code == 500
    )  # never a private key


def test_gate_signing_on_off_and_the_side_by_side_report():
    import sys

    sys.path.insert(0, str(Path(__file__).parents[1] / "tools" / "reliability"))
    gate = _load("gate", Path(__file__).parents[1] / "tools" / "reliability" / "gate.py")
    on = gate.signing_env(True, {})
    assert on["EC_WEB_BOT_AUTH_KEY_FILE"].endswith("ec/web-bot-auth/key.pem")
    assert on["EC_WEB_BOT_AUTH_AGENT"] == "https://everything.dativon.com"
    assert gate.signing_env(False, {"EC_WEB_BOT_AUTH_KEY_FILE": "x"}) == {
        "EC_WEB_BOT_AUTH_KEY_FILE": "", "EC_WEB_BOT_AUTH_AGENT": ""}  # fmt: skip
    off = [{"store": "a", "platform": "shopify", "passed": True}, {"store": "b", "platform": "woo", "passed": False,
           "blocked": True, "reason": "403"}]  # fmt: skip
    signed = [{"store": "a", "platform": "shopify", "passed": False, "reason": "blocked signed bots"},
              {"store": "b", "platform": "woo", "passed": True}]  # fmt: skip
    text = gate.render_signing(off, signed)
    assert "| a | shopify | pass | fail | signing hurts | blocked signed bots |" in text
    assert "| b | woo | blocked | pass | signing helps |  |" in text
    assert "Unsigned: 1 of 2 passed. Signed: 1 of 2 passed." in text


def test_gate_never_visits_a_shopify_store_more_than_twice_a_day(tmp_path):
    import datetime as dt
    import sys

    sys.path.insert(0, str(Path(__file__).parents[1] / "tools" / "reliability"))
    gate = _load("gate", Path(__file__).parents[1] / "tools" / "reliability" / "gate.py")
    now = dt.datetime(2026, 12, 12, 12, 0, tzinfo=dt.UTC)

    def line(url, platform, hours_ago):
        at = (now - dt.timedelta(hours=hours_ago)).isoformat(timespec="seconds")
        return json.dumps({"url": url, "platform": platform, "at": at})

    results = tmp_path / "results.jsonl"
    results.write_text("\n".join([
        line("https://darla.example-store.com/products/a", "shopify", 20),
        line("https://darla.example-store.com/products/a", "shopify", 2),  # twice today: rests
        line("https://sight.example-store.com/products/b", "shopify", 30),
        line("https://sight.example-store.com/products/b", "shopify", 1),  # once in 24 h: may go once more
        line("https://woo.example-store.com/product/c/", "woocommerce", 1),
        line("https://woo.example-store.com/product/c/", "woocommerce", 2),  # not Shopify: not this rule
    ]))  # fmt: skip
    assert gate.shopify_visited_twice(results, now=now.timestamp()) == {"darla.example-store.com"}
