"""Which URLs and addresses the public demo may ever reach: https on port 443, a public hostname, and only
addresses that are globally routable. Blocks loopback, private, link-local, CGNAT, multicast, reserved and
unspecified ranges (IPv4 and IPv6, including IPv4-mapped IPv6), and names like localhost or *.internal.

`check_url` is the fast syntax check at the door; `resolve_public` is what the guard proxy calls before it
connects, and it connects to the exact address it checked (no second lookup, so no DNS rebinding gap).
"""

import ipaddress
import socket
from urllib.parse import urlsplit

BAD_SUFFIXES = (".localhost", ".local", ".internal", ".intranet", ".lan", ".home", ".corp", ".arpa", ".test",
                ".invalid", ".example", ".onion")  # fmt: skip
MAX_URL = 2000


class Unsafe(ValueError):
    """Not a URL the public demo will fetch. The message is safe to show."""


def ip_is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None or ip.teredo is not None:
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local)


def host_is_acceptable(host: str) -> bool:
    """A DNS name that could be a public store. IP literals are refused outright."""
    host = host.lower().rstrip(".")
    if not host or len(host) > 253 or "." not in host or host == "localhost":
        return False
    if any(host.endswith(suffix) for suffix in BAD_SUFFIXES):
        return False
    try:
        ipaddress.ip_address(host.strip("[]"))
        return False
    except ValueError:
        pass
    labels = host.split(".")
    if labels[-1].isdigit():  # 0x7f.1 style or other numeric tricks
        return False
    return all(label and len(label) <= 63 and all(c.isalnum() or c == "-" for c in label) for label in labels)


def check_url(url: str) -> str:
    """The URL, normalised, or Unsafe. No DNS here."""
    url = (url or "").strip()
    if len(url) > MAX_URL:
        raise Unsafe("that link is too long")
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise Unsafe("only https:// product links work in the demo")
    if parts.username or parts.password or "@" in parts.netloc:
        raise Unsafe("that link has a user name in it")
    try:
        port = parts.port
    except ValueError:
        raise Unsafe("that link has a bad port") from None
    if port not in (None, 443):
        raise Unsafe("only standard https links work in the demo")
    if not host_is_acceptable(parts.hostname or ""):
        raise Unsafe("that doesn't look like a public store address")
    return url


def resolve_public(host: str, port: int = 443, resolver=None) -> list[str]:
    """Every address the name resolves to, if ALL of them are public; else Unsafe. `resolver` for tests."""
    if not host_is_acceptable(host):
        raise Unsafe("not a public store address")
    resolver = resolver or (
        lambda h, p: [info[4][0] for info in socket.getaddrinfo(h, p, type=socket.SOCK_STREAM)]
    )
    try:
        addresses = list(dict.fromkeys(resolver(host, port)))
    except OSError:
        raise Unsafe("that store's address doesn't resolve") from None
    if not addresses:
        raise Unsafe("that store's address doesn't resolve")
    if not all(ip_is_public(address) for address in addresses):
        raise Unsafe("that address points inside a private network")
    return addresses
