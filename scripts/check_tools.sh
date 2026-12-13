#!/bin/bash
# Checks each tool connection without printing any key values.
# Usage: ~/hack/repo/scripts/check_tools.sh
export PATH="$HOME/.local/bin:$HOME/hack/tools/node/bin:$HOME/hack/tools/npm-global/node_modules/.bin:$PATH"
# Load .env in Python (python-dotenv) so a malformed line is never run as a shell command.
~/hack/.venv/bin/python - <<'PY2'
import os
from pathlib import Path
from dotenv import dotenv_values
v = dotenv_values(Path.home()/"hack"/".env")
keys = ["TRACEROOT_API_KEY","NOTTE_API_KEY","OPENAI_API_KEY","ANTHROPIC_API_KEY",
        "TELEGRAM_API_ID","TELEGRAM_API_HASH","TG_BOT_AGENT","TG_BOT_MAYA","TG_BOT_NOA","TG_BOT_DANIEL","TG_BOT_LIOR","TG_BOT_SAM"]
for k in keys: print(f"{k}: {'set' if v.get(k) else 'EMPTY'}")
other = sorted(k for k in v if k not in keys and v.get(k))
print("other keys set:", ", ".join(other) or "(none)")
bad = sum(1 for line in open(Path.home()/"hack"/".env") if line.strip() and not line.lstrip().startswith("#") and "=" not in line)
print(f"malformed lines (no KEY=): {bad}")
PY2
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
