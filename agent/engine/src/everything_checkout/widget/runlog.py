"""The demo's run log (Tomer, 2026-12-11: capture every bug while he tests): one JSON line per finished run in
<data dir>/runs.jsonl, built from the engine's own events. Store domain, platform, the rung that ran, the stage it
ended in, the plain reason, the timings and whether the live view showed frames. Never buyer data: no email,
address, name or card (reasons are scrubbed with the buyer's own values), and links only as host + path.
"""

import json
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from everything_checkout.safety import scrub

KEEP_BYTES = 5_000_000  # the log is cut back to its newest half past this size


def short_link(url: str) -> str:
    parts = urlsplit(url or "")
    return f"{(parts.hostname or '').lower()}{parts.path}"[:200]


class RunLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.runs: dict[str, dict] = {}
        self.context: dict = {}  # store, platform, link, secrets (buyer values to scrub, never written)
        self.frames_seen = lambda: False
        self._lock = threading.Lock()

    def begin(self, store: str, platform: str, link: str, secrets: list[str]) -> None:
        self.context = {
            "store": store,
            "platform": platform,
            "link": short_link(link),
            "secrets": list(secrets),
        }

    def feed(self, event: dict) -> dict | None:
        """Takes one engine event; returns the line written when a run ended, else None."""
        kind, run_id = event.get("type"), event.get("run")
        if kind == "phase" and event.get("phase") in ("staging", "paying") and run_id:
            self.runs[run_id] = {"run": run_id, "kind": "prestage" if event["phase"] == "staging" else "pay",
                                 "started": time.time(), "stages": {}, "stage": "", "method": ""}  # fmt: skip
            self.last_run = run_id
            return None
        run = self.runs.get(run_id) if run_id else self._latest()
        if run is None:
            return None
        if kind in ("prices", "ready") and event.get("method"):
            run["method"] = str(event["method"])[:20]
        if kind == "stage" and event.get("status") in ("done", "failed"):
            run["stages"][str(event.get("name", ""))[:40]] = event.get("ms")
            run["stage"] = str(event.get("name", ""))[:40]
        elif kind == "ready" and run["kind"] == "prestage":
            return self._finish(run, "ok", "staged")
        elif kind == "error":
            return self._finish(run, "failed", event.get("message", ""))
        elif kind == "outcome":
            status = str(event.get("status", ""))
            result = "ok" if status in ("dry_run_ok", "placed") else status or "unclear"
            return self._finish(run, result, event.get("message", ""))
        return None

    def _latest(self) -> dict | None:
        return self.runs.get(getattr(self, "last_run", ""))

    def _finish(self, run: dict, result: str, reason: str) -> dict:
        self.runs.pop(run["run"], None)
        line = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "run": run["run"],
            "kind": run["kind"],
            "result": result,
            "store": self.context.get("store", ""),
            "platform": self.context.get("platform", ""),
            "link": self.context.get("link", ""),
            "method": run["method"],
            "stage": run["stage"],
            "reason": scrub(reason, self.context.get("secrets", []))[:300],
            "stages_ms": run["stages"],
            "total_ms": int((time.time() - run["started"]) * 1000),
            "live_view_frames": bool(self.frames_seen()),
        }
        self.write(self.path, line)
        return line

    def write(self, path: Path, line: dict) -> None:
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a") as out:
                out.write(json.dumps(line, sort_keys=True) + "\n")
            if path.stat().st_size > KEEP_BYTES:
                lines = path.read_text().splitlines()
                path.write_text("\n".join(lines[len(lines) // 2 :]) + "\n")
