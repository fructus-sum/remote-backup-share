#!/usr/bin/env bash
# Builds a wheel of Backup Controller at a given tag into vendor/ (the tag defaults to the
# one this project is pinned to). Uses the existing `gh` sign-in; the clone is temporary.
set -euo pipefail

TAG="${1:-v0.5.13}"
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

gh repo clone fructus-sum/BackupController "$TMP/bc" -- -c advice.detachedHead=false --depth 1 --branch "$TAG" --quiet
mkdir -p "$REPO_DIR/vendor"
rm -f "$REPO_DIR"/vendor/backup_controller-*.whl
python3 -m pip wheel --quiet --no-deps --wheel-dir "$REPO_DIR/vendor" "$TMP/bc"
ls "$REPO_DIR"/vendor/backup_controller-*.whl
