#!/usr/bin/env bash
# run.sh <tag> <harness args...>   e.g.  run.sh info info   |   run.sh scan300c scan color 300 Z:\\tmp\\x.raw
set -uo pipefail
W=$(cd -- "$(dirname -- "$0")" && pwd)
PY=${S410_PYTHON:-$W/../app-venv/bin/python}
tag=$1; shift
export XDG_RUNTIME_DIR=/run/user/$(id -u) WAYLAND_DISPLAY=wayland-1 DISPLAY=:0
export WINEPREFIX=$W/prefix WINEDEBUG=-all
trace=$W/traces/$tag.jsonl; : > "$trace"
"$PY" -I "$W/usbbridge.py" "$trace" > "$W/traces/$tag.bridge.log" 2>&1 &
bp=$!
for i in $(seq 50); do grep -q listening "$W/traces/$tag.bridge.log" 2>/dev/null && break; sleep 0.1; done
cd "$W"
timeout "${HARNESS_TIMEOUT:-180}" wine harness.exe 'Z:'"${W//\//\\}"'\dll' "$@" > "$W/traces/$tag.harness.log" 2>&1
echo "harness exit $?"
sleep 0.5; kill $bp 2>/dev/null; wait $bp 2>/dev/null
wineserver -k 2>/dev/null
echo "trace lines: $(wc -l < "$trace")"
