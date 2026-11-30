#!/usr/bin/env bash
# Builds the Sender image: rbs-sender:dev (amd64) or rbs-sender:dev-arm64 (arm64), loaded into the
# local Docker only, never pushed. gocryptfs is built from its pinned source release.
# usage: scripts/build-sender.sh [--arch amd64|arm64]   (default: this machine's)
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_DIR"
source "$REPO_DIR/scripts/build-lib.sh"
parse_arch "$@"
version_args
docker build "${VERSION_ARGS[@]}" --platform "linux/$ARCH" -f docker/sender/Dockerfile -t "rbs-sender:$TAG" .
