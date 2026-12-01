#!/usr/bin/env bash
# Integration test for one backup job per folder (0.1.10): a real Sender with several folders
# mapped into /data, and real Keepers. Throw-away containers on one Docker network, nothing
# published; all removed on exit.
#   1. gocryptfs with several bind mounts (names and bytes are stable, a new folder changes nothing)
#   2. two Keepers get one job per folder, the owner's change on the Keeper is kept
#   3. a Keeper with the old single job switches over and keeps /backups/sender
#   4. a new folder and a renamed folder; the folder list is refused for others
#   5. a backup of one folder is restored with `rbs-sender restore --name`
# Not covered here: the skip list (a later step) and a lowered copy count on the remote screen
# (Backup Controller's own menu; by hand).
# usage: scripts/integration-folders.sh   (builds the images first if they are missing)
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ID="rbsfld$$"
source "$REPO/scripts/integration-lib.sh"

FOPTS=(--cap-add SYS_ADMIN --device /dev/fuse)
[ "$(cat /sys/module/apparmor/parameters/enabled 2>/dev/null)" = "Y" ] && FOPTS+=(--security-opt apparmor=unconfined)
KENV=(-e RBS_TEST_FOLDERS_SECONDS=15)

# The folders as the owner maps them: images, docs (own volumes, mounted into /data) next to a
# base folder that holds a hidden folder and one loose file.
sender_run() { # [extra docker options...]
  docker rm -f "$SENDER" >/dev/null 2>&1
  docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" --restart unless-stopped \
    -e SENDER_ENDPOINT="$SENDER:51820" -e TZ=Europe/Berlin -e RBS_TEST_FOLDER_SCAN_SECONDS=10 \
    -v "$ID-base:/data:ro" -v "$ID-img:/data/images:ro" -v "$ID-docs:/data/docs:ro" \
    -v "$ID-app:/appdata" "$@" "$SIMG" >/dev/null
}
view_sig() { # names and content hashes of the whole view, one line each
  sx sh -c 'cd /enc && find . -type f | sort | while read f; do echo "$f $(sha256sum "$f" | cut -c1-16)"; done'
}
sender_listed() { sx sh -c 'test -s /appdata/folders.json' && sx cat /appdata/folders.json | grep -q "$1"; }
enc_of() { sx python -c "import json,sys;print([f['enc'] for f in json.load(open('/appdata/folders.json'))['folders'] if f['name']==sys.argv[1]][0])" "$1"; }
cfg() { # keeper-letter python-expression on the settings (as `c`)
  kx "$1" python -c "import yaml; c = yaml.safe_load(open('/etc/backup-controller/config.yaml')); print($2)"
}
jobs_of() { cfg "$1" "' '.join(sorted(c['jobs']))"; }
unhold() {
  printf "yes\n" | docker exec -i "$(kname "$1")" backupctl resume --all >/dev/null 2>&1
  sleep 8
}
start_keeper() { # letter: start and wait until it hands over to the backup program
  run_keeper "$1" "${KENV[@]}"
  wait_for 90 sh -c "docker logs $(kname "$1") 2>&1 | grep -q 'Starting the backup program'"
}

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
for v in base img docs more app; do docker volume create "$ID-$v" >/dev/null; done
tool -v "$ID-base:/data" -v "$ID-img:/i" -v "$ID-docs:/d" -v "$ID-more:/m" --entrypoint sh "$SIMG" -c '
mkdir -p /data/images /data/docs /data/more /data/.hidden-stuff /data/renameme/sub
echo loose > /data/loose.txt; echo secret > /data/.hidden-stuff/s.txt; echo r > /data/renameme/sub/r.txt
for i in 1 2 3; do head -c 30000 /dev/urandom > /i/photo$i.jpg; done; echo "a note" > /i/note.txt
mkdir /d/deep; echo "doc one" > /d/one.txt; echo "doc two" > /d/deep/two.txt
echo "more files" > /m/m.txt'
init_keys app
sender_run
wait_for 90 sender_ready && pass "0b. the Sender starts with images and docs mapped into /data" || { fail "0b. the Sender starts"; docker logs "$SENDER" 2>&1 | tail -15; exit 1; }
SENDER_IP="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$SENDER")"

# --- 1. gocryptfs with several bind mounts ----------------------------------------------------

echo "== 1. gocryptfs with several bind mounts"
S1="$(view_sig)"
[ "$(echo "$S1" | grep -c 'jpg\|.')" -gt 0 ] && [ "$(sx sh -c 'ls /enc | grep -vc "^gocryptfs.diriv$"')" = 6 ] && pass "1a. the view shows the base folder's entries and both mounted folders (6 top entries)" || fail "1a. the view shows all folders"
[ "$(echo "$S1" | wc -l)" -ge 8 ] && pass "1b. the mounted folders' files are in the view ($(echo "$S1" | wc -l) files)" || fail "1b. the mounted folders' files are in the view"
sender_run; wait_for 90 sender_ready
S2="$(view_sig)"
[ "$S1" = "$S2" ] && pass "1c. after the container is created again every name and every byte is the same" || fail "1c. names and bytes are stable across a re-create"
sender_run -v "$ID-more:/data/more:ro"; wait_for 90 sender_ready
S3="$(view_sig)"
[ -z "$(comm -23 <(echo "$S1" | sort) <(echo "$S3" | sort))" ] && [ "$(echo "$S3" | wc -l)" -gt "$(echo "$S1" | wc -l)" ] && pass "1d. mapping one more folder adds names and changes none of the existing ones" || fail "1d. a new folder changes nothing else"
sx sh -c 'mount | grep -c " /enc "' | grep -qx 1 && ! sx sh -c 'ps aux' | grep -q -- "-one-file-system" && pass "1e. -one-file-system is not used" || fail "1e. -one-file-system is not used"
wait_for 60 sender_listed images
[ "$(sx python -c 'import json;print(len(json.load(open("/appdata/folders.json"))["folders"]))')" = 4 ] && pass "1f. the Sender lists 4 folders to back up (images, docs, more, renameme); hidden and loose files are not jobs" || { fail "1f. the Sender's folder list"; sx cat /appdata/folders.json | head -20; }

# --- 2. two Keepers -----------------------------------------------------------------------------

echo "== 2. Keepers A and B"
for k in A B; do
  code="$(invite "$k")"; pair "$k" "$code"
  [ "$PAIR_RC" = 0 ] && pass "2a. Keeper $k pairs" || { fail "2a. Keeper $k pairs"; echo "$PAIR_OUT" | tail -8 | sed 's/^/      | /'; }
done
start_keeper A && start_keeper B || fail "2b. the Keepers start"
IMG_ENC="$(enc_of images)"
for k in A B; do
  expect="$(for n in images docs more renameme; do jid "$(enc_of "$n")"; echo; done | sort | grep . | tr '\n' ' ' | sed 's/ $//')"
  [ "$(jobs_of $k)" = "$expect" ] && pass "2c. Keeper $k has one job for each of the 4 folders and no 'sender' job" || { fail "2c. Keeper $k has the 4 folder jobs"; note "got: $(jobs_of $k)"; note "want: $expect"; docker logs "$(kname $k)" 2>&1 | grep -i "folder\|job\|Backup Controller" | tail -5 | sed 's/^/      | /'; }
done
[ "$(cfg A "c['jobs']['$(jid "$IMG_ENC")']['display_name']")" = images ] && [ "$(cfg A "c['jobs']['$(jid "$IMG_ENC")']['mode']")" = snapshot ] && [ "$(cfg A "c['jobs']['$(jid "$IMG_ENC")']['retention']")" = "{'daily': 7, 'weekly': 4, 'monthly': 12}" ] && pass "2d. the job is named images, with snapshot and 7/4/12" || fail "2d. job name and default rules"
[ "$(cfg A "c['jobs']['$(jid "$IMG_ENC")']['source']")" = "/mnt/sources/sender/$IMG_ENC" ] && pass "2e. the job's source keeps the encrypted name" || fail "2e. the job's source keeps the encrypted name"
sx nft list table inet rbs | grep 7481 | grep -q "10.254.0.2, 10.254.0.3" && pass "2f. the Sender's firewall opens 7481 for the two paired Keepers only" || { fail "2f. firewall for 7481"; sx nft list table inet rbs | grep 7481; }
kx A sh -c 'nft list ruleset | grep -q "dport 7481"' && pass "2g. the Keeper's firewall lets 7481 out to the Sender" || fail "2g. the Keeper's firewall lets 7481 out"
# The owner lowers the copies kept for images on Keeper A (what the remote screen does): it stays.
kx A python - <<PY
import yaml
p = "/etc/backup-controller/config.yaml"
c = yaml.safe_load(open(p))
j = c["jobs"]["$(jid "$IMG_ENC")"]
j["retention"] = {"daily": 2, "weekly": 0, "monthly": 0}
j["display_name"] = "Holiday photos"
open(p, "w").write(yaml.safe_dump(c, sort_keys=False))
PY
sleep 40
[ "$(cfg A "c['jobs']['$(jid "$IMG_ENC")']['retention']['daily']")" = 2 ] && [ "$(cfg A "c['jobs']['$(jid "$IMG_ENC")']['display_name']")" = "Holiday photos" ] && pass "2h. a change made on the Keeper (copies kept, name) is not undone by the next folder check" || fail "2h. the owner's change is kept"
docker logs "$(kname A)" 2>&1 | grep -q "Backup jobs: added a backup job for 'images'" && pass "2i. the log says in plain words that the jobs were added" || fail "2i. the log says the jobs were added"

# --- 3. a Keeper with the old single job --------------------------------------------------------

echo "== 3. the switch from the old single job"
code="$(invite C)"; pair C "$code"
[ "$PAIR_RC" = 0 ] && pass "3a. Keeper C pairs" || fail "3a. Keeper C pairs"
tool -v "$ID-kC-cfg:/etc/backup-controller" -v "$ID-kC-backups:/backups" -v "$ID-kC-rbs:/var/lib/rbs" --entrypoint python "$KIMG" -c '
import yaml, os
p = "/etc/backup-controller/config.yaml"
c = yaml.safe_load(open(p))
c["jobs"] = {"sender": {"enabled": True, "display_name": "Sender", "source": "/mnt/sources/sender",
             "destination": "sender", "mode": "snapshot", "retention": {"daily": 7, "weekly": 4, "monthly": 12}}}
yaml.safe_dump(c, open(p, "w"), sort_keys=False)
os.makedirs("/backups/sender/snapshots/2026-01-01_000000", exist_ok=True)
open("/backups/sender/snapshots/2026-01-01_000000/old.bin", "w").write("old backup")
for n in ("folders-applied.json", "folders-seed.json"):
    if os.path.exists("/var/lib/rbs/" + n): os.remove("/var/lib/rbs/" + n)'
start_keeper C
[ "$(jobs_of C | tr ' ' '\n' | grep -c '^f-')" = 4 ] && ! jobs_of C | grep -qw sender && pass "3b. C now has the 4 folder jobs and the old 'sender' job is gone" || { fail "3b. C switched to folder jobs"; note "$(jobs_of C)"; }
[ "$(tool -v "$ID-kC-backups:/backups:ro" --entrypoint cat "$KIMG" /backups/sender/snapshots/2026-01-01_000000/old.bin)" = "old backup" ] && pass "3c. the old backups in /backups/sender are kept" || fail "3c. the old backups are kept"
docker logs "$(kname C)" 2>&1 | grep -q "removed the old single backup job (its backups are kept)" && pass "3d. the log says the old job was taken out and its backups kept" || fail "3d. the log says so"
docker rm -f "$(kname C)" >/dev/null 2>&1

# --- 4. a new folder, a renamed folder, a refused address ---------------------------------------

echo "== 4. changes in /data"
unhold A
tool -v "$ID-base:/data" --entrypoint sh "$SIMG" -c 'mv /data/renameme /data/renamed && mkdir -p /data/brandnew && echo n > /data/brandnew/n.txt'
wait_for 60 sender_listed renamed && pass "4a. the Sender notices the renamed folder and the new one" || fail "4a. the Sender notices the changes"
sx python -c '
import json
d = json.load(open("/appdata/folders.json"))
g = [x for x in d["gone"] if x["name"] == "renameme"]
assert g and g[0]["renamed_to"] == "renamed", d["gone"]' && pass "4b. it knows 'renameme' became 'renamed' (same inode)" || fail "4b. the rename is told by the inode"
wait_for 90 sh -c "docker exec $(kname A) grep -q brandnew /etc/backup-controller/config.yaml" && pass "4c. Keeper A adds jobs for 'renamed' and 'brandnew' by itself" || fail "4c. Keeper A adds the jobs"
[ "$(jobs_of A | wc -w)" = 6 ] && pass "4d. the old job for 'renameme' stays (6 jobs; the Keeper never removes a folder job)" || { fail "4d. old job stays"; note "$(jobs_of A)"; }
# 7481 answers only paired Keepers: from the Sender's own address (not a Keeper) it says 403.
[ "$(sx python -c '
import urllib.request, urllib.error
try:
    urllib.request.urlopen("http://10.254.0.1:7481/v1/folders", timeout=5)
    print(200)
except urllib.error.HTTPError as e:
    print(e.code)')" = 403 ] && pass "4e. an address that is not a paired Keeper is refused (403)" || fail "4e. another address is refused"
[ "$(kx A python -c '
import urllib.request, json
d = json.load(urllib.request.urlopen("http://10.254.0.1:7481/v1/folders", timeout=5))
print(d["format"], len(d["folders"]))')" = "1 5" ] && pass "4f. a paired Keeper gets the list through the tunnel" || fail "4f. a paired Keeper gets the list"
sx nft list table inet rbs | grep 7481 | grep -q "10.254.0.9" && fail "4g. only paired addresses are in the 7481 rule" || pass "4g. only paired addresses are in the 7481 rule"

# --- 5. restore one folder ----------------------------------------------------------------------

echo "== 5. restore one folder"
unhold A
IMG_JOB="$(jid "$IMG_ENC")"
kx A backupctl run "$IMG_JOB" >"$WORK/run.log" 2>&1; rc=$?
snap="$(kx A sh -c "ls -1 /backups/$IMG_ENC/snapshots | grep -v latest | sort | tail -1" | tr -d '\r')"
[ "$rc" = 0 ] && [[ "$snap" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}$ ]] && pass "5a. images is backed up on its own ($snap)" || { fail "5a. images is backed up"; tail -8 "$WORK/run.log" | sed 's/^/      | /'; }
for v in locked restored; do docker volume create "$ID-$v" >/dev/null; done
mkdir -p "$WORK/kit"
tool -v "$ID-app:/appdata:ro" -v "$WORK/kit:/kit" --entrypoint sh "$SIMG" -c 'cp /appdata/gocryptfs.conf /kit/ && cp /appdata/gocryptfs.pass /kit/password.txt'
tool -v "$ID-kA-backups:/backups:ro" -v "$ID-locked:/locked" --entrypoint sh "$SIMG" -c "cp -a /backups/$IMG_ENC/snapshots/$snap/. /locked/"
out="$(timeout 300 docker run --rm "${LIMITS[@]}" "${FOPTS[@]}" -v "$ID-locked:/locked:ro" -v "$WORK/kit:/kit:ro" -v "$ID-restored:/restored" "$SIMG" restore --name images 2>&1)"; rc=$?
[ "$rc" = 0 ] && echo "$out" | grep -q "Restore finished" && pass "5b. the folder's dated copy unlocks on its own with the kit and restores into /restored/images" || { fail "5b. restore of one folder"; echo "$out" | tail -8 | sed 's/^/      | /'; }
a="$(tool -v "$ID-img:/r:ro" --entrypoint sh "$SIMG" -c 'cd /r && find . -type f -exec sha256sum {} + | sort')"
b="$(tool -v "$ID-restored:/r:ro" --entrypoint sh "$SIMG" -c 'cd /r/images && find . -type f -exec sha256sum {} + | sort')"
[ -n "$a" ] && [ "$a" = "$b" ] && pass "5c. the restored files are the same as the original images folder" || fail "5c. restored files match"

echo
echo "folders: $PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
