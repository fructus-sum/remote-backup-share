#!/usr/bin/env bash
# Builds the Sender image as rbs-sender:dev (downloads the pinned gocryptfs release).
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_DIR"
docker build -f docker/sender/Dockerfile -t rbs-sender:dev .
