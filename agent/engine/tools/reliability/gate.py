"""Reliability gate and regression runner: dry runs of the old and/or new engine on a store list, politely.

    python tools/reliability/gate.py --engine both --stores tools/reliability/gate_stores.json --label gate
    python tools/reliability/gate.py --engine new --stores docs/regression-stores.md --label regression

Rules it keeps (INBOX 2026-12-11T00:48Z, 00:49Z, ~/ec/CLAUDE.md):
- dry runs only, the public 4242 test card only, nothing pressed (each driver stops before Place order);
- one visit per store per engine per round; at least --gap seconds between any two store visits and at least
  MIN_SAME_STORE_S between two visits to the same store (by either engine), remembered across rounds in
  visits.json; never store.nonesuch.com; a store that answered 403/429 or showed a wall is not retried;
- at most 2 of our Chromium browsers on the machine: waits while 2 or more are up; waits while the 1-minute
  load is above 6; everything heavy runs under nice 15; it stops only the processes it started;
- the old engine runs only in its own worktree and venv with HOME pointed at a scratch folder
  (old_engine_dry.py), never the live Checkout API or anything under ~/checkout-api or ~/.config;
- the new engine runs in its own page instance on 127.0.0.1:NEW_PORT with its own data folder.

Results: one JSON line per run in <data>/results.jsonl, and a dated section appended to docs/reliability.md.
"""

import argparse
import asyncio
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import signal
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from everything_checkout.politeness import VisitBudget  # noqa: E402

HOME = Path.home()
EC = HOME / "ec"
PRODUCT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("EC_RELIABILITY_DATA", EC / "reliability-data"))
OLD_TREE = Path(os.environ.get("EC_OLD_ENGINE", EC / "old-engine"))
OLD_VENV = Path(os.environ.get("EC_OLD_VENV", EC / "old-venv"))
NEW_VENV = Path(os.environ.get("EC_VENV", EC / "venv"))
BROWSERS = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", EC / "pw-browsers"))
# The old engine needs Chromium's sandbox, which on this VPS only starts for the AppArmor-covered install in
# ~/.cache/ms-playwright (Tomer's decision (a), 2026-12-11). Used READ-ONLY by path: nothing there is ever
# written, installed or changed, and PLAYWRIGHT_BROWSERS_PATH never points at it. Revision 1255 matches the old
# venv's Playwright (1.65.2).
OLD_CHROME = Path(
    os.environ.get(
        "EC_OLD_CHROME", HOME / ".cache" / "ms-playwright" / "chromium-1255" / "chrome-linux64" / "chrome"
    )
)
REPORT = PRODUCT / "docs" / "reliability.md"
NEW_PORT = int(os.environ.get("EC_RELIABILITY_PORT", "8896"))
FORBIDDEN_PORTS = {8787, 8788, 8790, 8890, 8892, 8893, 8894}
NEVER_VISIT = {"store.nonesuch.com"}
MIN_SAME_STORE_S = 1800  # 30 min per store (coordinator, 2026-12-11 04:40Z: halve the visit rate)
# Shopify limits by IP across its stores: two 429s within 10 minutes rest every Shopify store for 30 minutes
# (politeness.py). The 04:36 rotation (2026-12-13) drew two 429s in 4 minutes while the public demo also looked
# Shopify stores up, so a batch has at most 2 Shopify stores, at least 15 minutes apart.
SHOPIFY_PER_BATCH = 2
SHOPIFY_GAP_S = 900
MAX_LOAD = 6.0
MAX_BROWSERS = 2
RUN_TIMEOUT_S = 420
BLOCK_WORDS = re.compile(
    r"\b40[35]\b|\b429\b|captcha|bot.?check|cloudflare|security verification|blocked", re.I
)


# --- politeness ---------------------------------------------------------------------------------------------


def host_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def load_1m() -> float:
    return float(Path("/proc/loadavg").read_text().split()[0])


def our_browsers() -> int:
    """Our main Chromium processes: from our Playwright download (ours, Builder A's, Tomer's page), plus the
    gate's old-engine browsers (the sandboxed install, recognised by their profile under DATA). Production
    browsers from the same install (other profiles) are never counted, signalled or touched."""
    out = subprocess.run(["pgrep", "-fa", "chrome --"], capture_output=True, text=True).stdout
    mains = [line for line in out.splitlines() if line.strip() and "--type=" not in line]
    return sum(1 for line in mains if str(BROWSERS) in line or f"--user-data-dir={DATA}" in line)


def wait_until_quiet(need_browser: bool, say=print) -> None:
    while True:
        load, count = load_1m(), our_browsers() if need_browser else 0
        if load <= MAX_LOAD and count < MAX_BROWSERS:
            return
        say(f"  waiting: load {load:.1f}, browsers {count}")
        time.sleep(20)


class Visits:
    """When each store was last visited, by any engine, kept across rounds."""

    def __init__(self, path: Path):
        self.path = path
        self.seen: dict[str, float] = {}
        with contextlib.suppress(OSError, ValueError):
            self.seen = json.loads(path.read_text())
        self.last_any = max(self.seen.values(), default=0.0)

    def wait_for(self, host: str, gap_s: float, say=print, clock=time.time, sleep=time.sleep) -> None:
        while True:
            now = clock()
            same = self.seen[host] + MIN_SAME_STORE_S - now if host in self.seen else 0.0
            wait = max(same, self.last_any + gap_s - now)
            if wait <= 0:
                return
            say(f"  spacing: {int(wait)} s before {host}")
            sleep(min(wait, 60))

    def mark(self, host: str, clock=time.time) -> None:
        self.seen[host] = self.last_any = clock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.seen, indent=1, sort_keys=True))


# --- store lists --------------------------------------------------------------------------------------------


def read_stores(path: Path, section: str = "") -> list[dict]:
    """A JSON list ({name, platform, url}) or a Markdown table whose rows hold a product link. With `section`,
    only the tables under the Markdown heading that contains those words (up to the next heading of the same
    or a higher level). Rows without a product link are not stores to visit (see missing_links)."""
    text = path.read_text()
    if path.suffix == ".json":
        data = json.loads(text)
        return list(data["stores"] if isinstance(data, dict) else data)
    stores = []
    for line in _section_lines(text, section):
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not line.lstrip().startswith("|") or len(cells) < 3:
            continue
        link = next((c for c in cells if c.startswith("https://") or "](https://" in c), "")
        if not link:
            continue
        found = re.search(r"https://[^\s)>|]+", link)
        if found and store_key(found.group(0)) not in {
            store_key(s["url"]) for s in stores
        }:  # one row per store
            stores.append({"name": cells[0].strip("` "), "platform": cells[1].lower(), "url": found.group(0),
                           "note": cells[3] if len(cells) > 3 else ""})  # fmt: skip
    return stores


# Hosts that serve many sellers' checkouts: a store there is the whole link, not the host.
SHARED_HOSTS = {"buy.stripe.com", "checkout.stripe.com", "gumroad.com", "payhip.com"}


def store_key(url: str) -> str:
    host = host_of(url)
    return url.split("?")[0] if host in SHARED_HOSTS else host


def missing_links(path: Path, section: str = "") -> list[dict]:
    """Table rows in the section that name a store but carry no product link yet (not visited, listed)."""
    rows = []
    for line in _section_lines(path.read_text(), section):
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not line.lstrip().startswith("|") or len(cells) < 3 or set(cells[0]) <= set("-: "):
            continue
        if cells[0].lower() == "store" or any("https://" in c for c in cells):
            continue
        rows.append({"name": cells[0], "platform": cells[1].lower(), "note": cells[-1]})
    return rows


def _section_lines(text: str, section: str) -> list[str]:
    if not section:
        return text.splitlines()
    lines, inside, level = [], False, 0
    for line in text.splitlines():
        heading = re.match(r"^(#+)\s+(.*)", line)
        if heading:
            if inside and len(heading.group(1)) <= level:
                break
            if section.lower() in heading.group(2).lower():
                inside, level = True, len(heading.group(1))
                continue
        if inside:
            lines.append(line)
    return lines


# --- the plan (no visits) -----------------------------------------------------------------------------------

EST_RUN_S = {"old": 75, "new": 40}


def plan(engines: list[str], stores: list[dict], gap_s: float, now: float | None = None) -> list[dict]:
    """What a round would do, without visiting anything: the order, each visit's earliest start under the
    spacing rules and the politeness budget (one lookup per store per 10 min), and the stores it skips (never
    visit, resting after a 403/429 or wall, blocked in a recipe). Times are estimates (EST_RUN_S per run)."""

    now = time.time() if now is None else now
    visits = Visits(DATA / "visits.json")
    seen, last_any = dict(visits.seen), visits.last_any
    budget_state = {}
    with contextlib.suppress(OSError, ValueError):
        budget_state = json.loads(VisitBudget().path.read_text())
    lookups = dict(budget_state.get("lookups", {}))
    resting = recently_blocked(DATA / "results.jsonl", now) | recipe_blocked(now=now)
    steps, clock, last_shopify = [], now, 0.0
    for engine in engines:
        pending = []
        for store in stores:
            host = host_of(store["url"])
            row = {"engine": engine, "store": store.get("name") or host, "platform": store.get("platform", ""),
                   "host": host}  # fmt: skip
            if host in NEVER_VISIT:
                steps.append(row | {"skip": "never visited (milestone store)"})
            elif host in resting:
                steps.append(row | {"skip": "resting: a 403/429 or wall in the last 24 h or in its recipe"})
            else:
                pending.append((store, row))
        while pending:
            index, start = pick_next(
                [s for s, _ in pending], seen, last_any, gap_s, lookups, clock, last_shopify
            )
            store, row = pending.pop(index)
            if store.get("platform") == "shopify":
                last_shopify = start
            host, domain = host_of(store["url"]), raw_host(store["url"])
            steps.append(row | {"start": start, "waits_s": int(start - clock)})
            seen[host] = last_any = start + EST_RUN_S[engine]
            lookups[domain] = start
            clock = seen[host]
    return steps


def ready_at(
    store: dict,
    seen: dict,
    last_any: float,
    gap_s: float,
    lookups: dict,
    now: float,
    last_shopify: float = 0.0,
) -> float:
    """The earliest a visit to this store keeps every rule: --gap after any visit, MIN_SAME_STORE_S after the
    last visit to its host, SHOPIFY_GAP_S after the last Shopify store, and the machine-wide budget's one lookup
    per store per LOOKUP_GAP_S."""
    from everything_checkout.politeness import LOOKUP_GAP_S

    start = max(now, last_any + gap_s)
    if store.get("platform") == "shopify" and last_shopify:
        start = max(start, last_shopify + SHOPIFY_GAP_S)
    host = host_of(store["url"])
    if host in seen:
        start = max(start, seen[host] + MIN_SAME_STORE_S)
    domain = raw_host(store["url"])
    if domain in lookups:
        start = max(start, lookups[domain] + LOOKUP_GAP_S)
    return start


def pick_next(
    stores: list[dict],
    seen: dict,
    last_any: float,
    gap_s: float,
    lookups: dict,
    now: float,
    last_shopify: float = 0.0,
):
    """(index, start) of the store that can be visited soonest; the list's order breaks ties. A store still
    waiting for its spacing is passed over for a ready one and comes back later."""
    times = [ready_at(store, seen, last_any, gap_s, lookups, now, last_shopify) for store in stores]
    index = min(range(len(stores)), key=lambda i: (times[i], i))
    return index, times[index]


def show_plan(steps: list[dict], missing: list[dict]) -> str:
    fmt = lambda t: dt.datetime.fromtimestamp(t, dt.UTC).strftime("%H:%M")  # noqa: E731
    lines = ["| # | Engine | Store | Platform | Earliest start (UTC) | Note |", "|---|---|---|---|---|---|"]
    n = 0
    for step in steps:
        if "skip" in step:
            lines.append(
                f"| - | {step['engine']} | {step['store']} | {step['platform']} | skipped | {step['skip']} |"
            )
            continue
        n += 1
        note = f"waits {step['waits_s'] // 60} min for spacing" if step["waits_s"] >= 120 else ""
        lines.append(
            f"| {n} | {step['engine']} | {step['store']} | {step['platform']} | {fmt(step['start'])} | {note} |"
        )
    for row in missing:
        lines.append(
            f"| - | - | {row['name']} | {row['platform']} | not run | no product link yet: {row['note']} |"
        )
    runs = [s for s in steps if "skip" not in s]
    if runs:
        end = runs[-1]["start"] + EST_RUN_S[runs[-1]["engine"]]
        lines.append(f"\n{len(runs)} visits, {len(steps) - len(runs)} skipped, about "
                     f"{int((end - runs[0]['start']) / 60)} min from the first visit to the last.")  # fmt: skip
    return "\n".join(lines)


# --- engines ------------------------------------------------------------------------------------------------


def _result_line(out: str) -> dict | None:
    for line in reversed(out.splitlines()):
        if line.startswith("RESULT "):
            return json.loads(line[7:])
    return None


def _run(cmd: list[str], env: dict, cwd: Path) -> tuple[dict | None, str]:
    """Its own process group, so a timeout stops exactly what this started (and its browser), nothing else."""
    proc = subprocess.Popen(
        ["nice", "-n", "15", *cmd], env=env, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, start_new_session=True,
    )  # fmt: skip
    try:
        out, err = proc.communicate(timeout=RUN_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(10)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        return None, "timeout"
    return _result_line(out), err[-600:]


def old_env() -> dict:
    home = DATA / "old-home"
    home.mkdir(parents=True, exist_ok=True)
    chrome = OLD_CHROME
    keep = {k: os.environ[k] for k in ("PATH", "LANG", "TERM") if k in os.environ}
    return {
        **keep,
        "HOME": str(home),
        "PLAYWRIGHT_BROWSERS_PATH": str(BROWSERS),
        "AGENT_PAY_CHROME": str(chrome),
        "PYTHONPATH": str(OLD_TREE / "products" / "agent_card" / "relay" / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def run_old(url: str) -> dict:
    script = PRODUCT / "tools" / "reliability" / "old_engine_dry.py"
    result, err = _run(
        [str(OLD_VENV / "bin" / "python"), str(script), url, str(DATA / "old-home" / "browsers")],
        old_env(), DATA / "old-home",
    )  # fmt: skip
    return result or {"engine": "old", "url": url, "passed": False, "step": "driver", "reason": _tail(err)}


def _tail(err: str) -> str:
    lines = [line for line in err.splitlines() if line.strip()]
    return (lines[-1] if lines else "no result")[:300]


WBA_KEYS = ("EC_WEB_BOT_AUTH_KEY_FILE", "EC_WEB_BOT_AUTH_AGENT")


def signing_env(on: bool, base: dict | None = None) -> dict:
    """Web Bot Auth for the gate's page: on (our own key, ~/ec/web-bot-auth/key.pem, and our directory's origin,
    unless EC_WBA_KEY_FILE / EC_WBA_AGENT say otherwise) or off (both unset, whatever the shell had)."""
    base = os.environ if base is None else base
    if not on:
        return {name: "" for name in WBA_KEYS}
    return {
        "EC_WEB_BOT_AUTH_KEY_FILE": base.get("EC_WBA_KEY_FILE")
        or str(Path.home() / "ec" / "web-bot-auth" / "key.pem"),
        "EC_WEB_BOT_AUTH_AGENT": base.get("EC_WBA_AGENT") or "https://everything.dativon.com",
    }


def own_code_env(env: dict, product: Path = PRODUCT) -> dict:
    """The page server and the driver import this tree's own code (wt-run at HEAD for rotations), never the
    shared venv's editable install of ~/ec/repo, which may hold half-edited work (coordinator, 2026-12-13)."""
    src = str(product / "src")
    rest = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p and p != src]
    return {**env, "PYTHONPATH": os.pathsep.join([src, *rest])}


class NewPage:
    """Our own page instance for the gate (never Tomer's on 8890), stopped by its PID."""

    def __init__(self, port: int = NEW_PORT, signing: bool = False):
        if port in FORBIDDEN_PORTS:
            raise SystemExit(f"port {port} is reserved")
        self.port, self.proc, self.signing = port, None, signing
        self.base = f"http://127.0.0.1:{port}"

    def page_env(self) -> dict:
        env = own_code_env({
            **os.environ, "EC_HOST": "127.0.0.1", "EC_PORT": str(self.port), "EC_VISIT_PACING": "1",
            "EC_DATA_DIR": str(DATA / "new-data"), "PLAYWRIGHT_BROWSERS_PATH": str(BROWSERS),
        })  # fmt: skip
        env.pop("DEBUG", None)
        env.update(signing_env(self.signing))
        return env

    def __enter__(self) -> "NewPage":
        env = self.page_env()
        log = open(DATA / "new-page.log", "ab")  # noqa: SIM115 - closed in __exit__
        self.log = log
        self.proc = subprocess.Popen(
            ["nice", "-n", "15", str(NEW_VENV / "bin" / "python"), "-m", "everything_checkout.web.app"],
            env=env, cwd=PRODUCT, stdout=log, stderr=log, start_new_session=True,
        )  # fmt: skip
        for _ in range(60):
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", self.port), 0.5):
                return self
            time.sleep(0.5)
        self.__exit__()
        raise SystemExit("the gate's page did not start")

    def __exit__(self, *_) -> None:
        if self.proc is not None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait(5)
            self.proc = None
        with contextlib.suppress(Exception):
            self.log.close()

    def run(self, url: str) -> dict:
        script = PRODUCT / "tools" / "reliability" / "new_engine_dry.py"
        env = own_code_env({**os.environ})
        env.pop("DEBUG", None)
        result, err = _run([str(NEW_VENV / "bin" / "python"), str(script), self.base, url], env, PRODUCT)
        return result or {
            "engine": "new",
            "url": url,
            "passed": False,
            "step": "driver",
            "reason": _tail(err),
        }


# --- a round ------------------------------------------------------------------------------------------------


BLOCK_REST_H = 24


RECIPE_DIRS = (DATA / "new-data" / "recipes", EC / "data" / "recipes", EC / "widget-data" / "recipes")


def recipe_blocked(dirs=RECIPE_DIRS, now: float | None = None) -> set[str]:
    """Stores whose recipe (ours, the page's, the widget's) still holds a back-off (blocked_until in the future)
    or a 403/429 written in the last BLOCK_REST_H: skipped. An expired back-off no longer counts."""
    now = time.time() if now is None else now
    found: set[str] = set()
    for folder in dirs:
        for path in Path(folder).glob("*.json") if Path(folder).is_dir() else ():
            with contextlib.suppress(OSError, ValueError):
                text = path.read_text()
                data = json.loads(text)
                until = float(data.get("blocked_until") or 0)
                recent = now - float(data.get("updated") or now) < BLOCK_REST_H * 3600
                if until > now if "blocked_until" in data else recent and re.search(r"\b(?:403|429)\b", text):
                    found.add(host_of("https://" + path.stem))
    return found


def recently_blocked(path: Path, now: float | None = None) -> set[str]:
    """Stores that answered 403/429 or showed a wall to either engine within BLOCK_REST_H: never retried."""
    now = time.time() if now is None else now
    found: set[str] = set()
    with contextlib.suppress(OSError):
        for line in path.read_text().splitlines():
            with contextlib.suppress(ValueError, KeyError):
                result = json.loads(line)
                at = dt.datetime.fromisoformat(result["at"]).timestamp()
                if now - at < BLOCK_REST_H * 3600 and (result.get("blocked") or blocked(result)):
                    found.add(host_of(result["url"]))
    return found


SHOPIFY_VISITS_PER_DAY = 2


def shopify_visited_twice(
    path: Path, now: float | None = None, limit: int = SHOPIFY_VISITS_PER_DAY
) -> set[str]:
    """Shopify stores the gate visited `limit` times (either engine) in the last 24 h: not visited again until a
    day has passed (Shopify answered 429 to darla and sightglasscoffee after a day of tests, 2026-12-11)."""
    now = time.time() if now is None else now
    counts: dict[str, int] = {}
    with contextlib.suppress(OSError):
        for line in path.read_text().splitlines():
            with contextlib.suppress(ValueError, KeyError):
                result = json.loads(line)
                if result.get("platform") != "shopify":
                    continue
                at = dt.datetime.fromisoformat(result["at"]).timestamp()
                if now - at < 24 * 3600:
                    host = host_of(result["url"])
                    counts[host] = counts.get(host, 0) + 1
    return {host for host, count in counts.items() if count >= limit}


def shopify_resting() -> bool:
    """Shopify rests machine-wide after two of its stores answered 429 within 10 minutes (politeness.py)."""
    from everything_checkout import politeness

    with contextlib.suppress(Exception):
        return bool(politeness.platform_rest_left(VisitBudget(), "shopify"))
    return False


def raw_host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def budget_before(url: str, old: bool, say=print) -> None:
    """The machine-wide politeness budget (everything_checkout/politeness.py), shared with the engine, the
    pages and Builder A's drivers: one new store per 30 s machine-wide. The old engine's own option pick reads
    the product once, outside our engine, so its side also waits for the store's lookup slot (one per 10 min)
    and records it."""
    budget, domain = VisitBudget(pacing=True), raw_host(url)
    asyncio.run(budget.pace_new_store(domain))
    if old:
        while True:
            allowed, left = budget.lookup_allowed(domain)
            if allowed:
                break
            say(f"  politeness budget: {left} s before a lookup at {domain}")
            time.sleep(min(left, 60) or 1)
        budget.record_lookup(domain)


def blocked(result: dict) -> bool:
    return not result.get("passed") and bool(BLOCK_WORDS.search(result.get("reason", "")))


def round_(
    engine: str, stores: list[dict], gap_s: float, label: str, say=print, signing: bool = False
) -> list[dict]:
    DATA.mkdir(parents=True, exist_ok=True)
    DATA.chmod(0o700)
    visits = Visits(DATA / "visits.json")
    resting = recently_blocked(DATA / "results.jsonl") | recipe_blocked()
    for store in stores:
        if host_of(store["url"]) in resting:
            say(
                f"skip {host_of(store['url'])}: it blocked us (403/429 or a wall) in the last {BLOCK_REST_H} h"
            )
    shopify_full = shopify_visited_twice(DATA / "results.jsonl")
    for store in stores:
        if host_of(store["url"]) in shopify_full and host_of(store["url"]) not in resting:
            say(f"skip {host_of(store['url'])}: a Shopify store visited twice in the last 24 h")
    resting |= shopify_full
    stores = [s for s in stores if host_of(s["url"]) not in NEVER_VISIT | resting]
    results = []
    stamp = dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M UTC")
    page = None
    try:
        if engine == "new":
            wait_until_quiet(need_browser=True, say=say)
            page = NewPage(signing=signing).__enter__()
        pending = list(stores)
        last_shopify = 0.0
        while pending:
            if shopify_resting() and any(s.get("platform") == "shopify" for s in pending):
                for store in [s for s in pending if s.get("platform") == "shopify"]:
                    say(
                        f"skip {host_of(store['url'])}: Shopify is resting machine-wide (two 429s); next batch"
                    )
                pending = [s for s in pending if s.get("platform") != "shopify"]
                if not pending:
                    break
            lookups = {}
            with contextlib.suppress(OSError, ValueError):
                lookups = json.loads(VisitBudget().path.read_text()).get("lookups", {})
            index, start = pick_next(
                pending, visits.seen, visits.last_any, gap_s, lookups, time.time(), last_shopify
            )
            store = pending.pop(index)
            host = host_of(store["url"])
            while (left := start - time.time()) > 0:  # the soonest store; others ready later come back
                say(f"  next ready: {host} in {int(left)} s")
                time.sleep(min(left, 60))
            visits.wait_for(host, gap_s, say=say)
            wait_until_quiet(need_browser=engine == "old", say=say)
            say(f"{engine}: {host}")
            budget_before(store["url"], old=engine == "old", say=say)
            visits.mark(host)
            if store.get("platform") == "shopify":
                last_shopify = time.time()
            result = run_old(store["url"]) if engine == "old" else page.run(store["url"])
            with contextlib.suppress(Exception):
                VisitBudget(pacing=True).record_visit(raw_host(store["url"]))
            if engine == "new":
                result["signing"] = "on" if signing else "off"
            result.update(store=store.get("name") or host, platform=store.get("platform", ""), label=label,
                          round=stamp, at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
                          blocked=blocked(result))  # fmt: skip
            visits.mark(host)
            results.append(result)
            with open(DATA / "results.jsonl", "a") as out:
                out.write(json.dumps(result) + "\n")
            say(
                f"  {'PASS' if result['passed'] else 'FAIL'} {result.get('elapsed_ms')} ms {result['reason'][:120]}"
            )
    finally:
        if page is not None:
            page.__exit__()
    return results


# --- the report ---------------------------------------------------------------------------------------------


def _s(ms) -> str:
    return f"{ms / 1000:.1f} s" if isinstance(ms, int | float) else ""


def _usd(cents) -> str:
    return f"${cents / 100:.2f}" if isinstance(cents, int) else "?"


def _median(values: list) -> str:
    values = [v for v in values if isinstance(v, int | float)]
    return _s(statistics.median(values)) if values else "n/a"


def summary(results: list[dict]) -> dict:
    passed = [r for r in results if r.get("passed")]
    return {
        "runs": len(results),
        "passed": len(passed),
        "rate": f"{100 * len(passed) / len(results):.0f}%" if results else "n/a",
        "median_total": _median([r.get("total_ms") for r in passed]),
        "median_done": _median([r.get("card_ms") for r in passed]),
        "median_total_net": _median([_net(r, "total_ms") for r in passed]),
        "median_done_net": _median([_net(r, "card_ms") for r in passed]),
        "paced": any(r.get("pacing_ms") for r in results),
    }


def _net(result: dict, key: str):
    """A time without the engine's own politeness waits (pacing_ms, from its notes)."""
    value = result.get(key)
    return value - (result.get("pacing_ms") or 0) if isinstance(value, int | float) else None


def _row(result: dict | None) -> list[str]:
    if result is None:
        return ["", "", "", ""]
    verdict = "pass" if result.get("passed") else ("blocked" if result.get("blocked") else "fail")
    why = "" if result.get("passed") else (result.get("reason") or result.get("step", ""))
    if asked := result.get("asked"):
        shown, final = asked.get("shown"), asked.get("final")
        why = (
            f"total changed after full price ({_usd(shown)} shown, {_usd(final)} at Pay); confirmed once "
            + why
        )
    why = why.replace("|", "/").replace("\n", " ")[:110]
    times = [_s(result.get("total_ms")), _s(result.get("card_ms"))]
    if result.get("pacing_ms"):
        times = [f"{t} ({_s(_net(result, k))} excl. pacing)" if t else t for t, k in
                 zip(times, ("total_ms", "card_ms"), strict=True)]  # fmt: skip
    return [verdict, *times, why]


def method(result: dict | None) -> str:
    """The rung of the method ladder that got the store through (the last tier tried), with the ones before."""
    tiers = [t for t in (result or {}).get("methods") or [] if t]
    if not tiers:
        return ""
    return tiers[-1] if len(tiers) == 1 else f"{tiers[-1]} (after {', '.join(tiers[:-1])})"


def verdict(old: dict | None, new: dict | None) -> str:
    """New vs old on one store: beats (passes where old failed, or passes faster), matches, or not yet."""
    if not new:
        return ""
    old_ok, new_ok = bool(old and old.get("passed")), bool(new.get("passed"))
    if not new_ok:
        return "not yet" if old_ok else "both fail" if old else "fails"
    if not old_ok:
        return "beats (old fails)" if old else "passes"
    o, n = old.get("card_ms"), new.get("card_ms")
    if isinstance(o, int | float) and isinstance(n, int | float) and n < o:
        return f"beats ({o / max(n, 1):.1f}x faster)"
    return "matches"


def render(title: str, old: list[dict], new: list[dict], note: str = "") -> str:
    when = (old or new)[0]["round"] if (old or new) else ""
    lines = [f"## {title} ({when})", ""]
    if note:
        lines += [note, ""]
    by_store: dict[str, dict] = {}
    for result in old:
        by_store.setdefault(result["store"], {"platform": result.get("platform", "")})["old"] = result
    for result in new:
        by_store.setdefault(result["store"], {"platform": result.get("platform", "")})["new"] = result
    if old and new:
        lines += [
            "| Store | Platform | Old | Old: full price | Old: card in | Old: why | New | New: full price | "
            "New: card in | New: why | New: method | New vs old |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for store, row in by_store.items():
            cells = [store, row["platform"], *_row(row.get("old")), *_row(row.get("new"))]
            cells += [method(row.get("new")), verdict(row.get("old"), row.get("new"))]
            lines.append("| " + " | ".join(cells) + " |")
        lines += [
            "",
            "| Engine | Runs | Passed | Success rate | Median full price | Median card in |",
            "|---|---|---|---|---|---|",
        ]
        for name, results in (("old", old), ("new", new)):
            s = summary(results)
            lines.append(
                f"| {name} | {s['runs']} | {s['passed']} | {s['rate']} | {s['median_total']} | {s['median_done']} |"
            )
        both = [r for r in by_store.values() if r.get("old", {}).get("passed")]
        held = [r for r in both if r.get("new", {}).get("passed")]
        lines += [
            "",
            f"Stores the old engine passed: {len(both)}. The new engine passed {len(held)} of them.",
        ]
        missing = [
            store
            for store, r in by_store.items()
            if r.get("old", {}).get("passed") and not r.get("new", {}).get("passed")
        ]
        if missing:
            lines.append("Old passes, new fails (port the missing handling): " + ", ".join(missing) + ".")
    else:
        results = old or new
        lines += [
            "| Store | Platform | Result | Full price | Card in | Why | Method |",
            "|---|---|---|---|---|---|---|",
        ]
        for store, row in by_store.items():
            one = row.get("old") or row.get("new")
            lines.append(
                "| " + " | ".join([store, row["platform"], *_row(one), method(row.get("new"))]) + " |"
            )
        s = summary(results)
        lines += ["", f"Runs {s['runs']}, passed {s['passed']} ({s['rate']}), median full price {s['median_total']}, "
                  f"median card in {s['median_done']}."]  # fmt: skip
        if s["paced"]:
            lines.append(f"Without the engine's politeness waits: median full price {s['median_total_net']}, "
                         f"median card in {s['median_done_net']}.")  # fmt: skip
    return "\n".join(lines) + "\n"


def render_signing(off: list[dict], on: list[dict]) -> str:
    """Web Bot Auth measurement: the same stores with signing off and on, pass rates side by side (some sites
    block every signed bot; others let a known one through)."""
    stores: dict = {}
    for kind, results in (("off", off), ("on", on)):
        for result in results:
            stores.setdefault(result["store"], {"platform": result.get("platform", "")})[kind] = result

    def cell(result: dict | None) -> str:
        if result is None:
            return "not run"
        return "pass" if result.get("passed") else ("blocked" if result.get("blocked") else "fail")

    lines = ["", "### Web Bot Auth: unsigned vs signed", "",
             "| Store | Platform | Unsigned | Signed | Difference | Signed reason |",
             "|---|---|---|---|---|---|"]  # fmt: skip
    for store, row in sorted(stores.items()):
        a, b = row.get("off"), row.get("on")
        diff = ""
        if a and b and a.get("passed") != b.get("passed"):
            diff = "signing helps" if b.get("passed") else "signing hurts"
        reason = "" if not b or b.get("passed") else str(b.get("reason", ""))[:80].replace("|", "/")
        lines.append(f"| {store} | {row['platform']} | {cell(a)} | {cell(b)} | {diff} | {reason} |")

    def rate(results: list[dict]) -> str:
        return (
            f"{sum(1 for r in results if r.get('passed'))} of {len(results)} passed"
            if results
            else "none run"
        )

    lines += ["", f"Unsigned: {rate(off)}. Signed: {rate(on)}.", ""]
    return "\n".join(lines)


def append_report(section: str, path: Path = REPORT) -> None:
    text = path.read_text() if path.exists() else ""
    path.write_text(text.rstrip("\n") + "\n\n" + section if text else section)


def past_results(label: str, since: str, path: Path | None = None) -> tuple[list[dict], list[dict]]:
    """The last run per store and engine for `label` at or after `since` (ISO), from results.jsonl."""
    path = path or DATA / "results.jsonl"
    last: dict[tuple[str, str], dict] = {}
    with contextlib.suppress(OSError):
        for line in path.read_text().splitlines():
            result = json.loads(line)
            if result.get("label") == label and result.get("at", "") >= since:
                last[(result["engine"], result["store"])] = result
    pick = lambda engine: [r for (e, _), r in last.items() if e == engine]  # noqa: E731
    return pick("old"), pick("new")


# --- rotation: a daily slice of a big list, each store at most once a week -----------------------------------

ROTATE_DAYS = 7


def last_visits(path: Path | None = None, visits_path: Path | None = None) -> dict[str, float]:
    """When each store host was last visited by any gate run (results.jsonl and visits.json)."""
    seen: dict[str, float] = {}
    with contextlib.suppress(OSError):
        for line in (path or DATA / "results.jsonl").read_text().splitlines():
            with contextlib.suppress(ValueError, KeyError):
                result = json.loads(line)
                at = dt.datetime.fromisoformat(result["at"]).timestamp()
                host = host_of(result["url"])
                seen[host] = max(seen.get(host, 0.0), at)
    with contextlib.suppress(OSError, ValueError):
        for host, at in json.loads((visits_path or DATA / "visits.json").read_text()).items():
            seen[host] = max(seen.get(host, 0.0), float(at))
    return seen


def parse_caps(values: list[str]) -> dict[str, int]:
    """["shopify=4", "wix=2,ecwid=1"] -> {"shopify": 4, "wix": 2, "ecwid": 1}. Raises ValueError on a bad one."""
    caps = {}
    for value in values:
        for part in filter(None, (v.strip() for v in value.split(","))):
            platform, _, count = part.partition("=")
            if not platform.strip() or not count.strip().isdigit():
                raise ValueError(f"--cap wants platform=N, not {part!r}")
            caps[platform.strip().lower()] = int(count)
    return caps


def rotation_pick(
    stores: list[dict],
    n: int,
    seen: dict[str, float],
    now: float,
    days: int = ROTATE_DAYS,
    caps: dict[str, int] | None = None,
) -> list[dict]:
    """About `n` stores for today: only stores not visited in the last `days` days, platform quotas in proportion
    to the list (rounded, then topped up from the platforms that still have stores), the longest-unvisited first
    within a platform (never visited first, then list order). Shared checkout hosts count as one store. `caps`
    ({"shopify": 4}) is the most stores of a platform per run; its leftover slots go to the other platforms."""
    caps = dict(caps or {})
    caps["shopify"] = min(caps.get("shopify", SHOPIFY_PER_BATCH), SHOPIFY_PER_BATCH)
    eligible: dict[str, list[dict]] = {}
    for store in stores:
        if now - seen.get(host_of(store["url"]), 0.0) >= days * 86400:
            eligible.setdefault(store.get("platform") or "other", []).append(store)
    for group in eligible.values():
        group.sort(key=lambda s: seen.get(host_of(s["url"]), 0.0))  # stable: list order breaks ties
    weights: dict[str, int] = {}
    for store in stores:
        weights[store.get("platform") or "other"] = weights.get(store.get("platform") or "other", 0) + 1
    total = sum(weights.values()) or 1
    quota = {
        p: min(len(eligible.get(p, [])), round(n * w / total), caps.get(p, n)) for p, w in weights.items()
    }
    left = n - sum(quota.values())
    while left > 0:
        room = [p for p in weights if min(len(eligible.get(p, [])), caps.get(p, n)) > quota[p]]
        if not room:
            break
        best = max(room, key=lambda p: (weights[p] / total * n - quota[p], weights[p]))
        quota[best] += 1
        left -= 1
    chosen, hosts = [], set()
    for platform in weights:
        for store in eligible.get(platform, []):
            if len([c for c in chosen if (c.get("platform") or "other") == platform]) >= quota[platform]:
                break
            if host_of(store["url"]) in hosts:
                continue
            hosts.add(host_of(store["url"]))
            chosen.append(store)
    return chosen


def pass_rates(label: str, since: float, path: Path | None = None) -> dict[str, tuple[int, int]]:
    """Per platform, (runs, passed) of the new engine's `label` runs since `since`; the last run per store."""
    last: dict[str, dict] = {}
    with contextlib.suppress(OSError):
        for line in (path or DATA / "results.jsonl").read_text().splitlines():
            with contextlib.suppress(ValueError, KeyError):
                result = json.loads(line)
                if result.get("label") != label or result.get("engine") != "new":
                    continue
                if dt.datetime.fromisoformat(result["at"]).timestamp() >= since:
                    last[host_of(result["url"])] = result
    rates: dict[str, tuple[int, int]] = {}
    for result in last.values():
        if result.get(
            "store_side"
        ):  # sold out at the store: not a run of the engine (new_engine_dry.SOLD_OUT)
            continue
        runs, passed = rates.get(result.get("platform") or "other", (0, 0))
        rates[result.get("platform") or "other"] = (runs + 1, passed + bool(result.get("passed")))
    return rates


def render_rates(rates: dict[str, tuple[int, int]], days: int = ROTATE_DAYS) -> str:
    lines = [f"Per platform, the last {days} days of rotation runs (new engine, last run per store):", "",
             "| Platform | Stores run | Passed | Pass rate |", "|---|---|---|---|"]  # fmt: skip
    for platform, (runs, passed) in sorted(rates.items(), key=lambda kv: -kv[1][0]):
        lines.append(f"| {platform} | {runs} | {passed} | {100 * passed / runs:.0f}% |")
    runs, passed = sum(r for r, _ in rates.values()), sum(p for _, p in rates.values())
    if runs:
        lines.append(f"| all | {runs} | {passed} | {100 * passed / runs:.0f}% |")
    return "\n".join(lines) + "\n"


def run_lock(path: Path | None = None):
    """One gate run at a time on this machine (2026-12-13: a re-check and a rotation ran at once on the same page
    port). Returns the open lock file (kept for the run), or None when another run holds it. rotation_batch.sh
    asks the same lock (flock -n) instead of matching command lines."""
    path = path or DATA / "gate.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a")  # noqa: SIM115 (held open for the whole run)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def main(argv: list[str] | None = None) -> None:
    global MIN_SAME_STORE_S
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--engine", choices=("old", "new", "both"), default="new")
    parser.add_argument("--stores", type=Path, required=True)
    parser.add_argument("--label", default="regression")
    parser.add_argument(
        "--gap", type=float, default=60.0, help="seconds between any two store visits (>= 60)"
    )
    parser.add_argument("--only", default="", help="comma-separated store names to run")
    parser.add_argument(
        "--same-store-min",
        type=float,
        default=MIN_SAME_STORE_S / 60,
        help="minutes between visits to one store (>= 10)",
    )
    parser.add_argument("--no-report", action="store_true")
    parser.add_argument(
        "--signing",
        choices=("off", "on", "both"),
        default="off",
        help="Web Bot Auth for the new engine: off (default), on (our own key), or both rounds, compared",
    )
    parser.add_argument(
        "--section", default="", help="only the store tables under the heading with these words"
    )
    parser.add_argument("--plan", action="store_true", help="show the round's plan and visit nothing")
    parser.add_argument(
        "--rotate", type=int, default=0, help="a daily slice: about N stores, none visited in the last 7 days"
    )
    parser.add_argument(
        "--cap",
        action="append",
        default=[],
        help="with --rotate: at most N stores of a platform per run, e.g. --cap wix=2 (repeatable); Shopify is "
        f"never more than {SHOPIFY_PER_BATCH}",
    )
    parser.add_argument(
        "--from-results", default="", help="no visits: report runs of --label at or after this UTC time"
    )
    args = parser.parse_args(argv)
    # SIGTERM ends the run through its finally blocks, so the gate's own page server is stopped too (10:00
    # 2026-12-13: a stopped gate left its web.app running).
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    if not args.from_results and not args.plan:
        lock = run_lock()
        if lock is None:
            print("another gate run is going; skip")
            return
    if args.from_results:
        old, new = past_results(args.label, args.from_results)
        section = render("Reliability gate: old vs new" if old and new else args.label.capitalize(), old, new)
        print(section)
        if not args.no_report:
            append_report(section)
        return
    MIN_SAME_STORE_S = max(1800, int(args.same_store_min * 60))
    if args.gap < 60:
        raise SystemExit("--gap must be at least 60 seconds")
    stores = read_stores(args.stores, args.section)
    if args.only:
        wanted = set(args.only.split(","))
        stores = [s for s in stores if s.get("name") in wanted]
    if args.rotate:
        resting = recently_blocked(DATA / "results.jsonl") | recipe_blocked()
        stores = [s for s in stores if host_of(s["url"]) not in NEVER_VISIT | resting]
        stores = rotation_pick(stores, args.rotate, last_visits(), time.time(), caps=parse_caps(args.cap))
        counts: dict[str, int] = {}
        for store in stores:
            counts[store.get("platform") or "other"] = counts.get(store.get("platform") or "other", 0) + 1
        print(f"Rotation: {len(stores)} stores today " + ", ".join(f"{p} {n}" for p, n in counts.items()))
    if args.plan:
        engines = ["old", "new"] if args.engine == "both" else [args.engine]
        print(show_plan(plan(engines, stores, args.gap), missing_links(args.stores, args.section)))
        return
    old = round_("old", stores, args.gap, args.label) if args.engine in ("old", "both") else []
    runs_new = args.engine in ("new", "both")
    new = round_("new", stores, args.gap, args.label, signing=args.signing == "on") if runs_new else []
    signed = (
        round_("new", stores, args.gap, args.label, signing=True)
        if runs_new and args.signing == "both"
        else []
    )
    title = (
        "Reliability gate: old vs new"
        if args.engine == "both"
        else f"{args.label.capitalize()}: {args.engine} engine"
    )
    section = render(title, old, new)
    if signed:
        section += render_signing(new, signed)
    if args.rotate:
        section += "\n" + render_rates(pass_rates(args.label, time.time() - ROTATE_DAYS * 86400))
    print(section)
    if not args.no_report:
        append_report(section)


if __name__ == "__main__":
    sys.exit(main())
