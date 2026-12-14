#!/usr/bin/env bash
# Integration test for the Sender's upload speed limit (MAX_TRANSFER_SPEED_MBPS on the Sender):
# one Sender, one Keeper. Checks the cap on wg0 and the log line, how long a 20 MB copy takes, a
# restart with another value and with none, a bad value, the lower of two limits winning, and the
# cap coming back after the built-in WireGuard is started again. Throw-away containers, nothing
# published, all removed on exit.
# usage: scripts/integration-upload.sh   (builds the images first if they are missing)
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ID="rbsupl$$"
source "$REPO/scripts/integration-lib.sh"

for img in "$SIMG:build-sender.sh" "$KIMG:build-keeper.sh"; do
  docker image inspect "${img%%:build*}" >/dev/null 2>&1 || "$REPO/scripts/${img##*:}" >/dev/null 2>&1
done
if docker image inspect "$SIMG" >/dev/null 2>&1 && docker image inspect "$KIMG" >/dev/null 2>&1; then
  pass "0. the Sender and Keeper images are built"
else
  fail "0. the Sender and Keeper images are built"; exit 1
fi
docker network create "$NET" >/dev/null
for v in data app; do docker volume create "$ID-$v" >/dev/null; done
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'mkdir -p /data/docs && echo hello > /data/docs/note.txt && echo x > /data/marker.txt && for i in 1 2 3 4 5; do head -c 20000000 /dev/urandom > /data/up$i.bin; done && chmod -R a+rX /data'
init_keys app

start_sender() { # [env options...]: (re)create the Sender, wait until it serves
  docker rm -f "$SENDER" >/dev/null 2>&1
  docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" \
    -e SENDER_ENDPOINT="$SENDER:51820" -e TZ=Europe/Berlin "$@" \
    -v "$DATA_MOUNT" -v "$ID-app:/appdata" "$SIMG" >/dev/null
  wait_for 60 sender_ready && wait_for 60 handshake_any
}
handshake_any() { handshake "$(kname K)"; }
slog() { docker logs "$SENDER" 2>&1; }
slog_has() { local l; l="$(slog)"; grep -q -- "$1" <<<"$l"; } # no early-exit pipe: with pipefail, grep -q can fail the pipe
cap_shown() { sx tc qdisc show dev wg0 2>&1 | grep -q "tbf .*rate $1"; }
no_cap() { ! sx tc qdisc show dev wg0 2>&1 | grep -q tbf; }
copy_secs() { # n (1 to 5): the share shows encrypted names, so the n-th big file is read; seconds to read 20 MB of the share through the tunnel
  local a b
  a=$(date +%s)
  if ! kx K sh -c "f=\$(find /mnt/sources/sender -type f -size +10M | sort | sed -n ${1}p); cat \"\$f\" > /dev/null" >"$WORK/copy.err" 2>&1; then
    sed 's/^/      | /' "$WORK/copy.err" >&2
    kx K ls -la /mnt/sources/sender 2>&1 | head -8 | sed 's/^/      | /' >&2
    echo 999
    return
  fi
  b=$(date +%s)
  echo $((b - a))
}
ready_for_copy() { [ "$(kx K sh -c "find /mnt/sources/sender -type f -size +10M | wc -l")" -ge 5 ]; }

echo "== U1. pair a Keeper"
sender_boot() { docker rm -f "$SENDER" >/dev/null 2>&1; docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" -e SENDER_ENDPOINT="$SENDER:51820" -e TZ=Europe/Berlin -v "$DATA_MOUNT" -v "$ID-app:/appdata" "$SIMG" >/dev/null; wait_for 60 sender_ready; }
sender_boot || { fail "U1a. the Sender starts"; slog | tail -15; exit 1; }
CODE="$(invite K)" || { fail "U1b. invite"; exit 1; }
pair K "$CODE"
[ "$PAIR_RC" = 0 ] && pass "U1b. the Keeper pairs" || { fail "U1b. the Keeper pairs"; echo "$PAIR_OUT" | tail -10; exit 1; }
run_keeper K -e RBS_TEST_FOLDERS_SECONDS=10
wait_for 90 sh -c "docker logs $(kname K) 2>&1 | grep -q 'Starting the backup program'" && pass "U1c. the Keeper starts" || fail "U1c. the Keeper starts"
# A new Keeper's backups are on hold until its owner confirms the email address (the share is
# mounted after that); the owner's step is simulated by clearing the hold.
printf "yes\n" | kx K backupctl resume --all >/dev/null 2>&1
sleep 10; wait_for 120 sh -c "! docker exec $(kname K) pgrep -x rsync"
wait_for 60 ready_for_copy && pass "U1d. the Keeper can read the share" || fail "U1d. the Keeper can read the share"

echo "== U2. 8 Mbit/s on the Sender"
start_sender -e MAX_TRANSFER_SPEED_MBPS=8 && wait_for 60 ready_for_copy
if slog_has "Uploads to Keepers are limited to 8 Mbit/s in total." && cap_shown 8Mbit; then pass "U2a. the log says 8 Mbit/s and the cap shows on wg0"; else fail "U2a. the log says 8 Mbit/s and the cap shows on wg0"; sx tc qdisc show dev wg0 2>&1 | sed 's/^/      | /'; slog | tail -8 | sed 's/^/      | /'; fi
t=$(copy_secs 1); note "20 MB at 8 Mbit/s took $t s"
if [ "$t" -ge 18 ] && [ "$t" -le 28 ]; then pass "U2b. a 20 MB copy at 8 Mbit/s takes 18 to 28 s"; else fail "U2b. a 20 MB copy at 8 Mbit/s takes 18 to 28 s"; fi

echo "== U3. another value, then none"
start_sender -e MAX_TRANSFER_SPEED_MBPS=16 && wait_for 60 ready_for_copy
if slog_has "limited to 16 Mbit/s in total" && cap_shown 16Mbit; then pass "U3a. a restart with 16 shows the new rate"; else fail "U3a. a restart with 16 shows the new rate"; sx tc qdisc show dev wg0 2>&1 | sed 's/^/      | /'; fi
start_sender && wait_for 60 ready_for_copy
if slog_has "Uploads to Keepers are not speed-limited." && no_cap; then pass "U3b. a restart without the setting shows no cap"; else fail "U3b. a restart without the setting shows no cap"; sx tc qdisc show dev wg0 2>&1 | sed 's/^/      | /'; fi
t=$(copy_secs 2); note "20 MB without a limit took $t s"
if [ "$t" -lt 10 ]; then pass "U3c. without the setting the same copy is much faster"; else fail "U3c. without the setting the same copy is much faster"; fi

echo "== U4. a bad value"
docker rm -f "$SENDER" >/dev/null 2>&1
out="$(docker run --rm --label dev.ephemeral=true --memory 512m --cpus 1 -v "$ID-app:/appdata" -e MAX_TRANSFER_SPEED_MBPS=fast "$SIMG" 2>&1)"; rc=$?
out="$(printf '%s\n' "$out" | grep -v ': Starting Remote Backup Share ')"
if [ "$rc" = 2 ] && [ "$out" = "MAX_TRANSFER_SPEED_MBPS must be a whole number of megabits per second, such as 20, or empty for no limit." ]; then pass "U4. a bad speed stops the Sender with the plain message"; else fail "U4. a bad speed stops the Sender with the plain message"; note "$rc $out"; fi

echo "== U5. both sides set a limit: the lower one wins"
docker rm -f "$(kname K)" >/dev/null 2>&1
start_sender -e MAX_TRANSFER_SPEED_MBPS=32 || true
run_keeper K -e RBS_TEST_FOLDERS_SECONDS=10 -e MAX_TRANSFER_SPEED_MBPS=8
wait_for 90 handshake_any && wait_for 60 ready_for_copy
t=$(copy_secs 3); note "20 MB, Sender 32 and Keeper 8 Mbit/s, took $t s"
if [ "$t" -ge 18 ] && [ "$t" -le 28 ]; then pass "U5. the lower limit (the Keeper's 8) applies"; else fail "U5. the lower limit (the Keeper's 8) applies"; fi

echo "== U6. the cap comes back after the built-in WireGuard is started again"
start_sender -e RBS_WG_USERSPACE=1 -e MAX_TRANSFER_SPEED_MBPS=8 -e RBS_TEST_TUNNEL_CHECK_SECONDS=5 || true
if slog_has "tunnel is up (userspace)" && cap_shown 8Mbit; then pass "U6a. built-in WireGuard: the cap shows on wg0"; else fail "U6a. built-in WireGuard: the cap shows on wg0"; fi
sx pkill -f wireguard-go >/dev/null 2>&1
if wait_for 60 sh -c "docker logs $SENDER 2>&1 | grep -q 'The private tunnel is back.'" && cap_shown 8Mbit; then pass "U6b. after the tunnel is started again the cap is back"; else fail "U6b. after the tunnel is started again the cap is back"; slog | tail -8 | sed 's/^/      | /'; sx tc qdisc show dev wg0 2>&1 | sed 's/^/      | /'; fi

echo
echo "TOTAL: $PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
