#!/usr/bin/env bash
# Start the widget service on 127.0.0.1:8893 and the demo host site on 127.0.0.1:8894 (local build: dry runs
# only, test cards only, mock vault). Open http://127.0.0.1:8894/?product=<shopify product url>.
# Stop with Ctrl+C (both stop). Data in ~/ec/widget-data (hosts.json, browser profile, recipes).
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="$here/src"  # this checkout's code, not the venv's editable install of ~/ec/repo (half-edited work must never go live)
export EC_WIDGET_HOST=127.0.0.1
export EC_WIDGET_PORT="${EC_WIDGET_PORT:-8893}"
export EC_WIDGET_DATA_DIR="${EC_WIDGET_DATA_DIR:-$HOME/ec/widget-data}"
export EC_WIDGET_PUBLIC_URL="${EC_WIDGET_PUBLIC_URL:-http://127.0.0.1:$EC_WIDGET_PORT}"
export EC_HOST_DEMO_PORT="${EC_HOST_DEMO_PORT:-8894}"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/ec/pw-browsers}"
venv="${EC_VENV:-$HOME/ec/venv}"
cd "$here"
nice -n 15 "$venv/bin/python" -m everything_checkout.widget.host_demo &
host_pid=$!
trap 'kill "$host_pid" 2>/dev/null || true' EXIT
nice -n 15 "$venv/bin/python" -m everything_checkout.widget.app
