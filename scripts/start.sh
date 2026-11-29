#!/usr/bin/env bash
# Start the app. If an older version is already running (for example after `git pull`),
# stop it and start the new code, so the page and the server always match.
# Uses only Python's standard library.
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${PORT:-8000}"
CODE_VERSION="$(python3 -c 'import clipper; print(clipper.__version__)')"

json_field() {  # json_field <field>  (reads JSON on stdin)
  python3 -c 'import sys, json
try:
    print(json.load(sys.stdin).get(sys.argv[1], ""))
except Exception:
    print("")' "$1"
}

HEALTH="$(curl -fsS --max-time 3 "http://localhost:${PORT}/api/health" 2>/dev/null || true)"
if [ -n "$HEALTH" ]; then
  RUNNING_VERSION="$(printf '%s' "$HEALTH" | json_field version)"
  if [ "$RUNNING_VERSION" = "$CODE_VERSION" ]; then
    echo "Clipping Studio ${CODE_VERSION} is already running on port ${PORT}."
    exit 0
  fi
  echo "An older Clipping Studio (${RUNNING_VERSION:-unknown}) is running. Restarting with ${CODE_VERSION}…"
  PID="$(printf '%s' "$HEALTH" | json_field pid)"
  if [ -n "$PID" ]; then
    kill "$PID" 2>/dev/null || true
  else
    # Versions before 0.2.1 don't report a pid: stop processes whose command is exactly
    # "python… -m clipper" (never anything that merely mentions it).
    python3 - <<'PY'
import os, signal
for pid in filter(str.isdigit, os.listdir("/proc")):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            argv = f.read().rstrip(b"\0").split(b"\0")
    except OSError:
        continue
    if len(argv) == 3 and os.path.basename(argv[0]).startswith(b"python") \
            and argv[1:] == [b"-m", b"clipper"]:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except OSError:
            pass
PY
  fi
  for _ in $(seq 1 50); do
    curl -fsS --max-time 1 "http://localhost:${PORT}/api/health" >/dev/null 2>&1 || break
    sleep 0.1
  done
fi
exec python3 -m clipper
