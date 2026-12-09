#!/usr/bin/env bash
# Integration test for the Sender image with two real Keeper images. Run on a dev machine.
# Throw-away containers on one Docker network, nothing published; all removed on exit.
# usage: scripts/integration-sender.sh   (builds the images first if they are missing)
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ID="rbssit$$"
NET="$ID-net"
SENDER="$ID-sender"
KA="$ID-ka"
KB="$ID-kb"
KC="$ID-kc"
SIMG=rbs-sender:dev
# One backup job per folder (0.1.10): the test data is mapped as the one folder /data/files.
DATA_MOUNT="$ID-data:/data/files:ro"
KIMG=rbs-keeper:dev
mkdir -p "$REPO/.test-out"
WORK="$(mktemp -d "$REPO/.test-out/sit.XXXXXX")"   # test keys and bundles live only here
LIMITS=(--memory 512m --cpus 1 --label dev.ephemeral=true)
# The Sender's container rights: FUSE for the encrypted view (SYS_ADMIN, /dev/fuse), the
# tunnel and firewall (NET_ADMIN, /dev/net/tun). Hosts that use AppArmor block the FUSE mount
# under Docker's default profile, so there the Sender runs unconfined by AppArmor.
SOPTS=(--cap-add NET_ADMIN --cap-add SYS_ADMIN --device /dev/fuse --device /dev/net/tun)
# The Keeper's rights, as in the Keeper test (the SMB mount needs SYS_ADMIN, DAC_READ_SEARCH).
KOPTS=(--cap-add NET_ADMIN --cap-add SYS_ADMIN --cap-add DAC_READ_SEARCH --device /dev/net/tun)
# The decrypt check's own container: FUSE only.
FOPTS=(--cap-add SYS_ADMIN --device /dev/fuse)
if [ "$(cat /sys/module/apparmor/parameters/enabled 2>/dev/null)" = "Y" ]; then
  SOPTS+=(--security-opt apparmor=unconfined)
  KOPTS+=(--security-opt apparmor=unconfined)
  FOPTS+=(--security-opt apparmor=unconfined)
fi
PASSES=0
FAILS=0

cleanup() {
  # Safe order: unmount on the Keepers first, then remove the Keepers, then the Sender; a
  # share whose server has gone makes a Keeper slow or impossible to remove.
  for k in "$KA" "$KB" "$KC"; do docker exec "$k" umount -l /mnt/sources/sender >/dev/null 2>&1; done
  docker rm -f "$KA" "$KB" "$KC" >/dev/null 2>&1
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
denc() { sx sh -c 'ls /enc | grep -v "^gocryptfs.diriv$" | head -1' | tr -d '\r'; }  # the folder's encrypted name
jid() { printf 'f-%s' "$(printf '%s' "${1:-$(denc)}" | sha256sum | cut -c1-10)"; }
tool() { # image args...: a throw-away container with the usual limits
  docker run --rm --label dev.ephemeral=true --memory 512m --cpus 1 "$@"
}
init_keys() { # appdata-volume-name (like app): make the encryption keys, as "Start fresh" does.
  # A fresh Sender waits for the owner's choice on its web page; this script is not about that choice.
  tool -v "$DATA_MOUNT" -v "$ID-$1:/appdata" --entrypoint python "$SIMG" -c \
    'from pathlib import Path; from rbs.sender import start; start.init_view(Path("/appdata"))'
}
wait_for() { # seconds command...
  local n="$1"; shift
  for _ in $(seq "$n"); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done
  return 1
}
connects() { # container host port: does a TCP connection open within 3 seconds?
  docker exec "$1" python -c "
import socket, sys
s = socket.socket(); s.settimeout(3)
try:
    s.connect((sys.argv[1], int(sys.argv[2])))
except OSError:
    sys.exit(1)" "$2" "$3"
}
handshake() { # container: has it completed a WireGuard handshake?
  local t
  t="$(docker exec "$1" wg show wg0 latest-handshakes 2>/dev/null | awk 'NR==1{print $2}')"
  [ -n "$t" ] && [ "$t" != 0 ]
}
start_sender() {
  init_keys app
  docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" --restart unless-stopped \
    -e SENDER_ENDPOINT="$SENDER:51820" -e TZ=Europe/Berlin \
    -v "$DATA_MOUNT" -v "$ID-app:/appdata" "$SIMG" >/dev/null
}
sender_ready() { docker logs "$SENDER" 2>&1 | grep -c "Starting the file share" >/dev/null && connects "$SENDER" 10.254.0.1 445; }
start_keeper() { # name (A|B|C) [extra docker run options]
  local c="$ID-k$(echo "$1" | tr A-Z a-z)"
  shift
  docker run -d --name "$c" --network "$NET" "${LIMITS[@]}" "${KOPTS[@]}" -e RBS_TEST_FOLDERS_SECONDS=10 "$@" \
    -v "$c-cfg:/etc/backup-controller" -v "$c-state:/var/lib/backup-controller" \
    -v "$c-log:/var/log/backup-controller" -v "$c-backups:/backups" \
    -v "$c-rbs:/var/lib/rbs" "$KIMG" >/dev/null
}
keeper_ready() { docker logs "$1" 2>&1 | grep -c "Starting the backup program" >/dev/null; }
# A new Keeper's backups are on hold until the owner has confirmed its email address (see the
# pairing test); the owner's step is simulated by clearing the hold.
unhold() {
  printf "yes\n" | docker exec -i "$1" backupctl resume --all >/dev/null 2>&1
  # Clearing the hold lets the scheduler catch up on a missed cycle; let that finish first.
  sleep 10
  wait_for 120 sh -c "! docker exec $1 pgrep -x rsync"
}
pair_keeper() { # name (A|B|C) [extra docker run options]: invite, then pair a Keeper to its end
  local n="$1" c; shift
  c="$ID-k$(echo "$n" | tr A-Z a-z)"
  local code
  code="$(sx rbs-sender keeper invite "$n" 2>/dev/null)" || return 1
  docker run -d --name "$c" --network "$NET" "${LIMITS[@]}" "${KOPTS[@]}" "$@" -e "RBS_PAIRING_CODE=$code" \
    -v "$c-cfg:/etc/backup-controller" -v "$c-state:/var/lib/backup-controller" \
    -v "$c-log:/var/log/backup-controller" -v "$c-backups:/backups" \
    -v "$c-rbs:/var/lib/rbs" "$KIMG" >/dev/null
  local rc
  rc="$(timeout 240 docker wait "$c")"
  [ "$rc" = 0 ] || docker logs "$c" 2>&1 | tail -12 | sed 's/^/      | /'
  docker rm -f "$c" >/dev/null 2>&1
  return "$rc"
}
kx() { local c="$1"; shift; docker exec -i "$c" "$@"; }
report_field() { sed -n "s|^ *$1 *: *\(.*\)|\1|p" "$2" | head -1; }
report_counts() { sed -n "s|^ *New files: \([0-9]*\), changed: \([0-9]*\), deleted at the source: \([0-9]*\).*|\1 / \2 / \3|p" "$1" | head -1; }
newest_snapshot() { kx "$1" sh -c "ls -1d /backups/$(denc)/snapshots/* | sort | tail -1"; }

# Unlock a snapshot folder of Keeper volume $1 (forward mode) and compare it with /data.
# $2 = "config" (the saved settings and password) or "masterkey" (the master key alone).
# $3 = "nolinks" (default; the Keeper mounted without POSIX links, so links are left out of
# the comparison) or "links" (the 4 test links must be there, as links, with the same target).
decrypt_check() {
  tool "${FOPTS[@]}" -e "ENC=$(denc)" -v "$1-backups:/backups:ro" -v "$ID-app:/appdata:ro" -v "$ID-data:/data:ro" \
    --entrypoint sh "$SIMG" -c '
set -e
snap=$(ls -1d /backups/$ENC/snapshots/* | sort | tail -1)
mkdir /plain
if [ "$1" = config ]; then
  gocryptfs -ro -nosyslog -config /appdata/gocryptfs.conf -passfile /appdata/gocryptfs.pass "$snap" /plain
else
  mk=$(gocryptfs-xray -dumpmasterkey /appdata/gocryptfs.conf < /appdata/gocryptfs.pass)
  gocryptfs -ro -nosyslog -aessiv -masterkey="$mk" "$snap" /plain
fi
rc=0
if [ "$2" = links ]; then
  # Links are compared as links (their target text), never followed.
  diff -r --no-dereference /data /plain >/tmp/diff.out 2>&1 || rc=$?
  (cd /data && find . -type l -printf "%p -> %l\n" | sort) >/tmp/links.data
  (cd /plain && find . -type l -printf "%p -> %l\n" | sort) >/tmp/links.plain
  cmp /tmp/links.data /tmp/links.plain >>/tmp/diff.out 2>&1 || rc=$?
  [ "$(wc -l < /tmp/links.plain)" = 4 ] || { echo "expected 4 links, found $(wc -l < /tmp/links.plain)" >>/tmp/diff.out; rc=1; }
else
  skip=$(find /data -type l -printf "-x %f ")
  diff -r --no-dereference $skip /data /plain >/tmp/diff.out 2>&1 || rc=$?
  [ "$(find /plain -type l | wc -l)" = 0 ] || { echo "unexpected links" >>/tmp/diff.out; rc=1; }
fi
echo "snapshot: $(basename "$snap"), files: $(find /plain -type f | wc -l), links: $(find /plain -type l | wc -l)"
head -5 /tmp/diff.out
fusermount3 -u /plain
exit $rc' sh "$2" "${3:-nolinks}"
}

# --- set-up -----------------------------------------------------------------------------------

echo "== set-up"
for img in "$SIMG:build-sender.sh" "$KIMG:build-keeper.sh"; do
  if ! docker image inspect "${img%%:build*}" >/dev/null 2>&1; then
    "$REPO/scripts/${img##*:}" >/dev/null 2>&1
  fi
done
if docker image inspect "$SIMG" >/dev/null 2>&1 && docker image inspect "$KIMG" >/dev/null 2>&1; then
  pass "0. the Sender and Keeper images are built"
else
  fail "0. the Sender and Keeper images are built"; exit 1
fi
docker network create "$NET" >/dev/null
for v in data app; do docker volume create "$ID-$v" >/dev/null; done
tool -v "$ID-data:/data" -v "$REPO/docker/test/make_tree.py:/make_tree.py:ro" --entrypoint python "$SIMG" /make_tree.py /data \
  || { echo "could not make the test tree"; exit 1; }
tool -v "$ID-data:/data:ro" --entrypoint sh "$SIMG" -c 'echo "test tree: $(find /data -type f | wc -l) files, $(du -sm /data | cut -f1) MB"' | sed 's/^/      /'

# --- 1. the Sender starts ---------------------------------------------------------------------

echo "== 1. the Sender"
t_start=$(date +%s)
start_sender
if wait_for 60 sender_ready; then pass "1a. the Sender starts"; else fail "1a. the Sender starts"; docker logs "$SENDER" 2>&1 | tail -15 | sed 's/^/      | /'; exit 1; fi
note "start-up took $(( $(date +%s) - t_start )) s"
sx mountpoint -q /enc && pass "1b. /enc is mounted" || fail "1b. /enc is mounted"
if [ -z "$(sx find /enc -name 'gocryptfs.conf*' 2>/dev/null)" ] && ! sx ls /enc | grep -qE 'gocryptfs\.(conf|pass)'; then pass "1c. gocryptfs.conf is not inside /enc"; else fail "1c. gocryptfs.conf is not inside /enc"; fi
if sx sh -c 'touch /enc/x' 2>/dev/null; then fail "1d. /enc is read-only"; else pass "1d. /enc is read-only"; fi
sx sh -c "grep -E ' /enc fuse' /proc/mounts" | grep -q 'ro,' && pass "1e. the view is mounted ro" || fail "1e. the view is mounted ro"
if sx grep -q AESSIV /appdata/gocryptfs.conf; then pass "1f. the view uses AES-SIV"; else fail "1f. the view uses AES-SIV"; fi
[ "$(sx stat -c %a /appdata/gocryptfs.conf /appdata/gocryptfs.pass /appdata/wg/private.key | tr '\n' ' ')" = "600 600 600 " ] && pass "1g. the saved secrets are root-only (0600)" || fail "1g. the saved secrets are root-only (0600)"
if sx sh -c 'wc -c < /appdata/gocryptfs.pass' | awk '{exit !($1 >= 44)}'; then pass "1h. the password is 32+ random bytes in base64"; else fail "1h. the password is 32+ random bytes in base64"; fi
sx testparm -s >/dev/null 2>&1 && pass "1i. smb.conf is valid (testparm)" || fail "1i. smb.conf is valid (testparm)"
note "sender log: $(docker logs "$SENDER" 2>&1 | grep -c 'sender:') start-up lines"
SENDER_IP="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$SENDER")"

# --- 2. add two Keepers -----------------------------------------------------------------------

echo "== 2. pair Keepers (one-time codes)"
for n in A B; do
  pair_keeper "$n" && pass "2$n. Keeper $n pairs from its code" || fail "2$n. Keeper $n pairs from its code"
done
sx rbs-sender keeper list | sed 's/^/      /'
[ "$(sx rbs-sender keeper list | wc -l)" = 2 ] && pass "2c. keeper list shows both" || fail "2c. keeper list shows both"
sx sh -c 'grep -c . /appdata/keepers.json >/dev/null; ! grep -q "PrivateKey" /appdata/keepers.json' && pass "2d. keepers.json holds no Keeper private key" || fail "2d. keepers.json holds no Keeper private key"
sx sh -c 'wg show wg0 peers | wc -l' | grep -q '^2$' && pass "2e. both peers are live on wg0 without a restart" || fail "2e. both peers are live on wg0 without a restart"
sx sh -c 'testparm -s 2>/dev/null | grep -c "^\[k-"' | grep -q '^2$' && pass "2f. both shares are live" || fail "2f. both shares are live"

# --- 3. Keeper A backs up ---------------------------------------------------------------------

echo "== 3. Keeper A"
start_keeper A
if wait_for 90 keeper_ready "$KA"; then pass "3a. Keeper A starts"; else fail "3a. Keeper A starts"; docker logs "$KA" 2>&1 | tail -15 | sed 's/^/      | /'; fi
unhold "$KA"
wait_for 30 handshake "$KA" && pass "3b. the handshake works" || fail "3b. the handshake works"
kx "$KA" sh -c "grep -E ' /mnt/sources/sender cifs ro[ ,]' /proc/mounts" >/dev/null 2>&1 && pass "3c. the share is mounted read-only" || fail "3c. the share is mounted read-only"
if kx "$KA" sh -c 'echo x > /mnt/sources/sender/new.txt' 2>/dev/null; then fail "3d. a write is refused"; else pass "3d. a write is refused"; fi
t0=$(date +%s)
kx "$KA" backupctl container run-now >"$WORK/a1.log" 2>&1; rc=$?
FULL_SECONDS=$(( $(date +%s) - t0 ))
note "run-now exit $rc, $FULL_SECONDS s; $(report_counts "$WORK/a1.log")"
snap="$(newest_snapshot "$KA")"
[ -n "$snap" ] && pass "3e. a snapshot exists ($(basename "$snap"))" || { fail "3e. a snapshot exists"; tail -8 "$WORK/a1.log" | sed 's/^/      | /'; }
kx "$KA" grep -rl 'CANARY-CONTENT' /backups >/dev/null 2>&1 && fail "3f. the canary contents are not in the backup" || pass "3f. the canary contents are not in the backup"
kx "$KA" sh -c 'find /backups -iname "*canary*" -o -name "*Ünï*" -o -name "*long-name*" -o -name "*projects*" -o -name "*photos*" | grep -q .' && fail "3g. no plain names are in the backup" || pass "3g. no plain names are in the backup"
kx "$KA" sh -c 'find /backups -type f | wc -l' | awk '{exit !($1 >= 200)}' && pass "3h. the backup holds the test files" || fail "3h. the backup holds the test files"

# --- 4. decrypt check -------------------------------------------------------------------------

echo "== 4. decrypt check"
out="$(decrypt_check "$ID-ka" config 2>&1)"; rc=$?
[ "$rc" = 0 ] && pass "4a. the snapshot unlocks with the config and password: identical to /data" || { fail "4a. the snapshot unlocks with the config and password: identical to /data"; echo "$out" | tail -8 | sed 's/^/      | /'; }
note "$(echo "$out" | head -1)"
out="$(decrypt_check "$ID-ka" masterkey 2>&1)"; rc=$?
[ "$rc" = 0 ] && pass "4b. the snapshot unlocks with the master key alone: identical to /data" || { fail "4b. the snapshot unlocks with the master key alone: identical to /data"; echo "$out" | tail -8 | sed 's/^/      | /'; }

# --- 5. the rename case -----------------------------------------------------------------------

echo "== 5. folder renames (the gocryptfs bug)"
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'mv /data/projects/team/deep /data/projects/team/deep-new && mv /data/projects /data/projects-2025 && sync' && pass "5a. a top folder and a nested folder are renamed" || fail "5a. folders renamed"
kx "$KA" backupctl container run-now >"$WORK/a2.log" 2>&1; rc=$?
note "run 2 exit $rc: $(report_counts "$WORK/a2.log")"
# A renamed folder looks like a mass delete plus a mass add, so Backup Controller stops and waits
# for approval (backupctl approve <incident id>); the test approves it and runs again.
inc="$(kx "$KA" backupctl incidents 2>&1)"
job_id="$(jid)"
incid="$(printf '%s\n' "$inc" | awk -v j="$job_id" '($2 == j || $2 == "files") && $3 == "open" {print $1; exit}')"
if [ -n "$incid" ]; then
  note "a safety stop was raised ($incid): $(printf '%s' "$inc" | tr -s ' \n' ' ' | cut -c1-160)"
  kx "$KA" backupctl approve "$incid" >"$WORK/approve.log" 2>&1; note "approve: exit $?"
  kx "$KA" backupctl container run-now >"$WORK/a2.log" 2>&1; rc=$?
  note "run 2 again exit $rc: $(report_counts "$WORK/a2.log")"
else
  fail "5a2. the rename raised the expected safety stop"
  head -6 "$WORK/a2.log" | sed 's/^/      | a2: /'; printf '%s\n' "$inc" | head -6 | sed 's/^/      | inc: /'
fi
out="$(decrypt_check "$ID-ka" config 2>&1)"; rc=$?
[ "$rc" = 0 ] && pass "5b. the newest snapshot after the renames decrypts: identical to /data" || { fail "5b. the newest snapshot after the renames decrypts: identical to /data"; echo "$out" | tail -8 | sed 's/^/      | /'; }
note "$(echo "$out" | head -1)"

# --- 6. a moved file --------------------------------------------------------------------------

echo "== 6. moved file"
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'cd /data/photos/2024 && f=$(ls | head -1) && i1=$(stat -c %i "$f") && cp -p "$f" "$f.new" && mv "$f.new" "$f" && [ "$i1" != "$(stat -c %i "$f")" ]' && pass "6a. a file is copied to a new inode (same content and date)" || fail "6a. a file is copied to a new inode"
kx "$KA" backupctl run "$(jid)" >"$WORK/a3.log" 2>&1; rc=$?
ch="$(report_counts "$WORK/a3.log")"
note "run exit $rc: $ch"
# The folder's own 16-byte name file (gocryptfs.diriv) carries the folder's change date, and moving
# the file changed that date; nothing else may be copied.
tr="$(report_field 'Copied' "$WORK/a3.log")"
if [ "$ch" = "0 / 0 / 0" ] || { [ "$ch" = "0 / 1 / 0" ] && [ "$tr" = "16 B" ]; }; then pass "6b. nothing but the folder's 16-byte name file is copied for the moved file"; else fail "6b. nothing but the folder's name file is copied for the moved file"; tail -8 "$WORK/a3.log" | sed 's/^/      | /'; fi

# --- 7. isolation -----------------------------------------------------------------------------

echo "== 7. isolation"
start_keeper B
if wait_for 90 keeper_ready "$KB"; then pass "7a. Keeper B starts"; else fail "7a. Keeper B starts"; docker logs "$KB" 2>&1 | tail -15 | sed 's/^/      | /'; fi
unhold "$KB"
wait_for 30 handshake "$KB" && pass "7b. B's handshake works" || fail "7b. B's handshake works"
kx "$KB" sh -c "grep -E ' /mnt/sources/sender cifs ro[ ,]' /proc/mounts" >/dev/null 2>&1 && pass "7c. B's own share is mounted read-only" || fail "7c. B's own share is mounted read-only"
APW="$(kx "$KA" sh -c 'cat /var/lib/rbs/smb.credentials')"
AUSER="$(printf '%s\n' "$APW" | sed -n 's/^username=//p')"; APASS="$(printf '%s\n' "$APW" | sed -n 's/^password=//p')"
kx "$KB" mkdir -p /mnt/x
if kx "$KB" mount -t cifs "//10.254.0.1/k-${AUSER#k-}" /mnt/x -o "ro,vers=3.1.1,username=$AUSER,password=$APASS" >/dev/null 2>&1; then fail "7d. from B, A's share with A's login is refused"; kx "$KB" umount -l /mnt/x; else pass "7d. from B, A's share with A's login is refused"; fi
sx sh -c 'for p in 22 80 8080 9999; do nohup python -m http.server $p --bind 10.254.0.1 >/dev/null 2>&1 & done; sleep 1'
if connects "$KA" 10.254.0.1 445; then pass "7e. from A, tcp 445 answers on the Sender"; else fail "7e. from A, tcp 445 answers on the Sender"; fi
for p in 22 80 8080 9999; do
  if connects "$KA" 10.254.0.1 "$p"; then fail "7f. from A, tcp $p on the Sender is blocked"; else pass "7f. from A, tcp $p on the Sender is blocked"; fi
done
BADDR="$(sx python -c 'import json;print([k["addr"] for k in json.load(open("/appdata/keepers.json"))["keepers"] if k["name"]=="B"][0])')"
for p in 22 445 8091; do
  if connects "$KA" "$BADDR" "$p"; then fail "7g. A can not reach B's tunnel address ($BADDR) on $p"; else pass "7g. A can not reach B's tunnel address ($BADDR) on $p"; fi
done
if connects "$KA" "$SENDER_IP" 445; then fail "7h. the Sender's Docker address does not answer SMB"; else pass "7h. the Sender's Docker address does not answer SMB"; fi
sx sh -c 'cat /proc/sys/net/ipv4/ip_forward; nft list chain inet rbs forward' | tr '\n' ' ' | grep -q 'policy drop' && pass "7i. forwarding is dropped" || fail "7i. forwarding is dropped"

# --- 10. idle memory --------------------------------------------------------------------------

echo "== 10. memory and time"
sleep 15
note "Sender idle: $(docker stats --no-stream --format '{{.MemUsage}} (cpu {{.CPUPerc}})' "$SENDER")"
note "full backup of the test tree on A (first run, through the tunnel): $FULL_SECONDS s"

# --- 9. restart the Sender --------------------------------------------------------------------

echo "== 9. restart the Sender"
# A folder's own 16-byte marker file in the view takes the folder's date, and the Keeper's share
# mount caches folder dates for up to a minute. So the change made in step 6 shows up in a
# snapshot a little later; take that one now, so the run after the restart is the clean one.
sleep 65
kx "$KA" backupctl run "$(jid)" >"$WORK/a3b.log" 2>&1
note "run before the restart: $(report_counts "$WORK/a3b.log")"
hash_view() { sx sh -c 'cd /enc && find . -type f | sort | xargs -d "\n" sha256sum | sha256sum | cut -c1-16'; }
H1="$(hash_view)"
PUB1="$(sx cat /appdata/wg/public.key)"; CONF1="$(sx sha256sum /appdata/gocryptfs.conf | cut -c1-16)"
docker stop "$SENDER" >/dev/null 2>&1
docker rm -f "$SENDER" >/dev/null 2>&1   # a new container: nothing but /appdata and /data survives
start_sender
if wait_for 60 sender_ready; then pass "9a. the Sender starts again"; else fail "9a. the Sender starts again"; docker logs "$SENDER" 2>&1 | tail -10 | sed 's/^/      | /'; fi
[ "$(docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$SENDER")" = "$SENDER_IP" ] || note "the Sender's Docker address changed; Keepers follow it within 5 minutes"
[ "$(sx cat /appdata/wg/public.key)" = "$PUB1" ] && [ "$(sx sha256sum /appdata/gocryptfs.conf | cut -c1-16)" = "$CONF1" ] && pass "9b. same keys and same view settings" || fail "9b. same keys and same view settings"
[ "$(hash_view)" = "$H1" ] && pass "9c. the encrypted output is identical (same hash of every file)" || fail "9c. the encrypted output is identical"
sx sh -c 'wg show wg0 peers | wc -l' | grep -q '^2$' && pass "9d. both peers are back" || fail "9d. both peers are back"
wait_for 90 handshake "$KA" && wait_for 90 handshake "$KB" && pass "9e. both Keepers reconnect" || fail "9e. both Keepers reconnect"
wait_for 60 kx "$KA" sh -c 'ls /mnt/sources/sender | grep -q .' && wait_for 60 kx "$KB" sh -c 'ls /mnt/sources/sender | grep -q .' && pass "9f. both shares read again" || fail "9f. both shares read again"
kx "$KA" backupctl run "$(jid)" >"$WORK/a4.log" 2>&1; rc=$?
ch="$(report_counts "$WORK/a4.log")"; note "run after restart: exit $rc, $ch"
if [ "$ch" = "0 / 0 / 0" ] && [ "$rc" = 0 ]; then pass "9g. a new snapshot after the restart sends nothing"; else fail "9g. a new snapshot after the restart sends nothing"; tail -12 "$WORK/a4.log" | sed 's/^/      | /'
  bad="$(sed -n 's/.*first: \([^)]*\))/\1/p' "$WORK/a4.log" | head -1)"
  if [ -n "$bad" ]; then
    note "reading $bad on A: $(kx "$KA" sh -c "ls -l '/mnt/sources/sender/$(denc)/$bad' 2>&1; wc -c < '/mnt/sources/sender/$(denc)/$bad' 2>&1" | tr '\n' ' ')"
    note "reading it on the Sender: $(sx sh -c "ls -l '/enc/$(denc)/$bad' 2>&1; wc -c < '/enc/$(denc)/$bad' 2>&1" | tr '\n' ' ')"
  fi
  docker logs "$SENDER" 2>&1 | tail -8 | sed 's/^/      | sender: /'
fi

# --- 11. the Sender restarts, five times ------------------------------------------------------

echo "== 11. five Sender restarts in a row; the next backup works at once each time"
bad=0
for i in 1 2 3 4 5; do
  docker stop "$SENDER" >/dev/null 2>&1; docker rm -f "$SENDER" >/dev/null 2>&1
  start_sender
  wait_for 60 sender_ready || { note "restart $i: the Sender did not start"; bad=$((bad + 1)); continue; }
  kx "$KA" backupctl run "$(jid)" >"$WORK/r$i.log" 2>&1; rc=$?   # straight away, no waiting
  if [ "$rc" = 0 ] && grep -q 'backed up' "$WORK/r$i.log"; then note "restart $i: backup worked first time"; else bad=$((bad + 1)); note "restart $i: exit $rc: $(grep -E 'Why:|failed' "$WORK/r$i.log" | head -2 | tr -s ' ' | tr '\n' ' ')"; fi
done
[ "$bad" = 0 ] && pass "11a. after each of 5 Sender restarts the next backup works first time" || fail "11a. after each of 5 Sender restarts the next backup works first time ($bad failed)"

# --- 12. the Sender down for two minutes during a run -----------------------------------------

echo "== 12. the Sender down for 2 minutes during a Keeper run"
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'head -c 300000000 /dev/urandom > /data/photos/outage-test.bin' || fail "12a. test file made"
note "waiting 70 s so the Keeper's share sees the new file"
sleep 70
before="$(kx "$KA" sh -c "ls /backups/$(denc)/snapshots | wc -l")"
before_files="$(kx "$KA" sh -c "find /backups/$(denc)/snapshots -type f | wc -l")"
kx "$KA" backupctl run "$(jid)" >"$WORK/o1.log" 2>&1 &
runpid=$!
wait_for 60 kx "$KA" pgrep -x rsync
sleep 2
docker stop -t 5 "$SENDER" >/dev/null 2>&1; docker rm -f "$SENDER" >/dev/null 2>&1
note "rsync was running: $(kx "$KA" pgrep -x rsync | wc -l) process(es); the Sender is down for 120 s"
sleep 120
start_sender
wait "$runpid"; rc=$?
reason="$(sed -n 's/^ *Why: *//p' "$WORK/o1.log" | head -1)"
if [ "$rc" = 0 ]; then note "the run waited for the Sender and finished"; else note "the run failed cleanly (exit $rc): $reason"; fi
after_files="$(kx "$KA" sh -c "find /backups/$(denc)/snapshots -type f | wc -l")"
# Either way nothing may have been deleted: the earlier snapshots are all still there, and the files in them.
[ "$(kx "$KA" sh -c "ls /backups/$(denc)/snapshots | wc -l")" -ge "$before" ] && [ "$after_files" -ge "$before_files" ] && pass "12a. nothing was deleted by the run (snapshots $before -> $(kx "$KA" sh -c "ls /backups/$(denc)/snapshots | wc -l"), files $before_files -> $after_files)" || fail "12a. nothing was deleted by the run"
if [ "$rc" = 0 ] || { [ -n "$reason" ] && ! grep -q Traceback "$WORK/o1.log"; }; then pass "12b. the run finished or failed with a clear reason"; else fail "12b. the run finished or failed with a clear reason"; tail -8 "$WORK/o1.log" | sed 's/^/      | /'; fi
wait_for 60 sender_ready; wait_for 90 handshake "$KA"
kx "$KA" backupctl run "$(jid)" >"$WORK/o2.log" 2>&1; rc=$?
if [ "$rc" = 0 ] && grep -q 'backed up' "$WORK/o2.log"; then pass "12c. the next run succeeds"; else fail "12c. the next run succeeds"; tail -8 "$WORK/o2.log" | sed 's/^/      | /'; fi

# --- 13. the Sender stops if gocryptfs or smbd stops ------------------------------------------

echo "== 13. the Sender exits if a part stops"
ready_count() { docker logs "$SENDER" 2>&1 | grep -c "Starting the file share"; }
exit_code() { docker inspect -f '{{.State.ExitCode}}' "$SENDER"; }
# gocryptfs killed hard, no restart policy: the container must exit with an error.
docker update --restart no "$SENDER" >/dev/null
sx pkill -9 -x gocryptfs
wait_for 40 sh -c "[ \"\$(docker inspect -f '{{.State.Running}}' $SENDER)\" = false ]" && [ "$(exit_code)" != 0 ] && pass "13a. gocryptfs killed: the container exits with an error (exit $(exit_code))" || fail "13a. gocryptfs killed: the container exits with an error"
docker logs "$SENDER" 2>&1 | tail -3 | sed 's/^/      | /'
docker update --restart unless-stopped "$SENDER" >/dev/null
docker start "$SENDER" >/dev/null
wait_for 60 sender_ready
n0="$(ready_count)"
# smbd killed hard, with the restart policy: the container comes back by itself.
sx pkill -9 -x smbd
wait_for 60 sh -c "[ \$(docker logs $SENDER 2>&1 | grep -c 'Starting the file share') -gt $n0 ]" && pass "13b. smbd killed: the container restarts by itself (restart count $(docker inspect -f '{{.RestartCount}}' "$SENDER"))" || fail "13b. smbd killed: the container restarts by itself"
wait_for 60 sender_ready; wait_for 90 handshake "$KA"
# gocryptfs stopped (SIGTERM), with the restart policy.
n0="$(ready_count)"
sx pkill -x gocryptfs
wait_for 60 sh -c "[ \$(docker logs $SENDER 2>&1 | grep -c 'Starting the file share') -gt $n0 ]" && pass "13c. gocryptfs stopped: the container restarts by itself" || fail "13c. gocryptfs stopped: the container restarts by itself"
wait_for 60 sender_ready; wait_for 90 handshake "$KA"
kx "$KA" backupctl run "$(jid)" >"$WORK/e1.log" 2>&1; rc=$?
if [ "$rc" = 0 ] && grep -q 'backed up' "$WORK/e1.log"; then pass "13d. the Keeper backs up fine after the restarts"; else fail "13d. the Keeper backs up fine after the restarts"; tail -6 "$WORK/e1.log" | sed 's/^/      | /'; fi
# docker stop: clean, within 30 s, with the view unmounted and exit code 0.
t0=$(date +%s)
docker stop "$SENDER" >/dev/null 2>&1
secs=$(( $(date +%s) - t0 ))
if [ "$secs" -lt 30 ] && [ "$(exit_code)" = 0 ] && docker logs "$SENDER" 2>&1 | tail -3 | grep -q "Stopping"; then pass "13e. docker stop is clean ($secs s, exit 0)"; else fail "13e. docker stop is clean ($secs s, exit $(exit_code))"; docker logs "$SENDER" 2>&1 | tail -4 | sed 's/^/      | /'; fi
docker start "$SENDER" >/dev/null
wait_for 60 sender_ready; wait_for 90 handshake "$KA"

# --- 14. links -------------------------------------------------------------------------------

echo "== 14. symbolic links"
# The default Keeper mount has no POSIX links (see POSIX_ENV in the Keeper's start.py): the
# 4 links are left out, and the Sender says so.
kx "$KA" sh -c 'cat /var/lib/rbs/mount-mode' | grep -qx no-posix && pass "14a. the Keeper records that it mounted without links (mount-mode no-posix)" || fail "14a. the Keeper records mount-mode no-posix"
[ "$(kx "$KA" sh -c 'find /mnt/sources/sender -type l | wc -l')" = 0 ] && [ "$(kx "$KA" sh -c "find '$(newest_snapshot "$KA")' -type l | wc -l")" = 0 ] && pass "14b. without POSIX links the share and the snapshot hold no links, and the files do" || fail "14b. fallback: no links in share and snapshot"
[[ "$(docker logs "$SENDER" 2>&1)" == *"4 links are not backed up"* ]] && pass "14c. the Sender's log says: 4 links are not backed up" || fail "14c. the Sender's log says: 4 links are not backed up"
sx rbs-sender health 2>&1 | grep -q '"links_not_backed_up": 4' && pass "14d. the health output shows links_not_backed_up: 4" || fail "14d. the health output shows links_not_backed_up: 4"
mark_all() { # true|false: what the Keepers have said about links
  sx python -c "
import json, sys
from pathlib import Path
from rbs.sender import start
p = '/appdata/keepers.json'
d = json.load(open(p))
for k in d['keepers']:
    k['posix'] = sys.argv[1] == 'true'
json.dump(d, open(p, 'w'))
print('count', start.check_links(Path('/appdata')))" "$1" 2>&1
}
mark_all true | grep -q 'count 0' && sx rbs-sender health | grep -q '"links_not_backed_up": 0' && pass "14e. 0 links not backed up when every Keeper keeps links" || fail "14e. 0 links not backed up when every Keeper keeps links"
mark_all false >/dev/null

# Keeper C opts in to the POSIX links: a first backup (no earlier snapshot to link to).
pair_keeper C -e RBS_LINKS_POSIX=1 || fail "14f. Keeper C pairs"
sx python -c 'import json;print([k["posix"] for k in json.load(open("/appdata/keepers.json"))["keepers"] if k["name"]=="C"][0])' | grep -qx True && pass "14f2. pairing told the Sender that C keeps links" || fail "14f2. pairing told the Sender that C keeps links"
start_keeper C -e RBS_LINKS_POSIX=1
wait_for 90 keeper_ready "$KC" && unhold "$KC" && wait_for 30 handshake "$KC" && pass "14f. Keeper C starts with POSIX links asked for" || { fail "14f. Keeper C starts"; docker logs "$KC" 2>&1 | tail -8 | sed 's/^/      | /'; }
kx "$KC" sh -c 'cat /var/lib/rbs/mount-mode' | grep -qx posix && pass "14g. C records mount-mode posix" || fail "14g. C records mount-mode posix"
[ "$(kx "$KC" sh -c 'find /mnt/sources/sender -type l | wc -l')" = 4 ] && pass "14h. C's share shows the 4 links as links" || fail "14h. C's share shows the 4 links as links"
# Clearing the hold (see unhold) already ran C's first backup, as the scheduler's catch-up.
[ "$(kx "$KC" sh -c "ls /backups/$(denc)/snapshots | wc -l")" -ge 1 ] && pass "14i. C's first backup works" || fail "14i. C's first backup works"
snap="$(newest_snapshot "$KC")"
[ "$(kx "$KC" sh -c "find '$snap' -type l | wc -l")" = 4 ] && pass "14j. C's snapshot holds the 4 links as links" || fail "14j. C's snapshot holds the 4 links as links"
out="$(decrypt_check "$KC" config links 2>&1)"; rc=$?
[ "$rc" = 0 ] && pass "14k. C's snapshot decrypts: identical to /data, links included (same targets)" || { fail "14k. C's snapshot decrypts: identical to /data, links included"; echo "$out" | tail -8 | sed 's/^/      | /'; }
note "$(echo "$out" | head -1)"
SECRET="$(sx cat /appdata/gocryptfs.pass)"
leak=0
for l in $(kx "$KC" sh -c "find '$snap' /mnt/sources/sender -type l"); do
  out="$(kx "$KC" sh -c "cat '$l' 2>&1; ls -R '$l/' 2>&1" | tr -d '\n')"
  case "$out" in *"$SECRET"*|*"gocryptfs"*) leak=1;; esac
done
[ "$leak" = 0 ] && pass "14l. reading through the links shows nothing from the Sender's own files" || fail "14l. reading through the links shows nothing from the Sender's own files"
# The server itself must refuse to follow a link, even for a Keeper that asks it to directly.
if kx "$KC" sh -c 'apt-get update -qq >/dev/null 2>&1 && apt-get install -y -qq --no-install-recommends smbclient >/dev/null 2>&1'; then
  CCR="$(kx "$KC" cat /var/lib/rbs/smb.credentials)"; CU="$(printf '%s\n' "$CCR" | sed -n 's/^username=//p')"; CP="$(printf '%s\n' "$CCR" | sed -n 's/^password=//p')"
  ok=1; n=0
  for l in $(kx "$KC" sh -c "cd /mnt/sources/sender && find . -type l" | sed 's|^\./||'); do
    n=$((n + 1))
    out="$(kx "$KC" smbclient "//10.254.0.1/$CU" -U "$CU%$CP" -m SMB3_11 -c "get $l /tmp/got; ls $l/*; cd $l" 2>&1)"
    [ "$(printf '%s\n' "$out" | grep -c STOPPED_ON_SYMLINK)" = 3 ] || { ok=0; note "link $l: $out"; }
    kx "$KC" test ! -e /tmp/got || ok=0
  done
  [ "$ok" = 1 ] && [ "$n" = 4 ] && pass "14m. the Sender refuses to follow any of the $n links (get, list, enter: STOPPED_ON_SYMLINK)" || fail "14m. the Sender refuses to follow the links"
else
  note "14m. skipped: smbclient could not be installed on Keeper C"
fi
kx "$KC" umount -l /mnt/sources/sender >/dev/null 2>&1
docker rm -f "$KC" >/dev/null 2>&1
sx rbs-sender keeper remove C >/dev/null 2>&1 && pass "14n. keeper remove C" || fail "14n. keeper remove C"

# --- 8. remove A ------------------------------------------------------------------------------

echo "== 8. remove Keeper A"
sx rbs-sender keeper remove A >/dev/null 2>&1 && pass "8a. keeper remove A" || fail "8a. keeper remove A"
sx sh -c 'wg show wg0 peers | wc -l' | grep -q '^1$' && pass "8b. A's peer is gone" || fail "8b. A's peer is gone"
sx sh -c 'testparm -s 2>/dev/null | grep -c "^\[k-"' | grep -q '^1$' && pass "8c. A's share is gone" || fail "8c. A's share is gone"
sx sh -c 'pdbedit -L | grep -c "^k-"' | grep -q '^1$' && pass "8d. A's SMB user is gone" || fail "8d. A's SMB user is gone"
kx "$KA" umount -l /mnt/sources/sender >/dev/null 2>&1
if connects "$KA" 10.254.0.1 445; then fail "8e. A can no longer reach the Sender"; else pass "8e. A can no longer reach the Sender"; fi
if kx "$KA" mount /mnt/sources/sender >/dev/null 2>&1; then fail "8f. A's mount now fails"; else pass "8f. A's mount now fails"; fi
kx "$KB" sh -c 'ls /mnt/sources/sender | grep -q .' && pass "8g. B still reads its share" || fail "8g. B still reads its share"
kx "$KB" backupctl container run-now >"$WORK/b1.log" 2>&1; rc=$?
out="$(decrypt_check "$ID-kb" config 2>&1)"; rc2=$?
[ "$rc2" = 0 ] && pass "8h. B still backs up, and its snapshot decrypts: identical to /data" || { fail "8h. B still backs up, and its snapshot decrypts"; tail -6 "$WORK/b1.log" | sed 's/^/      | /'; echo "$out" | tail -5 | sed 's/^/      | /'; }

echo
echo "TOTAL: $PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
