#!/usr/bin/env bash
# Makes a release from a tagged commit on main: checks, tag, images for amd64 and arm64, the tags
# <version>, <major>.<minor> and latest, and a GitHub release with that version's changelog text.
# usage: scripts/release.sh <version> [--skip-checks] [--dry-run]
#   --skip-checks  do not run scripts/check-all.sh (printed loudly)
#   --dry-run      run the refusal checks, then print every command instead of running it
# It refuses unless: the tree is clean, you are on main, main equals origin/main, pyproject.toml
# has this version, CHANGELOG.md has a section for it and the tag v<version> does not exist yet.
# Nothing leaves this machine until you type "yes". It logs out of the registry at the end.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_DIR"
source "$REPO_DIR/scripts/build-lib.sh"

REGISTRY=ghcr.io
OWNER=fructus-sum
IMAGES=(keeper sender)

usage() { echo "usage: $0 <version> [--skip-checks] [--dry-run]" >&2; exit 2; }
refuse() { echo "Refusing to release: $*" >&2; exit 1; }

VERSION=""
SKIP=0
DRY=0
for arg in "$@"; do
  case "$arg" in
    --skip-checks) SKIP=1 ;;
    --dry-run) DRY=1 ;;
    -*) usage ;;
    *) [ -z "$VERSION" ] || usage; VERSION="$arg" ;;
  esac
done
[ -n "$VERSION" ] || usage
[[ "$VERSION" =~ ^([0-9]+)\.([0-9]+)\.[0-9]+$ ]] || refuse "'$VERSION' is not a version like 1.2.3."
SHORT="${BASH_REMATCH[1]}.${BASH_REMATCH[2]}"
TAG="v$VERSION"

# Runs a command, or only prints it with --dry-run.
run() {
  if [ "$DRY" = 1 ]; then printf '[dry run]'; printf ' %q' "$@"; printf '\n'; else "$@"; fi
}

# --- refusals (read-only; only older tags are never required) ------------------------------------
[ -z "$(git status --porcelain)" ] || refuse "the working tree has changes. Commit or remove them."
BRANCH="$(git rev-parse --abbrev-ref HEAD)"
[ "$BRANCH" = main ] || refuse "you are on '$BRANCH', not main."
git fetch --quiet origin main || refuse "could not read origin/main."
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] \
  || refuse "main is not the same as origin/main. Pull or push first."
[ "$(pyproject_version)" = "$VERSION" ] \
  || refuse "pyproject.toml says version '$(pyproject_version)', not '$VERSION'."
grep -q "^## \[$VERSION\]" CHANGELOG.md 2>/dev/null || refuse "CHANGELOG.md has no section for $VERSION."
NOTES="$(awk -v v="$VERSION" '
  /^## \[/ { if (on) exit; on = (index($0, "## [" v "]") == 1); next }
  on { print }' CHANGELOG.md)"
[ -n "$(printf '%s' "$NOTES" | tr -d '[:space:]')" ] || refuse "the CHANGELOG.md section for $VERSION is empty."
! git rev-parse -q --verify "refs/tags/$TAG" >/dev/null || refuse "the tag $TAG already exists."
if git ls-remote --exit-code --tags origin "refs/tags/$TAG" >/dev/null 2>&1; then
  refuse "the tag $TAG already exists on origin."
fi

REVISION="$(git rev-parse HEAD)"
NOTES_FILE="$(mktemp "${TMPDIR:-/tmp}/rbs-release-notes.XXXXXX")"
printf '%s\n' "$NOTES" > "$NOTES_FILE"
trap 'rm -f "$NOTES_FILE"' EXIT

# --- checks ------------------------------------------------------------------------------------
if [ "$SKIP" = 1 ]; then
  echo "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!" >&2
  echo "!!  --skip-checks: the full local check (scripts/check-all.sh) is NOT being run.   !!" >&2
  echo "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!" >&2
else
  run scripts/check-all.sh --arm64
fi

# --- last chance to stop -----------------------------------------------------------------------
echo "About to publish $VERSION (commit ${REVISION:0:12}) as $REGISTRY/$OWNER/rbs-keeper and rbs-sender,"
echo "with the tags $VERSION, $SHORT and latest, push the tag $TAG and make a GitHub release."
if [ "$DRY" = 1 ]; then
  echo "[dry run] would ask: Type yes to publish $VERSION"
else
  read -r -p "Type yes to publish $VERSION: " answer
  [ "$answer" = yes ] || { echo "Nothing was published."; exit 1; }
fi

logout() { run docker logout "$REGISTRY" || true; }
trap 'logout; rm -f "$NOTES_FILE"' EXIT

run git tag -a "$TAG" -m "Remote Backup Share $VERSION"

# --- images ------------------------------------------------------------------------------------
if [ "$DRY" = 1 ]; then
  echo "[dry run] gh auth token | docker login $REGISTRY -u $OWNER --password-stdin"
else
  gh auth token | docker login "$REGISTRY" -u "$OWNER" --password-stdin
fi

# The Keeper image needs the pinned Backup Controller wheel.
if ! ls vendor/backup_controller-*.whl >/dev/null 2>&1; then run scripts/fetch-bc.sh; fi

for name in "${IMAGES[@]}"; do
  ref="$REGISTRY/$OWNER/rbs-$name"
  for arch in amd64 arm64; do
    run docker buildx build --platform "linux/$arch" -f "docker/$name/Dockerfile" \
      --build-arg "VERSION=$VERSION" --build-arg "REVISION=$REVISION" \
      -t "$ref:$VERSION-$arch" --push .
  done
  run docker buildx imagetools create -t "$ref:$VERSION" -t "$ref:$SHORT" -t "$ref:latest" \
    "$ref:$VERSION-amd64" "$ref:$VERSION-arm64"
done

run git push origin "$TAG"
run gh release create "$TAG" --title "Remote Backup Share $VERSION" \
  --notes-file "$NOTES_FILE" --verify-tag
echo "Released $VERSION."
