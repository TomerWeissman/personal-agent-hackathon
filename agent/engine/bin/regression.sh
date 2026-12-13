#!/usr/bin/env bash
# Regression runner: dry-runs the engines on the stores in docs/regression-stores.md and appends the dated
# success rate and per-store timings to docs/reliability.md (INBOX 2026-12-11T00:49Z).
#
#   bin/regression.sh                      the new engine, every store in the list (one row per store)
#   bin/regression.sh --confirm            the "Confirmation set" section, old engine then new (gate style)
#   bin/regression.sh --confirm --plan     the plan only: order, earliest start times, skips; visits nothing
#   bin/regression.sh --only a,b           just these store names
#
# Polite by construction (tools/reliability/gate.py): one visit per store per engine, 60 s between any two
# visits, 30 minutes between two visits to one store, the machine-wide politeness budget (one new store per
# 30 s, one lookup per store per 10 min), a store with a 403/429 or wall in the last 24 h or in its recipe is
# skipped and never retried, at most 2 of our browsers, waits while the 1-minute load is above 6, nice 15.
# Dry runs only, public test card only, Place order is never pressed. Its own page on 127.0.0.1:8896.
# Not scheduled: no cron is installed. Tomer approves any daily schedule.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/ec/pw-browsers}"
export EC_VISIT_PACING=1
unset DEBUG # DEBUG=pw:api would log typed values
venv="${EC_VENV:-$HOME/ec/venv}"
data="${EC_RELIABILITY_DATA:-$HOME/ec/reliability-data}"
mkdir -p "$data" && chmod 700 "$data"
args=(--engine new --label regression)
if [[ "${1:-}" == "--confirm" ]]; then
  shift
  args=(--engine both --label confirm --section "Confirmation set")
fi
cd "$here"
run=(nice -n 15 "$venv/bin/python" -u tools/reliability/gate.py --stores docs/regression-stores.md "${args[@]}" "$@")
if [[ " $* " == *" --plan "* ]]; then
  exec "${run[@]}"  # reads local files only; no lock needed
fi
exec flock -n "$data/regression.lock" "${run[@]}"
