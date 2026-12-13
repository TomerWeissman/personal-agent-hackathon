---
id: PRD-widget (draft; a global PRD id is claimed on main when this branch merges, then the file moves to prd/)
title: Everything Checkout embeddable widget
type: prd
status: draft
owner: claude
updated: 2026-12-11
parent: Everything Checkout (no roadmap item yet: Tomer to add one; see open question 7)
quality_tier: T3
# approved_by: tomer
---
# PRD: Everything Checkout embeddable widget

## 1. Business goal
Let any site, app or chat add any product from any online store and let its customers buy it in place.
Why now: the public demo (everything.dativon.com) starts collecting early-access hosts this week; the widget is
what they sign up for, and the first beta hosts need it to test with.

## 2. Success metric (measured on the first 20 real beta orders, owner: Tomer)
- A host embeds it with one script tag in under 10 minutes (first 3 beta hosts).
- Shopify: link to full price 6 s or less, Pay to store confirmation 7 s or less (median).
- Zero card data in host pages, events, logs or our database (card-leak grep and tests on every release).
- Card testing: a device or card is blocked by its 3rd failed attempt in an hour (R6).

## 3. Users & problem
Hosts: stores, apps and chat assistants that want to sell products they don't stock. Today they send people
away to the other store (lost sale) or build per-store integrations. Buyers: want to pay where they are.

## 4. Scope
**In:** script-tag embed and "buy this link" mode; hosted card box with a vault; host keys with allowed
origins; status events to the host; fraud, velocity and politeness limits; kill switches; Shopify first.
**Out:** holding funds (the buyer's card pays the store directly; the store is the merchant of record); saved
cards; returns beyond passing the store's order number; any LLM in the purchase path; public go-live (R13).

## 5. Requirements
- R1: One script tag (`widget.js` with `data-host-key`) mounts the widget in an iframe served by our origin
  and sizes it to its content.
- R2: "Buy this link": `EverythingCheckout.buyLink(url)` from JS; for chats, a link-out page
  `/buy?k=&u=&exp=&sig=` whose signature is an HMAC with the host's secret over key, url and expiry
  (unsigned or expired links are refused).
- R3: The host receives events only, via postMessage to its verified origin: ready, price (item),
  full_price (item, shipping, tax, total), stage (name, ms), outcome (status, total, store order number), error
  (code, plain message). Never card data, never the buyer's address or email.
- R4: The card is typed only into our card box (an iframe on our origin). It goes straight to the vault for a
  single-use token that expires in 10 minutes. The engine detokenizes only while typing into the store's own
  card fields, holds it in a bytearray and wipes it. The local mock vault accepts processor test cards only;
  real orders through a host need the real vault's hosted fields (Basis Theory or similar) AND a finished PCI
  scope review. Per-card limits key on the vault's keyed fingerprint (HMAC with a secret key), never a plain hash.
- R5: Host keys: a public key id, a secret (for R2 signatures), allowed origins, enabled flag, mode
  (`dry_run_only` or `real_allowed`) and limits. The widget page sends `frame-ancestors <allowed origins>`;
  `/w` refuses loads that are not in an iframe (Sec-Fetch-Dest) or whose Referer origin isn't allowed; the
  widget checks its ancestor origin before every postMessage. Keys can be rotated and revoked; a disabled key
  stops working on the next request.
- R6: Fraud and velocity limits (defaults, per host overridable): per card 3 purchases a day, blocked 24 h
  after 3 declines; per device (widget session id plus IP; cookies in a third-party frame are not relied on)
  5 purchases a day, blocked 1 h after 3 failed attempts or 3 distinct cards in an hour; per host 50
  purchases and $2,500 a day; across all hosts per card and per IP the same caps apply. "Unclear" outcomes
  count as failures for blocking and are never retried. When a limit trips, a bot check (e.g. Turnstile)
  is required before the next attempt (beta).
- R7: CSRF inside a cross-site iframe: a per-session token issued to the widget page (not a cookie) that every
  POST repeats in a header, plus an Origin check against our own origin.
- R8: Pay is enabled only after the full price is shown, and only after a consent line the buyer sees: the
  store's name as the seller, the final total, a link to the store's terms, and "Everything Checkout places
  this order with the store for you." We record time, total and store for each consent. (The local page's
  "pay before full price" mode is not offered in the widget.)
- R9: Store politeness across all hosts: pre-stage rate limits per host, per device and per store origin, a
  minimum gap between checkouts on one store, and a 403/429 back-off shared by all hosts.
- R10: Kill switches: a global real-order switch, off by default (like EC_ALLOW_REAL); per-host disable and
  per-host dry-run-only mode, effective on the next request.
- R11: Privacy: the buyer's address and email go to the store only; we keep them only in memory for the
  purchase (none in logs or databases); the widget shows a one-line privacy notice with a link.
- R12: Operations: every failed or unclear order raises an alert to Tomer (Slack #needs-you via the existing
  notifier, read-only text) with store, total and outcome; per-host 80% limit alerts go the same way.
- R13: Public go-live needs Tomer's explicit go (an "ask first" item); until then the widget runs on 127.0.0.1.

## 6. Design
- `widget.js` (host page): creates the iframe (`/w?k=<key>`), sizes it, offers `mount`, `buyLink`, `on`, and
  accepts messages only when `event.origin` is our origin and `event.source` is its own iframe.
- Widget page (our origin): the same checkout component as the local page with the card fields replaced by
  the card box iframe; posts events to `parent` with targetOrigin set to the verified host origin.
- Card box (our origin, separate iframe): number, expiry, code; tokenizes and hands only the token to the
  widget page (same-origin postMessage). Later replaced by the vault's hosted fields.
- Vault interface: `tokenize`, `detokenize_for_typing` (single use), `discard`, `fingerprint`, `is_test`.
  v1 is a local in-memory mock; the payment slot gets `VaultCardSource(token)`.
- Engine: unchanged API. Widget lookups and the widget's browser go through the demo's guard proxy (no
  requests to private addresses).
- Capacity: the engine runs one purchase at a time per warm browser. Beta target: 2 concurrent buyers
  (2 browsers) on a dedicated machine, a queue of 10 with "a few seconds" shown, refuse beyond that. Hosting:
  a separate service next to the demo; the shared VPS is not the beta host (open question 8).

## 7. Test plan (each R has a named test)
- Unit: host keys and origins (R5), signed links (R2), /w iframe-only and Referer checks (R5), CSRF token and
  Origin (R7), fraud counters, blocks and expiry (R6), pre-stage limits (R9), kill switches (R10), mock vault
  single use, expiry and wipe (R4), host events never carry card data or address (R3), consent required (R8).
- Integration: demo host page on another localhost port embeds the widget; widget.js drops messages from other
  origins and uses an exact targetOrigin (R1, R3); token flow from card box to typing and wipe in a dry run on
  one Shopify store with the 4242 test card, stopped before Place order.
- Card-leak grep after every live run. UX review of the widget with Tomer before beta (T3).

## 8. Rollout, rollback & risks
- Rollout: local mock vault (now); Basis Theory account and PCI scope review (Tomer); private beta with 3
  hosts in dry-run-only mode; then real orders per host with low caps, each step approved by Tomer.
- Rollback: global real-order switch off (R10), disable a host key (R10), redeploy the previous build.
- Monitoring: errors and unclear outcomes alert Tomer (R12); daily regression runner on the reliability set.
- Risks: store bot walls on a datacenter IP (Web Bot Auth port); store terms of service; chargebacks (the store
  is the merchant of record); card testing through hosts (R6); capacity under bursts.
- Legal review before any real order through a host: PCI DSS scope, acting as the buyer's agent at
  third-party stores and their terms, money transmission (we never hold funds: confirm), consumer protection
  and the consent text (R8), refunds, privacy (GDPR/CCPA notice, R11), Web Bot Auth identification.
- Open questions for Tomer:
  1. Pricing: a fee per order, a share for the host, or a subscription?
  2. R3 sends the store's order number to the host; should hosts also get the buyer's email (not in v1)?
  3. Who handles support and returns for "unclear" or failed orders: the host, the store, or us?
  4. Default limits in R6 and R9: right for the beta?
  5. Basis Theory hosted fields from day one of the beta (R4 says yes for real orders)?
  6. First hosts to invite from the early-access list.
  7. A roadmap item for Everything Checkout, so this PRD has a parent.
  8. Beta hosting: a dedicated machine, separate from the VPS that runs live customer checkouts?
