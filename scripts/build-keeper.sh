#!/usr/bin/env bash
# Builds the Keeper image: rbs-keeper:dev (amd64) or rbs-keeper:dev-arm64 (arm64), loaded into the
# local Docker only, never pushed. Fetches Backup Controller first if needed.
# usage: scripts/build-keeper.sh [--arch amd64|arm64]   (default: this machine's)
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_DIR"
source "$REPO_DIR/scripts/build-lib.sh"
parse_arch "$@"
version_args
if ! ls vendor/backup_controller-*.whl >/dev/null 2>&1; then
  scripts/fetch-bc.sh
fi
docker build "${VERSION_ARGS[@]}" --platform "linux/$ARCH" -f docker/keeper/Dockerfile -t "rbs-keeper:$TAG" .
