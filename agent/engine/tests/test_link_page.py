"""The chat demo's checkout link page (widget/link_page.py): strict look parameters, the product link through the
demo's SSRF guard, a strict CSP, no live view, the prompt, and card data that never leaves the page except to
our own pay endpoint. No store is visited: the browser test answers every request itself."""

import json
import os
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from everything_checkout.widget import link_page
from everything_checkout.widget.link_page import Look, parse_look, plain_text, render

STATIC = Path(link_page.__file__).parent / "static"
PRODUCT = "https://shop.example.com/products/sticker"  # never visited: every request is answered here
TEST_DIGITS = "4242424242424242"


def page_csp(frame_ancestors: str) -> str:  # the widget app's page_csp, as it is today
    return (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        f"connect-src 'self'; frame-src 'self'; frame-ancestors {frame_ancestors}; base-uri 'none'; "
        "form-action 'none'; object-src 'none'"
    )


def client() -> TestClient:
    app = FastAPI()
    link_page.mount(app, make_session=lambda request: "session-token", page_csp=page_csp)
    return TestClient(app, base_url="https://127.0.0.1")


# --- look parameters: valid values kept, anything else ignored ---


@pytest.mark.parametrize(
    "params,expected",
    [
        ({"theme": "dark"}, {"theme": "dark"}),
        ({"theme": "Light"}, {"theme": "light"}),
        ({"theme": "neon"}, {"theme": ""}),
        ({"accent": "1F5EFF"}, {"accent": "1f5eff"}),
        ({"accent": "#1f5eff"}, {"accent": ""}),
        ({"accent": "1f5ef"}, {"accent": ""}),
        ({"accent": "red;}body{x"}, {"accent": ""}),
        ({"radius": "0"}, {"radius": 0}),
        ({"radius": "16"}, {"radius": 16}),
        ({"radius": "17"}, {"radius": None}),
        ({"radius": "-1"}, {"radius": None}),
        ({"radius": "8px"}, {"radius": None}),
        ({"radius": "٣"}, {"radius": None}),  # a non-ASCII digit
        ({"font": "serif"}, {"font": "serif"}),
        ({"font": "comic"}, {"font": ""}),
        ({"density": "compact"}, {"density": "compact"}),
        ({"density": "tiny"}, {"density": ""}),
        ({"fields": "noemail,noname"}, {"fields": ("noemail", "noname")}),
        ({"fields": "noname, nophone"}, {"fields": ("noname",)}),
        ({"fields": "nocard"}, {"fields": ()}),
    ],
)
def test_look_parameters_are_validated(params, expected):
    look = parse_look(params)
    for name, value in expected.items():
        assert getattr(look, name) == value


@pytest.mark.parametrize(
    "value,kept",
    [
        ("Buy now", "Buy now"),
        ("Pay $5.00 now", "Pay $5.00 now"),
        ("Café Olé", "Café Olé"),
        ("  Buy   it  ", "Buy it"),
        ("x" * 24, "x" * 24),
        ("x" * 25, ""),
        ("<b>Buy</b>", ""),
        ('Buy" onclick="x', ""),
        ("Buy\nnow", "Buy now"),
        ("Buy\x00now", ""),
        ("https://evil.example", ""),
        ("visit evil.com", ""),
        ("www.evil", ""),
        ("javascript:alert(1)", ""),
        ("a/b", ""),
        ("", ""),
    ],
)
def test_label_and_brand_are_plain_text_or_dropped(value, kept):
    assert plain_text(value) == kept
    assert parse_look({"label": value}).label == kept
    assert parse_look({"brand": value}).brand == kept


def test_accent_text_colour_follows_the_accent():
    assert Look(accent="ffd400").accent_ink() == "#141414"
    assert Look(accent="1f1f6b").accent_ink() == "#ffffff"


# --- the page ---


def test_render_uses_only_validated_values_and_drops_the_live_view():
    template = (STATIC / link_page.TEMPLATE).read_text()
    look = parse_look({"theme": "dark", "accent": "1f5eff", "radius": "4", "font": "mono", "density": "compact",
                       "fields": "noemail", "label": "Buy now", "brand": "Acme & Co"})  # fmt: skip
    html = render(template, "tok", PRODUCT, look)
    assert "/watch.js" not in html and "{{" not in html
    assert 'data-theme="dark"' in html and 'data-font="mono"' in html and 'data-fields="noemail"' in html
    assert (
        "<style>html:root[data-ec-link]{--accent:#1f5eff;--accent-ink:#ffffff;--radius:4px}</style>" in html
    )
    assert 'data-label="Buy now"' in html and 'data-brand="Acme &amp; Co"' in html
    assert f'data-sample="{PRODUCT}"' in html  # the widget looks the product up as soon as it loads
    assert '<script src="/checkout-link.js"></script></body>' in html
    assert 'data-on="0"' in html  # no buyer hand-off on this page


def test_the_template_markers_are_all_there():
    """If the demo widget's HTML changes shape, this fails before the page does."""
    render((STATIC / link_page.TEMPLATE).read_text(), "tok", PRODUCT, Look())
    with pytest.raises(link_page.TemplateChanged):
        render("<html><body></body></html>", "tok", PRODUCT, Look())


def test_checkout_route_headers_and_a_good_link():
    response = client().get("/checkout", params={"link": PRODUCT, "theme": "dark"})
    assert response.status_code == 200
    csp = response.headers["content-security-policy"]
    for part in ("script-src 'self'", "connect-src 'self'", "form-action 'none'",
                 "object-src 'none'", "base-uri 'none'"):  # fmt: skip
        assert part in csp
    assert "unsafe-eval" not in csp and "script-src 'self';" in csp
    # only chat apps may frame it (Claude artifacts, ChatGPT canvas, MCP views); no wildcard, no other site
    ancestors = csp.split("frame-ancestors ")[1].split(";")[0].split()
    assert "https://*.claudeusercontent.com" in ancestors and "https://claude.ai" in ancestors
    assert "*" not in ancestors and "https:" not in ancestors and "'none'" not in ancestors
    assert all(a.startswith("https://") or a == "'self'" for a in ancestors)  # 'self': our /demo-chat
    assert "x-frame-options" not in response.headers  # it would override frame-ancestors in some browsers
    assert f'data-sample="{PRODUCT}"' in response.text and "session-token" in response.text


@pytest.mark.parametrize("bad", ["http://shop.example.com/p", "https://127.0.0.1/admin", "https://user@shop.example.com/p",
                                 "javascript:alert(1)", "https://localhost/x", "https://shop.example.com:8443/p"])  # fmt: skip
def test_a_link_the_ssrf_guard_refuses_is_never_loaded(bad):
    response = client().get("/checkout", params={"link": bad})
    assert response.status_code == 200
    assert 'data-sample=""' in response.text
    assert bad not in response.text  # not echoed anywhere
    assert re.search(r'data-problem="[^"]+"', response.text)


def test_injection_attempts_never_reach_the_page():
    attempts = {"label": "<script>alert(1)</script>", "brand": '"><img src=x onerror=alert(1)>',
                "accent": "000;}</style><script>x</script>", "theme": "dark\"><script>", "font": "x;y",
                "radius": "4;color:red", "fields": "<b>"}  # fmt: skip
    text = client().get("/checkout", params={"link": PRODUCT, **attempts}).text
    for value in attempts.values():
        assert value not in text
    assert "alert(1)" not in text and "onerror" not in text
    assert text.count("<script") == text.count('<script src="/')  # every script is one of ours


def test_prompt_is_served_verbatim_as_text_cached_an_hour():
    response = client().get("/prompt.txt")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["cache-control"] == "public, max-age=3600"
    assert response.text.startswith("You are a checkout assistant demo for Everything Checkout.\n")
    assert "https://everything.dativon.com/checkout?link=<encoded URL>" in response.text
    assert response.text.rstrip().endswith(
        "If the message is neither a product link nor a product request, ask for one again."
    )
    assert (
        "or tell me what you're looking for" in response.text
    )  # a product request works too, not only a link
    assert "Search the web" in response.text and "not a search result, category" in response.text


def test_static_files_are_served():
    c = client()
    assert c.get("/checkout-link.js").headers["content-type"].startswith("text/javascript")
    assert c.get("/checkout-look.css").headers["content-type"].startswith("text/css")


# --- card data stays on the page except for our own pay endpoint ---

NETWORK = re.compile(r"\bfetch\(|XMLHttpRequest|sendBeacon|WebSocket|EventSource|new Image|\.src\s*=|location|"
                     r"postMessage|window\.open|import\(|navigator\.")  # fmt: skip


def test_the_link_script_never_reads_the_card_or_talks_to_the_network():
    js = (STATIC / "checkout-link.js").read_text()
    code = "\n".join(line for line in js.splitlines() if not line.lstrip().startswith("//"))
    assert not NETWORK.search(code)
    for card_field in ("'cn'", "'ex'", "'cv'", "#cn", "#ex", "#cv", "input", "value"):
        assert card_field not in code
    assert "innerHTML" not in code and "insertAdjacentHTML" not in code


def test_the_widget_sends_the_card_only_to_api_pay():
    js = (STATIC / "demo-widget.js").read_text()
    # Every request the widget makes goes to one of our own /api/ paths (same origin; the CSP's connect-src
    # 'self' enforces it in the browser too).
    paths = re.findall(r"post\('([^']+)'", js) + re.findall(r"EventSource\('([^']+)'", js)
    assert paths and all(path.startswith("/api/") for path in paths)
    assert not re.search(r"\bfetch\(\s*['\"`]https?:", js) and "sendBeacon" not in js
    # The card boxes' values are read in exactly one place that sends them: the /api/pay body.
    reads = [m.start() for m in re.finditer(r"\$\('(cn|ex|cv)'\)\.value(?!\s*=)", js)]
    sends = [i for i in reads if "post('/api/pay'" in js[max(0, i - 300) : i]]
    checks = [i for i in reads if "TEST.has(" in js[max(0, i - 40) : i + 120]]  # the test-card-only check
    assert len(sends) == 3 and set(reads) == set(sends) | set(checks)


@pytest.mark.slow
def test_in_a_browser_the_card_goes_only_to_api_pay(tmp_path):
    """A real (headless) browser on the rendered page, every request answered here: the test card's digits
    show up in exactly one request, the POST to /api/pay, and nothing goes to any other origin."""
    playwright = pytest.importorskip("playwright.sync_api")
    gate = _gate()
    if gate is not None and gate.our_browsers() >= 2:
        pytest.skip("two browsers already running on this machine")
    origin = "https://checkout.test"
    page_html = client().get("/checkout", params={"link": PRODUCT, "label": "Buy now", "brand": "Acme"}).text
    product = {"url": PRODUCT, "name": "Sticker", "store": "shop.example", "price_cents": 500, "supported": True,
               "variants": [], "options": {}}  # fmt: skip
    prices = {"subtotal_cents": 500, "shipping_cents": 300, "tax_cents": 40, "total_cents": 840}
    seen = []

    def answer(route):
        request = route.request
        seen.append((request.method, request.url, request.post_data or ""))
        path = request.url.removeprefix(origin).split("?")[0]
        if not request.url.startswith(origin):
            return route.abort()
        files = {"/demo-widget.js": "demo-widget.js", "/checkout-link.js": "checkout-link.js",
                 "/checkout-look.css": "checkout-look.css"}  # fmt: skip
        if path == "/checkout":
            return route.fulfill(body=page_html, content_type="text/html",
                                 headers={"Content-Security-Policy": link_page.csp(page_csp)})  # fmt: skip
        if path in files:
            kind = "text/css" if path.endswith(".css") else "text/javascript"
            return route.fulfill(body=(STATIC / files[path]).read_text(), content_type=kind)
        replies = {"/api/events": None, "/api/lookup": {"product": product},
                   "/api/prestage": {"ok": True, "prices": prices},
                   "/api/pay": {"outcome": {"status": "dry_run_ok", "message": "stopped before Place order",
                                            "total_cents": 840}}}  # fmt: skip
        if path == "/api/events":
            return route.fulfill(body=": connected\n\n", content_type="text/event-stream")
        if path in replies:
            return route.fulfill(body=json.dumps(replies[path]), content_type="application/json")
        return route.fulfill(body=json.dumps({"ok": True}), content_type="application/json")

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/ec/pw-browsers"))
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.route("**/*", answer)
            page.goto(origin + "/checkout?link=" + PRODUCT)
            # Locators, not evaluated strings: the page's own CSP (no 'unsafe-eval') stays on in this test.
            page.locator("#pname", has_text="Sticker").wait_for(timeout=10000)
            page.locator("#pay:not([disabled])").wait_for(timeout=10000)
            assert page.inner_text("#pay").startswith("Buy now")
            assert page.inner_text("#via") == "via Acme"
            with page.expect_response("**/api/pay", timeout=10000):
                page.click("#pay")
            page.wait_for_timeout(500)
        finally:
            browser.close()
    with_card = [(m, u) for m, u, body in seen if TEST_DIGITS in re.sub(r"\D", "", body)]
    assert with_card == [("POST", origin + "/api/pay")]
    assert all(u.startswith(origin) for _m, u, _b in seen)
    assert not any("/watch" in u for _m, u, _b in seen)  # no live view


def _gate():
    import importlib.util

    path = Path(__file__).parents[1] / "tools" / "reliability" / "gate.py"
    spec = importlib.util.spec_from_file_location("reliability_gate_for_link_page", path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:
        return None
    return module


def test_checkout_has_no_visible_link_row_or_random_button():
    """The link comes from the URL: its row (input, hint, random-store button) is display:none and aria-hidden,
    yet still in the DOM for the widget's script."""
    from html.parser import HTMLParser

    class Finder(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack, self.found = [], {}

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag not in ("input", "img", "meta", "link", "br"):
                self.stack.append(attrs)
            if attrs.get("id") in ("link", "random"):
                chain = [*self.stack, attrs]
                self.found[attrs["id"]] = any(
                    "display:none" in (a.get("style") or "").replace(" ", "")
                    and a.get("aria-hidden") == "true"
                    for a in chain
                )

        def handle_endtag(self, tag):
            if self.stack and tag not in ("input", "img", "meta", "link", "br"):
                self.stack.pop()

    finder = Finder()
    finder.feed(client().get("/checkout", params={"link": PRODUCT}).text)
    assert finder.found == {"link": True, "random": True}


def test_prompt_steers_product_requests_neutrally():
    """Findings 29: the store's own product page, no platform rules, no store sizes, nothing about who blocks us."""
    text = client().get("/prompt.txt").text
    for word in ("Shopify", "WooCommerce", "small", "block", "Amazon", "big retailers"):
        assert word not in text
    assert "store's own product page" in text and "marketplace listing" in text and "under $250" in text
