# Forked verbatim (imports rewritten) from products/agent_card/prototype/src/agent_pay/sandbox_guard.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
# ruff: noqa: E501 - messages an agent reads, kept whole so they stay readable.
"""Whether the browser on a debugging port may be asked about a purchase or given the card.

Allows only what it can positively identify. Every listener on the port, IPv4 or IPv6, must be a known browser run by
this login, started with exactly this port and none of the switches that weaken its sandbox. One it can't read means
refuse, even beside one it can. Chrome only reveals its command line over CDP when started with --enable-automation,
and this browser isn't, so this asks the system.

That catches an unsandboxed browser or something else on the port, not a hostile program running as this login, which
could name itself chrome but could also just read the card through the port: see "Not protected" in the README.
"""

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
PROC = Path("/proc")
LISTENING = "0A"
# Absolute, so a thin PATH can't stop a normal purchase or put something else in their place.
NETSTAT = "/usr/sbin/netstat"
PS = "/bin/ps"
# macOS's sysctl numbers for one process's exact arguments: CTL_KERN, KERN_PROCARGS2.
CTL_KERN, KERN_PROCARGS2 = 1, 49
ARGUMENTS_MAX_BYTES = 1 << 20
BROWSER_NAMES = frozenset(
    {
        "chrome",
        "chromium",
        "chromium-browser",
        "google-chrome",
        "google-chrome-stable",
        "Google Chrome",
        "Google Chrome for Testing",
        "Chromium",
    }
)
PORT_SWITCH = "remote-debugging-port"
# From Chromium's sandbox/policy/switches.cc, plus the ones elsewhere that put a page in an unsandboxed process.
SANDBOX_OFF = frozenset(
    {
        "no-sandbox",
        "no-zygote-sandbox",
        "disable-seccomp-filter-sandbox",
        "disable-namespace-sandbox",
        "disable-setuid-sandbox",
        "disable-gpu-sandbox",
        "disable-landlock-sandbox",
        "disable-webnn-compiler-sandbox",
        "allow-sandbox-debugging",
        "gpu-sandbox-allow-sysv-shm",
        "no-zygote",
        "single-process",
        "in-process-gpu",
    }
)
WHAT_TO_DO = (
    "Agent Pay won't ask the phone or type a card into it. Stop that browser (agent-pay browser --stop, if this "
    "program started it), then run agent-pay browser as a login that isn't root. agent-pay doctor checks it"
)
NO_SANDBOX = f"the agent's browser is running with NO SANDBOX, so a store page could reach this login's files. {WHAT_TO_DO}"
AS_ROOT = (
    f"the agent's browser is running as root, so a store page could reach the whole machine. {WHAT_TO_DO}"
)
CANT_TELL = f"can't confirm the agent's browser has its sandbox, because {{why}}. {WHAT_TO_DO}"
# On macOS: "Google Chrome:47920  00100 00000006", and in older versions a pid and an effective pid as numbers.
NETSTAT_PID = re.compile(r"(?::|\s)(\d+)\s+(?:\d+\s+)?[0-9a-f]{5}\s+[0-9a-f]{8}")


@dataclass(frozen=True)
class Listener:
    uid: int
    executable: str
    arguments: tuple[str, ...]


def _rows_on_port(port: int, proc: Path) -> list[tuple[str, int] | None]:
    """(socket inode, owner) for each listening socket on the port. None for a row it can't make sense of."""
    rows = []
    for table in ("net/tcp", "net/tcp6"):
        try:
            lines = (proc / table).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            try:
                if fields[3] == LISTENING and int(fields[1].rsplit(":", 1)[1], 16) == port:
                    rows.append((fields[9], int(fields[7])))
            except (IndexError, ValueError):
                rows.append(None)
    return rows


def _holds_socket(process_folder: Path, socket: str) -> bool:
    try:
        descriptors = list((process_folder / "fd").iterdir())
    except OSError:
        return False
    for descriptor in descriptors:
        try:
            if os.readlink(descriptor) == socket:
                return True
        except OSError:  # a browser closes files all the time, so one can vanish mid-scan
            continue
    return False


def _arguments_from_cmdline(raw: bytes, executable: str) -> tuple[str, ...]:
    """The arguments in /proc/<pid>/cmdline, normally each ended by a zero byte. On Linux, Chromium rewrites its
    own process title (base's SetProcessTitleFromCommandLine) to one string: its executable, then every switch,
    joined by spaces. That form is split on spaces. Splitting can bring a sandbox switch hidden inside another
    argument into view, which only refuses; it can't hide one."""
    text = raw.rstrip(b"\0")
    prefix = os.fsencode(executable) + b" "
    if executable and b"\0" not in text and text.startswith(prefix):
        words = text[len(prefix) :].split(b" ")
        return (executable, *(os.fsdecode(word) for word in words if word))
    return tuple(os.fsdecode(argument) for argument in raw.split(b"\0")[:-1])


def _read_from_proc(pid: int, proc: Path) -> Listener | None:
    folder = proc / str(pid)
    try:
        raw = (folder / "cmdline").read_bytes()
        executable = os.readlink(folder / "exe")
        return Listener(folder.stat().st_uid, executable, _arguments_from_cmdline(raw, executable))
    except OSError:
        return None


def _listeners_from_proc(port: int, proc: Path) -> list[Listener | None]:
    """None for each socket nobody here can read, such as root's or another login's."""
    found: list[Listener | None] = []
    rows = _rows_on_port(port, proc)
    folders = [folder for folder in proc.iterdir() if folder.name.isdigit()] if rows else []
    for row in rows:
        if row is None or row[1] != os.geteuid():
            found.append(None)
            continue
        holders = [folder for folder in folders if _holds_socket(folder, f"socket:[{row[0]}]")]
        found += [_read_from_proc(int(folder.name), proc) for folder in holders] or [None]
    return found


def _pids_from_netstat(port: int, listing: str) -> list[int | None]:
    """netstat, not lsof: lsof doesn't show another login's sockets here, and netstat does, with their pid."""
    pids: list[int | None] = []
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) > 5 and fields[5] == "LISTEN" and fields[3].rsplit(".", 1)[-1] == str(port):
            found = NETSTAT_PID.search(line)
            pids.append(int(found[1]) if found else None)
    return pids


def _exact_arguments(pid: int) -> tuple[str, tuple[str, ...]] | None:
    """The executable and arguments as they were passed, from the kernel. macOS's ps can only join them with
    spaces, which can't be split again. It answers only for this login's own processes."""
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    name = (ctypes.c_int * 3)(CTL_KERN, KERN_PROCARGS2, pid)
    size = ctypes.c_size_t(ARGUMENTS_MAX_BYTES)
    buffer = ctypes.create_string_buffer(size.value)
    if libc.sysctl(name, 3, buffer, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
        return None
    # An argument count, the executable, padding of zero bytes, then the arguments, then the environment.
    raw = buffer.raw[: size.value]
    count = int.from_bytes(raw[:4], sys.byteorder)
    executable, _, rest = raw[4:].partition(b"\0")
    arguments = rest.lstrip(b"\0").split(b"\0")
    if not executable or count < 1 or len(arguments) < count:
        return None
    return os.fsdecode(executable), tuple(os.fsdecode(argument) for argument in arguments[:count])


def _read_from_macos(pid: int) -> Listener | None:
    try:
        uid = int(
            subprocess.run(
                [PS, "-o", "uid=", "-p", str(pid)], capture_output=True, text=True, timeout=10
            ).stdout
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    exact = _exact_arguments(pid)
    # Root's process can't have its arguments read from here, but its owner is all this needs to refuse it.
    if exact is None:
        return Listener(uid, "", ()) if uid == 0 else None
    return Listener(uid, *exact)


def _listeners_from_macos(port: int) -> list[Listener | None]:
    command = [NETSTAT, "-anv", "-p", "tcp"]
    try:
        # netstat cuts long process names mid-character, so undecodable bytes are normal here.
        listing = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [_read_from_macos(pid) if pid else None for pid in _pids_from_netstat(port, listing)]


def _switch_name(argument: str) -> str:
    """Chromium takes both - and --, and any =value counts as the switch being on."""
    if not argument.startswith("-"):
        return ""
    return argument.lstrip("-").split("=", 1)[0]


def _switches(arguments: tuple[str, ...]) -> tuple[str, ...]:
    """Chromium stops reading switches at a bare --. What follows it is a page to open, so it can't turn on a port."""
    words = arguments[1:]
    return words[: words.index("--")] if "--" in words else words


def judge(listener: Listener, port: int, my_uid: int) -> str | None:
    """Words saying why this process can't be trusted, or None. The sandbox switches are looked for anywhere,
    since finding one by mistake past a -- only refuses, and a port only counts where Chromium would read it."""
    if any(_switch_name(argument) in SANDBOX_OFF for argument in listener.arguments[1:]):
        return NO_SANDBOX
    if listener.uid == 0:
        return AS_ROOT
    if listener.uid != my_uid:
        return CANT_TELL.format(why=f"what's listening on port {port} belongs to another login")
    if Path(listener.executable).name not in BROWSER_NAMES:
        return CANT_TELL.format(why=f"what's listening on port {port} isn't a browser this knows")
    ports = [word for word in _switches(listener.arguments) if _switch_name(word) == PORT_SWITCH]
    # Every one, since Chromium uses the last and a forwarder could add the right one beside its own.
    if not ports or any(word != f"--{PORT_SWITCH}={port}" for word in ports):
        return CANT_TELL.format(why=f"the browser on port {port} wasn't started with exactly that port")
    return None


def _local_port(cdp_url: str) -> int | None:
    try:
        parts = urlsplit(cdp_url)
        return parts.port if parts.hostname in LOCAL_HOSTS else None
    except ValueError:
        return None


def why_not_safe(cdp_url: str, platform: str = sys.platform, proc: Path = PROC) -> str | None:
    """Words for the agent saying why this browser must not be used, or None only if every listener was seen
    to be safe."""
    port = _local_port(cdp_url)
    if not port:
        return CANT_TELL.format(why="it isn't on this machine")
    linux = platform.startswith("linux")
    listeners = _listeners_from_proc(port, proc) if linux else _listeners_from_macos(port)
    if not listeners:
        return CANT_TELL.format(why=f"no process this login can see is listening on port {port}")
    answers = [
        judge(listener, port, os.geteuid())
        if listener
        else CANT_TELL.format(why=f"something on port {port} can't be read")
        for listener in listeners
    ]
    # The worst answer, so a browser with no sandbox is called that even if something else there is unreadable too.
    for words in (NO_SANDBOX, AS_ROOT):
        if words in answers:
            return words
    return next((words for words in answers if words), None)


def as_sentence(why: str) -> str:
    return f"{why[0].upper()}{why[1:]}."
