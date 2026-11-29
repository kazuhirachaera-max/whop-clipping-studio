#!/usr/bin/env bash
# Get the latest code for this branch, then (re)start the app with it.
set -euo pipefail
cd "$(dirname "$0")/.."
git pull --ff-only
exec bash scripts/start.sh
