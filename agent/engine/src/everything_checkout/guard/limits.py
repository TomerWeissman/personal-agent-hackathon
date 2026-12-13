"""In-memory rate limits for the public demo: sliding windows per key (visitor IP, store domain)."""

import time
from collections import defaultdict, deque


class Window:
    """At most `count` events per `seconds` for each key."""

    def __init__(self, count: int, seconds: float, clock=time.monotonic):
        self.count, self.seconds, self.clock = count, seconds, clock
        self._events: dict[str, deque] = defaultdict(deque)

    def _trim(self, key: str) -> deque:
        events = self._events[key]
        cutoff = self.clock() - self.seconds
        while events and events[0] <= cutoff:
            events.popleft()
        return events

    def allow(self, key: str) -> bool:
        """Records the event and returns True, or returns False (nothing recorded) when over the limit."""
        events = self._trim(key)
        if len(events) >= self.count:
            return False
        events.append(self.clock())
        if len(self._events) > 50_000:  # bounded memory under a flood
            for stale in [k for k, v in self._events.items() if not v][:10_000]:
                del self._events[stale]
        return True

    def retry_after(self, key: str) -> int:
        events = self._trim(key)
        return 0 if len(events) < self.count else max(1, int(events[0] + self.seconds - self.clock()) + 1)
