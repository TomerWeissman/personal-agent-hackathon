#!/usr/bin/env bash
# The public landing page (everything.dativon.com; Tomer's mockups 2026-12-13): hero, request access, and the demo
# widget in a drawer. Dry runs only, test cards only, public per-IP limits, one run at a time with a short queue,
# at most 20 new Shopify stores per hour, no store contact until a visitor acts. Binds 127.0.0.1:8900 only; the
# Cloudflare route everything.dativon.com -> http://127.0.0.1:8900 publishes it. Also serves /.well-known/ucp and
# /.well-known/http-message-signatures-directory from ~/ec/web-bot-auth/public.
# Smoke check:  curl -fsS http://127.0.0.1:${EC_WIDGET_PORT:-8900}/healthz
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
export EC_WIDGET_PUBLIC=1
export EC_WIDGET_PAGE=site
export EC_WIDGET_TRUST_FORWARDED=1  # CF-Connecting-IP, honoured only from cloudflared on 127.0.0.1
export EC_DEMO_OWNER=0  # no owner mode on the public page (the app refuses it there anyway)
export EC_UCP=0  # UCP's own HTTP client is outside the SSRF guard: off here (the app refuses to start with it on)
unset EC_UCP_TOKEN
export EC_HANDOFF=1  # a store's CAPTCHA goes to the visitor as a picture of just that check
export EC_VISIT_PACING=checkout  # new stores' checkouts spaced machine-wide
export EC_CHECKOUT_GAP_S="${EC_CHECKOUT_GAP_S:-10}"
export EC_WIDGET_HOST=127.0.0.1
export EC_WIDGET_PORT="${EC_WIDGET_PORT:-8900}"
export EC_WIDGET_DATA_DIR="${EC_WIDGET_DATA_DIR:-$HOME/ec/landing-data}"
export EC_WIDGET_PUBLIC_URL="${EC_WIDGET_PUBLIC_URL:-https://everything.dativon.com}"
export EC_WELL_KNOWN_DIR="${EC_WELL_KNOWN_DIR:-$HOME/ec/web-bot-auth/public}"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/ec/pw-browsers}"
venv="${EC_VENV:-$HOME/ec/venv}"
export PYTHONPATH="$here/src"  # this checkout's code, not the venv's editable install of ~/ec/repo (half-edited work must never go live)
cd "$here"
exec nice -n 15 "$venv/bin/python" -m everything_checkout.widget.app
