#!/usr/bin/env bash
# Integration test for the Keeper image against a stand-in Sender. Run on a dev machine.
# Throw-away containers on one Docker network, nothing published; all removed on exit.
# usage: scripts/integration-keeper.sh   (builds rbs-keeper:dev first if it is missing)
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ID="rbsit$$"
NET="$ID-net"
SENDER="$ID-sender"
KEEPER="$ID-keeper"
IMG=rbs-keeper:dev
SIMG=rbs-standin:dev
WORK="$(mktemp -d)"   # test keys live only here
LIMITS=(--memory 512m --cpus 1 --label dev.ephemeral=true)
# The Keeper's container rights, as in the design: the tunnel and firewall (NET_ADMIN,
# /dev/net/tun) and the read-only SMB mount (SYS_ADMIN, DAC_READ_SEARCH). Hosts that use
# AppArmor block the SMB mount under Docker's default profile, so there the Keeper runs
# unconfined by AppArmor.
TUN=(--cap-add NET_ADMIN --cap-add SYS_ADMIN --cap-add DAC_READ_SEARCH --device /dev/net/tun)
if [ "$(cat /sys/module/apparmor/parameters/enabled 2>/dev/null)" = "Y" ]; then
  TUN+=(--security-opt apparmor=unconfined)
fi
# Extra Docker options for the Keeper only, for trying other rights.
# shellcheck disable=SC2206
[ -n "${KEEPER_EXTRA_CAPS:-}" ] && TUN+=(${KEEPER_EXTRA_CAPS})
VOLS=(cfg state log backups rbs)
PASSES=0
FAILS=0

cleanup() {
  # Unmount the share and remove the Keeper while the stand-in still answers; a share
  # whose server has gone makes the Keeper slow or impossible to remove.
  docker exec "$KEEPER" umount -l /mnt/sources/sender >/dev/null 2>&1
  docker rm -f "$KEEPER" >/dev/null 2>&1
  docker rm -f "$SENDER" >/dev/null 2>&1
  local left
  for _ in $(seq 90); do
    left=$(docker ps -aq --filter "name=$ID-")
    [ -z "$left" ] && break
    echo "$left" | xargs -r docker rm -f >/dev/null 2>&1
    sleep 1
  done
  [ -n "$(docker ps -aq --filter "name=$ID-")" ] && echo "WARNING: test containers named $ID-* are still there; remove them with: docker rm -f \$(docker ps -aq --filter name=$ID-)"
  for v in "${VOLS[@]}"; do docker volume rm -f "$ID-$v" >/dev/null 2>&1; done
  docker volume rm -f "$ID-rbs0" >/dev/null 2>&1
  docker network rm "$NET" >/dev/null 2>&1
  docker rmi "$SIMG" >/dev/null 2>&1
  rm -rf "$WORK"
}
trap cleanup EXIT

pass() { PASSES=$((PASSES + 1)); echo "PASS  $1"; }
fail() { FAILS=$((FAILS + 1)); echo "FAIL  $1"; }
check() { local name="$1"; shift; if "$@" >/dev/null 2>&1; then pass "$name"; else fail "$name"; fi; }
note() { echo "      $*"; }
sx() { docker exec -i "$SENDER" "$@"; }
kx() { docker exec -i "$KEEPER" "$@"; }

wait_for() { # seconds command...
  local n="$1"; shift
  for _ in $(seq "$n"); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done
  return 1
}

handshake() { # prints a non-zero timestamp when the Sender has seen the Keeper
  local t
  t="$(sx wg show wg0 latest-handshakes 2>/dev/null | awk '{print $2}')"
  [ -n "$t" ] && [ "$t" != 0 ]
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

start_keeper() { # extra docker args...
  docker run -d --name "$KEEPER" --network "$NET" "${LIMITS[@]}" "${TUN[@]}" \
    -v "$ID-cfg:/etc/backup-controller" -v "$ID-state:/var/lib/backup-controller" \
    -v "$ID-log:/var/log/backup-controller" -v "$ID-backups:/backups" \
    -v "$ID-rbs:/var/lib/rbs" "$@" "$IMG" >/dev/null
}

stop_keeper() { # unmount the share first: a share that is still mounted makes removal very slow
  docker exec "$KEEPER" umount -l /mnt/sources/sender >/dev/null 2>&1
  docker rm -f "$KEEPER" >/dev/null 2>&1
  local i # a removal can fail while docker is still busy with it: wait until it is really gone
  for i in $(seq 30); do
    docker container inspect "$KEEPER" >/dev/null 2>&1 || return 0
    sleep 2
    docker rm -f "$KEEPER" >/dev/null 2>&1
  done
}

reset_volumes() { # keeps rbs (the pairing state), clears the Backup Controller volumes
  for v in cfg state log backups; do
    docker volume rm -f "$ID-$v" >/dev/null 2>&1; docker volume create "$ID-$v" >/dev/null
  done
}

klog() { docker logs "$KEEPER" 2>&1; }
keeper_has() { local l; l="$(klog)"; case "$l" in *"$1"*) return 0;; *) return 1;; esac; }
keeper_ready() { keeper_has "Starting the backup program"; }

# --- set-up ----------------------------------------------------------------------------------

echo "== set-up"
if ! docker image inspect "$IMG" >/dev/null 2>&1; then
  "$REPO/scripts/build-keeper.sh" >/dev/null 2>&1
fi
docker image inspect "$IMG" >/dev/null 2>&1 && pass "1a. the Keeper image is built" || { fail "1a. the Keeper image is built"; exit 1; }
docker build -q -f "$REPO/docker/test/standin.Dockerfile" -t "$SIMG" "$REPO/docker/test" >/dev/null || { echo "stand-in build failed"; exit 1; }
docker network create "$NET" >/dev/null
for v in "${VOLS[@]}" rbs0; do docker volume create "$ID-$v" >/dev/null; done

# Keys, made inside the stand-in image.
mk() { docker run --rm --label dev.ephemeral=true --memory 512m --cpus 1 "$SIMG" sh -c "$1"; }
SPRIV="$(mk 'wg genkey')"
SPUB="$(printf '%s' "$SPRIV" | docker run --rm -i --label dev.ephemeral=true --memory 512m --cpus 1 "$SIMG" wg pubkey)"
KPRIV="$(mk 'wg genkey')"
KPUB="$(printf '%s' "$KPRIV" | docker run --rm -i --label dev.ephemeral=true --memory 512m --cpus 1 "$SIMG" wg pubkey)"
PSK="$(mk 'wg genpsk')"
SMBPW="$(mk 'head -c 12 /dev/urandom | base64 | tr -d "/+="')"
mk 'ssh-keygen -q -t ed25519 -N "" -f /tmp/k && cat /tmp/k /tmp/k.pub' >"$WORK/ssh.out"
sed -n '/BEGIN/,/END/p' "$WORK/ssh.out" >"$WORK/remote_key"
grep '^ssh-ed25519' "$WORK/ssh.out" | cut -d' ' -f1,2 >"$WORK/remote_key.pub"
chmod 0600 "$WORK/remote_key"

# Stand-in Sender: WireGuard, Samba (read-only share, one user), a listener on 9999.
docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" --cap-add NET_ADMIN "$SIMG" sleep infinity >/dev/null
docker cp "$WORK/remote_key" "$SENDER:/root/remote_key"
sx chmod 0600 /root/remote_key
sx sh -c "
set -e
umask 077
mkdir -p /enc/data/docs /srv/f/v1
echo rbs-marker > /enc/marker.txt
echo rbs-marker > /enc/data/marker.txt
echo hello > /enc/data/docs/a.txt
head -c 20000 /dev/urandom > /enc/data/docs/big.bin
echo '{\"format\":1,\"folders\":[{\"enc\":\"data\",\"name\":\"data\"}]}' > /srv/f/v1/folders
chmod -R a+rX /enc
cat > /etc/wg0.conf <<CONF
[Interface]
PrivateKey = $SPRIV
ListenPort = 51820
[Peer]
PublicKey = $KPUB
PresharedKey = $PSK
AllowedIPs = 10.254.0.2/32
CONF
ip link add wg0 type wireguard
wg setconf wg0 /etc/wg0.conf
ip addr add 10.254.0.1/24 dev wg0
ip link set wg0 up
useradd -M -s /usr/sbin/nologin k-test
printf '%s\n%s\n' '$SMBPW' '$SMBPW' | smbpasswd -a -s k-test
cat > /etc/samba/smb.conf <<CONF
[global]
  interfaces = 10.254.0.1/24
  bind interfaces only = yes
  server min protocol = SMB3
  map to guest = never
[k-test]
  path = /enc
  read only = yes
  valid users = k-test
CONF
smbd -D
nohup python -m http.server 9999 --bind 10.254.0.1 >/dev/null 2>&1 &
nohup python -m http.server 7481 --bind 10.254.0.1 --directory /srv/f >/dev/null 2>&1 &
" || { echo "stand-in set-up failed"; exit 1; }

# The Keeper's saved state, written by hand through the image's own state code.
write_state() { # volume
  docker run --rm --label dev.ephemeral=true --memory 512m --cpus 1 --entrypoint python \
    -v "$1:/var/lib/rbs" -e SPUB="$SPUB" -e KPRIV="$KPRIV" -e PSK="$PSK" -e SMBPW="$SMBPW" \
    -e REMOTE_PUB="$(cat "$WORK/remote_key.pub")" -e ENDPOINT="$SENDER:51820" "$IMG" -c '
import os
from rbs import state as st
s = st.KeeperState(endpoint=os.environ["ENDPOINT"], sender_pub=os.environ["SPUB"],
    sender_addr="10.254.0.1", keeper_addr="10.254.0.2", share="k-test", smb_user="k-test",
    remote_screen_key=os.environ["REMOTE_PUB"])
st.save(s, os.environ["KPRIV"], os.environ["PSK"], os.environ["SMBPW"])
'
}
write_state "$ID-rbs" || { echo "could not write the Keeper state"; exit 1; }

# --- 9. no state, no code ---------------------------------------------------------------------

echo "== 9. not paired"
out="$(docker run --rm --label dev.ephemeral=true --memory 512m --cpus 1 -v "$ID-rbs0:/var/lib/rbs" "$IMG" 2>&1)"; rc=$?
out="$(printf '%s\n' "$out" | grep -v ': Starting Remote Backup Share ')"  # the version line comes first
if [ "$rc" = 2 ] && [ "$out" = "This Keeper is not paired yet. Add the pairing code from your friend's Sender to the container settings and start it again." ]; then
  pass "9. no state and no code: exit 2 with the plain message"
else
  fail "9. no state and no code: exit 2 with the plain message"; note "exit $rc: $out"
fi

# --- scenario A: kernel WireGuard, limit 20 -------------------------------------------------------

echo "== A. kernel WireGuard, KEEPER_LIMIT_GB=20"
start_keeper -e KEEPER_LIMIT_GB=20 -e TZ=Europe/Berlin
if wait_for 90 keeper_ready; then pass "A. the Keeper starts"; else fail "A. the Keeper starts"; docker logs "$KEEPER" 2>&1 | tail -15 | sed 's/^/      | /'; fi
# Backups are on hold until the owner confirms the email address; the owner's step is simulated.
[[ "$(kx backupctl status 2>&1)" == *"Waiting for the owner to confirm the email address"* ]] && pass "A2. backups are on hold until the email address is confirmed" || fail "A2. backups are on hold until the email address is confirmed"
printf 'yes\n' | kx backupctl resume --all >/dev/null 2>&1
if keeper_has "tunnel is up (kernel)"; then pass "2a. wg0 up with kernel WireGuard"; else fail "2a. wg0 up with kernel WireGuard"; fi
if wait_for 30 handshake; then pass "2a. handshake with the stand-in (kernel)"; else fail "2a. handshake with the stand-in (kernel)"; fi

out="$(kx backupctl config validate 2>&1)"; rc=$?
[ "$rc" = 0 ] && pass "1b. backupctl config validate is clean" || { fail "1b. backupctl config validate is clean"; note "$out"; }
out="$(kx backupctl doctor 2>&1)"; rc=$?
if [ "$rc" = 0 ] && ! printf '%s' "$out" | grep -qiE 'FAIL|ERROR|problem'; then
  pass "1c. backupctl doctor shows no problems"
else
  fail "1c. backupctl doctor shows no problems"; printf '%s\n' "$out" | sed 's/^/      | /'
fi

echo "== 3. the share"
if kx sh -c "grep -E ' /mnt/sources/sender cifs ro[ ,]' /proc/mounts" >/dev/null 2>&1; then pass "3a. the share is mounted read-only"; else fail "3a. the share is mounted read-only"; klog | grep -iE 'mount|cifs|share' | head -5 | sed 's/^/      | /'; fi
[ "$(kx cat /mnt/sources/sender/marker.txt 2>/dev/null)" = rbs-marker ] && pass "3b. the marker file reads" || fail "3b. the marker file reads"
if kx sh -c 'echo x > /mnt/sources/sender/new.txt' 2>/dev/null; then fail "3c. a write is refused"; else pass "3c. a write is refused"; fi

echo "== 4. size limit"
lim="$(kx sh -c "grep -E '^ +limit:' /etc/backup-controller/config.yaml" 2>&1)"
case "$lim" in *20GB*) pass "4a. limit 20GB is set";; *) fail "4a. limit 20GB is set"; note "$lim";; esac

echo "== 5. SSH remote screen"
out="$(sx python /opt/ssh_pty.py /root/remote_key rbs-remote@10.254.0.2 id 2>&1)"
note "screen: $(printf '%s' "$out" | tr -s ' \n' ' ' | cut -c1-100)"
if printf '%s' "$out" | grep -qi 'backup' && printf '%s' "$out" | grep -q 'EXIT=0' && ! printf '%s' "$out" | grep -q 'uid='; then
  pass "5a. the remote screen opens; a requested command (id) never runs"
else
  fail "5a. the remote screen opens; a requested command (id) never runs"; printf '%s\n' "$out" | tail -6 | sed 's/^/      | /'
fi
out="$(sx ssh -T -i /root/remote_key -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR rbs-remote@10.254.0.2 id 2>&1)"
if printf '%s' "$out" | grep -q 'uid='; then fail "5b. no shell without a terminal"; else pass "5b. no shell without a terminal"; fi
if sx ssh -o PreferredAuthentications=password -o PubkeyAuthentication=no -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR rbs-remote@10.254.0.2 true >/dev/null 2>&1; then
  fail "5c. password login is refused"
else
  pass "5c. password login is refused"
fi
KDOCKER="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$KEEPER")"
if connects "$SENDER" "$KDOCKER" 22; then fail "5d. port 22 does not answer on the Docker address"; else pass "5d. port 22 does not answer on the Docker address"; fi

echo "== 6. names service"
NKEY="$(kx cat /etc/backup-controller/names-endpoint.key 2>/dev/null)"
code() { sx curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$@"; }
[ "$(code http://10.254.0.2:8091/v1/stops)" = 401 ] && pass "6a. /v1/stops without the key: 401" || fail "6a. /v1/stops without the key: 401"
[ "$(code -H "Authorization: Bearer $NKEY" http://10.254.0.2:8091/v1/stops)" = 200 ] && pass "6b. /v1/stops with the key: 200" || fail "6b. /v1/stops with the key: 200"
[ "$(code http://10.254.0.2:8091/v1/status)" = 401 ] && pass "6c. /v1/status without the key: 401" || fail "6c. /v1/status without the key: 401"
body="$(sx curl -s --max-time 5 -H "Authorization: Bearer $NKEY" -w '\n%{http_code}' http://10.254.0.2:8091/v1/status)"
if [ "$(printf '%s' "$body" | tail -1)" = 200 ] && printf '%s' "$body" | head -n -1 | sx python -c '
import json, sys
d = json.load(sys.stdin)
sys.exit(0 if d["format"] == 1 and d["email"]["configured"] is False else 1)'; then
  pass "6d. /v1/status with the key: 200, format 1, email not configured"
else
  fail "6d. /v1/status with the key: 200, format 1, email not configured"; note "$body" | cut -c1-200
fi

echo "== 7. firewall"
connects "$KEEPER" 10.254.0.1 445 && pass "7a. tcp 445 on the stand-in answers" || fail "7a. tcp 445 on the stand-in answers"
connects "$KEEPER" 10.254.0.1 9999 && fail "7b. tcp 9999 on the stand-in is blocked" || pass "7b. tcp 9999 on the stand-in is blocked"

echo "== 8. backups"
kx backupctl container run-now >"$WORK/run1.log" 2>&1; rc1=$?
SNAP1="$(kx sh -c 'ls -d /backups/data/* 2>/dev/null | head -5')"
note "run-now exit $rc1; folders: $(printf '%s' "$SNAP1" | tr '\n' ' ')"
sleep 2
kx backupctl run "f-$(printf data | sha256sum | cut -c1-10)" >"$WORK/run2.log" 2>&1 || kx backupctl container run-now >"$WORK/run2.log" 2>&1
kx sh -c 'find /backups/data -name marker.txt' >"$WORK/markers" 2>&1
NM="$(wc -l <"$WORK/markers")"; note "second run: $(tr -s " \n" " " <"$WORK/run2.log" | cut -c1-300)"
if [ "$NM" -ge 1 ]; then pass "8a. a snapshot of the share exists"; else fail "8a. a snapshot of the share exists"; tail -8 "$WORK/run1.log" | sed 's/^/      | /'; fi
# Retention keeps one snapshot per day, so the first one is gone by now. Backup Controller's own
# report says how many unchanged files the second snapshot linked to the first one.
linked="$(sed -n 's/^ *Unchanged: *\([0-9]*\).*/\1/p' "$WORK/run2.log" | head -1)"
changed="$(sed -n 's/^ *New files: \([0-9]*\), changed: \([0-9]*\), deleted at the source: \([0-9]*\).*/\1 \/ \2 \/ \3/p' "$WORK/run2.log" | head -1)"
links="$(kx sh -c 'stat -c %h /backups/data/snapshots/*/marker.txt' 2>/dev/null | head -1)"
if [ "${linked:-0}" -ge 3 ] && [ "$changed" = "0 / 0 / 0" ]; then
  pass "8b. the second snapshot hard-links unchanged files ($linked linked, nothing copied)"
else
  fail "8b. the second snapshot hard-links unchanged files"; tail -8 "$WORK/run2.log" | sed 's/^/      | /'
fi
note "link count of the marker file in the kept snapshot: ${links:-?}"

# Runs back to back, one after the other with no pause: first on unchanged data, then with one
# file changed before each run. Every run must succeed, see exactly the change that was made
# (a mount that keeps old folder listings shows none, or fails the hard-link check) and link the rest.
echo "== 8c. back-to-back runs"
last_event() { kx sh -c 'grep -E "snapshot_failed|backup_complete" /var/log/backup-controller/events-current.jsonl | tail -1'; }
bad=0
for r in 1 2 3 4 5 6; do
  want=1
  if [ "$r" -le 2 ]; then want=0; else sx sh -c "echo 'changed $r' > /enc/data/docs/a.txt; touch -d @$((1700000000 + r * 100)) /enc/data/docs/a.txt"; fi
  kx backupctl container run-now >"$WORK/b2b.log" 2>&1
  ev="$(last_event)"
  case "$ev" in
    *'"result":"success"'*"\"changed\":$want,"*) : ;;
    *) bad=$((bad + 1)); note "run $r (wanted $want changed): $ev" ;;
  esac
  case "$ev" in *'"hardlinked":0'*) bad=$((bad + 1)); note "run $r linked nothing: $ev" ;; esac
done
[ "$bad" = 0 ] && pass "8c. six runs back to back (2 unchanged, 4 with a change) all succeed, see the change and hard-link the rest" || fail "8c. six runs back to back"

echo "== 8d. folders a job may back up"
# The remote screen applies these same edits (settings_ops); nothing is saved here.
try_add() { # SOURCE: prints BC's refusal, or "accepted"
  kx python3 -c '
import sys, yaml
from backup_controller.config import settings_ops as o
raw = yaml.safe_load(open("/etc/backup-controller/config.yaml"))
try:
    o.apply_ops(raw, [{"op": "job_add", "job": "extra", "name": "Extra", "source": sys.argv[1], "destination": "extra"}])
    print("accepted")
except o.EditError as e:
    print(e)' "$1" 2>&1
}
for dir in /var/lib/rbs /etc/backup-controller; do
  out="$(try_add "$dir")"
  case "$out" in
    *"This copy only backs up folders under /mnt/sources"* | *"That folder can't be backed up"*) pass "8d. adding a job for $dir is refused: $out" ;;
    *) fail "8d. adding a job for $dir is refused"; note "$out" ;;
  esac
done
out="$(try_add /mnt/sources/sender)"
[ "$out" = accepted ] && pass "8d. a folder under /mnt/sources is accepted" || { fail "8d. a folder under /mnt/sources is accepted"; note "$out"; }
out="$(kx backupctl doctor 2>&1)"
if printf '%s\n' "$out" | grep -q "PASS  source_folders"; then pass "8d. backupctl doctor shows source_folders fine"; else fail "8d. backupctl doctor shows source_folders fine"; printf '%s\n' "$out" | sed 's/^/      | /'; fi
[ "$(kx grep -c '^  allowed_sources:' /etc/backup-controller/config.yaml)" = 1 ] && pass "8d. the settings list the allowed folder" || fail "8d. the settings list the allowed folder"

echo "== 8e. the Keeper's log in plain words"
# Move the schedule to two minutes from now, so a real scheduled backup runs and its lines come
# through the Keeper's log.
at="$(kx python -c "
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
print((datetime.now(ZoneInfo(os.environ.get('TZ') or 'Europe/London')) + timedelta(minutes=2)).strftime('%H:%M'))")"
kx sed -i "s/^  time: .*/  time: \"$at\"/" /etc/backup-controller/config.yaml
sched_done() { local l; l="$(klog)"; case "$l" in *"The scheduled backup finished."*|*"The scheduled backup ended with problems"*) return 0;; *) return 1;; esac; }
if wait_for 240 sched_done; then pass "8e. the scheduled backup runs and the Keeper's log says so in plain words"; else fail "8e. the scheduled backup runs and the Keeper's log says so"; klog | tail -15 | sed 's/^/      | /'; fi
L="$(klog)"; [[ "$L" == *"Starting the scheduled backup."* ]] && pass "8e. the log says: Starting the scheduled backup." || fail "8e. the log says: Starting the scheduled backup."
if grep -q "Folder '[^']*': " <<<"$L"; then pass "8e. a result line names the folder"; else fail "8e. a result line names the folder"; klog | tail -12 | sed 's/^/      | /'; fi
if grep -qE "Folder f-[0-9a-f]{10}|^  f-[0-9a-f]{10}|f-[0-9a-f]{10}: ok" <<<"$L"; then fail "8e. no folder id in the log's result lines"; else pass "8e. no folder id in the log's result lines"; fi
# With under 20 GB really free on this machine, the disk is the smaller figure and the plain disk
# wording is the right one (Backup Controller picks it), so either line passes.
if grep -qE "Backup space: [0-9.]+ GB left of the 20 GB limit\. [0-9.]+ GB is always kept free\.|Backup disk space: [0-9.]+ GB free of [0-9.]+ GB\. [0-9.]+ GB is always kept free\." <<<"$L"; then pass "8e. the space line is in GB (the 20 GB limit, or the disk when it is smaller)"; else fail "8e. the space line is in GB"; klog | tail -12 | sed 's/^/      | /'; fi
if grep -qE "container: |names-endpoint listening|heal-sources|backup run:|GiB|no interrupted run" <<<"$L"; then fail "8e. no routine lines or raw words are left in the log"; grep -E "container: |names-endpoint listening|heal-sources|backup run:|GiB|no interrupted run" <<<"$L" | head -5 | sed 's/^/      | /'; else pass "8e. no routine lines or raw words are left in the log"; fi
# Every line starts with a time, except the lines Docker itself adds.
bad="$(grep -vE '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} (keeper|sender): ' <<<"$L" | grep -v '^$' | head -5)"
if [ -z "$bad" ]; then pass "8e. every line in the Keeper's log starts with a time"; else fail "8e. every line in the Keeper's log starts with a time"; printf '%s\n' "$bad" | sed 's/^/      | /'; fi
if [ "$(grep -c 'Backups may use up to 20 GB' <<<"$L")" = 1 ]; then pass "8e. the limit line appears once, for the change"; else fail "8e. the limit line appears once, for the change"; fi
note "the Keeper's log so far:"; printf '%s\n' "$L" | sed 's/^/      | /'

echo "== 8f. free-space levels: new Keepers 10/5; an older Keeper moves from 20/10 once"
klevels() { kx python -c 'import yaml
s = yaml.safe_load(open("/etc/backup-controller/config.yaml"))["storage"]
print(s["warning_free_percent"], s["critical_free_percent"])'; }
starts() { klog | grep -c "Starting the backup program"; }
STARTS_BEFORE=0 # global: wait_for has its own local n, which a helper's n would read instead
more_starts() { [ "$(starts)" -gt "$STARTS_BEFORE" ]; }
restart_keeper() { STARTS_BEFORE="$(starts)"; docker restart "$KEEPER" >/dev/null; wait_for 120 more_starts; }
[ "$(klevels)" = "10 5" ] && pass "8f. a new Keeper warns at 10% left and keeps 5% free" || fail "8f. a new Keeper's levels are 10/5 (got: $(klevels))"
kx test -f /var/lib/rbs/space-levels-10-5 && pass "8f. the one-time move is marked done on a new Keeper" || fail "8f. the one-time move is marked done on a new Keeper"
kx backupctl storage set-levels --warning 20 --critical 10 >/dev/null 2>&1
kx rm -f /var/lib/rbs/space-levels-10-5 # as a Keeper from before this release
if restart_keeper && [ "$(klevels)" = "10 5" ] && grep -q "Free-space warning now at 10% left, and 5% is kept free." <<<"$(klog)"; then
  pass "8f. an older Keeper on the old levels moves to 10/5 at its next start, and says so"
else
  fail "8f. an older Keeper moves to 10/5 (got: $(klevels))"; klog | tail -8 | sed 's/^/      | /'
fi
kx backupctl storage set-levels --warning 20 --critical 10 >/dev/null 2>&1 # the owner's own choice later
restart_keeper && [ "$(klevels)" = "20 10" ] && pass "8f. a later choice of 20/10 is kept at the next start" || fail "8f. a later choice of 20/10 is kept (got: $(klevels))"

echo "== 11. idle memory"
sleep 15
note "idle: $(docker stats --no-stream --format '{{.MemUsage}} (cpu {{.CPUPerc}})' "$KEEPER")"

echo "== 10. stop"
t0=$(date +%s)
docker stop "$KEEPER" >/dev/null 2>&1
t1=$(date +%s)
ec="$(docker inspect -f '{{.State.ExitCode}}' "$KEEPER")"
if [ $((t1 - t0)) -lt 30 ] && [ "$ec" = 0 ]; then pass "10. docker stop took $((t1 - t0)) s and exited cleanly"; else fail "10. docker stop took $((t1 - t0)) s, exit code $ec"; fi
stop_keeper

# --- scenario B: userspace WireGuard, no limit --------------------------------------------------

echo "== B. userspace WireGuard, no limit"
reset_volumes
sx wg set wg0 peer "$KPUB" remove >/dev/null 2>&1
sx sh -c "echo '$PSK' > /tmp/psk && wg set wg0 peer '$KPUB' preshared-key /tmp/psk allowed-ips 10.254.0.2/32" >/dev/null 2>&1
start_keeper -e RBS_WG_USERSPACE=1 -e KEEPER_LIMIT_GB=
if wait_for 90 keeper_ready; then pass "B. the Keeper starts"; else fail "B. the Keeper starts"; docker logs "$KEEPER" 2>&1 | tail -15 | sed 's/^/      | /'; fi
if keeper_has "tunnel is up (userspace)"; then pass "2b. wg0 up with the built-in WireGuard"; else fail "2b. wg0 up with the built-in WireGuard"; docker ps -a --filter "name=$KEEPER" --format '{{.Status}}' | sed 's/^/      | /'; klog | tail -12 | sed 's/^/      | /'; fi
if wait_for 40 handshake; then pass "2b. handshake with the stand-in (userspace)"; else fail "2b. handshake with the stand-in (userspace)"; fi
lim="$(kx sh -c "grep -cE '^ +limit:' /etc/backup-controller/config.yaml" 2>&1)"
[ "$lim" = 0 ] && pass "4b. an empty limit means no limit" || fail "4b. an empty limit means no limit"
[ "$(kx cat /mnt/sources/sender/marker.txt 2>/dev/null)" = rbs-marker ] && pass "3d. the share reads through the built-in tunnel" || fail "3d. the share reads through the built-in tunnel"
stop_keeper

# --- scenario C: speed limit (MAX_TRANSFER_SPEED_MBPS) -------------------------------------------

echo "== C. speed limit"
sx sh -c 'for n in 1 2 3; do head -c 20000000 /dev/urandom > /enc/speed$n.bin; done; chmod a+r /enc/speed*.bin'
copy_secs() { # file: seconds to read 20 MB of the share through the tunnel
  local a b
  a=$(date +%s)
  kx sh -c "cat /mnt/sources/sender/$1 > /dev/null" >/dev/null 2>&1
  b=$(date +%s)
  echo $((b - a))
}
cap_shown() { kx tc filter show dev wg0 parent ffff: 2>&1 | grep -q "rate $1"; }
no_cap() { ! kx tc qdisc show dev wg0 2>&1 | grep -q ingress; }
start_and_wait() { # speed value (may be empty)
  stop_keeper
  wait_for 90 sh -c "[ -z \"\$(docker ps -aq --filter name=$KEEPER)\" ]"
  start_keeper -e MAX_TRANSFER_SPEED_MBPS="$1"
  wait_for 90 keeper_ready && wait_for 40 handshake && wait_for 30 kx test -f /mnt/sources/sender/marker.txt
}
if start_and_wait 8; then
  if keeper_has "Incoming backups are limited to 8 Mbit/s." && cap_shown 8Mbit; then pass "C1a. 8 Mbit/s: the cap shows on wg0 and the Keeper says so"; else fail "C1a. 8 Mbit/s: the cap shows on wg0 and the Keeper says so"; kx tc qdisc show dev wg0 2>&1 | sed 's/^/      | /'; klog | grep -i limit | sed 's/^/      | /'; fi
  t=$(copy_secs speed1.bin); note "20 MB at 8 Mbit/s took $t s"
  if [ "$t" -ge 15 ] && [ "$t" -le 28 ]; then pass "C1b. a 20 MB copy at 8 Mbit/s takes 15 to 28 s"; else fail "C1b. a 20 MB copy at 8 Mbit/s takes 15 to 28 s"; fi
else
  fail "C1. the Keeper starts with a speed limit"; klog | tail -15 | sed 's/^/      | /'
fi
if start_and_wait 16; then
  if keeper_has "limited to 16 Mbit/s" && cap_shown 16Mbit; then pass "C2a. a restart with 16 shows the new rate"; else fail "C2a. a restart with 16 shows the new rate"; fi
else fail "C2a. the Keeper restarts with 16"; fi
if start_and_wait ""; then
  if keeper_has "not speed-limited" && no_cap; then pass "C2b. a restart without the setting shows no cap"; else fail "C2b. a restart without the setting shows no cap"; kx tc qdisc show dev wg0 2>&1 | sed 's/^/      | /'; fi
  t=$(copy_secs speed2.bin); note "20 MB without a limit took $t s"
  if [ "$t" -lt 10 ]; then pass "C2c. without the setting the same copy is much faster"; else fail "C2c. without the setting the same copy is much faster"; fi
else fail "C2b. the Keeper restarts without a limit"; fi
# The same cap with the built-in WireGuard (a tun device).
stop_keeper
if wait_for 90 sh -c "[ -z \"\$(docker ps -aq --filter name=$KEEPER)\" ]" && start_keeper -e RBS_WG_USERSPACE=1 -e MAX_TRANSFER_SPEED_MBPS=8 && wait_for 90 keeper_ready && wait_for 40 handshake && wait_for 30 kx test -f /mnt/sources/sender/marker.txt; then
  if keeper_has "tunnel is up (userspace)" && cap_shown 8Mbit; then pass "C4a. built-in WireGuard: the cap shows on wg0"; else fail "C4a. built-in WireGuard: the cap shows on wg0"; kx tc qdisc show dev wg0 2>&1 | sed 's/^/      | /'; fi
  t=$(copy_secs speed3.bin); note "20 MB at 8 Mbit/s (built-in WireGuard) took $t s"
  if [ "$t" -ge 12 ]; then pass "C4b. built-in WireGuard: the copy is clearly slower than unlimited"; else fail "C4b. built-in WireGuard: the copy is clearly slower than unlimited"; fi
else fail "C4. the Keeper starts with the built-in WireGuard and a limit"; klog | tail -10 | sed 's/^/      | /'; fi
stop_keeper
out="$(docker run --rm --label dev.ephemeral=true --memory 512m --cpus 1 -v "$ID-rbs:/var/lib/rbs" -e MAX_TRANSFER_SPEED_MBPS=fast "$IMG" 2>&1)"; rc=$?
out="$(printf '%s\n' "$out" | grep -v ': Starting Remote Backup Share ')"
if [ "$rc" = 2 ] && [ "$out" = "MAX_TRANSFER_SPEED_MBPS must be a whole number of megabits per second, such as 20, or empty for no limit." ]; then pass "C3. a bad speed stops with the plain message"; else fail "C3. a bad speed stops with the plain message"; note "$rc $out"; fi

echo "== bad limit"
out="$(docker run --rm --label dev.ephemeral=true --memory 512m --cpus 1 -v "$ID-rbs:/var/lib/rbs" -e KEEPER_LIMIT_GB=lots "$IMG" 2>&1)"; rc=$?
if [ "$rc" = 2 ] && printf '%s' "$out" | grep -q 'whole number'; then pass "4c. a bad limit stops with a plain message"; else fail "4c. a bad limit stops with a plain message"; note "$rc $out"; fi

echo
echo "TOTAL: $PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
