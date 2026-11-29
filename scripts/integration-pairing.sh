#!/usr/bin/env bash
# Integration test for pairing: a real Sender and real Keepers, paired from one-time codes.
# Throw-away containers on one Docker network, nothing published; all removed on exit.
# usage: scripts/integration-pairing.sh   (builds the images first if they are missing)
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ID="rbspit$$"
NET="$ID-net"
SENDER="$ID-sender"
SIMG=rbs-sender:dev
KIMG=rbs-keeper:dev
mkdir -p "$REPO/.test-out"
WORK="$(mktemp -d "$REPO/.test-out/pit.XXXXXX")"
LIMITS=(--memory 512m --cpus 1 --label dev.ephemeral=true)
SOPTS=(--cap-add NET_ADMIN --cap-add SYS_ADMIN --device /dev/fuse --device /dev/net/tun)
KOPTS=(--cap-add NET_ADMIN --cap-add SYS_ADMIN --cap-add DAC_READ_SEARCH --device /dev/net/tun)
if [ "$(cat /sys/module/apparmor/parameters/enabled 2>/dev/null)" = "Y" ]; then
  SOPTS+=(--security-opt apparmor=unconfined)
  KOPTS+=(--security-opt apparmor=unconfined)
fi
PASSES=0
FAILS=0

cleanup() {
  # Safe order: unmount on the Keepers first, then remove the Keepers, then the Sender.
  for k in $(docker ps -aq --filter "name=$ID-k"); do docker exec "$k" umount -l /mnt/sources/sender >/dev/null 2>&1; done
  docker ps -aq --filter "name=$ID-k" | xargs -r docker rm -f >/dev/null 2>&1
  docker rm -f "$SENDER" >/dev/null 2>&1
  local left
  for _ in $(seq 90); do
    left=$(docker ps -aq --filter "name=$ID-")
    [ -z "$left" ] && break
    echo "$left" | xargs -r docker rm -f >/dev/null 2>&1
    sleep 1
  done
  [ -n "$(docker ps -aq --filter "name=$ID-")" ] && echo "WARNING: test containers named $ID-* are still there; remove them with: docker rm -f \$(docker ps -aq --filter name=$ID-)"
  docker volume ls -q --filter "name=$ID-" | xargs -r docker volume rm -f >/dev/null 2>&1
  docker network rm "$NET" >/dev/null 2>&1
  rm -rf "$WORK"
}
trap cleanup EXIT

pass() { PASSES=$((PASSES + 1)); echo "PASS  $1"; }
fail() { FAILS=$((FAILS + 1)); echo "FAIL  $1"; }
check() { local name="$1"; shift; if "$@" >/dev/null 2>&1; then pass "$name"; else fail "$name"; fi; }
note() { echo "      $*"; }
sx() { docker exec -i "$SENDER" "$@"; }
tool() { docker run --rm --label dev.ephemeral=true --memory 512m --cpus 1 "$@"; }
wait_for() { local n="$1"; shift; for _ in $(seq "$n"); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done; return 1; }
connects() { # container host port: does a TCP connection open within 3 seconds?
  docker exec "$1" python -c "
import socket, sys
s = socket.socket(); s.settimeout(3)
try:
    s.connect((sys.argv[1], int(sys.argv[2])))
except OSError:
    sys.exit(1)" "$2" "$3"
}
handshake() {
  local t
  t="$(docker exec "$1" wg show wg0 latest-handshakes 2>/dev/null | awk 'NR==1{print $2}')"
  [ -n "$t" ] && [ "$t" != 0 ]
}
sender_ready() { docker logs "$SENDER" 2>&1 | grep -q "The pairing service is ready" && connects "$SENDER" 10.254.0.1 445; }
kname() { echo "$ID-k$1"; }
kvol() { # keeper-name: its five volumes as docker options
  local c="$ID-k$1"
  echo "-v $c-cfg:/etc/backup-controller -v $c-state:/var/lib/backup-controller -v $c-log:/var/log/backup-controller -v $c-backups:/backups -v $c-rbs:/var/lib/rbs"
}
run_keeper() { # name [env/options...]: start (detached) a Keeper container with its volumes
  local n="$1"; shift
  # shellcheck disable=SC2046
  docker run -d --name "$(kname "$n")" --network "$NET" "${LIMITS[@]}" "${KOPTS[@]}" "$@" $(kvol "$n") "$KIMG" >/dev/null
}
pair() { # name code [options...]: run a Keeper with a code to its end. Sets PAIR_RC and PAIR_OUT.
  local n="$1" code="$2"; shift 2
  run_keeper "$n" -e "RBS_PAIRING_CODE=$code" "$@"
  PAIR_RC="$(timeout 240 docker wait "$(kname "$n")")"
  PAIR_OUT="$(docker logs "$(kname "$n")" 2>&1)"
  docker rm -f "$(kname "$n")" >/dev/null 2>&1
}
invite() { sx rbs-sender keeper invite "$1" 2>"$WORK/invite.err"; }
peers() { sx sh -c 'wg show wg0 peers | wc -l'; }
smbusers() { sx sh -c 'pdbedit -L | grep -c "^k-"'; }
shares() { sx sh -c 'testparm -s 2>/dev/null | grep -c "^\[k-"'; }
keeper_count() { sx python -c 'import json;print(len(json.load(open("/appdata/keepers.json"))["keepers"]))' 2>/dev/null || echo 0; }
screen_keys() { sx sh -c 'ls /appdata/screen 2>/dev/null | wc -l'; }
waiting_entries() { sx sh -c 'ls /appdata/pairing 2>/dev/null | wc -l'; }
field() { # keeper-name field
  sx python -c "
import json, sys
for k in json.load(open('/appdata/keepers.json'))['keepers']:
    if k['name'] == sys.argv[1]:
        print(k[sys.argv[2]])" "$1" "$2"
}
rbs_files() { tool -v "$ID-k$1-rbs:/var/lib/rbs:ro" --entrypoint sh "$KIMG" -c 'ls -A /var/lib/rbs | grep -v "^ssh$" | tr "\n" " "'; }
kx() { docker exec -i "$(kname "$1")" "${@:2}"; }
tamper() { # change one letter in the middle of a code
  local c="$1" n=$(( ${#1} / 2 ))
  local ch="${c:$n:1}" new=A
  [ "$ch" = A ] && new=B
  echo "${c:0:$n}$new${c:$((n + 1))}"
}

stop_here() { [ "${STOP_AFTER:-}" = "$1" ] && { echo "(stopped after part $1)"; exit 0; }; return 0; }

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
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'mkdir -p /data/docs /data/photos && for i in 1 2 3 4 5 6 7 8; do head -c 20000 /dev/urandom > /data/docs/f$i.bin; done && echo hello > /data/photos/note.txt'
docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" --restart unless-stopped \
  -e SENDER_ENDPOINT="$SENDER:51820" -e TZ=Europe/Berlin \
  -v "$ID-data:/data:ro" -v "$ID-app:/appdata" "$SIMG" >/dev/null
wait_for 60 sender_ready && pass "0b. the Sender starts, with its pairing service" || { fail "0b. the Sender starts"; docker logs "$SENDER" 2>&1 | tail -15; exit 1; }
SENDER_IP="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$SENDER")"

# --- 1. pair Keeper A, then run it ------------------------------------------------------------

echo "== 1. invite and pair Keeper A"
CODE_A="$(invite A)"; rc=$?
[ "$rc" = 0 ] && [[ "$CODE_A" =~ ^RBS1-[A-Za-z0-9_-]+$ ]] && pass "1a. keeper invite prints one RBS1- line" || { fail "1a. keeper invite prints one RBS1- line"; cat "$WORK/invite.err"; }
note "code length: ${#CODE_A}; $(cat "$WORK/invite.err")"
[ "$(waiting_entries)" = 1 ] && [ "$(peers)" = 1 ] && pass "1b. one waiting entry and one one-time peer" || fail "1b. one waiting entry and one one-time peer"
[[ "$(sx nft list table inet rbs 2>&1)" == *"tcp dport 7480 accept"* ]] && pass "1c. the pairing port is open for the waiting address only" || fail "1c. the pairing port is open for the waiting address only"
sx sh -c 'grep -c . /appdata/pairing/*.json >/dev/null; ! grep -q -e "'"${CODE_A:6:20}"'" /appdata/pairing/*.json' && pass "1d. the entry holds no copy of the code" || fail "1d. the entry holds no copy of the code"
t0=$(date +%s)
pair A "$CODE_A"
note "pairing took $(( $(date +%s) - t0 )) s, exit $PAIR_RC"
[ "$PAIR_RC" = 0 ] && echo "$PAIR_OUT" | grep -qx "Paired. Remove the pairing settings and start the container again." && pass "1e. Keeper A pairs and exits 0 with the message" || { fail "1e. Keeper A pairs and exits 0 with the message"; echo "$PAIR_OUT" | tail -20 | sed 's/^/      | /'; }
echo "$PAIR_OUT" | grep -E '^keeper: test' | sed 's/^/      /'
[ "$(keeper_count)" = 1 ] && [ "$(waiting_entries)" = 0 ] && [ "$(peers)" = 1 ] && [ "$(smbusers)" = 1 ] && [ "$(shares)" = 1 ] && pass "1f. A has its entry, peer, SMB user and share; the code is used up" || fail "1f. A has its entry, peer, SMB user and share; the code is used up"
[ -n "$(field A ssh_host_key)" ] && [ -n "$(field A names_key)" ] && [ -n "$(field A remote_screen_key)" ] && [ "$(sx sh -c 'ls /appdata/screen | wc -l')" = 1 ] && [ "$(sx stat -c %a /appdata/screen/$(field A id).key)" = 600 ] && pass "1g. A's host key and names key are stored; its remote-screen key pair is kept root-only" || fail "1g. A's host key and names key are stored; its remote-screen key pair is kept root-only"
[ "$(field A posix)" = False ] && pass "1h. A's links mark (no POSIX links) is stored" || fail "1h. A's links mark is stored"
[[ "$(sx nft list table inet rbs 2>&1)" == *"7480"* ]] && fail "1i. the pairing port is closed again" || pass "1i. the pairing port is closed again"
rbs_files A | grep -q 'pairing-used' && pass "1j. the used code's hash is recorded on A" || fail "1j. the used code's hash is recorded on A"
rbs_files A | grep -q 'previous' && fail "1k. a first pairing leaves no older copy" || pass "1k. a first pairing leaves no older copy"
grep -q "$CODE_A" <(docker logs "$SENDER" 2>&1) && fail "1l. the code is not in the Sender's log" || pass "1l. the code is not in the Sender's log"

echo "== 1m. Keeper A without the code"
run_keeper A
if wait_for 90 sh -c "docker logs $(kname A) 2>&1 | grep -q 'Starting the backup program'"; then pass "1m. Keeper A starts normally without the code"; else fail "1m. Keeper A starts normally"; docker logs "$(kname A)" 2>&1 | tail -10 | sed 's/^/      | /'; fi
wait_for 30 handshake "$(kname A)" && pass "1n. the handshake works on the new keys" || fail "1n. the handshake works on the new keys"
kx A sh -c "grep -E ' /mnt/sources/sender cifs ro[ ,]' /proc/mounts" >/dev/null 2>&1 && pass "1o. the share is mounted read-only" || fail "1o. the share is mounted read-only"
echo "== 9. BC is frozen until the email is confirmed"
kx A backupctl status >"$WORK/status.txt" 2>&1; grep -qi "Waiting for the owner to confirm the email address" "$WORK/status.txt" && pass "9a. BC on A is frozen with the email reason" || { fail "9a. BC on A is frozen with the email reason"; sed 's/^/      | /' "$WORK/status.txt" | head; }
kx A backupctl container run-now >"$WORK/frozen.log" 2>&1
kx A sh -c 'ls /backups/sender/snapshots 2>/dev/null | wc -l' | grep -qx 0 && pass "9b. no backup runs while frozen" || fail "9b. no backup runs while frozen"
printf "yes\n" | kx A backupctl resume --all >/dev/null 2>&1
sleep 10; wait_for 120 sh -c "! docker exec $(kname A) pgrep -x rsync"
kx A backupctl run sender >"$WORK/a1.log" 2>&1; rc=$?
[ "$rc" = 0 ] && [ "$(kx A sh -c 'ls /backups/sender/snapshots | wc -l')" -ge 1 ] && pass "1p. after the owner clears the hold, A backs up through the share" || { fail "1p. A backs up through the share"; tail -8 "$WORK/a1.log" | sed 's/^/      | /'; }
sx python -c 'import json;print(json.load(open("/appdata/keepers.json"))["keepers"][0]["names_key"])' >"$WORK/nk"
curl_names() { kx A python -c "
import sys, urllib.request
r = urllib.request.Request('http://10.254.0.2:8091/v1/status', headers={'Authorization': 'Bearer ' + sys.argv[1]})
print(urllib.request.urlopen(r, timeout=5).status)" "$(cat "$WORK/nk")"; }
curl_names 2>/dev/null | grep -qx 200 && pass "1q. the stored names key opens /v1/status on A" || fail "1q. the stored names key opens /v1/status on A"
docker stop -t 30 "$(kname A)" >/dev/null 2>&1; docker rm -f "$(kname A)" >/dev/null 2>&1

stop_here 1
# --- 2. the same code again -------------------------------------------------------------------

echo "== 2. the same code again"
pair A "$CODE_A"
[ "$PAIR_RC" = 2 ] && echo "$PAIR_OUT" | grep -q "already been used" && pass "2a. the used code is refused with a plain message (exit 2)" || { fail "2a. the used code is refused"; echo "$PAIR_OUT" | tail -5 | sed 's/^/      | /'; }
[ "$(keeper_count)" = 1 ] && [ "$(peers)" = 1 ] && pass "2b. nothing changed on the Sender" || fail "2b. nothing changed on the Sender"

stop_here 2
# --- 3. a second Keeper, isolation ------------------------------------------------------------

echo "== 3. Keeper B from its own code, isolation"
CODE_B="$(invite B)"
pair B "$CODE_B"
[ "$PAIR_RC" = 0 ] && pass "3a. Keeper B pairs" || { fail "3a. Keeper B pairs"; echo "$PAIR_OUT" | tail -12 | sed 's/^/      | /'; }
[ "$(keeper_count)" = 2 ] && [ "$(peers)" = 2 ] && [ "$(smbusers)" = 2 ] && pass "3b. two Keepers, two peers, two SMB users" || fail "3b. two Keepers, two peers, two SMB users"
run_keeper A
run_keeper B
wait_for 90 sh -c "docker logs $(kname B) 2>&1 | grep -q 'Starting the backup program'" && wait_for 90 sh -c "docker logs $(kname A) 2>&1 | grep -q 'Starting the backup program'" && pass "3c. both Keepers run" || fail "3c. both Keepers run"
wait_for 30 handshake "$(kname A)" && wait_for 30 handshake "$(kname B)" || true
APW="$(kx A sh -c 'cat /var/lib/rbs/smb.credentials')"
AUSER="$(printf '%s\n' "$APW" | sed -n 's/^username=//p')"; APASS="$(printf '%s\n' "$APW" | sed -n 's/^password=//p')"
kx B mkdir -p /mnt/x
if kx B mount -t cifs "//10.254.0.1/$AUSER" /mnt/x -o "ro,vers=3.1.1,username=$AUSER,password=$APASS" >/dev/null 2>&1; then fail "3d. from B, A's share with A's login is refused"; kx B umount -l /mnt/x; else pass "3d. from B, A's share with A's login is refused"; fi
BADDR="$(field B addr)"
for p in 22 445 8091; do
  if connects "$(kname A)" "$BADDR" "$p"; then fail "3e. A cannot reach B's tunnel address on $p"; else pass "3e. A cannot reach B's tunnel address on $p"; fi
done
kx B sh -c 'ls /mnt/sources/sender | grep -q .' && pass "3f. B reads its own share" || fail "3f. B reads its own share"
docker rm -f "$(kname B)" >/dev/null 2>&1

# --- 4. expired codes -------------------------------------------------------------------------

echo "== 4. expired codes"
EXPIRED_CODE="$(sx python -c '
import time
from pathlib import Path
from rbs.sender import pairing, start, store
net, d = start.settings()
with store.locked(d):
    text, entry = pairing.invite("E", d, net, store.parse_endpoint("x.example.org:51820"), now=lambda: time.time() - 90000)
    print(text)
    print("expired at", entry.expires, file=__import__("sys").stderr)
' 2>/dev/null)"
pair E "$EXPIRED_CODE"
[ "$PAIR_RC" = 2 ] && echo "$PAIR_OUT" | grep -q "has run out" && pass "4a. a code past its time is refused by the Keeper, with a plain message" || { fail "4a. an expired code is refused"; echo "$PAIR_OUT" | tail -4 | sed 's/^/      | /'; }
sx python -c '
import time
from rbs.sender import pairing, start, store
net, d = start.settings()
with store.locked(d):
    changed = pairing.expire(d, time.time())
    start.reload(d, net)
print("changed", changed)' >"$WORK/expire.out" 2>&1; grep -q "changed True" "$WORK/expire.out" && pass "4b. the expiry check removes the old entry" || fail "4b. the expiry check removes the old entry"
[ "$(waiting_entries)" = 0 ] && [ "$(peers)" = 2 ] && pass "4c. no waiting entry and no one-time peer is left" || fail "4c. no waiting entry and no one-time peer is left"
# A code that is fine for the Keeper but ran out on the Sender: its one-time peer goes, so the tunnel never opens.
CODE_X="$(invite X)"
[ "$(peers)" = 3 ] && pass "4d. a waiting code adds one one-time peer" || fail "4d. a waiting code adds one one-time peer"
sx python -c '
import json, glob, time
for f in glob.glob("/appdata/pairing/*.json"):
    d = json.load(open(f)); d["expires"] = time.time() - 5; json.dump(d, open(f, "w"))
from rbs.sender import pairing, start, store
net, dd = start.settings()
with store.locked(dd):
    pairing.expire(dd, time.time())
    start.reload(dd, net)'
[ "$(peers)" = 2 ] && [ "$(waiting_entries)" = 0 ] && pass "4e. when a code runs out its one-time peer is dropped" || fail "4e. when a code runs out its one-time peer is dropped"
pair X "$CODE_X"
[ "$PAIR_RC" = 2 ] && echo "$PAIR_OUT" | grep -q "did not answer" && pass "4f. a Keeper with that code is refused with a plain message" || { fail "4f. a Keeper with a code the Sender dropped is refused"; echo "$PAIR_OUT" | tail -4 | sed 's/^/      | /'; }

# --- 5. a code used twice ---------------------------------------------------------------------

echo "== 5. a code used twice"
pair A2 "$CODE_B"
[ "$PAIR_RC" = 2 ] && echo "$PAIR_OUT" | grep -q "did not answer" && pass "5a. a second Keeper with B's used code is refused" || { fail "5a. a second Keeper with a used code is refused"; echo "$PAIR_OUT" | tail -4 | sed 's/^/      | /'; }
[ "$(keeper_count)" = 2 ] && [ "$(peers)" = 2 ] && pass "5b. nothing was added" || fail "5b. nothing was added"

# --- 6. a tampered code -----------------------------------------------------------------------

echo "== 6. a tampered code"
CODE_T="$(invite T)"
pair T "$(tamper "$CODE_T")"
[ "$PAIR_RC" = 2 ] && echo "$PAIR_OUT" | grep -q "damaged" && pass "6a. a changed code is refused with a plain message" || { fail "6a. a changed code is refused"; echo "$PAIR_OUT" | tail -4 | sed 's/^/      | /'; }
pair T "${CODE_T:0:40}"
[ "$PAIR_RC" = 2 ] && echo "$PAIR_OUT" | grep -q "damaged\|not right" && pass "6b. a cut-off code is refused" || fail "6b. a cut-off code is refused"
pair T "RBS9-${CODE_T:5}"
[ "$PAIR_RC" = 2 ] && echo "$PAIR_OUT" | grep -q "different version" && pass "6c. a code of another version is refused" || fail "6c. a code of another version is refused"
[ "$(waiting_entries)" = 1 ] && pass "6d. the real code is still waiting" || fail "6d. the real code is still waiting"
sx rbs-sender keeper list | grep -c . | grep -qx 2 && pass "6e. no Keeper was added" || fail "6e. no Keeper was added"

# --- 7. forced failures, each rolled back; the same code still works --------------------------

echo "== 7. forced failures (T's code, kept waiting)"
BASE_PEERS="$(peers)"      # two Keepers and the waiting one-time peer of T
BASE_USERS="$(smbusers)"; BASE_SHARES="$(shares)"; BASE_SCREEN="$(screen_keys)"
sx sh -c 'cat /appdata/keepers.json' >"$WORK/keepers.before"
rolled_back() { # label keeper-volume-name
  local ok=1
  [ "$(keeper_count)" = 2 ] || { ok=0; note "keepers.json has $(keeper_count) Keepers"; }
  [ "$(peers)" = "$BASE_PEERS" ] || { ok=0; note "peers: $(peers), expected $BASE_PEERS"; }
  [ "$(smbusers)" = "$BASE_USERS" ] || { ok=0; note "samba users: $(smbusers), expected $BASE_USERS"; }
  [ "$(shares)" = "$BASE_SHARES" ] || { ok=0; note "shares: $(shares), expected $BASE_SHARES"; }
  [ "$(screen_keys)" = "$BASE_SCREEN" ] || { ok=0; note "remote-screen keys: $(screen_keys), expected $BASE_SCREEN"; }
  [ "$(waiting_entries)" = 1 ] || { ok=0; note "waiting entries: $(waiting_entries)"; }
  [ "$(sx sh -c "sed -n 's/\"name\": \"\\(.*\\)\",/\\1/p' /appdata/keepers.json | grep -c $2")" = 0 ] || ok=0
  local left; left="$(rbs_files "$2")"
  [ "$left" = "" ] || { ok=0; note "state left on the Keeper: $left"; }
  [ "$ok" = 1 ]
}
forced() { # label name mode expected-text [keeper docker options...]
  local label="$1" n="$2" mode="$3" want="$4"; shift 4
  docker cp "$REPO/docker/test/force.py" "$SENDER:/tmp/force.py" >/dev/null
  [ "$mode" = none ] || docker exec -d "$SENDER" python /tmp/force.py "$mode" T
  pair "$n" "$CODE_T" "$@"
  if [ "$PAIR_RC" = 2 ] && echo "$PAIR_OUT" | grep -q "$want"; then pass "7$label. is caught: $want (exit 2)"; else fail "7$label. is caught: $want"; echo "$PAIR_OUT" | tail -8 | sed 's/^/      | /'; fi
  sleep 2
  if rolled_back "$label" "$n"; then pass "7$label. and fully rolled back (list, SMB users, peers, shares, keys, Keeper state)"; else fail "7$label. fully rolled back"; fi
}
forced a F1 smb-password "could not be opened with the new login"
forced b F2 writable-share "allowed a file to be written"
forced c F3 host-key "could not open the remote screen"
# The names service killed over and over on the Keeper, from the start.
docker cp "$REPO/docker/test/force.py" "$SENDER:/tmp/force.py" >/dev/null
run_keeper F4 -e "RBS_PAIRING_CODE=$CODE_T"
docker exec -d "$(kname F4)" sh -c 'for i in $(seq 400); do pkill -f "names-endpoint serv[e]"; sleep 0.2; done'
PAIR_RC="$(timeout 240 docker wait "$(kname F4)")"; PAIR_OUT="$(docker logs "$(kname F4)" 2>&1)"; docker rm -f "$(kname F4)" >/dev/null 2>&1
if [ "$PAIR_RC" = 2 ] && echo "$PAIR_OUT" | grep -q "could not read the Keeper's status"; then pass "7d. is caught: the names service is down (exit 2)"; else fail "7d. is caught: the names service is down"; echo "$PAIR_OUT" | tail -8 | sed 's/^/      | /'; fi
sleep 2
rolled_back d F4 && pass "7d. and fully rolled back" || fail "7d. fully rolled back"
# The same code still works afterwards.
pair T "$CODE_T"
[ "$PAIR_RC" = 0 ] && [ "$(keeper_count)" = 3 ] && [ "$(waiting_entries)" = 0 ] && pass "7e. after four failures the same code still pairs (exit 0)" || { fail "7e. the same code still pairs afterwards"; echo "$PAIR_OUT" | tail -10 | sed 's/^/      | /'; }

# --- 8. the pairing port ----------------------------------------------------------------------

echo "== 8. the pairing port is closed after pairing"
if connects "$(kname A)" 10.254.0.1 7480; then fail "8a. from a paired Keeper (own firewall on), 7480 does not answer"; else pass "8a. from a paired Keeper (own firewall on), 7480 does not answer"; fi
kx A nft delete table inet rbs >/dev/null 2>&1   # take the Keeper's own rules away: only the Sender's rules remain
for p in 7480 22 8080 9999; do
  if connects "$(kname A)" 10.254.0.1 "$p"; then fail "8b. with the Keeper's firewall off, the Sender still blocks $p"; else pass "8b. with the Keeper's firewall off, the Sender still blocks $p"; fi
done
connects "$(kname A)" 10.254.0.1 445 && pass "8c. and still answers the share on 445" || fail "8c. and still answers the share on 445"
tool --network "$NET" --entrypoint python "$KIMG" -c "
import socket, sys
for ip in (sys.argv[1],):
    for port in (7480, 445):
        s = socket.socket(); s.settimeout(3)
        try:
            s.connect((ip, port)); print('open', port); sys.exit(1)
        except OSError:
            pass" "$SENDER_IP" && pass "8d. from the Docker network the Sender's address answers neither 7480 nor 445" || fail "8d. from the Docker network the Sender's address answers neither 7480 nor 445"
sx sh -c 'ss -ltn | grep ":7480"' | grep -q '10.254.0.1:7480' && ! sx sh -c 'ss -ltn | grep ":7480"' | grep -q '0.0.0.0:7480' && pass "8e. the service listens on the tunnel address only" || fail "8e. the service listens on the tunnel address only"
docker rm -f "$(kname A)" >/dev/null 2>&1

# --- 10. removing a Keeper --------------------------------------------------------------------

echo "== 10. removing a Keeper deletes all of its keys"
AID="$(field A id)"; ANAMES="$(field A names_key)"; AHOST="$(field A ssh_host_key | cut -d' ' -f2)"; APUB="$(field A public_key)"
sx rbs-sender keeper remove A >/dev/null 2>&1 && pass "10a. keeper remove A" || fail "10a. keeper remove A"
sx sh -c "test ! -e /appdata/screen/$AID.key" && pass "10b. A's remote-screen key is deleted" || fail "10b. A's remote-screen key is deleted"
sx sh -c "! grep -rq -e '$ANAMES' -e '$AHOST' -e '$AID' /appdata/keepers.json" && pass "10c. A's names key, pinned host key and entry are gone" || fail "10c. A's names key, pinned host key and entry are gone"
sx sh -c "! wg show wg0 peers | grep -q '$APUB'" && [ "$(smbusers)" = 2 ] && [ "$(shares)" = 2 ] && pass "10d. A's peer, SMB user and share are gone" || fail "10d. A's peer, SMB user and share are gone"
[ "$(screen_keys)" = 2 ] && pass "10e. the other Keepers' remote-screen keys are untouched" || fail "10e. the other Keepers' remote-screen keys are untouched"

echo
echo "TOTAL: $PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
