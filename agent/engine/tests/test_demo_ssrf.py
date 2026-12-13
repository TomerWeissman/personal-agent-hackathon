"""SSRF guard for the public demo: URL checks, DNS answers that point inside, the proxy, and redirects.

Every address below is only ever handed to the guard to prove it is REFUSED; nothing here connects out.
"""

import asyncio

import httpx
import pytest

from everything_checkout.guard.netguard import Unsafe, check_url, ip_is_public, resolve_public
from everything_checkout.guard.proxy import GuardProxy


@pytest.mark.parametrize(
    "url",
    [
        "http://shop.example.com/products/x",  # not https
        "https://localhost/products/x",
        "https://127.0.0.1/products/x",
        "https://[::1]/products/x",
        "https://10.0.0.5/products/x",
        "https://169.254.169.254/",
        "https://2130706433/",  # decimal loopback
        "https://0x7f.1/",
        "https://shop.internal/products/x",
        "https://printer.local/",
        "https://user:pw@shop.com/products/x",
        "https://shop.com:8787/products/x",
        "https://shop.com:8443/products/x",
        "ftp://shop.com/x",
        "file:///x",
        "https://nodots/products/x",
    ],
)
def test_bad_urls_refused(url):
    with pytest.raises(Unsafe):
        check_url(url)


def test_good_url_passes():
    assert check_url(" https://shop.example.co.uk/products/mug?variant=1 ").startswith("https://shop.")


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0",
     "224.0.0.1", "240.0.0.1", "255.255.255.255", "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1",
     "::ffff:10.0.0.1", "2002:7f00:1::1", "192.0.2.1", "198.18.0.1"],
)  # fmt: skip
def test_inside_addresses_are_not_public(address):
    assert not ip_is_public(address)


def test_public_addresses():
    assert ip_is_public("23.227.38.65") and ip_is_public("2606:4700::6810:1")


def _nx(host, port):
    raise OSError("no such name")


def test_dns_pointing_inside_is_refused():
    with pytest.raises(Unsafe):
        resolve_public("rebind-shop.com", resolver=lambda h, p: ["127.0.0.1"])
    with pytest.raises(Unsafe):  # one private answer among public ones is enough to refuse
        resolve_public("mixed-shop.com", resolver=lambda h, p: ["23.227.38.65", "10.0.0.7"])
    with pytest.raises(Unsafe):
        resolve_public("gone-shop.com", resolver=_nx)
    assert resolve_public("shop.com", resolver=lambda h, p: ["23.227.38.65"]) == ["23.227.38.65"]


async def _raw(port: int, request: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request)
    await writer.drain()
    answer = await asyncio.wait_for(reader.read(200), 5)
    writer.close()
    return answer


def _proxy_answers(requests: list[bytes], resolver) -> list[bytes]:
    async def run():
        proxy = GuardProxy(resolver=resolver)
        port = await proxy.start()
        try:
            return [await _raw(port, request) for request in requests]
        finally:
            await proxy.close()

    return asyncio.run(run())


def test_proxy_refuses_inside_targets():
    dns = {"rebind-shop.com": ["127.0.0.1"], "meta-shop.com": ["169.254.169.254"], "shop.com": ["10.0.0.1"]}
    answers = _proxy_answers(
        [
            b"CONNECT 127.0.0.1:443 HTTP/1.1\r\n\r\n",
            b"CONNECT localhost:443 HTTP/1.1\r\n\r\n",
            b"CONNECT rebind-shop.com:443 HTTP/1.1\r\n\r\n",
            b"CONNECT meta-shop.com:443 HTTP/1.1\r\n\r\n",
            b"CONNECT shop.com:443 HTTP/1.1\r\n\r\n",
            b"CONNECT shop.com:8787 HTTP/1.1\r\n\r\n",
            b"GET http://127.0.0.1:8787/ HTTP/1.1\r\n\r\n",
            b"GET http://shop.com/ HTTP/1.1\r\n\r\n",
        ],
        resolver=lambda h, p: dns.get(h, ["127.0.0.1"]),
    )
    assert all(answer.startswith(b"HTTP/1.1 403") for answer in answers), answers


def test_redirect_inside_is_refused_by_the_client_hook():
    """The lookup client checks every request it makes, redirects included (network layer: the proxy)."""
    from everything_checkout.guard.http import guarded_client

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.host == "shop.com":
            return httpx.Response(302, headers={"Location": "https://127.0.0.1/admin"})
        return httpx.Response(200, text="inside")

    client = guarded_client(proxy_url=None, transport=httpx.MockTransport(handle))
    with pytest.raises(Unsafe):
        client.get("https://shop.com/products/x")
