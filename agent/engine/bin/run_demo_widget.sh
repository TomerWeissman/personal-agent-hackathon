#!/usr/bin/env bash
# Local demo widget (Tomer's mockup wired to the real engine): dry runs only, test cards only, Shopify only.
# Binds 127.0.0.1 only. From a laptop: ssh -N -L 8898:127.0.0.1:8898 <user>@<vps>, then open http://localhost:8898/
# Smoke check:  curl -fsS http://127.0.0.1:${EC_WIDGET_PORT:-8898}/healthz
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="$here/src"  # this checkout's code, not the venv's editable install of ~/ec/repo (half-edited work must never go live)
export EC_WIDGET_PUBLIC=1
export EC_WIDGET_PAGE=demo
export EC_WIDGET_TRUST_FORWARDED=0
export EC_DEMO_OWNER="${EC_DEMO_OWNER:-1}"  # Tomer's own tests over the loopback tunnel: generous limits
export EC_VISIT_PACING="${EC_VISIT_PACING:-0}"  # owner demo: no machine-wide wait between stores (per-store rules stay)
export EC_HANDOFF="${EC_HANDOFF:-1}"  # the buyer hand-off for a store's CAPTCHA (demo only; docs/PRD-buyer-handoff.md)
export EC_WIDGET_HOST=127.0.0.1
export EC_WIDGET_PORT="${EC_WIDGET_PORT:-8898}"
export EC_WIDGET_DATA_DIR="${EC_WIDGET_DATA_DIR:-$HOME/ec/demo-widget-data}"
export EC_WIDGET_PUBLIC_URL="${EC_WIDGET_PUBLIC_URL:-http://127.0.0.1:$EC_WIDGET_PORT}"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/ec/pw-browsers}"
venv="${EC_VENV:-$HOME/ec/venv}"
cd "$here"
exec nice -n 15 "$venv/bin/python" -m everything_checkout.widget.app
