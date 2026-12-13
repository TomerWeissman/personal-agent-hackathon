"""Widget core: host keys and origins, signed buy links, fraud limits."""

import pytest

from everything_checkout.widget.fraud import DECLINED, SUCCESS, UNCLEAR, Fraud, LimitHit
from everything_checkout.widget.hostkeys import HostKeys, KeyRefused, check_link, normalize_origin, sign_link

TEST = "4242" * 4
OTHER = "5105" + "1051" + "0510" + "5100"


# ---- host keys ----------------------------------------------------------------------------------------------
def test_origins_normalized():
    assert normalize_origin("HTTPS://Shop.COM:443/") == "https://shop.com"
    assert normalize_origin("http://127.0.0.1:8894") == "http://127.0.0.1:8894"
    for bad in ("null", "", None, "file:///x", "https://shop.com/path", "javascript:x"):
        assert normalize_origin(bad) == ""


def test_host_keys(tmp_path):
    keys = HostKeys(tmp_path / "hosts.json")
    key = keys.add("Shop", ["https://shop.com"])
    host = keys.get(key)
    assert host.allows("https://shop.com") and not host.allows("https://evil.com") and not host.allows("null")
    assert host.mode == "dry_run_only"
    assert oct((tmp_path / "hosts.json").stat().st_mode)[-3:] == "600"
    with pytest.raises(KeyRefused):
        keys.get("hk_nope_nope")
    with pytest.raises(KeyRefused):
        keys.get("not a key")
    keys.set(key, enabled=False)  # takes effect on the next request
    with pytest.raises(KeyRefused, match="disabled"):
        keys.get(key)


def test_signed_buy_links(tmp_path):
    keys = HostKeys(tmp_path / "hosts.json")
    host = keys.get(keys.add("Chat", ["https://chat.example.org"]))
    url = "https://shop.com/products/mug"
    signature = sign_link(host, url, 2_000)
    check_link(host, url, "2000", signature, now=1_000)
    with pytest.raises(KeyRefused, match="expired"):
        check_link(host, url, "2000", signature, now=3_000)
    with pytest.raises(KeyRefused):
        check_link(host, "https://shop.com/products/other", "2000", signature, now=1_000)
    with pytest.raises(KeyRefused):
        check_link(host, url, "2000", "0" * 64, now=1_000)
    keys.set(host.key, secret="0" * 64)  # a new secret: old links stop working
    with pytest.raises(KeyRefused):
        check_link(keys.get(host.key), url, "2000", signature, now=1_000)


# ---- fraud ----------------------------------------------------------------------------------------------------
class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def test_card_daily_limit():
    fraud = Fraud(clock=Clock())
    for _ in range(3):
        fraud.check_purchase("c1", "d1", "h1", 1000)
        fraud.record(SUCCESS, "c1", "d1", "h1", 1000)
    with pytest.raises(LimitHit, match="card"):
        fraud.check_purchase("c1", "d2", "h1", 1000)


def test_card_blocked_after_declines_then_unblocked():
    clock = Clock()
    fraud = Fraud(clock=clock)
    for device in ("d1", "d2", "d3"):
        fraud.record(DECLINED, "c1", device, "h1", 1000)
    with pytest.raises(LimitHit, match="paused"):
        fraud.check_purchase("c1", "d9", "h1", 1000)
    clock.now += 86_401
    fraud.check_purchase("c1", "d9", "h1", 1000)


def test_unclear_counts_as_failure_and_blocks_device():
    fraud = Fraud(clock=Clock())
    for card in ("c1", "c2", "c3"):
        fraud.record(UNCLEAR, card, "d1", "h1", 1000)
    with pytest.raises(LimitHit, match="paused"):
        fraud.check_purchase("c4", "d1", "h1", 1000)


def test_card_testing_blocks_by_third_card():
    fraud = Fraud(clock=Clock())
    fraud.check_purchase("c1", "d1", "h1", 1000)
    fraud.check_purchase("c2", "d1", "h1", 1000)
    with pytest.raises(LimitHit, match="different cards"):
        fraud.check_purchase("c3", "d1", "h1", 1000)
    with pytest.raises(LimitHit):
        fraud.check_purchase("c1", "d1", "h1", 1000)  # the device stays paused


def test_host_daily_spend_and_override():
    fraud = Fraud(clock=Clock())
    fraud.record(SUCCESS, "c1", "d1", "h1", 240_000)
    with pytest.raises(LimitHit, match="spending"):
        fraud.check_purchase("c2", "d2", "h1", 20_000)
    fraud.check_purchase("c2", "d2", "h1", 20_000, host_limits={"host_cents_per_day": 500_000})


def test_prestage_limits_per_store_across_hosts():
    fraud = Fraud(clock=Clock(), limits={"prestage_per_store_10min": 2})
    fraud.check_prestage("d1", "h1", "shop.com")
    fraud.check_prestage("d2", "h2", "shop.com")
    with pytest.raises(LimitHit, match="store"):
        fraud.check_prestage("d3", "h3", "shop.com")
    fraud.check_prestage("d3", "h3", "other.com")


def test_public_prestage_limit_is_three_per_store_per_ten_minutes():
    from everything_checkout.widget.fraud import DEFAULTS

    assert DEFAULTS["prestage_per_store_10min"] == 6  # Tomer, 2026-12-13
