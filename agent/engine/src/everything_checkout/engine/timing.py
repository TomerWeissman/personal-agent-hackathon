"""Per-stage timings for every run, streamed to the page as they happen and kept in the run history."""

import contextlib
import time
import uuid
from collections.abc import Callable


class Run:
    """One pre-stage or purchase. `emit` gets small dicts the page draws (never any card data)."""

    def __init__(self, kind: str, emit: Callable[[dict], None], started: float | None = None):
        self.id = uuid.uuid4().hex[:10]
        self.kind = kind
        self.emit = emit
        self.t0 = started if started is not None else time.perf_counter()
        self.stages: list[dict] = []
        self.tier = ""
        self.notes: list[str] = []
        self.on_prices = None  # set by the engine: a handler reports an early full price through it

    def ms(self) -> int:
        return int((time.perf_counter() - self.t0) * 1000)

    def send(self, kind: str, **data) -> None:
        self.emit({"run": self.id, "kind": self.kind, "type": kind, "at_ms": self.ms(), **data})

    def set_tier(self, tier: str) -> None:
        self.tier = tier
        self.send("tier", tier=tier)

    def note(self, text: str) -> None:
        self.notes.append(text)
        self.send("note", text=text)

    @contextlib.asynccontextmanager
    async def stage(self, name: str):
        start = time.perf_counter()
        self.send("stage", name=name, status="start")
        status = "done"
        try:
            yield
        except BaseException:
            status = "failed"
            raise
        finally:
            took = int((time.perf_counter() - start) * 1000)
            self.stages.append({"name": name, "ms": took, "status": status})
            self.send("stage", name=name, status=status, ms=took)

    def summary(self) -> dict:
        return {"run": self.id, "kind": self.kind, "tier": self.tier, "total_ms": self.ms(), "stages": self.stages,
                "notes": self.notes}  # fmt: skip
