# Shopify UCP route: setup for Tomer

The engine can now open a Shopify store's checkout through Shopify's Universal Commerce Protocol (UCP) instead of
the cart link: it asks the store's Checkout MCP to create the checkout with the item, the buyer's email and
address, reads the store's own item, shipping, tax and total, then opens the checkout's `continue_url` in our
browser, where the usual card typing, total check, price rule, wrong-item guard and single press run. We never
call `complete_checkout` (Shopify allows that only with its permission and a token).

It is OFF by default (`EC_UCP` unset, no token). Code: `src/everything_checkout/stores/ucp.py`. Sources read on
2026-12-12: shopify.dev/docs/agents (auth-and-rate-limiting, get-started/profile,
carts-and-checkout/checkout-mcp) and ucp.dev/specification/shopping/checkout (and its MCP binding).

## Auth tiers

| Tier | How | Use |
|---|---|---|
| Anonymous | `EC_UCP=1`, no headers | Demo and tests only (Shopify: not for production; checkout writes share an IP-wide limit) |
| Signed | `EC_UCP=1` plus Web Bot Auth on (`EC_WEB_BOT_AUTH_KEY_FILE`, `EC_WEB_BOT_AUTH_AGENT`) | Requests signed (RFC 9421) with our own key; `UCP-Agent: profile="https://everything.dativon.com/.well-known/ucp"` |
| Token | `EC_UCP_TOKEN=<JWT>` | After a Dev Dashboard sign-up (below); Shopify then also wants the buyer's IP (`Shopify-Buyer-IP`) |

Assumption to confirm: Shopify's signed tier documents ECDSA P-256 keys (Ed25519 only for the Web Bot Auth
variant). Our key is Ed25519, sent as the Web Bot Auth variant. If Shopify refuses it, we add a P-256 key.

## 1. Host the agent profile (Tomer)

On the VPS:

    cd ~/ec/repo/products/everything_checkout
    ~/ec/venv/bin/python bin/ucp_profile.py        # writes ~/ec/web-bot-auth/public/.well-known/ucp

The landing instance (`bin/run_landing.sh`, 127.0.0.1:8900) serves it at `/.well-known/ucp` (application/json), beside the Web Bot
Auth key directory. In the Cloudflare tunnel for everything.dativon.com add a second route like the key
directory's: path `/.well-known/ucp`, service `http://127.0.0.1:8900`. Check:

    curl -si https://everything.dativon.com/.well-known/ucp

It must show `{"ucp": {"version": "2026-08-25", "capabilities": {...}}, "keys": [...]}` (public key only).

## 2. Optional: the Token tier (Tomer)

Sign up in Shopify's Dev Dashboard as an agent developer, create the client, and get a client id and secret.
The token is fetched with `POST https://api.shopify.com/auth/access_token` (`client_id`, `client_secret`,
`grant_type=client_credentials`); it lasts 60 minutes. Put the secret in our own env file under ~/ec (never in
the repo); we then add the small token refresher and set `EC_UCP_TOKEN`.

## 3. Legal look (Tomer)

Read Shopify's agent / Catalog terms (linked from shopify.dev/docs/agents) before production use, in particular:
what an agent may do on a merchant's behalf, data use, and whether opening the `continue_url` in our browser for
the buyer is within them.

## 4. Decide: ask Shopify for complete_checkout?

With Shopify's permission (and the Token tier) the order could be completed through UCP with a payment handler
instead of typing the card into the store's page. That's a bigger change to our payment design (the card slot,
vaulting); today we don't need it.

## Turning it on and off

On for a process: `export EC_UCP=1` (anonymous or signed) or `export EC_UCP_TOKEN=...`. Off: unset both. Shopify
stores then try `ucp` first; anything unexpected (no UCP checkout offered, no `continue_url`, a `continue_url`
that doesn't open a checkout) hands down to the cart-link rung before any card is typed. Rate limits (HTTP 429 or
"Rate limit exceeded") count as a 429: the store backs off, and two stores rest all Shopify for 30 minutes.

## First live check (2026-12-12, flybyjing.com, anonymous tier)

- Discovery: `/.well-known/ucp` answered 200 and offered checkout over MCP; the endpoint is on the store's
  myshopify domain (`https://<shop>.myshopify.com/api/ucp/mcp`), not its own domain.
- `create_checkout` answered 422 "UCP discovery failed": Shopify fetches the agent profile named in every call,
  anonymous tier included, and ours isn't hosted yet. The run handed down to the cart link and the dry run
  finished as usual. So step 1 (host the profile) comes before anything else; `EC_UCP_PROFILE_URL` overrides
  the profile URL if it's hosted elsewhere.
