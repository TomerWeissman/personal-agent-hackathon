"""Store memory: Never Forget learns from its own runs which shops waste time.

After every search and checkout it records, per shop host, what happened (dead site, blocked us, checkout failed,
or worked). Before the next search it skips shops that keep failing, so the products checked are the ones that can
actually be bought. Every skip and every lesson is a traceroot span ('store_memory.skip' / 'store_memory.learn').

Rules (simple on purpose):
  - a dead site (address doesn't exist)             -> skipped after 1 failure
  - blocked / wrong page / checkout didn't go through -> skipped after 2 failures with no success since
  - a success resets the shop; lessons expire after 7 days
File: ~/hack-settings/nf-store-memory.json (no personal data: host names and counts only).
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from nf import tracing

PATH = Path(os.environ.get("NF_STORE_MEMORY", str(Path.home() / "hack-settings" / "nf-store-memory.json")))
TTL_S = 7 * 24 * 3600
_lock = threading.Lock()


def host(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower().removeprefix("www.")


def _load() -> dict:
    try:
        return json.loads(PATH.read_text())
    except Exception:
        return {}


def _save(mem: dict) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(mem, indent=1, sort_keys=True))
    tmp.replace(PATH)


def kind_of(reason: str) -> str | None:
    """Map a store-check / checkout reason to a lesson kind, or None if it says nothing about the shop."""
    r = (reason or "").lower()
    if ("doesn't exist" in r or "site may be gone" in r or "name or service" in r or "couldn't be reached" in r
            or "certificate" in r):
        return "dead"
    if "refused" in r or "bot" in r or "blocked" in r or "leads to another page" in r or "429" in r:
        return "blocked"
    if "checkout" in r:
        return "checkout_failed"
    return None


def learn(url: str, ok: bool, reason: str = "") -> None:
    h = host(url)
    if not h:
        return
    k = None if ok else kind_of(reason)
    if not ok and not k:
        return                                   # e.g. sold out / over budget: the product's fault, not the shop's
    with _lock:
        mem = _load()
        e = mem.get(h) or {"fails": 0, "ok": 0}
        if ok:
            e.update(fails=0, ok=e.get("ok", 0) + 1, kind="ok", reason="")
        else:
            e.update(fails=e.get("fails", 0) + 1, kind=k, reason=reason[:120])
        e["t"] = time.time()
        mem[h] = e
        _save(mem)


def learn_many(results: list[tuple[str, bool, str]]) -> int:
    """Record a batch [(url, ok, reason)]; returns how many lessons were stored."""
    n = 0
    with tracing.span("store_memory.learn", n=len(results)) as sp:
        for url, ok, reason in results:
            try:
                if ok or kind_of(reason):
                    learn(url, ok, reason)
                    n += 1
            except Exception:
                pass
        sp.output({"stored": n})
    return n


def should_skip(url: str) -> str | None:
    """Reason to skip this shop, or None."""
    e = _load().get(host(url))
    if not e or time.time() - e.get("t", 0) > TTL_S:
        return None
    if e.get("kind") == "dead" and e.get("fails", 0) >= 1:
        return f"site was gone last time ({e.get('reason', '')[:60]})"
    if e.get("fails", 0) >= 2:
        return f"failed {e['fails']}x in past runs ({e.get('kind')})"
    return None


def stats() -> dict:
    mem = _load()
    now = time.time()
    live = {h: e for h, e in mem.items() if now - e.get("t", 0) <= TTL_S}
    return {"shops": len(live), "skipping": sum(1 for h in live if should_skip("https://" + h)),
            "good": sum(1 for e in live.values() if e.get("kind") == "ok")}
