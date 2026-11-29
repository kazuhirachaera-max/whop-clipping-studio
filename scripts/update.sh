#!/usr/bin/env bash
# Get the latest code for this branch, then (re)start the app with it.
set -euo pipefail
cd "$(dirname "$0")/.."
# Back up first. If the backup fails, stop without changing anything.
if [ -f clipper/backup.py ]; then
  python3 -m clipper.backup create --label pre-update || {
    echo "Backup failed, so nothing was updated. See the message above."; exit 1; }
fi
git pull --ff-only
exec bash scripts/start.sh
