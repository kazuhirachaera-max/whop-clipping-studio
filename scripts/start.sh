#!/usr/bin/env bash
# Start the app unless it's already running. Uses only Python's standard library.
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${PORT:-8000}"
if curl -fsS "http://localhost:${PORT}/api/health" >/dev/null 2>&1; then
  echo "Clipping Studio is already running on port ${PORT}."
  exit 0
fi
exec python3 -m clipper
