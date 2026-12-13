"""httpx for no-browser lookups on the public pages, through the SSRF guard (moved from the old demo/quotes.py)."""

import httpx

from everything_checkout.guard.netguard import check_url
from everything_checkout.stores import lookup as lookup_mod


def guarded_client(proxy_url: str | None, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """httpx for lookups: every request (redirects too) is checked here, and leaves through the guard proxy,
    which checks the resolved address. `transport` replaces the network in tests."""

    def check(request: httpx.Request) -> None:
        check_url(str(request.url))

    return httpx.Client(
        headers=lookup_mod.HEADERS,
        follow_redirects=True,
        max_redirects=5,
        timeout=8,
        proxy=proxy_url if transport is None else None,
        transport=transport,
        event_hooks={"request": [check]},
    )
