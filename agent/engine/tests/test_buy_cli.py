"""bin/buy (PRD R20, R24, R29): every change logged; the switch; the leak grep finds a planted test number."""

from everything_checkout.buy import cli
from everything_checkout.buy.settings import Settings
from everything_checkout.buy.store import Store


def test_changes_are_logged_and_the_switch_needs_both_parts(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("EC_BUY_DATA", str(tmp_path / "d"))
    assert cli.main(["approve", "Tester@Example.com"]) == 0
    assert cli.main(["on"]) == 0
    settings = Settings.load(tmp_path / "d")
    assert not settings.real_switch_on()  # the flag alone isn't enough: EC_BUY_REAL=1 is Tomer's own step
    settings.env_file.write_text("EC_BUY_REAL=1\n")
    settings.env_file.chmod(0o600)
    assert settings.real_switch_on()
    assert cli.main(["off"]) == 0 and not settings.real_switch_on()
    assert cli.main(["reset-lock", "tester@example.com"]) == 0
    assert cli.main(["revoke", "tester@example.com"]) == 0
    assert cli.main(["approve", "not-an-email"]) == 2
    store = Store(settings.db_path)
    logged = [row["command"] for row in store.all("SELECT command FROM cli_log ORDER BY at")]
    assert logged == ["approve tester@example.com", "on", "off", "reset-lock tester@example.com",
                      "revoke tester@example.com"]  # fmt: skip
    assert not store.approved("tester@example.com")
    assert "real orders: off" in capsys.readouterr().out


def test_leak_grep_finds_every_form_and_reports_file_names_only(tmp_path):
    number = "4242" * 4
    root = tmp_path / "ec"
    for name, data in (
        ("plain.txt", number.encode()),
        ("spaced.log", b"x 4242 4242 4242 4242 y"),
        ("dashed.json", b'"4242-4242-4242-4242"'),
        ("chrome.db", number.encode("utf-16-le")),
        ("clean.txt", b"4242 nothing else"),
    ):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    found = sorted(p.rsplit("/", 1)[1] for p in cli.files_holding([root], cli.card_forms(number)))
    assert found == ["chrome.db", "dashed.json", "plain.txt", "spaced.log"]
