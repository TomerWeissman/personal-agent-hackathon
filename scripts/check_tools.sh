#!/bin/bash
# Checks each tool connection without printing any key values.
# Usage: ~/hack/repo/scripts/check_tools.sh
export PATH="$HOME/.local/bin:$HOME/hack/tools/node/bin:$HOME/hack/tools/npm-global/node_modules/.bin:$PATH"
ENV=~/hack/.env
set -a; [ -f "$ENV" ] && . "$ENV"; set +a
for k in TRACEROOT_API_KEY NOTTE_API_KEY OPENAI_API_KEY ANTHROPIC_API_KEY PHOTON_API_KEY; do
  if [ -n "${!k:-}" ]; then echo "$k: set"; else echo "$k: EMPTY"; fi
done
echo "--- tools"
for c in uv harbor smol node photon docker; do command -v $c >/dev/null && echo "$c: $(command -v $c)" || echo "$c: missing"; done
harbor plugins list 2>/dev/null | grep -i traceroot >/dev/null && echo "harbor traceroot plugin: ok" || echo "harbor traceroot plugin: not found"
smol cloud ls >/dev/null 2>&1 && echo "smol auth: ok" || echo "smol auth: not logged in (run: smol auth login)"
~/hack/.venv/bin/python - <<'PY'
try:
    import notte_sdk; print("notte_sdk: import ok")
except Exception as e: print("notte_sdk: import FAIL", type(e).__name__)
try:
    import traceroot; print("traceroot: import ok")
except Exception as e: print("traceroot: import FAIL", type(e).__name__)
PY
