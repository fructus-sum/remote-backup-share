#!/usr/bin/env bash
# Builds the Keeper image as rbs-keeper:dev (fetches Backup Controller first if needed).
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_DIR"
if ! ls vendor/backup_controller-*.whl >/dev/null 2>&1; then
  scripts/fetch-bc.sh
fi
docker build -f docker/keeper/Dockerfile -t rbs-keeper:dev .
