#!/usr/bin/env bash
# Integration test for the tunnel coming back by itself: a real Sender and real Keepers on one Docker
# network (nothing published, all removed on exit). The Sender is reached by Docker's DNS.
# The final address change recreates the Sender and brings back a stopped Keeper without pairing.
#   1. the Sender gets a new address: the Keeper notices, looks the name up again, is back in
#      contact, and a backup works
#   2. the Keeper gets a new address: the Sender reaches it again (remote screen, web page)
#   3. the name stops resolving: the Keeper keeps the last address and says so once; when the Sender
#      then also moves, the tunnel comes back once the name works again; nothing gets stuck
#   4. the watcher process is killed: it is started again and logged
#   5. the built-in WireGuard dies in a Keeper and in the Sender: both come back without a restart
#   6. the Sender moves while the tunnel is healthy
#   7. a new name and port are learned and used, and a stopped Keeper uses SENDER_ADDRESS
#   8. with wg0 down, a request to port 7481 cannot leave on the Docker network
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
  kx K backupctl run "$(jid)" >"$WORK/k.log" 2>&1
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
  -v "$DATA_MOUNT" -v "$ID-app:/appdata" "$SIMG" >/dev/null
wait_for 90 sender_ready && pass "0b. the Sender starts (built-in WireGuard)" || { fail "0b. the Sender starts"; docker logs "$SENDER" 2>&1 | tail -15; exit 1; }
docker cp "$REPO/docker/test/web_client.py" "$SENDER:/tmp/web_client.py" >/dev/null
wcl POST /login "password=$PW" >/dev/null
CODE="$(invite K)"
pair K "$CODE" "${FAST[@]}" -e RBS_TEST_TUNNEL_REFRESH_SECONDS=600
[ "$PAIR_RC" = 0 ] && pass "0c. Keeper K pairs" || { fail "0c. Keeper K pairs"; echo "$PAIR_OUT" | tail -8; exit 1; }
run_keeper K "${FAST[@]}" -e RBS_TEST_TUNNEL_REFRESH_SECONDS=600 -e RBS_TEST_FOLDERS_SECONDS=5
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

# --- 7. the Sender announces a new name and port ----------------------------------------------

echo "== 7. a new name and port are used without pairing again"
ALIAS="$ID-new-address"
NEW_PORT=51821
ADDRESS="$ALIAS:$NEW_PORT"
NEW_IP="$(free_address 7)"
docker stop "$(kname U)" >/dev/null

run_moved_sender() { # IP listening-port: the same data, keys and Keeper list as before
  docker run -d --name "$SENDER" --network "$NET" --network-alias "$ALIAS" --ip "$1" \
    "${LIMITS[@]}" "${SOPTS[@]}" -e "SENDER_ENDPOINT=$ADDRESS" -e "SENDER_WG_PORT=$2" \
    -e TZ=Europe/Berlin -e "SENDER_PASSWORD=$PW" -e RBS_WG_USERSPACE=1 \
    -v "$DATA_MOUNT" -v "$ID-app:/appdata" "$SIMG" >/dev/null
}
confirmed() {
  sx python -c 'import json,sys; from pathlib import Path
from rbs.sender.folders import CONFIRMED_FILE
data = json.loads((Path("/appdata") / CONFIRMED_FILE).read_text())
sys.exit(data["keepers"].get(sys.argv[1]) != sys.argv[2])' "$KID" "$ADDRESS"
}
saved_address() {
  kx "$1" python -c 'import sys; from rbs.state import load
sys.exit(load().endpoint != sys.argv[1])' "$ADDRESS"
}

docker rm -f "$SENDER" >/dev/null
run_moved_sender "$SNEW2" 51820
if wait_for 90 sender_ready && wait_for 300 confirmed; then
  pass "7a. K learns and confirms the new address through the old port"
else
  fail "7a. K learns and confirms the new address through the old port"
fi
! saved_address K && points_at "$(kname K)" "$SNEW2:51820" \
  && pass "7b. K keeps using the working old address" || fail "7b. K keeps using the old address"

docker rm -f "$SENDER" >/dev/null
SENDER="$ID-sender-moved"
run_moved_sender "$NEW_IP" "$NEW_PORT"
if wait_for 90 sender_ready && wait_for 360 saved_address K \
  && points_at "$(kname K)" "$NEW_IP:$NEW_PORT" \
  && [ "$(docker inspect -f '{{.State.StartedAt}}' "$(kname K)")" = "$KSTART" ]; then
  pass "7c. K switches to the new address with the old name and port gone"
else
  fail "7c. K switches to the new address with the old name and port gone"
fi
wait_for 60 timeout 5 docker exec "$(kname K)" ls /mnt/sources/sender || true
backup_now && pass "7d. K backs up after the switch" || { fail "7d. K backs up"; tail -5 "$WORK/k.log"; }

docker rm "$(kname U)" >/dev/null
run_keeper U -e RBS_WG_USERSPACE=1 "${FAST[@]}" -e "SENDER_ADDRESS=$ADDRESS"
if keeper_up U && points_at "$(kname U)" "$NEW_IP:$NEW_PORT" \
  && connects "$(kname U)" 10.254.0.1 445; then
  pass "7e. the stopped Keeper uses SENDER_ADDRESS without pairing again"
else
  fail "7e. the stopped Keeper uses SENDER_ADDRESS"
fi

# --- 8. no folder or address requests can leave with wg0 down ----------------------------------

echo "== 8. port 7481 stays off the Docker network when wg0 is down"
LAN_TEST='table ip lan_test {
  chain output {
    type filter hook output priority 1; policy accept;
    ip daddr 10.254.0.1 oifname != "wg0" tcp dport 7481 counter
  }
}'
# The Keeper's priority-0 output chain drops leaks before the priority-1 counter.
if ! nft_load="$(printf '%s\n' "$LAN_TEST" | kx K nft -f - 2>&1)"; then
  fail "8. nft load failed: $nft_load"
elif ! route_del="$(kx K ip route del 10.254.0.1/32 dev wg0 2>&1)"; then
  fail "8. route del failed: $route_del"
elif ! link_down="$(kx K ip link set wg0 down 2>&1)"; then
  fail "8. link down failed: $link_down"
else
  route_status=0
  route_check="$(kx K ip route get 10.254.0.1 2>&1)" || route_status=$?
  if { [ "$route_status" = 0 ] && grep -q ' dev eth[^[:space:]]*' <<<"$route_check"; } ||
     { [ "$route_status" != 0 ] && grep -Eq '^RTNETLINK answers: (Network|Host) is unreachable$' <<<"$route_check"; }; then
    # connects uses docker exec in the container named by its first argument.
    connect_status=0
    connect_output="$(connects "$(kname K)" 10.254.0.1 7481 2>&1)" || connect_status=$?
    counter_status=0
    counter="$(kx K nft list chain ip lan_test output 2>&1)" || counter_status=$?
    failed_steps=()
    if [ "$connect_status" != 1 ] || [ -n "$connect_output" ]; then
      failed_steps+=("connect attempt")
    fi
    if [ "$counter_status" != 0 ] || ! grep -q 'counter packets 0 bytes 0' <<<"$counter"; then
      failed_steps+=("counter check")
    fi
    if [ "${#failed_steps[@]}" = 0 ]; then
      pass "8. no port 7481 packets leave on the Docker network"
    else
      fail "8. failed steps: ${failed_steps[*]}"
      note "route check (exit $route_status): $route_check"
      note "connect attempt inside $(kname K) (expected exit 1, got $connect_status): $connect_output"
      note "counter (exit $counter_status): $counter"
    fi
  else
    fail "8. route check failed (exit $route_status): $route_check"
  fi
fi
kx K nft delete table ip lan_test
kx K ip link set wg0 up
kx K ip route replace 10.254.0.1/32 dev wg0

echo
echo "passed: $PASSES, failed: $FAILS"
[ "$FAILS" = 0 ]
