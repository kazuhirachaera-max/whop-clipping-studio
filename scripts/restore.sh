#!/usr/bin/env bash
# Restore a backup. Stop the app first (Ctrl+C). Your current data is moved to
# data/pre-restore-<time>/ (never deleted), so a restore can be undone the same way.
# Usage: bash scripts/restore.sh data/backups/<folder>
set -euo pipefail
cd "$(dirname "$0")/.."
if [ $# -ne 1 ]; then
  echo "Usage: bash scripts/restore.sh data/backups/<folder>"
  echo "Available backups:"
  python3 -m clipper.backup list
  exit 1
fi
exec python3 -m clipper.backup restore "$1"
