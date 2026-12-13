# Everything Checkout in chat (MCP connector)

- Claude: Settings > Connectors > Add custom connector, name "Everything Checkout", URL `https://everything.dativon.com/mcp`, no auth. In a chat, paste a product link: Claude calls `show_checkout` and the widget shows in the reply.
- ChatGPT: Settings > Apps & Connectors > Advanced settings > turn on Developer mode, then Create (app), URL `https://everything.dativon.com/mcp`, authentication "No authentication". Pick it in a chat (+ > Developer mode) and paste a product link.
- The widget is a demo: real price, shipping and tax from the store, then a dry run with the test card (prefilled) that stops before Place order. Ask "make it dark" or "call the button Buy now" and it shows again with that look.
- Standard: MCP Apps (`ui://everything-checkout/checkout.html`, `text/html;profile=mcp-app`, `_meta.ui.csp.connectDomains` = our origin). Code: `src/everything_checkout/widget/mcp_widget.py`.
