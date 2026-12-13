# Web Bot Auth: our own key (setup for Tomer)

Web Bot Auth lets a store's bot protection see that our requests come from a known, identified agent: every
request to the store's own site carries `Signature-Agent`, `Signature-Input` and `Signature` headers, signed with
our key, and anyone can check them against our public key at
`https://everything.dativon.com/.well-known/http-message-signatures-directory`. It is OFF by default. It never signs
requests to payment providers or card frames, and the headers never carry buyer data
(`src/everything_checkout/engine/web_bot_auth.py`).

This is our own key, made on this VPS. It is never the company's live Checkout API key.

## 1. Make the key and the public directory (on the VPS)

    cd ~/ec/repo/products/everything_checkout
    ~/ec/venv/bin/python bin/wba_key.py create       # once: ~/ec/web-bot-auth/key.pem (folder 700, file 600)
    ~/ec/venv/bin/python bin/wba_key.py directory    # the public key set + its signature, valid 30 days

`create` refuses to overwrite an existing key. Run `directory` again before 30 days pass (it re-signs; nothing else
changes). It prints the key id (the key's JWK thumbprint).

## 2. Serve the directory

    bin/run_landing.sh          # 127.0.0.1:8900 serves /.well-known/http-message-signatures-directory

Check it on the VPS:

    curl -si http://127.0.0.1:8900/.well-known/http-message-signatures-directory

Expect `200`, `Content-Type: application/http-message-signatures-directory+json`, `Cache-Control: public,
max-age=86400`, `Signature-Input: binding=...`, `Signature: binding=...`, and a JSON body `{"keys":[{"kty":"OKP",
"crv":"Ed25519","x":"..."}]}` (a public key only; the server refuses to send anything with a private part).
Every other path answers 404.

## 3. Cloudflare route (Tomer)

In the Cloudflare tunnel for everything.dativon.com, add a public hostname route:

- Hostname: `everything.dativon.com`, path: `/.well-known/http-message-signatures-directory`
- Service: `http://127.0.0.1:8900` (the landing instance)

Then, from anywhere:

    curl -si https://everything.dativon.com/.well-known/http-message-signatures-directory

It must show the same headers and body as step 2.

## 4. Registration (Tomer)

Cloudflare: Dashboard, Bots, Verified Bots (signed agents), "Submit a bot/agent" (see Cloudflare's docs page
"Web Bot Auth"). Enter:

- Name: Everything Checkout (Dativon)
- Purpose: buys a product the shopper chose, on the store's own checkout, on the shopper's behalf
- Verification method: Web Bot Auth (HTTP message signatures)
- Key directory URL: `https://everything.dativon.com/.well-known/http-message-signatures-directory`
- Signature-Agent value: `"https://everything.dativon.com"`
- Contact: the company's contact address
- User agent: Chromium's own, plus the token `EverythingCheckout/1.0`

Other networks (Akamai, Fastly and the like) take the same directory URL where they accept signed agents.

## 5. Turn signing on and off

On, for a process (the demo, a page, a run):

    export EC_WEB_BOT_AUTH_KEY_FILE=~/ec/web-bot-auth/key.pem
    export EC_WEB_BOT_AUTH_AGENT=https://everything.dativon.com

Off: unset both (the default). The key must be under ~/ec, mode 600; anything else refuses to start.

## 6. Measure whether it helps

The gate runs the same stores unsigned and then signed and puts the pass rates side by side in
docs/reliability.md ("Web Bot Auth: unsigned vs signed"; "signing helps" / "signing hurts" per store):

    ~/ec/venv/bin/python tools/reliability/gate.py --engine new --stores <list> --label wba --signing both

`--signing on` runs only signed. The two rounds keep the usual spacing (each store at most once per 30 minutes).
