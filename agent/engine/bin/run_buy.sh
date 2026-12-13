#!/usr/bin/env bash
# The signed-in real-purchase page on 127.0.0.1:8895 (PRD R27): start | stop | status.
# Reach it from a laptop with:  ssh -L 8895:127.0.0.1:8895 <vps>   then open http://localhost:8895/buy
# Own data and env file in ~/ec/buy-data (0700, env 0600). Real orders stay off until Tomer puts
# EC_BUY_REAL=1 in ~/ec/buy-data/buy.env AND runs `bin/buy on`. Stopped by its PID only.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="$here/src"  # this checkout's code, not the venv's editable install of ~/ec/repo (half-edited work must never go live)
data="${EC_BUY_DATA:-$HOME/ec/buy-data}"
pidfile="$data/buy.pid"
log="$data/buy.log"
venv="${EC_VENV:-$HOME/ec/venv}"
mkdir -p "$data" && chmod 700 "$data"
running() { [[ -f "$pidfile" ]] && kill -0 "$(cat "$pidfile")" 2>/dev/null; }
case "${1:-status}" in
  start)
    if running; then echo "already running (pid $(cat "$pidfile"))"; exit 0; fi
    unset DEBUG  # DEBUG=pw:api would log typed values
    export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/ec/pw-browsers}"
    export EC_VISIT_PACING=1
    cd "$here"
    umask 077
    nohup nice -n 15 "$venv/bin/python" -m everything_checkout.buy.app >>"$log" 2>&1 </dev/null &
    echo $! >"$pidfile"
    echo "started on http://127.0.0.1:8895/buy (pid $(cat "$pidfile")); log $log"
    ;;
  stop)
    if running; then kill "$(cat "$pidfile")"; echo "stopped (pid $(cat "$pidfile"))"; else echo "not running"; fi
    rm -f "$pidfile"
    ;;
  status)
    if running; then echo "running (pid $(cat "$pidfile")) on 127.0.0.1:8895"; else echo "not running"; fi
    ;;
  *) echo "usage: bin/run_buy.sh start|stop|status" >&2; exit 2 ;;
esac
