"""Never Forget event bus (WS4).

`emit(kind, **data)` is the one call every module uses. It:
  1. builds an event dict {id, t, kind, ...data} with secret keys dropped
     (debug_url / cdp_url and anything that looks like them never leave this function),
  2. prints one JSON line to stdout (same as the old stub, handy in logs),
  3. publishes it to in-process subscribers (the web server, if it runs in this process),
  4. if NF_EVENTS_URL is set (e.g. http://127.0.0.1:9100/api/event), POSTs it there in a
     background thread with header X-NF-Token: <token>, so a separate agent process can feed
     the mission-control page. Network failures never raise into the agent.

Kinds: log, step, browser, option, guard, receipt, error, budget, run (status=start|end).
Token: env NF_EVENTS_TOKEN, else ~/hack-settings/nf_events_token (created on first use by
`token()`), shared by the web server and the agent process on the same machine.
"""
from __future__ import annotations

import atexit
import itertools
import json
import os
import queue
import secrets
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Callable

SECRET_KEYS = {"debug_url", "cdp_url", "cdp", "ws_url", "wss_url", "devtools_url", "api_key", "token"}
TOKEN_FILE = Path.home() / "hack-settings" / "nf_events_token"
HISTORY_MAX = 500

_ids = itertools.count(1)
_lock = threading.Lock()
_subs: list[Callable[[dict], None]] = []
history: deque[dict] = deque(maxlen=HISTORY_MAX)


def _scrub(v: Any) -> Any:
    """Recursively drop secret keys (debug/cdp URLs) from dicts and lists."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            kl = str(k).lower()
            if kl in SECRET_KEYS or "debug_url" in kl or "cdp" in kl:
                continue
            out[k] = _scrub(x)
        return out
    if isinstance(v, (list, tuple)):
        return [_scrub(x) for x in v]
    if hasattr(v, "__dataclass_fields__"):
        from dataclasses import asdict
        return _scrub(asdict(v))
    return v


def make_event(kind: str, data: dict) -> dict:
    ev = {"id": next(_ids), "t": time.time(), "kind": str(kind)}
    ev.update(_scrub(data))
    ev["kind"] = str(kind)
    return json.loads(json.dumps(ev, default=str))  # JSON-safe copy


def subscribe(fn: Callable[[dict], None]) -> Callable[[], None]:
    """Register fn(event) for every published event; returns an unsubscribe function."""
    with _lock:
        _subs.append(fn)

    def _unsub():
        with _lock:
            if fn in _subs:
                _subs.remove(fn)
    return _unsub


def publish(ev: dict) -> dict:
    """Publish an already-built event locally (no stdout, no HTTP push). Used by the web server."""
    with _lock:
        history.append(ev)
        subs = list(_subs)
    for fn in subs:
        try:
            fn(ev)
        except Exception:
            pass
    return ev


def clear_history() -> None:
    with _lock:
        history.clear()


# ---- optional HTTP push to the web server -------------------------------------------------
_pushq: "queue.Queue[dict]" = queue.Queue(maxsize=2000)
_pusher: threading.Thread | None = None


def token() -> str:
    """Shared secret for POST /api/event. Env first, then the private token file (created if absent)."""
    t = os.environ.get("NF_EVENTS_TOKEN", "").strip()
    if t:
        return t
    try:
        if TOKEN_FILE.exists():
            t = TOKEN_FILE.read_text().strip()
            if t:
                return t
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        t = secrets.token_urlsafe(24)
        TOKEN_FILE.write_text(t)
        os.chmod(TOKEN_FILE, 0o600)
        return t
    except Exception:
        return ""


def _push_loop():
    url = os.environ.get("NF_EVENTS_URL", "").strip()
    tok = token()
    while True:
        ev = _pushq.get()
        try:
            req = urllib.request.Request(
                url, data=json.dumps(ev).encode(), method="POST",
                headers={"Content-Type": "application/json", "X-NF-Token": tok})
            urllib.request.urlopen(req, timeout=3).read()
        except Exception:
            pass  # never break the agent because the page is down


def _push(ev: dict):
    global _pusher
    if not os.environ.get("NF_EVENTS_URL", "").strip():
        return
    if _pusher is None or not _pusher.is_alive():
        _pusher = threading.Thread(target=_push_loop, daemon=True, name="nf-events-push")
        _pusher.start()
    try:
        _pushq.put_nowait(ev)
    except queue.Full:
        pass


def flush(timeout: float = 3.0):
    """Wait (briefly) until queued HTTP pushes are sent; call at the end of a short-lived process."""
    end = time.time() + timeout
    while not _pushq.empty() and time.time() < end:
        time.sleep(0.05)
    time.sleep(0.1)


@atexit.register
def _flush_at_exit():
    if os.environ.get("NF_EVENTS_URL", "").strip() and _pusher is not None:
        flush(3.0)


def emit(kind: str, **data) -> dict:
    ev = make_event(kind, data)
    try:
        print(json.dumps(ev), flush=True)
    except Exception:
        pass
    publish(ev)
    _push(ev)
    return ev


if __name__ == "__main__":  # smoke test: python -m nf.events  (pushes if NF_EVENTS_URL is set)
    emit("run", status="start", friend="Artem")
    emit("log", msg="hello from nf.events", debug_url="SHOULD_NOT_APPEAR")
    flush()
