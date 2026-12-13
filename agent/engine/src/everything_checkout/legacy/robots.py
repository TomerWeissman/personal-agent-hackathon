# Forked verbatim (imports rewritten) from products/agent_card/checkout_worker/src/checkout_worker/robots.py
# at release/dec10-speed b6a4d6af. Used only as the fallback walk; see legacy/__init__.py.
"""robots.txt, per the prototype's checkout notes and ADR-0015.

ADR-0015 lets a purchase the owner asked for skip robots.txt; ADR-0020 skips it for every account
(WORKER_SKIP_ROBOTS_ACCOUNTS=*). An account that skips it never fetches it at all: its status said nothing
about the store's pages, yet a 403 on robots.txt ended jobs as "robots.txt: … a block" (payhip.com,
falconembroidery.com, 2026-11-10). A block shows on the store's own pages, where the walk reads it. For an
account that obeys robots.txt, RFC 9309 holds: a 4xx means no rules; a 5xx means it can't be read, so the
cart is treated as forbidden.

Rules are read as RFC 9309 says: the longest matching rule wins (an Allow on a tie), with `*` and `$`. The
standard library's parser takes the first match on some Python versions (3.14.4, the VPS's), so a leading
`Allow: /` let everything through. Besides /cart and /checkout up front, every page the walk lands on is
checked (RobotsGuard), on whatever host it is: a platform's own checkout path (Square's /s/checkout/) is
only known once the store sends us there. A forbidden page ends the job at once, before anything is pressed.
"""

import contextlib
import re
from collections.abc import Callable
from urllib.parse import urlsplit

from playwright.sync_api import Page

from everything_checkout.legacy.walls import Wall

USER_AGENT = "*"
ROBOTS_UNREADABLE = (
    "robots.txt answered {status}, so the store's rules can't be read, and this account isn't cleared to "
    "skip them (ADR-0015)"
)
# The usual cart and checkout, then platforms' own (BigCommerce, Square Online): a store's rules name only
# paths it has, so a rule against one of these is a rule against its checkout.
CHECKOUT_PATHS = ("/cart", "/checkout", "/cart.php", "/checkout.php", "/s/checkout/", "/store/checkout")
Rule = tuple[bool, str]  # (allow, path pattern)


def parse_rules(robots_text: str) -> list[Rule]:
    """The rules of every group that names `User-agent: *`."""
    rules: list[Rule] = []
    agents: list[str] = []
    in_rules = False
    for raw in robots_text.splitlines():
        line = raw.split("#", 1)[0].strip()
        name, _, value = line.partition(":")
        name, value = name.strip().lower(), value.strip()
        if name == "user-agent":
            if in_rules:
                agents, in_rules = [], False
            agents.append(value)
        elif name in ("allow", "disallow"):
            in_rules = True
            if USER_AGENT in agents and value:
                rules.append((name == "allow", value))
    return rules


def _pattern(path: str) -> re.Pattern:
    ends = path.endswith("$")
    body = ".*".join(re.escape(part) for part in path.rstrip("$").split("*"))
    return re.compile(body + ("$" if ends else ""))


def allowed(rules: list[Rule], path: str) -> bool:
    best: Rule | None = None
    for allow, pattern in rules:
        if _pattern(pattern).match(path):
            longer = best is None or len(pattern) > len(best[1])
            if longer or (len(pattern) == len(best[1]) and allow):
                best = (allow, pattern)
    return best is None or best[0]


def path_of(url: str) -> str:
    parts = urlsplit(url)
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def forbidden_paths(robots_text: str, url: str) -> list[str]:
    """Which of the product page, cart and checkout the rules forbid for every robot."""
    rules = parse_rules(robots_text)
    found: list[str] = []
    for path in (path_of(url), *CHECKOUT_PATHS):
        # /cart.php needn't be named when /cart already is.
        if not allowed(rules, path) and not any(path.startswith(shorter) for shorter in found):
            found.append(path)
    return found


def forbidden_page(url: str, path: str) -> str:
    host = urlsplit(url).hostname or ""
    return (
        f"the store's robots rules forbid {path} on {host} for automated visitors, and this account isn't "
        "cleared to skip them (ADR-0015)"
    )


class RobotsGuard:
    """Checks each page the walk lands on against its host's rules. Hosts other than the store's are read
    with the browser's own request context (same cookies and identity), without leaving the page."""

    def __init__(self, skip: bool, fetch: Callable[[str], tuple[int | None, str]]):
        self.skip, self.fetch = skip, fetch
        self.rules: dict[str, list[Rule]] = {}

    def learn(self, host: str, status: int | None, text: str) -> None:
        self.rules[host] = parse_rules(text) if status == 200 else []

    def check(self, url: str) -> None:
        parts = urlsplit(url)
        if self.skip or parts.scheme != "https" or not parts.hostname:
            return
        if parts.hostname not in self.rules:
            status, text = (None, "")
            with contextlib.suppress(Exception):
                status, text = self.fetch(f"https://{parts.netloc}/robots.txt")
            self.learn(parts.hostname, status, text)
        if not allowed(self.rules[parts.hostname], path_of(url)):
            raise Wall(forbidden_page(url, path_of(url)))


def _read(page: Page, url: str) -> tuple[int | None, str]:
    parts = urlsplit(url)
    response = page.goto(f"{parts.scheme}://{parts.netloc}/robots.txt", wait_until="domcontentloaded")
    status = response.status if response else None
    text = ""
    with contextlib.suppress(Exception):
        text = page.evaluate("() => document.body ? document.body.innerText : ''")
    return status, text


def request_reader(page: Page) -> Callable[[str], tuple[int | None, str]]:
    def fetch(url: str) -> tuple[int | None, str]:
        answer = page.request.get(url, timeout=15000, max_redirects=3)
        return answer.status, answer.text() if answer.ok else ""

    return fetch


def check_robots(page: Page, url: str, skip: bool) -> RobotsGuard:
    """Read in the browser the job shops with, before any other page on the site, unless the account skips
    robots.txt. Returns the guard that checks every later page."""
    guard = RobotsGuard(skip, request_reader(page))
    if skip:
        return guard
    status, text = _read(page, url)
    if status is not None and status >= 500:
        raise Wall(ROBOTS_UNREADABLE.format(status=status))
    guard.learn(urlsplit(url).hostname or "", status, text)
    if status != 200:
        return guard
    forbidden = forbidden_paths(text, url)
    if forbidden:
        raise Wall(
            f"the store's robots rules forbid {', '.join(forbidden)} for automated visitors, and this "
            "account "
            "isn't cleared to skip them (ADR-0015)"
        )
    return guard
