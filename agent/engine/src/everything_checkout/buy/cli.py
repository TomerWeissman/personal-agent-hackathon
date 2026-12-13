"""bin/buy: Tomer's hand controls for the real-purchase page (PRD R20, R24, R29). Agents never run approve,
reset-lock or on, and never edit buy.env or the flag file. Every change here is logged in buy.db (cli_log).

  bin/buy approve <email>     add an email to the approved list
  bin/buy revoke <email>      remove it (its sessions end at once)
  bin/buy reset-lock <email>  unlock real orders after failed or unclear ones
  bin/buy on | off            real orders on (needs EC_BUY_REAL=1 in buy.env too) / off from the next request
  bin/buy list                approved emails, locks, switch state, the last 10 real-order log lines
  bin/buy leakgrep            asks for the card number (not echoed, not stored) and lists files that hold it
"""

import getpass
import os
import re
import subprocess
import sys
from pathlib import Path

from everything_checkout.buy.settings import Settings
from everything_checkout.buy.store import Store

LEAK_PLACES = ("buy-data", "data", "logs", "demo-data", "widget-data")


def card_forms(number: str) -> list[bytes]:
    """The number as text plain, spaced in 4s, dashed in 4s, and plain in UTF-16 (Chrome's own storage)."""
    digits = re.sub(r"\D", "", number)
    groups = [digits[i : i + 4] for i in range(0, len(digits), 4)]
    forms = [digits, " ".join(groups), "-".join(groups)]
    return [f.encode() for f in forms] + [digits.encode("utf-16-le")]


def files_holding(roots: list[Path], forms: list[bytes]) -> list[str]:
    found = []
    for root in roots:
        if not root.exists():
            continue
        for path in [root] if root.is_file() else root.rglob("*"):
            if not path.is_file() or path.stat().st_size > 200_000_000:
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            if any(form in data for form in forms):
                found.append(str(path))
    return found


def leakgrep(settings: Settings, number: str) -> list[str]:
    """R24: the page's data and browser profile, the engines' data dirs, /tmp, and the page's journal and tmux
    window if they exist. File names only."""
    ec = settings.data_dir.parent
    roots = [ec / place for place in LEAK_PLACES] + [settings.data_dir, Path("/tmp")]
    forms = card_forms(number)
    found = files_holding(roots, forms)
    for command in (["journalctl", "--user", "-u", "everything-checkout-buy", "--no-pager"],
                    ["tmux", "capture-pane", "-p", "-S", "-5000", "-t", "buy"]):  # fmt: skip
        try:
            out = subprocess.run(command, capture_output=True, timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if any(form in out for form in forms):
            found.append(" ".join(command[:2]))
    return found


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__)
        return 2
    command, rest = argv[0], argv[1:]
    settings = Settings.load()
    store = Store(settings.db_path)
    if command in ("approve", "revoke", "reset-lock"):
        if len(rest) != 1 or "@" not in rest[0]:
            print(f"usage: bin/buy {command} <email>")
            return 2
        email = rest[0].strip().lower()
        {"approve": store.approve, "revoke": store.revoke, "reset-lock": store.reset_lock}[command](email)
        store.log_cli(f"{command} {email}")
        print(f"{command}: {email}")
        return 0
    if command == "on":
        settings.flag_file.touch(mode=0o600)
        store.log_cli("on")
        env_on = settings.env.get("EC_BUY_REAL") == "1"
        print("real orders: flag on" + ("" if env_on else "; still off until EC_BUY_REAL=1 is in buy.env"))
        return 0
    if command == "off":
        settings.flag_file.unlink(missing_ok=True)
        store.log_cli("off")
        print("real orders: off (from the next request)")
        return 0
    if command == "list":
        for row in store.all("SELECT email, approved_at FROM approved_emails ORDER BY email"):
            print("approved:", row["email"])
        for row in store.all("SELECT email FROM locks"):
            print("locked:", row["email"])
        print("real orders:", "on" if settings.real_switch_on() else "off")
        for row in store.all(
            "SELECT at, store, total_cents, outcome, order_number FROM real_orders ORDER BY id DESC LIMIT 10"
        ):
            print("order:", row)
        return 0
    if command == "leakgrep":
        number = getpass.getpass("Card number to look for (not shown, not stored): ")
        try:
            found = leakgrep(settings, number)
        finally:
            number = ""  # noqa: F841 - drop the reference
        print("no file holds it" if not found else "FOUND in:\n  " + "\n  ".join(found))
        return 1 if found else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())
