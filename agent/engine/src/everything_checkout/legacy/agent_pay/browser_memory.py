# Forked verbatim (imports rewritten) from products/agent_card/prototype/src/agent_pay/browser_memory.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Removes what Chrome keeps of a card after a page has gone. It keeps session files for restoring tabs.

autocomplete=off stops Chrome keeping what's in a box, but a store's classic form POST is kept with its page
as well, and that holds the card. So once a checkout that typed a card ends, the tab forgets its Back history
and the profile's session files go. Chrome can go on writing to a file that's gone, and all that costs is
restoring tabs after a crash. It can't reach a copy already taken of the disk, such as a backup.
"""

import contextlib
import re
import subprocess
from pathlib import Path

from playwright.sync_api import Page

from everything_checkout.legacy.agent_pay import tab_guard
from everything_checkout.legacy.agent_pay.tab_guard import SESSION_FOLDERS

DATA_DIR_FLAG = re.compile(r"--user-data-dir=(.+?)(?=\s--|$)")


def _profile_folder(path: Path) -> bool:
    """Default, Profile 1..., or any folder already holding session folders. Not by its Preferences: a fresh
    profile on Linux writes those only later (the block missed Default that way)."""
    if not path.is_dir() or path.is_symlink():
        return False
    named = path.name == "Default" or re.fullmatch(r"Profile \d+", path.name) is not None
    return named or any((path / name).exists() for name in SESSION_FOLDERS)


def block_session_files(profile: Path) -> None:
    """Before a card goes on a page. Chrome's session files (for restoring tabs) can hold a page's form, the
    card included: on Linux CI (2026-11-12) the test card was in Default/Sessions/Session_* and Tabs_* 40 s
    after paying, whatever the timed purge did. So in each of the profile's folders (Default, Profile 1...)
    the session folders are emptied and made unwritable (0500), and Chrome can't create a session file again.
    A read-only file in their place didn't hold on Linux: Chrome removed it and made the folder again. What
    Chrome already had open it can go on writing, to a file that's no longer anywhere in the folders.

    Each folder is swapped for one made already locked (tab_guard.lock_session_folder), never emptied in
    place, and anything that goes wrong raises: the caller then doesn't type the card."""
    for folder in (path for path in profile.iterdir() if _profile_folder(path)):
        for name in SESSION_FOLDERS:
            tab_guard.lock_session_folder(folder / name)
        if not all(tab_guard.is_locked(folder / name) for name in SESSION_FOLDERS):
            raise OSError(f"the session folders in {folder.name} didn't stay locked")


def profile_folder(page: Page) -> Path | None:
    """From the browser's own command line, so it's the profile really in use and never a guess."""
    session = page.context.browser.new_browser_cdp_session()
    try:
        processes = session.send("SystemInfo.getProcessInfo")["processInfo"]
    finally:
        session.detach()
    pid = next(process["id"] for process in processes if process["type"] == "browser")
    # -ww: without it, ps on Linux cuts the line at COLUMNS (80 under pytest), so --user-data-dir was lost,
    # nothing was found, and neither the session block nor the purge ever ran (Linux CI, 2026-11-12).
    command = subprocess.run(
        ["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=5, check=True
    ).stdout
    found = DATA_DIR_FLAG.search(command)
    return Path(found[1]) if found else None


def forget_checkout(page: Page) -> None:
    """Best effort, and never allowed to change how the payment reads."""
    with contextlib.suppress(Exception):
        session = page.context.new_cdp_session(page)
        session.send("Page.resetNavigationHistory")
        session.detach()
    with contextlib.suppress(Exception):
        folder = profile_folder(page)
        if folder:
            tab_guard.purge_sessions(str(folder))
            tab_guard.spawn_purge(str(folder))
