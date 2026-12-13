#!/usr/bin/env bash
# Start the Everything Checkout page on 127.0.0.1 (default port 8890). Reach it from a laptop with:
#   ssh -L 8890:127.0.0.1:8890 <vps>   then open http://localhost:8890
# Runs at low CPU priority: the VPS also serves live customer checkouts.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="$here/src"  # this checkout's code, not the venv's editable install of ~/ec/repo (half-edited work must never go live)
export EC_HOST=127.0.0.1
export EC_PORT="${EC_PORT:-8890}"
export EC_DATA_DIR="${EC_DATA_DIR:-$HOME/ec/data}"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/ec/pw-browsers}"
unset DEBUG  # DEBUG=pw:api would log typed values
venv="${EC_VENV:-$HOME/ec/venv}"
cd "$here"
exec nice -n 15 "$venv/bin/python" -m everything_checkout.web.app
