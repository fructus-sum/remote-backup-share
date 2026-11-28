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
SIMG=rbs-sender:dev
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
  for k in "$KA" "$KB"; do docker exec "$k" umount -l /mnt/sources/sender >/dev/null 2>&1; done
  docker rm -f "$KA" "$KB" >/dev/null 2>&1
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
tool() { # image args...: a throw-away container with the usual limits
  docker run --rm --label dev.ephemeral=true --memory 512m --cpus 1 "$@"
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
  docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" \
    -e SENDER_ENDPOINT="$SENDER:51820" -e TZ=Europe/Berlin \
    -v "$ID-data:/data:ro" -v "$ID-app:/appdata" "$SIMG" >/dev/null
}
sender_ready() { docker logs "$SENDER" 2>&1 | grep -q "Starting the file share" && connects "$SENDER" 10.254.0.1 445; }
start_keeper() { # name (A|B)
  local c="$ID-k$(echo "$1" | tr A-Z a-z)"
  docker run -d --name "$c" --network "$NET" "${LIMITS[@]}" "${KOPTS[@]}" \
    -v "$c-cfg:/etc/backup-controller" -v "$c-state:/var/lib/backup-controller" \
    -v "$c-log:/var/log/backup-controller" -v "$c-backups:/backups" \
    -v "$c-rbs:/var/lib/rbs" "$KIMG" >/dev/null
}
keeper_ready() { docker logs "$1" 2>&1 | grep -q "Starting the backup program"; }
kx() { local c="$1"; shift; docker exec -i "$c" "$@"; }
report_field() { sed -n "s|^ *$1 *: *\(.*\)|\1|p" "$2" | head -1; }
newest_snapshot() { kx "$1" sh -c 'ls -1d /backups/sender/snapshots/* | sort | tail -1'; }

# Unlock a snapshot folder of Keeper volume $1 (forward mode) and compare it with /data.
# $2 = "config" (the saved settings and password) or "masterkey" (the master key alone).
decrypt_check() {
  tool "${FOPTS[@]}" -v "$1-backups:/backups:ro" -v "$ID-app:/appdata:ro" -v "$ID-data:/data:ro" \
    --entrypoint sh "$SIMG" -c '
set -e
snap=$(ls -1d /backups/sender/snapshots/* | sort | tail -1)
mkdir /plain
if [ "$1" = config ]; then
  gocryptfs -ro -nosyslog -config /appdata/gocryptfs.conf -passfile /appdata/gocryptfs.pass "$snap" /plain
else
  mk=$(gocryptfs-xray -dumpmasterkey /appdata/gocryptfs.conf < /appdata/gocryptfs.pass)
  gocryptfs -ro -nosyslog -aessiv -masterkey="$mk" "$snap" /plain
fi
rc=0
diff -r /data /plain >/tmp/diff.out 2>&1 || rc=$?
echo "snapshot: $(basename "$snap"), files: $(find /plain -type f | wc -l)"
head -5 /tmp/diff.out
fusermount3 -u /plain
exit $rc' sh "$2"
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
# The remote-screen key the Sender will hand out (the real exchange is pairing's job).
tool --entrypoint sh "$KIMG" -c 'ssh-keygen -q -t ed25519 -N "" -f /tmp/k && cut -d" " -f1,2 /tmp/k.pub' >"$WORK/screen.pub"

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

echo "== 2. add Keepers"
SCREEN="$(cat "$WORK/screen.pub")"
for n in A B; do
  out="$(sx rbs-sender keeper add "$n" --out "/tmp/$n.tar" --remote-screen-key "$SCREEN" 2>&1)"; rc=$?
  [ "$rc" = 0 ] && pass "2$n. keeper add $n" || { fail "2$n. keeper add $n"; note "$out"; }
  docker cp "$SENDER:/tmp/$n.tar" "$WORK/$n.tar"
  c="$ID-k$(echo "$n" | tr A-Z a-z)"
  for v in cfg state log backups rbs; do docker volume create "$c-$v" >/dev/null; done
  tool -v "$c-rbs:/var/lib/rbs" -v "$WORK:/w:ro" --entrypoint tar "$KIMG" -xf "/w/$n.tar" -C /var/lib/rbs || fail "2$n. the bundle unpacks"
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
wait_for 30 handshake "$KA" && pass "3b. the handshake works" || fail "3b. the handshake works"
kx "$KA" sh -c "grep -E ' /mnt/sources/sender cifs ro[ ,]' /proc/mounts" >/dev/null 2>&1 && pass "3c. the share is mounted read-only" || fail "3c. the share is mounted read-only"
if kx "$KA" sh -c 'echo x > /mnt/sources/sender/new.txt' 2>/dev/null; then fail "3d. a write is refused"; else pass "3d. a write is refused"; fi
t0=$(date +%s)
kx "$KA" backupctl container run-now >"$WORK/a1.log" 2>&1; rc=$?
FULL_SECONDS=$(( $(date +%s) - t0 ))
note "run-now exit $rc, $FULL_SECONDS s; $(report_field 'new/changed/deleted' "$WORK/a1.log")"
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
note "run 2 exit $rc: $(report_field 'new/changed/deleted' "$WORK/a2.log")"
# A renamed folder looks like a mass delete plus a mass add, so Backup Controller stops and waits
# for approval (backupctl approve <incident id>); the test approves it and runs again.
inc="$(kx "$KA" backupctl incidents 2>&1)"
incid="$(printf '%s\n' "$inc" | awk '$2 == "sender" && $3 == "open" {print $1; exit}')"
if [ -n "$incid" ]; then
  note "a safety stop was raised ($incid): $(printf '%s' "$inc" | tr -s ' \n' ' ' | cut -c1-160)"
  kx "$KA" backupctl approve "$incid" >"$WORK/approve.log" 2>&1; note "approve: exit $?"
  kx "$KA" backupctl container run-now >"$WORK/a2.log" 2>&1; rc=$?
  note "run 2 again exit $rc: $(report_field 'new/changed/deleted' "$WORK/a2.log")"
else
  fail "5a2. the rename raised the expected safety stop"
fi
out="$(decrypt_check "$ID-ka" config 2>&1)"; rc=$?
[ "$rc" = 0 ] && pass "5b. the newest snapshot after the renames decrypts: identical to /data" || { fail "5b. the newest snapshot after the renames decrypts: identical to /data"; echo "$out" | tail -8 | sed 's/^/      | /'; }
note "$(echo "$out" | head -1)"

# --- 6. a moved file --------------------------------------------------------------------------

echo "== 6. moved file"
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'cd /data/photos/2024 && f=$(ls | head -1) && i1=$(stat -c %i "$f") && cp -p "$f" "$f.new" && mv "$f.new" "$f" && [ "$i1" != "$(stat -c %i "$f")" ]' && pass "6a. a file is copied to a new inode (same content and date)" || fail "6a. a file is copied to a new inode"
kx "$KA" backupctl run sender >"$WORK/a3.log" 2>&1; rc=$?
ch="$(report_field 'new/changed/deleted' "$WORK/a3.log")"
note "run exit $rc: $ch"
[ "$ch" = "0 / 0 / 0" ] && pass "6b. nothing is copied for the moved file" || { fail "6b. nothing is copied for the moved file"; tail -8 "$WORK/a3.log" | sed 's/^/      | /'; }

# --- 7. isolation -----------------------------------------------------------------------------

echo "== 7. isolation"
start_keeper B
if wait_for 90 keeper_ready "$KB"; then pass "7a. Keeper B starts"; else fail "7a. Keeper B starts"; docker logs "$KB" 2>&1 | tail -15 | sed 's/^/      | /'; fi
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
kx "$KA" backupctl run sender >"$WORK/a3b.log" 2>&1
note "run before the restart: $(report_field 'new/changed/deleted' "$WORK/a3b.log")"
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
errs="$(kx "$KA" sh -c 'find /mnt/sources/sender -type f -exec cat {} + 2>&1 >/dev/null | head -3' | tr '\n' ' ')"
note "reading every file on A's share right after the restart: ${errs:-no errors}"
kx "$KA" backupctl run sender >"$WORK/a4.log" 2>&1; rc=$?
ch="$(report_field 'new/changed/deleted' "$WORK/a4.log")"; note "run after restart: exit $rc, $ch"
if [ "$ch" = "0 / 0 / 0" ] && [ "$rc" = 0 ]; then pass "9g. a new snapshot after the restart sends nothing"; else fail "9g. a new snapshot after the restart sends nothing"; tail -12 "$WORK/a4.log" | sed 's/^/      | /'
  bad="$(sed -n 's/.*first: \([^)]*\))/\1/p' "$WORK/a4.log" | head -1)"
  if [ -n "$bad" ]; then
    note "reading $bad on A: $(kx "$KA" sh -c "ls -l '/mnt/sources/sender/$bad' 2>&1; wc -c < '/mnt/sources/sender/$bad' 2>&1" | tr '\n' ' ')"
    note "reading it on the Sender: $(sx sh -c "ls -l '/enc/$bad' 2>&1; wc -c < '/enc/$bad' 2>&1" | tr '\n' ' ')"
  fi
  docker logs "$SENDER" 2>&1 | tail -8 | sed 's/^/      | sender: /'
fi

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
