"""Web Bot Auth in the warm browser (real Chromium, slow): the page's own requests are signed, another site's
are not touched. A throwaway key generated here; no key file, nothing registered anywhere."""

import asyncio
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from everything_checkout.engine.browser import WarmBrowser
from everything_checkout.engine.web_bot_auth import Signer

pytestmark = pytest.mark.slow
SEEN: list[tuple[str, str, dict]] = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        SEEN.append(
            (self.headers.get("Host", ""), self.path, {k.lower(): v for k, v in self.headers.items()})
        )
        port = self.server.server_address[1]
        if self.path == "/":
            body = (f'<script src="/own.js"></script><script src="http://localhost:{port}/other.js"></script>'
                    "<p>shop</p>").encode()  # fmt: skip
            kind = "text/html"
        else:
            body, kind = b"window.loaded = (window.loaded || 0) + 1;", "text/javascript"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body)


async def _run(tmp_path, port):
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    signer = Signer(Ed25519PrivateKey.generate(), "https://agent.example-ec.test")
    browser = WarmBrowser(tmp_path / "profile", headless=True, signer=signer)
    try:
        page = await browser.new_page()
        await page.goto(f"http://127.0.0.1:{port}/")
        await page.wait_for_function("() => window.loaded === 2", timeout=10000)
    finally:
        await browser.close()


def test_own_requests_signed_other_sites_untouched(tmp_path):
    SEEN.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        asyncio.run(_run(tmp_path, server.server_address[1]))
    finally:
        server.shutdown()
    own = [h for host, path, h in SEEN if host.startswith("127.0.0.1") and path in ("/", "/own.js")]
    other = [h for host, path, h in SEEN if host.startswith("localhost") and path == "/other.js"]
    assert len(own) == 2 and other, SEEN
    assert all(h.get("signature-agent") == '"https://agent.example-ec.test"' for h in own)
    assert all("EverythingCheckout/1.0" in h.get("user-agent", "") for h in own)
    assert all("signature" not in h and "EverythingCheckout" not in h.get("user-agent", "") for h in other)
