#!/usr/bin/env bash
# Make a complete, verified backup of projects (incl. videos), campaigns and settings.
# Usage: bash scripts/backup.sh [--label NAME]      List backups: python3 -m clipper.backup list
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 -m clipper.backup create "$@"
