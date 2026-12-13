"""The checkout link page for the chat demo (Tomer, 2026-12-13): a chat assistant hands people
GET /checkout?link=<encoded product URL>, which opens the demo widget with that product loaded and NO live view.
Everything else is the demo's: dry run, test card prefilled, the same endpoints, limits and SSRF guard.

Optional look parameters, validated here; an unknown or invalid value is ignored, never echoed:
  theme=light|dark  accent=<6 hex>  radius=0..16  font=inter|system|serif|mono  density=comfortable|compact
  fields=noemail,noname  label=<Pay button text, up to 24 chars>  brand=<up to 24 chars, shown as "via ...">
Nothing from a parameter becomes HTML, a URL, an image or a script: the look goes into CSS custom properties and
data attributes built only from validated tokens, and label/brand are set with textContent by checkout-link.js.

Builder B's module. Builder A's widget app mounts it inside create_app (it needs the app's own session maker):

    link_page.mount(app, make_session=lambda request: new_session(PUBLIC_HOST_KEY, config.origin, request).token,
                    page_csp=page_csp)

It also serves GET /prompt.txt (the chat demo's prompt, text/plain, cached for an hour)."""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response

from everything_checkout.guard.netguard import Unsafe, check_url

STATIC = Path(__file__).parent / "static"
TEMPLATE = "demo-widget.html"
TEXT_MAX = 24
FONTS = ("inter", "system", "serif", "mono")
FIELDS = ("noemail", "noname")
HEX = re.compile(r"[0-9a-fA-F]{6}")
# Plain words only: letters and digits in any script, spaces and a few punctuation marks. No markup characters,
# quotes, slashes or backslashes, so nothing reads as HTML, a path or a script, even if it were misused.
PLAIN = re.compile(r"[\w .,!?&'+\-$€£:()#]+")
URLISH = re.compile(r"://|www\.|\b[a-z0-9-]+\.(?:[a-z]{2,})\b|^[a-z][a-z0-9+.-]*:", re.IGNORECASE)


LINK_CELL = '        <div class="c"><label for="link">'
LINK_ROW = '<div class="r">\n' + LINK_CELL


class TemplateChanged(Exception):
    """The demo widget's HTML no longer has a marker this page relies on (caught by the tests)."""


@dataclass(frozen=True)
class Look:
    theme: str = ""
    accent: str = ""  # 6 hex digits, lower case, no "#"
    radius: int | None = None
    font: str = ""
    density: str = ""
    fields: tuple[str, ...] = field(default_factory=tuple)
    label: str = ""
    brand: str = ""

    def accent_ink(self) -> str:
        """Text colour on the accent: dark on a light accent, white on a dark one."""
        r, g, b = (int(self.accent[i : i + 2], 16) / 255 for i in (0, 2, 4))
        lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
        luminance = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
        return "#141414" if luminance > 0.4 else "#ffffff"


def plain_text(value: str | None) -> str:
    """Up to 24 characters of plain text, or "" (invalid values are dropped, never trimmed into something)."""
    value = " ".join((value or "").split())
    if not value or len(value) > TEXT_MAX or not PLAIN.fullmatch(value) or URLISH.search(value):
        return ""
    return value


def parse_look(params: Mapping[str, str]) -> Look:
    def one(name: str) -> str:
        value = params.get(name)
        return value.strip() if isinstance(value, str) else ""

    theme = one("theme").lower()
    font = one("font").lower()
    density = one("density").lower()
    accent = one("accent")
    radius_text = one("radius")
    radius = (
        int(radius_text)
        if radius_text.isascii() and radius_text.isdigit() and len(radius_text) <= 2
        else None
    )
    wanted = [part.strip().lower() for part in one("fields").split(",")]
    return Look(
        theme=theme if theme in ("light", "dark") else "",
        accent=accent.lower() if HEX.fullmatch(accent) else "",
        radius=radius if radius is not None and 0 <= radius <= 16 else None,
        font=font if font in FONTS else "",
        density=density if density in ("comfortable", "compact") else "",
        fields=tuple(f for f in FIELDS if f in wanted),
        label=plain_text(params.get("label")),
        brand=plain_text(params.get("brand")),
    )


def product_link(raw: str | None, guard: Callable[[str], str] = check_url) -> tuple[str, str]:
    """(the product URL, "") or ("", why): the demo's own SSRF guard decides, as /api/lookup does again."""
    if not raw:
        return "", "Paste a product link to start."
    try:
        return guard(raw), ""
    except Unsafe as error:
        return "", str(error)


def checkout_url(public_origin: str, url: str, look: Look) -> str:
    """The /checkout link for a product (already through the SSRF guard) and a validated look: only values that
    parse_look kept go into the query, so the link opens exactly the look the page would accept."""
    from urllib.parse import urlencode

    query = {"link": url}
    for name in ("theme", "accent", "font", "density", "label", "brand"):
        if getattr(look, name):
            query[name] = getattr(look, name)
    if look.radius is not None:
        query["radius"] = str(look.radius)
    if look.fields:
        query["fields"] = ",".join(look.fields)
    return f"{public_origin.rstrip('/')}/checkout?{urlencode(query)}"


def _swap(html: str, old: str, new: str) -> str:
    if html.count(old) != 1:
        raise TemplateChanged(old)
    return html.replace(old, new)


def render(template: str, token: str, url: str, look: Look, problem: str = "") -> str:
    attrs = ' data-ec-link="1"'
    for name in ("theme", "font", "density"):
        if getattr(look, name):
            attrs += f' data-{name}="{getattr(look, name)}"'
    if look.accent:
        attrs += ' data-ec-accent="1"'
    if look.fields:
        attrs += f' data-fields="{" ".join(look.fields)}"'
    variables = []
    if look.accent:
        variables += [f"--accent:#{look.accent}", f"--accent-ink:{look.accent_ink()}"]
    if look.radius is not None:
        variables.append(f"--radius:{look.radius}px")
    # html:root[...] outranks the widget's own ":root[data-theme]" rule.
    style = f"<style>html:root[data-ec-link]{{{';'.join(variables)}}}</style>" if variables else ""
    meta = (
        f'<meta name="ec-look" data-label="{escape(look.label, quote=True)}" '
        f'data-brand="{escape(look.brand, quote=True)}" data-problem="{escape(problem, quote=True)}">'
    )
    html = _swap(template, '<html lang="en">', f'<html lang="en"{attrs}>')
    html = _swap(html, "</head>", f'{meta}<link rel="stylesheet" href="/checkout-look.css">{style}</head>')
    html = _swap(html, '<script src="/watch.js"></script>', "")  # no live view on this page
    html = _swap(html, "</body>", '<script src="/checkout-link.js"></script></body>')
    # No "Product link" row (Tomer, 2026-12-13): the link comes from the URL. The row stays in the DOM, out of
    # sight and out of the accessibility tree, because the widget's script reads #link and wires #random.
    html = _swap(
        html, LINK_ROW, '<div class="r" hidden aria-hidden="true" style="display:none">\n' + LINK_CELL
    )
    html = _swap(html, "{{CSRF}}", token)
    html = _swap(html, "{{SAMPLE}}", escape(url, quote=True))  # the widget looks this link up once loaded
    html = _swap(html, "{{HANDOFF}}", "0")
    return _swap(html, "{{REPORT_HIDDEN}}", "hidden")


# Chat apps that may show this page inside a widget they draw (Claude artifacts, ChatGPT canvas, MCP views).
# frame-ancestors checks every ancestor, so both the sandbox origin and the chat app's own origin are listed.
# Nothing else may frame it. The page is a dry run with the test card and sends its session in a header, not
# a cookie, so it works in a third-party frame.
CHAT_FRAME_ANCESTORS = (
    "'self' https://claude.ai https://*.claude.ai https://claudeusercontent.com https://*.claudeusercontent.com "
    "https://*.claudemcpcontent.com https://chatgpt.com https://*.chatgpt.com https://*.oaiusercontent.com"
)


def csp(page_csp: Callable[[str], str]) -> str:
    """The demo page's own CSP (script-src 'self', connect-src 'self', form-action 'none'), framing allowed only
    by the chat apps above, with https images for the store's product picture."""
    return page_csp(CHAT_FRAME_ANCESTORS).replace("img-src 'self' data:", "img-src 'self' data: https:")


def mount(app: FastAPI, make_session: Callable[[Request], str], page_csp: Callable[[str], str],
          guard: Callable[[str], str] = check_url, finish: Callable[[str], str] = lambda html: html) -> None:  # fmt: skip
    @app.get("/checkout")
    async def checkout_link(request: Request) -> Response:
        params = request.query_params
        url, problem = product_link(params.get("link"), guard)
        html = render(
            (STATIC / TEMPLATE).read_text(), make_session(request), url, parse_look(params), problem
        )
        response = HTMLResponse(finish(html))  # the app versions its script and style links
        response.headers["Content-Security-Policy"] = csp(page_csp)  # frame-ancestors: chat apps only
        return response

    @app.get("/checkout-link.js")
    async def checkout_link_js() -> Response:
        return Response((STATIC / "checkout-link.js").read_text(), media_type="text/javascript")

    @app.get("/checkout-look.css")
    async def checkout_look_css() -> Response:
        return Response((STATIC / "checkout-look.css").read_text(), media_type="text/css")

    @app.get("/prompt.txt")
    async def prompt_txt() -> Response:
        return Response(
            (STATIC / "chat-prompt.txt").read_text(),
            media_type="text/plain; charset=utf-8",
            headers={"Cache-Control": "public, max-age=3600"},
        )
