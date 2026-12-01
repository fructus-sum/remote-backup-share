#!/usr/bin/env bash
# The merge check (there is no CI): every local check, one after another, never in parallel.
#   ruff check, ruff format --check, pytest, the image builds, then the integration scripts
#   (Keeper, Sender, pairing, folders, port, web, restore, rebuild, reconnect, upload). With --arm64 it also builds the arm64 images and runs
#   scripts/integration-arm64.sh (slow, needs qemu-user-static).
# It stops early on a lint or unit-test failure, waits while the machine load is over 4 before each
# integration script, prints one summary table and exits non-zero if anything failed.
# usage: scripts/check-all.sh [--arm64]
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO"
ARM=0
case "${1:-}" in --arm64) ARM=1 ;; "") ;; *) echo "usage: $0 [--arm64]" >&2; exit 2 ;; esac

LOGS="$(mktemp -d "${TMPDIR:-/tmp}/rbs-check.XXXXXX")"
VENV_BIN="$REPO/.venv/bin"
[ -x "$VENV_BIN/ruff" ] || VENV_BIN="$(dirname "$(command -v ruff)")"
ROWS=()
FAILED=0

# A rough guide: lint and unit tests 1, builds 5, Keeper 10, Sender 15, pairing 10, port 5, web 20, restore 10, folders 15, rebuild 10, reconnect 10, upload 5.
EST=$((1 + 5 + 10 + 15 + 10 + 15 + 5 + 20 + 10 + 10 + 10 + 5))
[ "$ARM" = 1 ] && EST=$((EST + 60))
echo "Expected to finish about $(date -d "+$EST minutes" +%H:%M)"

wait_for_load() {
  while awk '{exit !($1 > 4)}' /proc/loadavg; do sleep 30; done
}

run_step() { # name, then the command; adds a row to the table, returns the exit code
  local name="$1"; shift
  local log="$LOGS/${name//[^A-Za-z0-9]/_}.log" t0 rc
  t0=$(date +%s)
  "$@" >"$log" 2>&1; rc=$?
  local mins; mins=$(awk -v s=$(( $(date +%s) - t0 )) 'BEGIN{printf "%.1f", s/60}')
  local p=0 f=0
  if grep -q '^PASS' "$log"; then p=$(grep -c '^PASS' "$log"); f=$(grep -c '^FAIL' "$log"); fi
  if [ "$rc" = 0 ] && [ "$f" = 0 ]; then ROWS+=("$name|passed|$p|$f|$mins|$log"); else ROWS+=("$name|FAILED|$p|$f|$mins|$log"); FAILED=1; return 1; fi
}

table() {
  echo
  printf '%-22s %-8s %7s %7s %8s  %s\n' script result passed failed minutes log
  local r
  for r in "${ROWS[@]}"; do
    IFS='|' read -r n res p f m l <<<"$r"
    printf '%-22s %-8s %7s %7s %8s  %s\n' "$n" "$res" "$p" "$f" "$m" "$l"
  done
  echo
  [ "$FAILED" = 0 ] && echo "All checks passed." || echo "Some checks FAILED (see the logs)."
}

finish() { table; exit "$FAILED"; }

run_step "ruff check" "$VENV_BIN/ruff" check . || finish
run_step "ruff format" "$VENV_BIN/ruff" format --check . || finish
run_step "pytest" "$VENV_BIN/pytest" -q || finish

run_step "build sender" scripts/build-sender.sh || finish
run_step "build keeper" scripts/build-keeper.sh || finish
if [ "$ARM" = 1 ]; then
  run_step "build sender arm64" scripts/build-sender.sh --arch arm64 || finish
  run_step "build keeper arm64" scripts/build-keeper.sh --arch arm64 || finish
fi

for s in keeper sender pairing folders port web restore rebuild reconnect upload; do
  wait_for_load
  run_step "integration-$s" "scripts/integration-$s.sh"
done
if [ "$ARM" = 1 ]; then
  wait_for_load
  run_step "integration-arm64" scripts/integration-arm64.sh
fi
finish
