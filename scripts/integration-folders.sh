#!/usr/bin/env bash
# Integration test for one backup job per folder (0.1.10): a real Sender with several folders
# mapped into /data, and real Keepers. Throw-away containers on one Docker network, nothing
# published; all removed on exit.
#   1. gocryptfs with several bind mounts (names and bytes are stable, a new folder changes nothing)
#   2. two Keepers get one job per folder, the owner's change on the Keeper is kept
#   3. a Keeper with the old single job switches over and keeps /backups/sender
#   4. a new folder and a renamed folder; the folder list is refused for others
#   5. a backup of one folder is restored with `rbs-sender restore --name`
#   6. the master skip list (0.1.12): defaults, a change on the web page waits while a Keeper has a
#      file open, the view is opened again, and the Keepers' shares recover by themselves
# Not covered here: a lowered copy count on the remote screen (Backup Controller's own menu; by hand).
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
    -e SENDER_PASSWORD=skip-test-password -e RBS_TEST_SKIP_SECONDS=5 \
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
view_plain() { # the plain names of the files in one folder of the view, decrypted by the view itself
  sx python - "$1" <<'PY'
import os, sys
from rbs.sender import web_stops
root = "/enc/" + sys.argv[1]
names = []
with web_stops.Decryptor() as dec:
    for here, _dirs, files in os.walk(root):
        for f in files:
            if not f.startswith("gocryptfs."):
                rel = os.path.relpath(os.path.join(here, f), "/enc")
                names.append((dec.decrypt(rel) or "?").split("/", 1)[-1])
print(" ".join(sorted(names)))
PY
}
log_has() { # container text [seconds]: wait until the container's log has the text (read into a file first:
  # with pipefail, "docker logs | grep -q" fails when grep stops reading early)
  local c="$1" t="$2" n="${3:-60}" f="$WORK/log-has.txt"
  for _ in $(seq "$n"); do
    docker logs "$c" >"$f" 2>&1
    grep -qF -- "$t" "$f" && return 0
    sleep 1
  done
  return 1
}
skipweb() { # get | working | working-defaults | set TEXT | defaults | folder ID : skip pages through the web login
  sx python - "$@" <<'PY'
import http.cookiejar, re, sys, urllib.error, urllib.parse, urllib.request
base = "http://127.0.0.1:8080"
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def go(path, form=None):
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    try:
        reply = opener.open(base + path, data, timeout=30)
        return reply.status, reply.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()
go("/login", {"password": "skip-test-password"})
status, page = go("/skip")
token = re.search(r'name="token" value="([^"]+)"', page)[1]
if sys.argv[1] == "set":
    status, page = go("/skip", {"skip": sys.argv[2], "token": token})
elif sys.argv[1] == "defaults":
    _, confirmation = go("/skip", {"token": token, "edit": "defaults"})
    assert "Keep my list" in confirmation
    token = re.search(r'name="token" value="([^"]+)"', confirmation)[1]
    status, page = go("/skip/defaults", {"token": token, "confirm": "yes"})
elif sys.argv[1] == "working":
    status, page = go("/working")
elif sys.argv[1] == "working-defaults":
    status, page = go("/working?done=defaults")
elif sys.argv[1] == "folder":
    path = "/files/skip/" + sys.argv[2]
    assert go("/files/skip/images")[0] == 404
    assert go(path, {"skip": "*.txt"})[0] == 403
    assert go(path, {"token": token, "skip": "**"})[0] == 400
    _, refused = go(path, {"token": token, "skip": "!keep.txt"})
    assert "Lines can&#x27;t start with !" in refused
    assert "Files to skip for all folders" in go("/files")[1]
    status, page = go(path)
    pattern = "rbs-folder-skip-test-*.tmp"
    saved, feedback = go(path, {"token": token, "skip": pattern})
    assert saved == 200 and ("Waiting to apply your lists." in feedback or "Saved." in feedback)
    assert pattern in go(path)[1]
    assert go(path, {"token": token, "skip": ""})[0] == 200
    assert pattern not in go(path)[1]
print(status)
print(page)
PY
}
keeper_view() { # keeper-letter folder-enc-name: the encrypted names the Keeper's share shows, one line
  kx "$1" sh -c "ls -1 /mnt/sources/sender/$2 2>&1 | grep -v '^gocryptfs' | sort | tr '\n' ' '"
}
newest_files() { # keeper-letter folder-enc-name: the encrypted names in the newest dated backup, one line
  kx "$1" sh -c "d=/backups/$2/snapshots/\$(ls -1 /backups/$2/snapshots | grep -v latest | sort | tail -1); ls -1 \$d | grep -v '^gocryptfs' | sort | tr '\\n' ' '"
}
in_sync() { [ "$(keeper_view "$1" "$2")" = "$(sender_view "$2")" ]; }
sender_view() { sx sh -c "ls -1 /enc/$1 | grep -v '^gocryptfs' | sort | tr '\n' ' '"; }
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
log_has "$(kname A)" "Backup jobs: added a backup job for 'images'" && pass "2i. the log says in plain words that the jobs were added" || fail "2i. the log says the jobs were added"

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
log_has "$(kname C)" "removed the old single backup job (its backups are kept)" && pass "3d. the log says the old job was taken out and its backups kept" || fail "3d. the log says so"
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

# --- 6. the master skip list -------------------------------------------------------------------

echo "== 6. the master skip list"
tool -v "$ID-img:/i" --entrypoint sh "$SIMG" -c 'echo junk > /i/Thumbs.db; echo junk > /i/x.tmp; echo normal > /i/keep.txt'
NORMAL="keep.txt note.txt photo1.jpg photo2.jpg photo3.jpg"
[ "$(view_plain "$IMG_ENC")" = "$NORMAL" ] && pass "6a. the defaults leave Thumbs.db and x.tmp out of the view and keep a normal file" || { fail "6a. the defaults apply"; note "got: $(view_plain "$IMG_ENC")"; }
sx sh -c 'test ! -e /appdata/skip.txt' && pass "6b. no list was ever saved, so this is the built-in defaults (as on an install from before)" || fail "6b. no saved list yet"
unhold A
kx A backupctl run "$IMG_JOB" >"$WORK/run.log" 2>&1
[ "$(newest_files A "$IMG_ENC" | wc -w)" = 5 ] && pass "6c. Keeper A's newest backup has the 5 normal files and neither junk file" || { fail "6c. the junk is not in the Keeper's backup"; newest_files A "$IMG_ENC"; }
out="$(skipweb get)"
[ "${out%%$'\n'*}" = 200 ] && grep -q "Files to skip" <<<"$out" && grep -q "Thumbs.db" <<<"$out" && grep -q '\\#recycle' <<<"$out" && grep -q "Restore the defaults" <<<"$out" && grep -q "look deleted to the Keepers, so a safety stop may ask you to approve" <<<"$out" && pass "6d. the page lists the defaults, has the Restore button and the safety-stop warning" || fail "6d. the Files to skip page"
# A Keeper has a file open: a change waits.
kx A sh -c "nohup tail -f /mnt/sources/sender/$IMG_ENC/\$(ls /mnt/sources/sender/$IMG_ENC | grep -v '^gocryptfs' | head -1) >/dev/null 2>&1 &"
sleep 3
SMBD_BEFORE="$(sx pgrep -o smbd | tr -d '\r')"
VIEW_BEFORE="$(sx pgrep -o gocryptfs | tr -d '\r')"
out="$(skipweb set $'*.tmp\nkeep.txt\n# a note\n')"
[ "${out%%$'\n'*}" = 200 ] && grep -q "Waiting to apply your lists\." <<<"$out" && pass "6e. saving a change shows Waiting to apply" || { fail "6e. Waiting to apply is shown"; echo "${out%%$'\n'*}"; }
sleep 25
[ "$(sx pgrep -o gocryptfs | tr -d '\r')" = "$VIEW_BEFORE" ] && [ "$(view_plain "$IMG_ENC")" = "$NORMAL" ] && out="$(skipweb working)" && grep -q "Waiting to apply your lists\." <<<"$out" && pass "6f. while a Keeper has a file open the view is not touched and the page keeps waiting" || fail "6f. a change waits for open files"
kx A pkill tail
wait_for 90 sh -c "docker logs $SENDER 2>&1 | grep -q 'open again with the new list'" && pass "6g. once the file is closed the Sender opens its view again" || fail "6g. the view is opened again"
sleep 3
view_is_new() { [ "$(view_plain "$IMG_ENC")" = "Thumbs.db note.txt photo1.jpg photo2.jpg photo3.jpg" ]; }
wait_for 30 view_is_new && pass "6h. the control socket works after the remount and the view follows the new list (Thumbs.db back, keep.txt and x.tmp out)" || { fail "6h. the view follows the new list"; note "got: $(view_plain "$IMG_ENC")"; }
out="$(skipweb working)"; [ "${out%%$'\n'*}" = 200 ] && grep -q "Saved\." <<<"$out" && ! grep -q "Waiting to apply your lists\." <<<"$out" && pass "6i. the editor confirms the change was applied" || fail "6i. the editor confirms the change was applied"
tool -v "$ID-base:/data" --entrypoint sh "$SIMG" -c 'mkdir -p /data/afterskip && echo a > /data/afterskip/a.txt'
wait_for 60 sender_listed afterskip && pass "6j. the folder scan works after the remount (a new folder is found)" || fail "6j. the folder scan works after the remount"
[ "$(sx pgrep -o smbd | tr -d '\r')" != "$SMBD_BEFORE" ] && pass "6k. Samba was started again for the new view" || fail "6k. Samba was started again"
still_up() { local n l; n="$(docker inspect -f '{{.RestartCount}}' "$SENDER")"; l="$(docker logs "$SENDER" 2>&1)"; [ "$n" = 0 ] && ! grep -q "sender: Stopping." <<<"$l"; }
still_up && pass "6k2. applying the list did not stop or restart the Sender" || fail "6k2. the Sender kept running while the list was applied"
# The Keepers' shares: they must show the new view by themselves (stale or not), without any help.
for k in A B; do
  wait_for 120 in_sync "$k" "$IMG_ENC" && pass "6l. Keeper $k's share shows the new view again by itself" || { fail "6l. Keeper $k's share recovers"; note "$(keeper_view $k "$IMG_ENC")"; docker logs "$(kname $k)" 2>&1 | tail -5 | sed 's/^/      | /'; }
done
for k in A B; do
  note "Keeper $k: $(docker logs "$(kname $k)" 2>&1 | grep -c 'share is being opened again') time(s) the log said the share was opened again"
done
unhold A
kx A backupctl run "$IMG_JOB" >"$WORK/run.log" 2>&1
[ "$(newest_files A "$IMG_ENC")" = "$(sender_view "$IMG_ENC")" ] && pass "6m. the next backup follows the new list" || { fail "6m. the next backup follows the new list"; tail -5 "$WORK/run.log" | sed 's/^/      | /'; }
out="$(skipweb defaults)"
[ "${out%%$'\n'*}" = 200 ] && grep -q -e "The defaults are back" -e "Waiting to apply your lists\." <<<"$out" && sx sh -c 'test ! -e /appdata/skip.txt' && pass "6n. Restore the defaults removes the saved list" || fail "6n. Restore the defaults"
wait_for 90 sh -c "docker logs $SENDER 2>&1 | grep -c 'open again with the new list' | grep -qx 2"; sleep 3
[ "$(view_plain "$IMG_ENC")" = "$NORMAL" ] && pass "6o. after the defaults are back the view skips Thumbs.db and x.tmp again" || { fail "6o. defaults applied again"; note "got: $(view_plain "$IMG_ENC")"; }
out="$(skipweb working-defaults)"
grep -q "The defaults are back" <<<"$out" && pass "6o1. the page confirms the defaults are applied" || fail "6o1. the defaults confirmation"
still_up && pass "6o2. the second change did not stop or restart the Sender either" || fail "6o2. the Sender kept running on the second change"
wait_for 120 in_sync A "$IMG_ENC" && pass "6p. Keeper A's share recovers a second time" || fail "6p. Keeper A's share recovers a second time"
out="$(skipweb set $'ok\nbad\x01line\n')"
[ "${out%%$'\n'*}" = 400 ] && grep -q "Line 2 has a character" <<<"$out" && sx sh -c 'test ! -e /appdata/skip.txt' && pass "6q. a list with a bad character is refused and nothing is saved" || fail "6q. a bad list is refused"

if out="$(skipweb folder "$IMG_JOB")" && [ "${out%%$'\n'*}" = 200 ] &&
   grep -q '<h1>Files to skip in images</h1>' <<<"$out" &&
   grep -q 'Shared list (applies to every folder)' <<<"$out" &&
   grep -q 'Also skip in images (at most 200 lines)' <<<"$out"; then
  pass "6r. the folder skip page shows the shared list and checks ids, CSRF and bad patterns"
else
  fail "6r. the folder skip page"
fi

# --- 6b. a new folder reaches the Keepers ------------------------------------------------------

echo "== 6b. a new folder reaches the Keepers"
has_job() { # keeper-letter folder-name: the Keeper has a job for the folder (named by the Sender's list)
  local e; e="$(enc_of "$2" 2>/dev/null)" && [ -n "$e" ] && cfg "$1" "'$(jid "$e")' in c['jobs']" | grep -q True
}
# (a) a folder added to /data while the Sender runs
tool -v "$ID-base:/data" --entrypoint sh "$SIMG" -c 'mkdir -p /data/addrun && echo a > /data/addrun/a.txt'
wait_for 90 sender_listed addrun
wait_for 120 has_job A addrun && wait_for 60 has_job B addrun && pass "8a. a folder added while the Sender runs gets a job on both Keepers" || { fail "8a. a folder added while running"; docker logs "$(kname A)" 2>&1 | tail -5 | sed 's/^/      | /'; }
# (b) a folder added together with a new skip list (the view is opened again)
SMBD_B="$(sx pgrep -o smbd | tr -d '\r')"
SMBD_ALL="$(sx pgrep smbd | tr -d '\r' | tr '\n' ' ')"
tool -v "$ID-base:/data" --entrypoint sh "$SIMG" -c 'mkdir -p /data/addskip && echo a > /data/addskip/a.txt'
skipweb set $'*.tmp\n# second\n' >/dev/null
wait_for 90 sh -c "[ \"\$(docker exec $SENDER pgrep -o smbd | tr -d '\r')\" != \"$SMBD_B\" ]"
wait_for 90 sender_listed addskip
wait_for 150 has_job A addskip && wait_for 60 has_job B addskip && pass "8b. a folder added with a new skip list gets a job on both Keepers" || { fail "8b. a folder added with a skip list change"; docker logs "$(kname A)" 2>&1 | tail -5 | sed 's/^/      | /'; }
old_left() { local p; for p in $SMBD_ALL; do sx sh -c "kill -0 $p 2>/dev/null && ! grep -q '^State:.Z' /proc/$p/status" && return 0; done; return 1; }
old_left && fail "8b2. a Samba process from before the remount is still running" || pass "8b2. no Samba process from before the remount is left"
# (c) the container is created again with one more folder mapped
docker volume create "$ID-extra" >/dev/null
tool -v "$ID-extra:/x" -v "$ID-base:/data" --entrypoint sh "$SIMG" -c 'echo e > /x/e.txt; mkdir -p /data/extra'
sender_run -v "$ID-more:/data/more:ro" -v "$ID-extra:/data/extra:ro"
wait_for 90 sender_ready
wait_for 90 sender_listed extra
wait_for 180 has_job A extra && wait_for 60 has_job B extra && pass "8c. a folder mapped in a re-created Sender gets a job on both Keepers" || { fail "8c. a folder in a re-created Sender"; docker logs "$(kname A)" 2>&1 | tail -8 | sed 's/^/      | /'; }

# --- 7. folder lists in the real encrypted view -----------------------------------------------

echo "== 7. folder lists"
if docker run --rm -i "${LIMITS[@]}" "${FOPTS[@]}" --entrypoint python "$SIMG" - <<'PYTEST'
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from rbs import state as st
from rbs.sender import folders, render, skip, start, web_stops


@contextmanager
def view(app):
    before = time.monotonic()
    child = start.mount_view(app, skip.effective(app))
    mount_ms = (time.monotonic() - before) * 1000
    try:
        yield mount_ms
    finally:
        subprocess.run(["fusermount3", "-u", render.ENC_DIR], check=True)
        child.wait(timeout=10)


def plain_files():
    enc = Path(render.ENC_DIR)
    files = set()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(5)
        conn.connect(str(web_stops.SOCKET))
        with conn.makefile("rwb") as stream:
            for path in enc.rglob("*"):
                if path.is_file() and not path.name.startswith("gocryptfs."):
                    request = {"DecryptPath": str(path.relative_to(enc))}
                    stream.write(json.dumps(request).encode() + b"\n")
                    stream.flush()
                    result = json.loads(stream.readline())
                    assert result["ErrNo"] == 0, result
                    files.add(result["Result"])
    return files


def check_files(actual, expected, problems, stage):
    if actual != expected:
        problems.append(
            f"{stage}: wrongly skipped {sorted(expected - actual)!r}; "
            f"wrongly kept {sorted(actual - expected)!r}"
        )


with tempfile.TemporaryDirectory() as work:
    app = Path(work) / "settings"
    app.mkdir()
    data = Path(work) / "data"
    data.mkdir()
    render.DATA_DIR = str(data)
    render.ENC_DIR = str(Path(work) / "view")
    skip.EXCLUDE_FILE = Path(work) / "exclude.txt"
    web_stops.SOCKET = Path(work) / "view.sock"
    start.init_view(app)
    failures = []
    for name, sibling in (
        ("a+b", "aab"), ("a|b", "a"), ("a^b", "ab"), ("s$", "s"),
        ("q?", "qx"), ("x[1]", "x1"), ("a b", "ab"), ("x#y", "xy"),
        ("x!y", "xy"), (r"a\b", "ab"), ("end ", "end"), ("Photos", "Photos2"),
    ):
        files = {
            "skip.txt", "deep/skip.txt", "deep/cache/item", "deep/keep.txt",
            "root.txt", "deep/root.txt", "deep/#skip",
        }
        for folder in (name, sibling):
            for file in files:
                path = data / folder / file
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
        problems = []
        supported = name != "q?"
        if skip.folder_name_supported(name) != supported:
            problems.append(f"folder name check should return {supported}")
        sibling_files = {f"{sibling}/{file}" for file in files}
        folder_files = {f"{name}/{file}" for file in files}
        expected = sibling_files | {f"{name}/deep/keep.txt", f"{name}/deep/root.txt"}
        try:
            if supported:
                skip.save_folder(app, name, "skip.txt\ncache/\n/root.txt\n\\#skip")
            else:
                try:
                    skip.save_folder(app, name, "skip.txt")
                except st.StateError as exc:
                    if str(exc) != skip.UNSUPPORTED_NAME:
                        problems.append(f"saving failed for the wrong reason: {exc}")
                else:
                    problems.append("saving an unsupported folder list succeeded")
                expected = sibling_files | folder_files
            with view(app):
                check_files(plain_files(), expected, problems, "folder list")
            if name == "Photos" and supported:
                skip.save(app, name)
                with view(app):
                    check_files(plain_files(), sibling_files, problems, "shared list")
                skip.reset(app)
                assert skip.load_folders(app)[name], "reset removed the folder list"
                (data / name).rename(data / "Renamed")
                assert set(skip.orphan_lists(app).values()) == {name}, "list is not orphaned"
                assert "/Photos/**/skip.txt" in skip.effective(app), "orphan pattern was lost"
                (data / "Renamed").rename(data / name)
                assert skip.orphan_lists(app) == {}, "restored folder still has an orphan list"
                with view(app):
                    check_files(plain_files(), expected, problems, "restored folder")
        except Exception as exc:
            problems.append(f"{type(exc).__name__}: {exc}")
        finally:
            skip.reset(app)
            (app / skip.FOLDERS_FILE).unlink(missing_ok=True)
            for folder in (name, sibling, "Renamed"):
                path = data / folder
                if path.is_dir():
                    shutil.rmtree(path)
        if problems:
            failures.append(f"{name!r} beside {sibling!r}: " + "\n    ".join(problems))
        else:
            print(f"Checked {name!r} and {sibling!r}.")

    if failures:
        for failure in failures:
            print(f"Failed {failure}", flush=True)
        raise SystemExit(1)

    for number in range(5):
        folder = data / f"timing{number}"
        folder.mkdir()
        for index in range(100):
            (folder / f"keep{index}").touch()

    def timing():
        with view(app) as mount_ms:
            with web_stops.Decryptor(web_stops.SOCKET) as dec:
                scan = folders.scan(render.ENC_DIR, render.DATA_DIR, dec.decrypt)
            assert len(scan.folders) == 5
            before = time.monotonic()
            for _ in range(10):
                for folder in scan.folders:
                    with os.scandir(Path(render.ENC_DIR) / folder.enc) as entries:
                        files = [entry for entry in entries if entry.name != folders.DIRIV]
                        assert len(files) == 100
                        for entry in files:
                            os.stat(entry.path)
            lookup_ms = (time.monotonic() - before) * 1000 / 10
        return f"mount {mount_ms:.1f} ms, list and look up 500 files {lookup_ms:.1f} ms"

    skip.save(app, "")
    print(f"No skip lines: {timing()}.")
    for number in range(5):
        skip.save_folder(app, f"timing{number}", "\n".join(f"skip{i}" for i in range(200)))
    assert len(skip.effective(app)) == 1000
    print(f"1,000 skip lines: {timing()}.")
PYTEST
then
  pass "7. folder lists skip files only in the intended folders"
else
  fail "7. folder lists skip files only in the intended folders"
fi

echo
echo "folders: $PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
