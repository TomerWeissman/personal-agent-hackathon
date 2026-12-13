"""A demo host site on another origin (127.0.0.1:8894) that embeds the widget with one script tag, the way a
customer's site would, and shows the events it receives. Run: python -m everything_checkout.widget.host_demo
Env: EC_HOST_DEMO_PORT (8894), EC_WIDGET_PUBLIC_URL (http://127.0.0.1:8893), EC_HOST_KEY (hk_demo_local).
"""

import os

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, Response

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Demo host shop</title>
<style>
 body {{ margin: 0; font: 15px/1.5 system-ui, sans-serif; background: #fafaf7; color: #1b1b1b; }}
 main {{ max-width: 980px; margin: 0 auto; padding: 24px 16px; display: grid; gap: 20px;
         grid-template-columns: minmax(0, 1fr) minmax(0, 340px); }}
 @media (max-width: 760px) {{ main {{ grid-template-columns: 1fr; }} }}
 pre {{ background: #111; color: #cfe; padding: 10px; border-radius: 8px; font-size: 12px; white-space: pre-wrap;
        max-height: 520px; overflow: auto; }}
</style></head>
<body><main>
 <section><h1>Demo host shop</h1>
  <p>This page is on another origin. It embeds Everything Checkout with one script tag.</p>
  <div data-everything-checkout data-product-url="{product}"></div>
 </section>
 <aside><h2>Events the host receives</h2><pre id="log"></pre></aside>
</main>
<script src="{widget}/widget.js" data-host-key="{key}"></script>
<script src="/host.js"></script>
</body></html>"""

HOST_JS = """(() => {
  const log = document.getElementById('log');
  window.EverythingCheckout.on('*', (data, type) => {
    log.textContent += type + ' ' + JSON.stringify(data) + '\\n';
    log.scrollTop = log.scrollHeight;
  });
})();"""


def create_host_app(widget_url: str, key: str) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/", response_class=HTMLResponse)
    async def index(product: str = "") -> HTMLResponse:
        safe = product.replace('"', "%22").replace("<", "%3C")
        return HTMLResponse(PAGE.format(product=safe, widget=widget_url, key=key))

    @app.get("/host.js")
    async def host_js() -> Response:
        return Response(HOST_JS, media_type="text/javascript")

    return app


def main() -> None:
    import uvicorn

    port = int(os.environ.get("EC_HOST_DEMO_PORT", "8894"))
    widget = os.environ.get("EC_WIDGET_PUBLIC_URL", "http://127.0.0.1:8893").rstrip("/")
    key = os.environ.get("EC_HOST_KEY", "hk_demo_local")
    uvicorn.run(create_host_app(widget, key), host="127.0.0.1", port=port, access_log=False)


if __name__ == "__main__":
    main()
