# Forked verbatim (imports rewritten) from products/agent_card/prototype/src/agent_pay/tab_guard.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Small jobs that must outlive this program. Run by path, on the standard library only. No card reaches them.

Closes a checkout tab if the program holding the card dies, since the card can be in its boxes and nothing
else would empty them. It can't help if the whole computer stops or Chrome dies with it, and a store call
already running when the tab closes may still go through, so the store stays blocked as unclear.

Also removes Chrome's session files for a little while after a checkout: see browser_memory.
"""

import contextlib
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

CHECK_EVERY_S = 0.5
# Chrome creates a session file a few seconds after the page changes, so one purge at the end comes too early.
PURGE_AFTER_S = (5, 10, 15)
# Chrome's session-restore folders, which can hold a page's form (browser_memory.block_session_files).
SESSION_FOLDERS = ("Sessions", "Sessions_Encrypted")
LOCKED = 0o500
LOCK_TRIES = 5


def spawn(cdp_url: str, target_id: str, longest_s: float, profile_folder: str = "") -> subprocess.Popen:
    """A session of its own, so a signal to this program's process group doesn't reach it."""
    command = [sys.executable, "-I", str(Path(__file__))]
    command += [str(os.getpid()), cdp_url, target_id, str(longest_s), profile_folder]
    return subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def spawn_purge(profile_folder: str) -> None:
    """Leaves it running, so a program that ends right after the checkout still gets its files removed."""
    command = [sys.executable, "-I", str(Path(__file__)), "--purge", profile_folder]
    subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def lock_session_folder(target: Path) -> None:
    """The folder, empty and unwritable (0500). Whatever is there is first moved aside to a sibling name, and
    the folder is made already locked, so Chrome never gets a moment to write into an emptied but open one;
    then what was moved aside goes. Raises if it can't be done."""
    for _ in range(LOCK_TRIES):
        aside = None
        if target.is_symlink() or target.exists():
            aside = target.with_name(f".{target.name}.old-{os.getpid()}-{time.monotonic_ns()}")
            target.rename(aside)
        try:
            target.mkdir(mode=LOCKED)
        except FileExistsError:  # Chrome made it again in between: once more
            _remove(aside)
            continue
        target.chmod(LOCKED)  # mkdir's mode is masked by the umask, which can only take bits away
        _remove(aside)
        return
    raise OSError(f"{target} kept being made again")


def is_locked(target: Path) -> bool:
    return (
        target.is_dir()
        and not target.is_symlink()
        and target.stat().st_mode & 0o777 == LOCKED
        and not any(target.iterdir())
    )


def _remove(path: Path | None) -> None:
    """What was moved aside, or an error: it may hold session files."""
    if path is None:
        return
    if path.is_dir() and not path.is_symlink():
        path.chmod(0o700)
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)
    if path.exists() or path.is_symlink():
        raise OSError(f"{path} couldn't be removed")


def purge_sessions(profile_folder: str) -> None:
    # Sessions_Encrypted too: newer Chromium on Linux writes its session files there as well.
    for pattern in (f"*/{folder}/{kind}_*" for folder in SESSION_FOLDERS for kind in ("Session", "Tabs")):
        # A folder made unwritable (browser_memory) can't get new files anyway.
        for session_file in Path(profile_folder).glob(pattern):
            with contextlib.suppress(OSError):
                session_file.unlink(missing_ok=True)
    # And a session folder that's no longer locked (made again, or never locked) is locked again.
    for target in (path for name in SESSION_FOLDERS for path in Path(profile_folder).glob(f"*/{name}")):
        with contextlib.suppress(OSError):
            if not is_locked(target):
                lock_session_folder(target)
    # And what a lock moved aside but couldn't remove then (lock_session_folder's ".Sessions.old-*").
    for aside in (path for name in SESSION_FOLDERS for path in Path(profile_folder).glob(f"*/.{name}.old-*")):
        with contextlib.suppress(OSError):
            _remove(aside)


def _purge_for_a_while(profile_folder: str) -> None:
    for wait_s in PURGE_AFTER_S:
        time.sleep(wait_s)
        purge_sessions(profile_folder)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def main(argv: list[str]) -> None:
    pid, cdp_url, target_id, longest_s, profile_folder = (
        int(argv[0]),
        argv[1],
        argv[2],
        float(argv[3]),
        argv[4],
    )
    deadline = time.monotonic() + longest_s
    while time.monotonic() < deadline:
        if not _alive(pid) or os.getppid() != pid:
            # A dead parent can linger as a zombie, so a changed parent counts as well.
            urllib.request.urlopen(f"{cdp_url}/json/close/{target_id}", timeout=5).close()
            if profile_folder:
                _purge_for_a_while(profile_folder)
            return
        time.sleep(CHECK_EVERY_S)


if __name__ == "__main__":
    if sys.argv[1] == "--purge":
        _purge_for_a_while(sys.argv[2])
    else:
        main(sys.argv[1:])
