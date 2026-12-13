"""Spike S1: Notte session -> viewer URL present -> Playwright connect_over_cdp -> load a page -> stop."""
import time
try:
    import _env
except Exception: pass
from notte_sdk import NotteClient
from playwright.sync_api import sync_playwright
t0 = time.time()
client = NotteClient()
s = client.Session()
s.start()
try:
    print("session started:", bool(s.session_id), f"{time.time()-t0:.1f}s")
    info = s.debug_info()
    fields = [k for k, v in info.model_dump().items() if v]
    print("debug_info fields present:", fields)  # names only, never URLs
    cdp = s.cdp_url()
    print("cdp_url present:", bool(cdp))
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp(cdp)
        ctx = b.contexts[0] if b.contexts else b.new_context()
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://example.com", timeout=30000)
        print("CDP page title:", page.title())
    print("S1 PASS", f"{time.time()-t0:.1f}s")
finally:
    s.stop()
    print("session stopped")
