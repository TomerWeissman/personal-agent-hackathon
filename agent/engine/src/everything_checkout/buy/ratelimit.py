"""Per-IP and per-key limits in memory, and the client's address. Ported from the Checkout API (release/dec10-speed,
products/checkout_api/src/checkout_api/ratelimit.py: `client_ip` trusts CF-Connecting-IP only on a request from
loopback, i.e. from cloudflared on this machine; buckets per key and window). Here (R1): 10 sign-in requests per
client IP per hour."""

import time
from collections import defaultdict

LOOPBACK = {"127.0.0.1", "::1"}


def client_ip(request) -> str:
    peer = request.client.host if request.client else ""
    if peer in LOOPBACK and request.headers.get("cf-connecting-ip"):
        return request.headers["cf-connecting-ip"].strip()[:64]
    return peer


class Limiter:
    def __init__(self, limits: dict[str, tuple[int, float]], clock=time.monotonic):
        self.limits, self.clock = limits, clock
        self.hits: dict[tuple[str, str], list[float]] = defaultdict(list)

    def allow(self, key: str, kind: str) -> bool:
        most, window = self.limits[kind]
        now = self.clock()
        hits = [t for t in self.hits[(key, kind)] if t > now - window]
        if len(hits) >= most:
            self.hits[(key, kind)] = hits
            return False
        self.hits[(key, kind)] = [*hits, now]
        return True
