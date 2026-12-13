# Forked verbatim (imports rewritten) from products/agent_card/prototype/src/agent_pay/state.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""Limits that must survive a reconnect, kept in ~/.agent-pay/state.json. Never holds card data.

Every chat runs its own copy of the tool, so all of them read and write this file under a lock.
A blocked host is cleared by the person answering in the phone app. An older setup with no relay uses:
agent-pay blocked --clear shop.example
"""

import argparse
import contextlib
import fcntl
import json
import os
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

DEFAULT_PATH = Path.home() / ".agent-pay" / "state.json"


class RequestError(ValueError):
    """The agent's request is refused before anything is sent to the phone."""


def empty_state() -> dict:
    return {"last_refusal": None, "opened_at": [], "blocked_hosts": {}, "open_relay_request": None}


class StateFile:
    """The shared limits. With no path they live in memory only, which is what the tests use."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self._memory = empty_state()

    @contextlib.contextmanager
    def update(self) -> Iterator[dict]:
        """Hand out the state, then save it. An error inside the block saves nothing."""
        if self.path is None:
            yield self._memory
            return
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = os.open(self.path.parent, os.O_RDONLY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self._read()
            yield state
            self._write(state)
        except OSError as error:
            raise RequestError(
                f"could not use {self.path} ({type(error).__name__}); nothing was done"
            ) from None
        finally:
            os.close(lock)

    def _read(self) -> dict:
        if not self.path.exists():
            return empty_state()
        try:
            state = empty_state() | json.loads(self.path.read_text())
        except (ValueError, TypeError):
            state = None
        if not _well_formed(state):
            raise RequestError(
                f"{self.path} is damaged, so the limits can't be checked; the buyer must fix it"
            )
        return state

    def _write(self, state: dict) -> None:
        # mkstemp creates the file as 600 and the rename is atomic, so readers never see half a file.
        handle, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".state-")
        try:
            with os.fdopen(handle, "w") as stream:
                json.dump(state, stream)
            os.replace(temporary, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise


def _well_formed(state: dict | None) -> bool:
    """A damaged file must fail here, closed, and not partway through a purchase."""
    if state is None or not isinstance(state["opened_at"], list):
        return False
    if not isinstance(state["blocked_hosts"], dict):
        return False
    times = state["opened_at"] + ([] if state["last_refusal"] is None else [state["last_refusal"]])
    return all(isinstance(moment, int | float) for moment in times)


def clear_host(path: Path, host: str) -> bool:
    with StateFile(path).update() as state:
        return state["blocked_hosts"].pop(host, None) is not None


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="List or clear hosts blocked after an unclear payment.")
    parser.add_argument("--clear", metavar="HOST", help="unblock this host, after checking Wallet")
    arguments = parser.parse_args(argv)
    if arguments.clear:
        found = clear_host(DEFAULT_PATH, arguments.clear)
        print(f"Cleared {arguments.clear}." if found else f"{arguments.clear} was not blocked.")
        return
    with StateFile(DEFAULT_PATH).update() as state:
        blocked = state["blocked_hosts"]
    for host, entry in blocked.items():
        since = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry["since"]))
        print(f"{host}: {entry['reason']} (since {since})")
    if not blocked:
        print("No hosts are blocked.")


if __name__ == "__main__":
    main()
