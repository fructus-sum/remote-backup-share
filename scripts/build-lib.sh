#!/usr/bin/env bash
# Shared by build-sender.sh and build-keeper.sh. Sets ARCH (amd64 or arm64) and TAG (dev, or
# dev-arm64) from an optional "--arch amd64|arm64" (default: this machine's).
parse_arch() {
  case "$(uname -m)" in aarch64 | arm64) ARCH=arm64 ;; *) ARCH=amd64 ;; esac
  while [ $# -gt 0 ]; do
    case "$1" in
      --arch) ARCH="${2:-}"; shift 2 ;;
      *) echo "usage: $0 [--arch amd64|arm64]" >&2; exit 2 ;;
    esac
  done
  case "$ARCH" in amd64 | arm64) ;; *) echo "usage: $0 [--arch amd64|arm64]" >&2; exit 2 ;; esac
  # amd64 images are "dev"; arm64 images are "dev-arm64".
  if [ "$ARCH" = amd64 ]; then TAG=dev; else TAG=dev-arm64; fi
}

# The version in pyproject.toml (the one place it is written), read from the repo root.
pyproject_version() {
  sed -n 's/^version = "\(.*\)"$/\1/p' "${REPO_DIR:?}/pyproject.toml" | head -n 1
}

# Sets VERSION_ARGS: the build arguments that become the image's version and revision labels.
# Local builds are "<pyproject version>-dev".
version_args() {
  local rev
  rev="$(git -C "${REPO_DIR:?}" rev-parse HEAD 2>/dev/null || echo unknown)"
  VERSION_ARGS=(--build-arg "VERSION=$(pyproject_version)-dev" --build-arg "REVISION=$rev")
}
