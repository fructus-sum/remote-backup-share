#!/usr/bin/env bash
# Integration test for a WireGuard port that is not 51820: the Sender's container port stays 51820
# but the host port is 51999 (the install files' "<host port>:51820/udp"), SENDER_ENDPOINT uses
# 51999, and a real Keeper pairs through the published port and makes one backup.
# The port is published only on the test network's own gateway address (never 0.0.0.0), so a
# Keeper on that network reaches it the way a friend reaches a mapped port. Throw-away containers,
# all removed on exit.
# usage: scripts/integration-port.sh   (builds the images first if they are missing)
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ID="rbsprt$$"
HOSTPORT=51999
source "$REPO/scripts/integration-lib.sh"

echo "== set-up"
for img in "$SIMG:build-sender.sh" "$KIMG:build-keeper.sh"; do
  docker image inspect "${img%%:build*}" >/dev/null 2>&1 || "$REPO/scripts/${img##*:}" >/dev/null 2>&1
done
if docker image inspect "$SIMG" >/dev/null 2>&1 && docker image inspect "$KIMG" >/dev/null 2>&1; then
  pass "0. the Sender and Keeper images are built"
else
  fail "0. the Sender and Keeper images are built"; exit 1
fi
docker network create "$NET" >/dev/null
GATEWAY="$(docker network inspect -f '{{(index .IPAM.Config 0).Gateway}}' "$NET")"
for v in data app; do docker volume create "$ID-$v" >/dev/null; done
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'mkdir -p /data/docs && for i in 1 2 3 4; do head -c 20000 /dev/urandom > /data/docs/f$i.bin; done && echo hello > /data/docs/note.txt'
init_keys app
docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" --restart unless-stopped \
  -p "$GATEWAY:$HOSTPORT:51820/udp" \
  -e SENDER_ENDPOINT="$GATEWAY:$HOSTPORT" -e TZ=Europe/Berlin \
  -v "$ID-data:/data:ro" -v "$ID-app:/appdata" "$SIMG" >/dev/null
wait_for 60 sender_ready && pass "0b. the Sender starts, with its pairing service" || { fail "0b. the Sender starts"; docker logs "$SENDER" 2>&1 | tail -15; exit 1; }

echo "== 1. the published port"
PORTS="$(docker port "$SENDER")"
note "$PORTS"
[[ "$PORTS" == *"51820/udp -> $GATEWAY:$HOSTPORT"* ]] && [[ "$PORTS" != *"0.0.0.0"* ]] && pass "1a. host port $HOSTPORT maps to 51820/udp on the test network's own address only" || fail "1a. host port $HOSTPORT maps to 51820/udp, never on 0.0.0.0"
[ "$(sx printenv SENDER_WG_PORT)" = 51820 ] && pass "1b. inside the container WireGuard still uses 51820" || fail "1b. inside the container WireGuard still uses 51820"

echo "== 2. pair a Keeper through the mapped port and back up once"
CODE="$(invite K)"; rc=$?
[ "$rc" = 0 ] && [[ "$CODE" =~ ^RBS1-[A-Za-z0-9_-]+$ ]] && pass "2a. the invite works with SENDER_ENDPOINT on port $HOSTPORT" || { fail "2a. the invite works"; cat "$WORK/invite.err"; }
pair K "$CODE"
[ "$PAIR_RC" = 0 ] && echo "$PAIR_OUT" | grep -qx "Paired. Remove the pairing settings and start the container again." && pass "2b. the Keeper pairs through the mapped port" || { fail "2b. the Keeper pairs through the mapped port"; echo "$PAIR_OUT" | tail -15 | sed 's/^/      | /'; }
tool -v "$ID-kK-rbs:/var/lib/rbs:ro" --entrypoint sh "$KIMG" -c 'grep -rq "'"$GATEWAY:$HOSTPORT"'" /var/lib/rbs' >/dev/null 2>&1 && pass "2c. the Keeper's saved tunnel settings use port $HOSTPORT" || fail "2c. the Keeper's saved tunnel settings use port $HOSTPORT"
run_keeper K
if wait_for 90 sh -c "docker logs $(kname K) 2>&1 | grep -q 'Starting the backup program'"; then pass "2d. the Keeper starts normally"; else fail "2d. the Keeper starts normally"; docker logs "$(kname K)" 2>&1 | tail -10 | sed 's/^/      | /'; fi
wait_for 30 handshake "$(kname K)" && pass "2e. the tunnel is up through the mapped port" || fail "2e. the tunnel is up through the mapped port"
kx K sh -c "grep -E ' /mnt/sources/sender cifs ro[ ,]' /proc/mounts" >/dev/null 2>&1 && pass "2f. the share is mounted read-only" || fail "2f. the share is mounted read-only"
printf "yes\n" | kx K backupctl resume --all >/dev/null 2>&1
sleep 10; wait_for 120 sh -c "! docker exec $(kname K) pgrep -x rsync"
kx K backupctl run sender >"$WORK/run.log" 2>&1; rc=$?
[ "$rc" = 0 ] && [ "$(kx K sh -c 'ls /backups/sender/snapshots | wc -l')" -ge 1 ] && pass "2g. one backup runs through the mapped port" || { fail "2g. one backup runs"; tail -8 "$WORK/run.log" | sed 's/^/      | /'; }

echo
echo "TOTAL: $PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
