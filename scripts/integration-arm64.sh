#!/usr/bin/env bash
# Integration test for the arm64 images, run on an x86 machine through qemu-user emulation
# (Debian package qemu-user-static). Emulation is slow, so this is not the whole suite:
#   1. both arm64 images start and show the right plain messages;
#   2. the tools in the arm64 Sender image run, and `rbs-sender restore` opens a locked folder
#      and a kit made by the amd64 Sender;
#   3. one real pairing and one backup: arm64 Keeper with the amd64 Sender;
#   4. the other way round: arm64 Sender with an amd64 Keeper.
# Throw-away containers on one Docker network, nothing published; all removed on exit.
# usage: scripts/integration-arm64.sh   (builds the images first if they are missing)
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ID="rbsarm$$"
source "$REPO/scripts/integration-lib.sh"
AMD_S=rbs-sender:dev; AMD_K=rbs-keeper:dev; ARM_S=rbs-sender:dev-arm64; ARM_K=rbs-keeper:dev-arm64
LIMITS=(--memory "${ARM_MEMORY:-512m}" --cpus 1 --label dev.ephemeral=true)
FOPTS=(--cap-add SYS_ADMIN --device /dev/fuse)
[ "$(cat /sys/module/apparmor/parameters/enabled 2>/dev/null)" = "Y" ] && FOPTS+=(--security-opt apparmor=unconfined)
APPARMOR=()
[ "$(cat /sys/module/apparmor/parameters/enabled 2>/dev/null)" = "Y" ] && APPARMOR=(--security-opt apparmor=unconfined)
# The host's kernel WireGuard cannot be configured from an emulated arm64 process (its netlink
# messages are not translated), so arm64 containers use the built-in WireGuard (an existing setting).
SENV=(); KENV=()
START=$(date +%s)
SKIPS=0
skip() { SKIPS=$((SKIPS + 1)); echo "SKIP  $1"; }
elapsed() { echo "$(( $(date +%s) - START )) s"; }

kx() { docker exec -i "$(kname "$1")" "${@:2}"; }
unhold() {
  printf "yes\n" | docker exec -i "$1" backupctl resume --all >/dev/null 2>&1
  sleep 10
  wait_for 300 sh -c "! docker exec $1 pgrep -x rsync"
}
keeper_up() { docker logs "$(kname "$1")" 2>&1 | grep -c "Starting the backup program" >/dev/null; }
phase_down() { # remove the Keepers, then the Sender, then their volumes (the network stays)
  for k in $(docker ps -aq --filter "name=$ID-k"); do docker exec "$k" umount -l /mnt/sources/sender >/dev/null 2>&1; done
  docker ps -aq --filter "name=$ID-k" | xargs -r docker rm -f >/dev/null 2>&1
  docker rm -f "$SENDER" >/dev/null 2>&1
  sleep 2
  docker volume ls -q --filter "name=$ID-" | xargs -r docker volume rm -f >/dev/null 2>&1
}
start_sender() { # then wait until it is ready
  docker volume create "$ID-data" >/dev/null; docker volume create "$ID-app" >/dev/null
  tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'mkdir -p /data/docs /data/My\ Photos && for i in 1 2 3; do head -c 20000 /dev/urandom > /data/docs/f$i.bin; done && echo hello > "/data/My Photos/note é.txt"'
  init_keys app
  docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" -e SENDER_ENDPOINT="$SENDER:51820" -e TZ=Europe/Berlin "${SENV[@]}" \
    -v "$DATA_MOUNT" -v "$ID-app:/appdata" "$SIMG" >/dev/null
  wait_for 300 sender_ready
}
one_backup() { # label: pair Keeper A, start it, back up once, check the encrypted copy
  local label="$1" code
  code="$(invite A)" || { fail "$label: invite"; return 1; }
  pair A "$code" "${KENV[@]}"
  [ "$PAIR_RC" = 0 ] && pass "$label: pairs from a one-time code" || { fail "$label: pairs from a one-time code"; echo "$PAIR_OUT" | tail -10 | sed 's/^/      | /'; return 1; }
  run_keeper A "${KENV[@]}"
  wait_for 300 keeper_up A && pass "$label: the Keeper starts" || { fail "$label: the Keeper starts"; docker logs "$(kname A)" 2>&1 | tail -10 | sed 's/^/      | /'; return 1; }
  unhold "$(kname A)"
  wait_for 120 handshake "$(kname A)" && pass "$label: the tunnel handshake works" || fail "$label: the tunnel handshake works"
  kx A sh -c "grep -E ' /mnt/sources/sender cifs ro[ ,]' /proc/mounts" >/dev/null 2>&1 && pass "$label: the share is mounted read-only" || fail "$label: the share is mounted read-only"
  local enc; enc="$(denc)"
  [ -n "$enc" ] || { fail "$label: the Sender has a folder to back up"; return 1; }
  wait_for 120 job_ready A || { fail "$label: the Keeper has the folder's job"; return 1; }
  local t0; t0=$(date +%s)
  kx A backupctl run "$(jid "$enc")" >"$WORK/run.log" 2>&1
  note "backup took $(( $(date +%s) - t0 )) s"
  local snap; snap="$(kx A sh -c "ls -1d /backups/$enc/snapshots/* 2>/dev/null | sort | tail -1" | tr -d '\r')"
  [ -n "$snap" ] && pass "$label: a backup folder exists" || { fail "$label: a backup folder exists"; tail -8 "$WORK/run.log" | sed 's/^/      | /'; return 1; }
  kx A sh -c 'find /backups -type f | wc -l' | awk '{exit !($1 >= 4)}' && pass "$label: the backup holds the files" || fail "$label: the backup holds the files"
  kx A sh -c 'find /backups -name "*note*" -o -name "*docs*" -o -name "*Photos*" | grep -q .' && fail "$label: no plain names in the backup" || pass "$label: no plain names in the backup"
  # Open the copy with the Sender's own key, with the image of the OTHER architecture too.
  local img
  for img in "$SIMG" "$OTHER_S"; do
    tool "${FOPTS[@]}" -e "ENC=$enc" -v "$ID-kA-backups:/backups:ro" -v "$ID-app:/appdata:ro" -v "$ID-data:/data:ro" --entrypoint sh "$img" -c '
set -e
[ -n "$ENC" ]
snap=$(ls -1d /backups/$ENC/snapshots/* | sort | tail -1)
[ -n "$snap" ] && [ -d "$snap" ]
mkdir /plain
gocryptfs -ro -nosyslog -config /appdata/gocryptfs.conf -passfile /appdata/gocryptfs.pass "$snap" /plain
diff -r /plain /data' >"$WORK/dec.log" 2>&1 && pass "$label: the copy opens and equals /data ($img)" || { fail "$label: the copy opens and equals /data ($img)"; tail -5 "$WORK/dec.log" | sed 's/^/      | /'; }
  done
}

echo "== 0. images"
for pair_ in "$AMD_S:build-sender.sh:amd64" "$AMD_K:build-keeper.sh:amd64" "$ARM_S:build-sender.sh:arm64" "$ARM_K:build-keeper.sh:arm64"; do
  img="${pair_%%:build*}"; rest="${pair_#*:}"; script="${rest%%:*}"; arch="${rest##*:}"
  docker image inspect "$img" >/dev/null 2>&1 || "$REPO/scripts/$script" --arch "$arch" >/dev/null 2>&1
  [ "$(docker image inspect -f '{{.Architecture}}' "$img" 2>/dev/null)" = "$arch" ] && pass "0. $img is built ($arch)" || { fail "0. $img is built ($arch)"; exit 1; }
done
docker network create "$NET" >/dev/null

# The firewall (nftables) talks to the kernel over netlink. qemu-user cannot pass that on, so on an
# x86 machine an arm64 container cannot start its firewall; the real pairing and backup parts can then
# only run on a real arm64 machine. The probe says exactly what failed.
NFT_OK=1
nft_out="$(docker run --rm "${LIMITS[@]}" --cap-add NET_ADMIN --entrypoint nft "$ARM_S" list ruleset 2>&1)" || NFT_OK=0
if [ "$NFT_OK" = 0 ]; then
  note "arm64 firewall probe: $(echo "$nft_out" | grep -v '^WARNING' | head -1)"
fi

echo "== 1. the arm64 images start"
out="$(docker run --rm --name "$ID-kempty" "${LIMITS[@]}" -v "$ID-e1:/etc/backup-controller" -v "$ID-e2:/var/lib/backup-controller" -v "$ID-e3:/var/log/backup-controller" -v "$ID-e4:/backups" -v "$ID-e5:/var/lib/rbs" "$ARM_K" 2>&1)"
echo "$out" | grep -q "This Keeper is not paired yet\." && pass "1a. arm64 Keeper with no state says it is not paired" || { fail "1a. arm64 Keeper with no state says it is not paired"; echo "$out" | tail -5 | sed 's/^/      | /'; }
SIMG=$ARM_S; OTHER_S=$AMD_S
docker volume create "$ID-data" >/dev/null; docker volume create "$ID-app" >/dev/null
init_keys app
docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" -e RBS_WG_USERSPACE=1 -e SENDER_ENDPOINT="$SENDER:51820" -v "$DATA_MOUNT" -v "$ID-app:/appdata" "$ARM_S" >/dev/null
if [ "$NFT_OK" = 1 ]; then
  wait_for 300 sender_ready && pass "1b. arm64 Sender comes up with /data and /appdata" || { fail "1b. arm64 Sender comes up"; docker logs "$SENDER" 2>&1 | tail -10 | sed 's/^/      | /'; }
  wait_for 120 sh -c "docker exec $SENDER rbs-sender health | grep -q ."
  docker exec "$SENDER" rbs-sender health 2>&1 | sed 's/^/      health: /'
  [ "$(docker inspect -f '{{.State.Running}}' "$SENDER")" = true ] && pass "1c. arm64 Sender is still running (healthy)" || fail "1c. arm64 Sender is still running"
else
  # It gets as far as the encrypted view and the tunnel, then stops at the firewall.
  wait_for 300 sh -c "docker logs $SENDER 2>&1 | grep -q 'A start-up step failed'"
  docker logs "$SENDER" 2>&1 | grep -c "The encrypted view of /data is open" >/dev/null && docker logs "$SENDER" 2>&1 | grep -c "The private tunnel is up" >/dev/null && pass "1b. arm64 Sender opens /data and /appdata, the encrypted view and the tunnel" || { fail "1b. arm64 Sender start-up"; docker logs "$SENDER" 2>&1 | tail -8 | sed 's/^/      | /'; }
  skip "1c. arm64 Sender healthy: its firewall cannot start under emulation (nft: Netlink socket: Protocol not supported)"
fi
phase_down; note "after part 1: $(elapsed)"

echo "== 2. tools in the arm64 images, and restore of an amd64 Sender's folder"
t="$(tool --entrypoint sh "$ARM_S" -c 'gocryptfs -version | head -1; wg --version; wireguard-go --version; smbd --version' 2>&1)"
echo "$t" | sed 's/^/      /'
echo "$t" | grep -q "v2\.7\.0" && pass "2a. gocryptfs -version shows 2.7.0 (arm64)" || fail "2a. gocryptfs -version shows 2.7.0 (arm64)"
check "2b. gocryptfs-xray runs (arm64)" docker run --rm "${LIMITS[@]}" --entrypoint sh "$ARM_S" -c 'gocryptfs-xray -h 2>&1 | grep -qi usage'
check "2c. wg and wireguard-go run (arm64)" docker run --rm "${LIMITS[@]}" --entrypoint sh "$ARM_S" -c 'wg --version && wireguard-go --version'
check "2d. smbd runs (arm64)" docker run --rm "${LIMITS[@]}" --entrypoint smbd "$ARM_S" --version
check "2e. rsync runs (arm64 Keeper)" docker run --rm "${LIMITS[@]}" --entrypoint rsync "$ARM_K" --version
check "2f. backupctl --version runs (arm64 Keeper)" docker run --rm "${LIMITS[@]}" --entrypoint backupctl "$ARM_K" --version
# An amd64 Sender with a tiny tree, one backup by an amd64 Keeper, then restore with the arm64 image.
SIMG=$AMD_S; KIMG=$AMD_K; OTHER_S=$ARM_S
start_sender && pass "2g. the amd64 Sender starts" || { fail "2g. the amd64 Sender starts"; exit 1; }
SENDER_IP="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$SENDER")"
one_backup "2h. amd64 Sender + amd64 Keeper"
# Never copy from an empty path (that would copy the whole container): stop if there is no backup folder.
tool -e "ENC=$(denc)" -v "$ID-kA-backups:/backups:ro" -v "$ID-app:/appdata:ro" -v "$WORK:/w" --entrypoint sh "$AMD_S" -c '
set -e
[ -n "$ENC" ]
snap=$(ls -1d /backups/$ENC/snapshots/* | sort | tail -1)
[ -n "$snap" ] && [ -d "$snap" ]
mkdir -p /w/locked /w/kit && cp -a "$snap"/. /w/locked/
cp /appdata/gocryptfs.conf /w/kit/gocryptfs.conf && cp /appdata/gocryptfs.pass /w/kit/password.txt
chown -R '"$(id -u):$(id -g)"' /w' && pass "2i. a locked folder and a kit are taken from the amd64 side" || fail "2i. a locked folder and a kit are taken from the amd64 side"
docker volume create "$ID-restored" >/dev/null
out="$(timeout 900 docker run --rm "${LIMITS[@]}" "${FOPTS[@]}" -v "$WORK/locked:/locked:ro" -v "$WORK/kit:/kit:ro" -v "$ID-restored:/restored" "$ARM_S" restore 2>&1)"; rc=$?
[ "$rc" = 0 ] && pass "2j. rbs-sender restore on arm64 reads the amd64 folder: all files came back, checked" || { fail "2j. rbs-sender restore on arm64"; echo "$out" | tail -8 | sed 's/^/      | /'; }
tool -v "$ID-restored:/r:ro" -v "$ID-data:/data:ro" --entrypoint sh "$AMD_S" -c 'diff -r /r /data' >/dev/null 2>&1 && pass "2k. the restored files equal the originals" || fail "2k. the restored files equal the originals"
phase_down; note "after part 2: $(elapsed)"

echo "== 3. arm64 Keeper with the amd64 Sender"
if [ "$NFT_OK" = 0 ]; then
  skip "3. arm64 Keeper pairing and backup: the Keeper's firewall cannot start under emulation (nft: Netlink socket: Protocol not supported); needs a real arm64 machine"
else
SIMG=$AMD_S; KIMG=$ARM_K; OTHER_S=$ARM_S; SENV=(); KENV=(-e RBS_WG_USERSPACE=1)
start_sender && pass "3a. the amd64 Sender starts" || { fail "3a. the amd64 Sender starts"; exit 1; }
SENDER_IP="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$SENDER")"
one_backup "3. amd64 Sender + arm64 Keeper"
phase_down
fi
note "after part 3: $(elapsed)"

echo "== 4. arm64 Sender with an amd64 Keeper"
if [ "$NFT_OK" = 0 ]; then
  skip "4. arm64 Sender pairing and backup: the Sender's firewall cannot start under emulation (nft: Netlink socket: Protocol not supported); needs a real arm64 machine"
else
SIMG=$ARM_S; KIMG=$AMD_K; OTHER_S=$AMD_S; SENV=(-e RBS_WG_USERSPACE=1); KENV=()
start_sender && pass "4a. the arm64 Sender starts" || { fail "4a. the arm64 Sender starts"; docker logs "$SENDER" 2>&1 | tail -10 | sed 's/^/      | /'; exit 1; }
SENDER_IP="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$SENDER")"
one_backup "4. arm64 Sender + amd64 Keeper"
phase_down
fi
note "after part 4: $(elapsed)"

echo
echo "arm64 checks: $PASSES passed, $FAILS failed, $SKIPS skipped, $(elapsed)"
[ "$FAILS" = 0 ]
