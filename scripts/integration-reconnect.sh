#!/usr/bin/env bash
# Integration test for the tunnel coming back by itself: a real Sender and real Keepers on one Docker
# network (nothing published, all removed on exit). No container is restarted and nothing is paired
# again; the Sender is reached by its container name (Docker's DNS) as SENDER_ENDPOINT.
#   1. the Sender gets a new address: the Keeper notices, looks the name up again, is back in
#      contact, and a backup works
#   2. the Keeper gets a new address: the Sender reaches it again (remote screen, web page)
#   3. the name stops resolving: the Keeper keeps the last address and says so once; when the Sender
#      then also moves, the tunnel comes back once the name works again; nothing gets stuck
#   4. the watcher process is killed: it is started again and logged
#   5. the built-in WireGuard dies in a Keeper and in the Sender: both come back without a restart
# The Sender runs with the built-in WireGuard (so 5 can test it); the Keepers use the kernel's.
# The RBS_TEST_TUNNEL_* settings shorten the waits (a handshake renews about every 2 minutes, so
# "lost contact" still takes 1 to 3 minutes to be noticed).
# usage: scripts/integration-reconnect.sh   (builds the images first if they are missing)
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ID="rbsrcn$$"
source "$REPO/scripts/integration-lib.sh"

PW="reconnect test password"
FAST=(-e RBS_TEST_TUNNEL_CHECK_SECONDS=3 -e RBS_TEST_TUNNEL_HEALTHY_SECONDS=170
  -e RBS_TEST_TUNNEL_REAPPLY_SECONDS=20
  -e RBS_TEST_TUNNEL_BACKOFF_SECONDS=3 -e RBS_TEST_TUNNEL_BACKOFF_MAX_SECONDS=15
  -e RBS_TEST_TUNNEL_LOG_GAP_SECONDS=30)

wcl() { sx python /tmp/web_client.py http://127.0.0.1:8080 /tmp/jar "$@" 2>&1; }
count() { docker logs "$1" 2>&1 | grep -c -- "$2"; }
logged() { [ "$(count "$1" "$2")" -gt "$3" ]; } # container text how-many-before: it appeared since
shook_after() { # container epoch: its newest handshake is later than that
  local t
  t="$(docker exec "$1" wg show wg0 latest-handshakes 2>/dev/null | awk 'NR==1{print $2}')"
  [ -n "$t" ] && [ "$t" -gt "$2" ]
}
free_address() { # an unused address at the top of the test network's range
  python3 - "$(docker network inspect "$NET" -f '{{(index .IPAM.Config 0).Subnet}}')" "$1" <<'P'
import ipaddress, sys
net = ipaddress.ip_network(sys.argv[1])
print(list(net.hosts())[-int(sys.argv[2])])
P
}
move() { # container address: leave the network and come back with another address, same name
  docker network disconnect "$NET" "$1" && docker network connect --ip "$2" "$NET" "$1"
}
ip_of() { docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$1"; }
endpoint_of() { docker exec "$1" wg show wg0 endpoints | awk 'NR==1{print $2}'; }
points_at() { [ "$(endpoint_of "$1")" = "$2" ]; }
keeper_up() { # name: wait until it has started its backup program
  wait_for 120 sh -c "docker logs $(kname "$1") 2>&1 | grep -q 'Starting the backup program'"
}
backup_now() { # Keeper K: one real backup
  printf "yes\n" | kx K backupctl resume --all >/dev/null 2>&1
  sleep 10; wait_for 120 sh -c "! docker exec $(kname K) pgrep -x rsync"
  kx K backupctl run sender >"$WORK/k.log" 2>&1
}
screen_ok() { # the Sender's web page opens the remote screen of Keeper K
  local out
  out="$(wcl WS "$KID" "expect:Backup Controller" close)"
  [ "$(printf '%s\n' "$out" | grep -c '^EXPECT ok')" = 1 ]
}
reachable_on_page() { ! wcl GET / | grep -q "Can't reach this Keeper"; }

# --- set-up -----------------------------------------------------------------------------------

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
for v in data app; do docker volume create "$ID-$v" >/dev/null; done
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'mkdir -p /data/docs && for i in 1 2 3 4 5 6; do head -c 20000 /dev/urandom > /data/docs/f$i.bin; done'
init_keys app
docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" --restart unless-stopped \
  -e SENDER_ENDPOINT="$SENDER:51820" -e TZ=Europe/Berlin -e "SENDER_PASSWORD=$PW" \
  -e RBS_WG_USERSPACE=1 -e RBS_TEST_TUNNEL_CHECK_SECONDS=3 \
  -v "$ID-data:/data:ro" -v "$ID-app:/appdata" "$SIMG" >/dev/null
wait_for 90 sender_ready && pass "0b. the Sender starts (built-in WireGuard)" || { fail "0b. the Sender starts"; docker logs "$SENDER" 2>&1 | tail -15; exit 1; }
docker cp "$REPO/docker/test/web_client.py" "$SENDER:/tmp/web_client.py" >/dev/null
wcl POST /login "password=$PW" >/dev/null
CODE="$(invite K)"
pair K "$CODE" "${FAST[@]}" -e RBS_TEST_TUNNEL_REFRESH_SECONDS=600
[ "$PAIR_RC" = 0 ] && pass "0c. Keeper K pairs" || { fail "0c. Keeper K pairs"; echo "$PAIR_OUT" | tail -8; exit 1; }
run_keeper K "${FAST[@]}" -e RBS_TEST_TUNNEL_REFRESH_SECONDS=600
keeper_up K && wait_for 60 handshake "$(kname K)" && pass "0d. K is running with the tunnel up" || { fail "0d. K is running"; docker logs "$(kname K)" 2>&1 | tail; exit 1; }
KID="$(field K id)"
backup_now && pass "0e. a first backup works" || { fail "0e. a first backup works"; tail -5 "$WORK/k.log"; }
RESTARTS="$(docker inspect -f '{{.RestartCount}}' "$SENDER")"
KSTART="$(docker inspect -f '{{.State.StartedAt}}' "$(kname K)")"
[ "$(count "$(kname K)" "Lost contact")" = 0 ] && pass "0f. nothing was logged as lost while all was well" || fail "0f. nothing is logged as lost while all is well"

# --- 1. the Sender's address changes ----------------------------------------------------------

echo "== 1. the Sender gets a new address"
OLD="$(ip_of "$SENDER")"
NEW="$(free_address 3)"
LOST0="$(count "$(kname K)" "Lost contact")"
BACK0="$(count "$(kname K)" "Back in contact")"
T0="$(date +%s)"
move "$SENDER" "$NEW" && [ "$(ip_of "$SENDER")" = "$NEW" ] && pass "1a. the Sender moved to a new address, same name" || fail "1a. the Sender moved"
wait_for 330 logged "$(kname K)" "Lost contact with the Sender at" "$LOST0" && pass "1b. the Keeper logs that it lost contact" || fail "1b. the Keeper logs the loss"
wait_for 300 shook_after "$(kname K)" "$T0" && pass "1c. the Keeper is back in contact" || fail "1c. the Keeper is back in contact"
wait_for 30 logged "$(kname K)" "Back in contact with the Sender after" "$BACK0" && pass "1d. it says so" || fail "1d. it says so"
[ "$(count "$(kname K)" "Lost contact")" = $((LOST0 + 1)) ] && pass "1e. the loss was logged once" || fail "1e. the loss was logged once"
[ "$(endpoint_of "$(kname K)")" = "$NEW:51820" ] && pass "1f. the Keeper now points at the new address" || { fail "1f. the Keeper points at the new address"; note "got $(endpoint_of "$(kname K)")"; }
backup_now && pass "1g. a backup works" || { fail "1g. a backup works"; tail -5 "$WORK/k.log"; }
screen_ok && pass "1h. the remote screen opens" || fail "1h. the remote screen opens"
note "the Keeper's lines: $(docker logs "$(kname K)" 2>&1 | grep -E 'Lost contact|Looking up|Setting the tunnel|Back in contact' | tr '\n' '|')"

# --- 2. the Keeper's address changes ----------------------------------------------------------

echo "== 2. the Keeper gets a new address"
KNEW="$(free_address 4)"
T0="$(date +%s)"
move "$(kname K)" "$KNEW" && [ "$(ip_of "$(kname K)")" = "$KNEW" ] && pass "2a. the Keeper moved to a new address" || fail "2a. the Keeper moved"
wait_for 300 shook_after "$SENDER" "$T0" && pass "2b. the Sender has a new handshake" || fail "2b. the Sender has a new handshake"
[ "$(endpoint_of "$SENDER" | cut -d: -f1)" = "$KNEW" ] && pass "2c. the Sender follows the Keeper's new address" || { fail "2c. the Sender follows the Keeper"; note "got $(endpoint_of "$SENDER")"; }
wait_for 60 connects "$SENDER" 10.254.0.2 22 && pass "2d. the Sender reaches the Keeper's remote-screen service" || fail "2d. the Sender reaches the Keeper's remote-screen service"
screen_ok && pass "2e. the remote screen opens" || fail "2e. the remote screen opens"
wait_for 60 reachable_on_page && pass "2f. the Sender's page does not say it can't reach the Keeper" || fail "2f. the Sender's page status"

# --- 3. the name stops resolving ---------------------------------------------------------------

echo "== 3. the name cannot be looked up"
docker exec "$(kname K)" cat /etc/resolv.conf >"$WORK/resolv.conf"
docker exec "$(kname K)" sh -c 'echo "nameserver 192.0.2.53" >/etc/resolv.conf'
LOST0="$(count "$(kname K)" "Lost contact")"; BACK0="$(count "$(kname K)" "Back in contact")"
SNEW="$(free_address 5)"
T0="$(date +%s)"
move "$SENDER" "$SNEW"
wait_for 330 logged "$(kname K)" "Lost contact with the Sender at" "$LOST0" && pass "3a. with the name down and the Sender moved, the Keeper logs the loss" || fail "3a. the Keeper logs the loss"
wait_for 60 logged "$(kname K)" "name could not be looked up; using its last address" 0 && pass "3b. the Keeper says the name could not be looked up" || fail "3b. the Keeper says the name could not be looked up"
sleep 50
[ "$(count "$(kname K)" "name could not be looked up; using its last address")" = 1 ] && pass "3c. it said so once, not at every try" || fail "3c. it said so once"
shook_after "$(kname K)" "$T0" && fail "3e. no contact while the name is down" || pass "3e. no contact while the name is down (it keeps the last address)"
kx K backupctl status >/dev/null 2>&1 && pass "3f. the backup program still answers (nothing is stuck)" || fail "3f. the backup program still answers"
docker exec -i "$(kname K)" sh -c 'cat >/etc/resolv.conf' <"$WORK/resolv.conf"
wait_for 300 shook_after "$(kname K)" "$T0" && pass "3g. contact returns once the name works again" || fail "3g. contact returns once the name works again"
wait_for 30 logged "$(kname K)" "Back in contact with the Sender after" "$BACK0" && pass "3h. it says so" || fail "3h. it says so"
[ "$(endpoint_of "$(kname K)")" = "$SNEW:51820" ] && pass "3i. the Keeper points at the Sender's newest address" || fail "3i. the Keeper points at the Sender's newest address"
screen_ok && pass "3j. the remote screen opens" || fail "3j. the remote screen opens"

# --- 4. the watcher is killed ------------------------------------------------------------------

echo "== 4. the watcher is killed"
workers() { docker exec "$(kname K)" pgrep -f 'rbs.keeper watch-tunnel-worker'; }
OLDPID="$(workers | head -1)"
N0="$(count "$(kname K)" "The tunnel watcher stopped")"
[ -n "$OLDPID" ] && pass "4a. the watcher is running" || fail "4a. the watcher is running"
docker exec "$(kname K)" kill -9 "$OLDPID"
wait_for 40 sh -c "p=\$(docker exec $(kname K) pgrep -f 'rbs.keeper watch-tunnel-worker' | head -1); [ -n \"\$p\" ] && [ \"\$p\" != \"$OLDPID\" ]" && pass "4b. it is started again" || fail "4b. it is started again"
logged "$(kname K)" "The tunnel watcher stopped" "$N0" && pass "4c. it is logged" || fail "4c. it is logged"
kx K backupctl status >/dev/null 2>&1 && [ "$(docker inspect -f '{{.State.StartedAt}}' "$(kname K)")" = "$KSTART" ] && pass "4d. the backup program and container are untouched" || fail "4d. the backup program and container are untouched"

# --- 5. the built-in WireGuard dies ------------------------------------------------------------

echo "== 5. the built-in WireGuard stops"
CODE2="$(invite U)"
pair U "$CODE2" -e RBS_WG_USERSPACE=1 "${FAST[@]}" -e RBS_TEST_TUNNEL_REFRESH_SECONDS=15
[ "$PAIR_RC" = 0 ] && pass "5a. Keeper U (built-in WireGuard) pairs" || { fail "5a. Keeper U pairs"; echo "$PAIR_OUT" | tail -6; }
run_keeper U -e RBS_WG_USERSPACE=1 "${FAST[@]}" -e RBS_TEST_TUNNEL_REFRESH_SECONDS=15
keeper_up U && wait_for 60 handshake "$(kname U)" && pass "5b. U is running" || fail "5b. U is running"
USTART="$(docker inspect -f '{{.State.StartedAt}}' "$(kname U)")"
N0="$(count "$(kname U)" "The built-in WireGuard had stopped")"
T0="$(date +%s)"
docker exec "$(kname U)" pkill -x wireguard-go
wait_for 60 logged "$(kname U)" "The built-in WireGuard had stopped. Starting it again." "$N0" && pass "5c. U logs that it starts the tunnel again" || fail "5c. U logs that it starts the tunnel again"
wait_for 90 shook_after "$(kname U)" "$T0" && pass "5d. U's tunnel is back without a restart" || fail "5d. U's tunnel is back"
docker exec "$(kname U)" pgrep -x wireguard-go >/dev/null && [ "$(docker inspect -f '{{.State.StartedAt}}' "$(kname U)")" = "$USTART" ] && pass "5e. wireguard-go runs again in the same container" || fail "5e. wireguard-go runs again"
wait_for 60 connects "$SENDER" 10.254.0.3 22 && connects "$(kname U)" 10.254.0.1 445 && pass "5f. both sides reach each other's services again" || fail "5f. both sides reach each other's services"
N0="$(count "$SENDER" "The built-in WireGuard had stopped")"
T0="$(date +%s)"
docker exec "$SENDER" pkill -x wireguard-go
wait_for 60 logged "$SENDER" "The built-in WireGuard had stopped. Starting it again." "$N0" && pass "5g. the Sender logs that it starts the tunnel again" || fail "5g. the Sender logs that it starts the tunnel again"
wait_for 120 shook_after "$SENDER" "$T0" && pass "5h. the Sender's tunnel is back" || fail "5h. the Sender's tunnel is back"
wait_for 120 connects "$SENDER" 10.254.0.2 22 && wait_for 60 connects "$(kname K)" 10.254.0.1 445 && pass "5i. Keepers and Sender reach each other again" || fail "5i. Keepers and Sender reach each other again"
wait_for 60 sh -c "docker exec $SENDER pgrep -x wireguard-go" && [ "$(docker inspect -f '{{.RestartCount}}' "$SENDER")" = "$RESTARTS" ] && pass "5j. the Sender was not restarted" || fail "5j. the Sender was not restarted"
screen_ok && backup_now && pass "5k. the remote screen and a backup work at the end" || fail "5k. the remote screen and a backup work at the end"

# --- 6. a new address is followed before the tunnel drops --------------------------------------

echo "== 6. a changed address is followed while the tunnel is healthy"
ULOST="$(count "$(kname U)" "Lost contact")"
SNEW2="$(free_address 6)"
move "$SENDER" "$SNEW2"
wait_for 90 points_at "$(kname U)" "$SNEW2:51820" && pass "6a. U points at the Sender's new address within the refresh time" || fail "6a. U points at the new address"
[ "$(count "$(kname U)" "Lost contact")" = "$ULOST" ] && pass "6b. without ever logging a loss" || fail "6b. without logging a loss"
wait_for 90 connects "$(kname U)" 10.254.0.1 445 && pass "6c. U reaches the Sender again" || fail "6c. U reaches the Sender again"

echo
echo "passed: $PASSES, failed: $FAILS"
[ "$FAILS" = 0 ]
