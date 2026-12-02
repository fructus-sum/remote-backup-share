#!/usr/bin/env bash
# Integration test for `rbs-sender restore`: a real Sender with awkward test data, one real Keeper,
# one backup, then the restore guide's three options on a copy of one dated backup folder.
# Throw-away containers on one Docker network, nothing published; all removed on exit.
# Test kits and passwords live only in the temporary work folder.
# usage: scripts/integration-restore.sh   (builds the images first if they are missing)
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ID="rbsrst$$"
source "$REPO/scripts/integration-lib.sh"

PW="restore test web password"
JAR="$WORK/jar"
# The restore command's own container: FUSE only, as in the guide.
FOPTS=(--cap-add SYS_ADMIN --device /dev/fuse)
[ "$(cat /sys/module/apparmor/parameters/enabled 2>/dev/null)" = "Y" ] && FOPTS+=(--security-opt apparmor=unconfined)
APPARMOR=()
[ "$(cat /sys/module/apparmor/parameters/enabled 2>/dev/null)" = "Y" ] && APPARMOR=(--security-opt apparmor=unconfined)

# --- helpers ----------------------------------------------------------------------------------

web() { # METHOD PATH [args...]: sets W_STATUS and W_BODY (uses the cookie jar $JAR)
  W_BODY="$(docker exec "$ID-web" python /t/web_client.py "http://$SENDER_IP:8080" "/w/$(basename "$JAR")" "$@" 2>&1)"
  W_STATUS="$(printf '%s\n' "$W_BODY" | sed -n 's/^STATUS //p' | head -1)"
}
unhold() {
  printf "yes\n" | docker exec -i "$1" backupctl resume --all >/dev/null 2>&1
  sleep 10
  wait_for 120 sh -c "! docker exec $1 pgrep -x rsync"
}
newvol() { docker volume create "$ID-$1" >/dev/null; }
# restore_run LOCKED_VOLUME KIT_DIR RESTORED_VOLUME [docker options...]: sets R_RC and R_OUT
restore_run() {
  local locked="$1" kit="$2" restored="$3"; shift 3
  R_OUT="$(timeout 300 docker run --rm "${LIMITS[@]}" "${FOPTS[@]}" "$@" -v "$ID-$locked:/locked:ro" -v "$kit:/kit:ro" -v "$ID-$restored:/restored" "$SIMG" restore 2>&1)"
  R_RC=$?
}
# What a folder holds (not links): folder names, then files with size and date, then the contents' hashes.
# Folder dates are not compared: the Keeper's backup does not keep them.
SIG='cd "$1" && find . -mindepth 1 -type d -printf "d %p\n" | sort && find . -mindepth 1 -type f -printf "f %p %s %Ts\n" | sort && find . -type f -exec sha256sum {} + | sort'
same_as_data() { # restored-volume
  local a b
  a="$(tool -v "$ID-data:/data:ro" --entrypoint sh "$SIMG" -c "$SIG" sh /data 2>&1)"
  b="$(tool -v "$ID-$1:/r:ro" --entrypoint sh "$SIMG" -c "$SIG" sh /r 2>&1)"
  [ -n "$a" ] && [ "$a" = "$b" ] && return 0
  diff <(echo "$a") <(echo "$b") | head -8 | sed 's/^/      | /'
  return 1
}
is_empty() { [ "$(tool -v "$ID-$1:/r:ro" --entrypoint sh "$SIMG" -c 'ls -A /r | wc -l')" = 0 ]; }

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
for v in data app snap snap2; do newvol "$v"; done
tool -v "$ID-data:/data" -v "$REPO/docker/test/make_tree.py:/make_tree.py:ro" --entrypoint python "$SIMG" /make_tree.py /data || { echo "could not make the test tree"; exit 1; }
# More awkward names: spaces, brackets, non-English letters, a name of exactly 255 bytes, an empty
# folder inside a folder with a space, and a file with an old date.
tool -v "$ID-data:/data" --entrypoint python "$SIMG" -c '
import os
os.makedirs("/data/My Documents/Fotos (2019) é", exist_ok=True)
os.makedirs("/data/My Documents/empty one", exist_ok=True)
for name in ["report final (v2).txt", "Fotos (2019) é/Ünï côdé ñ 日本.txt", "n" * 251 + ".txt"]:
    open(os.path.join("/data/My Documents", name), "w").write("awkward name\n")
os.utime("/data/My Documents/report final (v2).txt", (946684800, 946684800))'
init_keys app
docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" --restart unless-stopped \
  -e SENDER_ENDPOINT="$SENDER:51820" -e TZ=Europe/Berlin -e "SENDER_PASSWORD=$PW" \
  -v "$DATA_MOUNT" -v "$ID-app:/appdata" "$SIMG" >/dev/null
sender_ready_web() { docker logs "$SENDER" 2>&1 | grep -c "The web page is ready" >/dev/null && connects "$SENDER" 10.254.0.1 445; }
wait_for 90 sender_ready_web && pass "0b. the Sender starts, with its web page" || { fail "0b. the Sender starts"; docker logs "$SENDER" 2>&1 | tail -15; exit 1; }
SENDER_IP="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$SENDER")"
docker run -d --name "$ID-web" --network "$NET" "${LIMITS[@]}" --user "$(id -u):$(id -g)" \
  -v "$REPO/docker/test:/t:ro" -v "$WORK:/w" --entrypoint sleep "$SIMG" infinity >/dev/null

# --- 1. one Keeper, one backup, a folder rename first -----------------------------------------

echo "== 1. a Keeper and a backup"
CODE="$(invite A)"
pair A "$CODE"
[ "$PAIR_RC" = 0 ] && pass "1a. Keeper A pairs" || { fail "1a. Keeper A pairs"; echo "$PAIR_OUT" | tail -8 | sed 's/^/      | /'; exit 1; }
run_keeper A
wait_for 90 sh -c "docker logs $(kname A) 2>&1 | grep -q 'Starting the backup program'" && pass "1b. Keeper A starts" || fail "1b. Keeper A starts"
unhold "$(kname A)"
wait_for 30 handshake "$(kname A)" && pass "1c. the handshake works" || fail "1c. the handshake works"
kx A backupctl container run-now >"$WORK/a1.log" 2>&1
# Rename folders after a first backup, then back up again: the second run is the awkward one.
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'mv /data/projects/team/deep /data/projects/team/deep-new && mv /data/projects /data/projects-2025 && sync' && pass "1d. a top folder and a nested folder are renamed" || fail "1d. folders renamed"
kx A backupctl container run-now >"$WORK/a2.log" 2>&1
job_id="$(jid)"
incid="$(kx A backupctl incidents 2>&1 | awk -v j="$job_id" '($2 == j || $2 == "files") && $3 == "open" {print $1; exit}')"
if [ -n "$incid" ]; then
  kx A backupctl approve "$incid" >/dev/null 2>&1
  kx A backupctl container run-now >"$WORK/a2.log" 2>&1
fi
snapname="$(kx A sh -c "ls -1 /backups/$(denc)/snapshots | sort | tail -1" | tr -d '\r')"
[[ "$snapname" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}$ ]] && pass "1e. the newest dated folder is $snapname" || { fail "1e. a dated folder exists"; tail -8 "$WORK/a2.log" | sed 's/^/      | /'; exit 1; }
# Copy ONLY that one dated folder out of the Keeper's backups volume: once inside a wrapper folder
# (snap), once as the dated folder itself (snap2).
tool -v "$ID-kA-backups:/backups:ro" -v "$ID-snap:/snap" -v "$ID-snap2:/snap2" --entrypoint sh "$SIMG" -c '
set -e
d=/backups/'"$(denc)"'/snapshots/'"$snapname"'
mkdir /snap/'"$snapname"' && cp -a "$d"/. /snap/'"$snapname"'/
cp -a "$d"/. /snap2/' && pass "1f. the dated folder is copied out of the Keeper" || fail "1f. the dated folder is copied"
tool -v "$ID-snap2:/s:ro" --entrypoint sh "$SIMG" -c 'find /s -type f | wc -l' | sed 's/^/      encrypted files copied: /'

# --- 2. the kit, as the web page gives it -----------------------------------------------------

echo "== 2. the recovery kit"
KIT_WEB="$WORK/kit-web"; KIT_FILES="$WORK/kit-files"; KIT_KEY="$WORK/kit-key"; KIT_BAD="$WORK/kit-bad"; KIT_RAND="$WORK/kit-rand"; KIT_NONE="$WORK/kit-none"
mkdir -p "$KIT_WEB" "$KIT_FILES" "$KIT_KEY" "$KIT_BAD" "$KIT_RAND" "$KIT_NONE"
rm -f "$JAR"; web POST /login "password=$PW"
web POST /kit "password=$PW" --token-from /kit
printf '%s' "$W_BODY" | python3 -c '
import html, re, sys
text = html.unescape(re.search(r"<pre id=\"kit\">(.*?)</pre>", sys.stdin.read(), re.S)[1])
out = sys.argv[1]
open(out + "/kit-web/recovery-kit.txt", "w").write(text)
parts = re.split(r"^(PASSWORD|MASTER KEY|SETTINGS FILE \(gocryptfs.conf\)|RESTORE INSTRUCTIONS)\n", text, flags=re.M)
for name, body in zip(parts[1::2], parts[2::2]):
    if name == "RESTORE INSTRUCTIONS":
        continue
    path = {"PASSWORD": "kit-files/password.txt", "MASTER KEY": "kit-key/masterkey.txt", "SETTINGS FILE (gocryptfs.conf)": "kit-files/gocryptfs.conf"}[name]
    open(out + "/" + path, "w").write(body.strip() + "\n")
cfg = open(out + "/kit-files/gocryptfs.conf").read()
open(out + "/kit-bad/gocryptfs.conf", "w").write(cfg)
open(out + "/kit-bad/password.txt", "w").write("not the password\n")
open(out + "/kit-rand/masterkey.txt", "w").write("-".join(["0123abcd" * 1] * 8) + "\n")' "$WORK"
[ -s "$KIT_WEB/recovery-kit.txt" ] && [ -s "$KIT_FILES/gocryptfs.conf" ] && [ -s "$KIT_KEY/masterkey.txt" ] && pass "2a. the kit is taken from the web page" || { fail "2a. the kit is taken from the web page"; exit 1; }

# --- 3. Option A ------------------------------------------------------------------------------

echo "== 3. Option A (the restore command)"
for v in r1 r2 r3 r4 r5 r6 r7 r8 r9; do newvol "$v"; done
t0=$(date +%s)
restore_run snap "$KIT_WEB" r1
note "took $(( $(date +%s) - t0 )) s, exit $R_RC"; echo "$R_OUT" | sed 's/^/      | /'
[ "$R_RC" = 0 ] && grep -q "^Restore finished: .* files, .*, checked\.$" <<<"$R_OUT" && pass "3a. recovery-kit.txt from the web page: restore finishes, checked" || fail "3a. recovery-kit.txt from the web page"
grep -q "one dated folder" <<<"$R_OUT" && pass "3b. a folder holding one dated folder: it goes one level in and says so" || fail "3b. one level in"
same_as_data r1 && pass "3c. the restored tree matches /data (names, sizes, dates, contents; links are not in this Keeper's copy)" || fail "3c. the restored tree matches /data"

restore_run snap2 "$KIT_FILES" r2
[ "$R_RC" = 0 ] && ! grep -q "one dated folder" <<<"$R_OUT" && same_as_data r2 && pass "3d. gocryptfs.conf + password.txt, dated folder given directly: matches" || { fail "3d. config and password"; echo "$R_OUT" | tail -5 | sed 's/^/      | /'; }
restore_run snap2 "$KIT_KEY" r3
[ "$R_RC" = 0 ] && grep -q "master key" <<<"$R_OUT" && same_as_data r3 && pass "3e. masterkey.txt alone: matches" || { fail "3e. master key alone"; echo "$R_OUT" | tail -5 | sed 's/^/      | /'; }
# The master key is read from standard input, never from a command line.
docker run -d --name "$ID-ps" "${LIMITS[@]}" "${FOPTS[@]}" -v "$ID-snap2:/locked:ro" -v "$KIT_KEY:/kit:ro" -v "$ID-r9:/restored" "$SIMG" restore >/dev/null
seen=""
for _ in $(seq 40); do
  seen="$(docker exec "$ID-ps" sh -c 'for f in /proc/[0-9]*/cmdline; do tr "\0" " " < "$f" 2>/dev/null; echo; done' 2>/dev/null | grep -E '(^|/)gocryptfs ')"
  [ -n "$seen" ] && break; sleep 0.2
done
mkey="$(tr -d '\n-' < "$KIT_KEY/masterkey.txt")"
if [ -n "$seen" ] && grep -q -e "-masterkey=stdin" <<<"$seen" && ! grep -qi -e "$mkey" -e "${mkey:0:16}" <<<"$seen"; then pass "3f. the master key is not on gocryptfs's command line (it comes in on standard input)"; else fail "3f. the master key is not on the command line"; note "seen: $seen"; fi
docker wait "$ID-ps" >/dev/null 2>&1; docker rm -f "$ID-ps" >/dev/null 2>&1

restore_run snap2 "$KIT_BAD" r4
if [ "$R_RC" != 0 ] && grep -q "does not match" <<<"$R_OUT" && ! grep -q "Traceback" <<<"$R_OUT" && is_empty r4; then pass "3g. a wrong password with no master key: refused plainly, nothing restored"; else fail "3g. a wrong password"; echo "$R_OUT" | tail -5 | sed 's/^/      | /'; fi
restore_run snap2 "$KIT_RAND" r5
if [ "$R_RC" != 0 ] && grep -q "does not match" <<<"$R_OUT" && is_empty r5; then pass "3h. a master key from another Sender: refused plainly, nothing restored"; else fail "3h. a wrong master key"; echo "$R_OUT" | tail -5 | sed 's/^/      | /'; fi
restore_run snap2 "$KIT_NONE" r5
if [ "$R_RC" != 0 ] && grep -q "no recovery kit" <<<"$R_OUT" && is_empty r5; then pass "3i. an empty kit folder: plain message"; else fail "3i. an empty kit folder"; fi
# A wrong password with the master key in the same kit: the master key is tried, and it says so.
cp "$KIT_KEY/masterkey.txt" "$KIT_BAD/masterkey.txt"
restore_run snap2 "$KIT_BAD" r6
[ "$R_RC" = 0 ] && grep -q "The password did not work" <<<"$R_OUT" && grep -q "The master key worked" <<<"$R_OUT" && same_as_data r6 && pass "3j. wrong password but a master key: falls back to the master key and says so" || { fail "3j. fallback to the master key"; echo "$R_OUT" | tail -5 | sed 's/^/      | /'; }

# A restored folder that is not empty is refused, and nothing changes.
tool -v "$ID-r7:/r" --entrypoint sh "$SIMG" -c 'echo keep > /r/mine.txt'
restore_run snap2 "$KIT_FILES" r7
[ "$R_RC" != 0 ] && grep -q "^The restored folder is not empty. Use an empty folder, so nothing is written over.$" <<<"$R_OUT" \
  && [ "$(tool -v "$ID-r7:/r:ro" --entrypoint sh "$SIMG" -c 'ls -A /r; cat /r/mine.txt' | tr '\n' ' ')" = "mine.txt keep " ] && pass "3k. a restored folder that is not empty: refused, nothing changed" || { fail "3k. non-empty restored folder"; echo "$R_OUT" | tail -3 | sed 's/^/      | /'; }

# Without /dev/fuse, and without SYS_ADMIN.
R_OUT="$(timeout 120 docker run --rm "${LIMITS[@]}" --cap-add SYS_ADMIN -v "$ID-snap2:/locked:ro" -v "$KIT_FILES:/kit:ro" -v "$ID-r8:/restored" "$SIMG" restore 2>&1)"; R_RC=$?
[ "$R_RC" != 0 ] && grep -q -e "--device /dev/fuse" <<<"$R_OUT" && ! grep -q Traceback <<<"$R_OUT" && pass "3l. without /dev/fuse: says what to add" || { fail "3l. without /dev/fuse"; echo "$R_OUT" | tail -3 | sed 's/^/      | /'; }
R_OUT="$(timeout 120 docker run --rm "${LIMITS[@]}" "${APPARMOR[@]}" --device /dev/fuse -v "$ID-snap2:/locked:ro" -v "$KIT_FILES:/kit:ro" -v "$ID-r8:/restored" "$SIMG" restore 2>&1)"; R_RC=$?
[ "$R_RC" != 0 ] && grep -q -e "--cap-add SYS_ADMIN" <<<"$R_OUT" && ! grep -q Traceback <<<"$R_OUT" && pass "3m. without SYS_ADMIN: says what to add" || { fail "3m. without SYS_ADMIN"; echo "$R_OUT" | tail -3 | sed 's/^/      | /'; }
is_empty r8 && pass "3n. nothing was written in either case" || fail "3n. nothing was written"

# Some names that cannot be unlocked: damage the copy (rename one encrypted file) and run again.
newvol snap3; newvol r10
tool -v "$ID-snap2:/a:ro" -v "$ID-snap3:/b" --entrypoint sh "$SIMG" -c '
cp -a /a/. /b/
f=$(find /b -type f ! -name "gocryptfs.*" | head -1)
mv "$f" "$(dirname "$f")/zz-not-a-locked-name-zz"'
restore_run snap3 "$KIT_FILES" r10
if [ "$R_RC" = 1 ] && grep -q "name(s) could not be unlocked" <<<"$R_OUT" && grep -q "older dated folder" <<<"$R_OUT" && ! grep -q Traceback <<<"$R_OUT"; then pass "3o. a name that cannot be unlocked: counted, the rest restored, exit 1, advice given"; else fail "3o. a name that cannot be unlocked (exit $R_RC)"; echo "$R_OUT" | tail -5 | sed 's/^/      | /'; fi

# --- 4. Options B and C from the guide, in a throw-away Debian container -----------------------

echo "== 4. Options B and C (Linux, pinned gocryptfs)"
guide() { # B|C
  tool "${FOPTS[@]}" -v "$ID-snap2:/mnt/locked:ro" -v "$KIT_FILES:/kit:ro" -v "$KIT_KEY:/key:ro" -v "$ID-$2:/home/user/restored" --entrypoint sh "$SIMG" -c '
set -e
mkdir -p ~/unlocked
if [ "$1" = B ]; then
  gocryptfs -ro -nosyslog -config /kit/gocryptfs.conf /mnt/locked ~/unlocked < /kit/password.txt >/dev/null
else
  gocryptfs -ro -nosyslog -aessiv -masterkey="$(cat /key/masterkey.txt)" /mnt/locked ~/unlocked >/dev/null
fi
cp -a ~/unlocked/. /home/user/restored/
fusermount3 -u ~/unlocked' sh "$1"
}
newvol rb; newvol rc
guide B rb >/dev/null 2>&1 && same_as_data rb && pass "4a. Option B: gocryptfs on Linux, then cp -a: matches" || fail "4a. Option B"
guide C rc >/dev/null 2>&1 && same_as_data rc && pass "4b. Option C: the master key alone: matches" || fail "4b. Option C"

# --- 5. a copy on exFAT keeps the long encrypted names ----------------------------------------

echo "== 5. exFAT"
exfat="$(timeout 400 docker run --rm "${LIMITS[@]}" "${FOPTS[@]}" -v "$ID-snap2:/locked:ro" -u 0 --entrypoint sh "$SIMG" -c '
export DEBIAN_FRONTEND=noninteractive
apt-get update >/dev/null 2>&1 && apt-get install -y --no-install-recommends exfatprogs exfat-fuse >/dev/null 2>&1 || { echo SKIP no packages; exit 0; }
command -v mkfs.exfat >/dev/null && command -v mount.exfat-fuse >/dev/null || { echo SKIP no exfat tools; exit 0; }
truncate -s 400M /tmp/x.img && mkfs.exfat /tmp/x.img >/dev/null 2>&1 || { echo SKIP mkfs failed; exit 0; }
mkdir /mnt/x && mount.exfat-fuse /tmp/x.img /mnt/x >/dev/null 2>&1 || { echo SKIP no exfat mount; exit 0; }
cp -r /locked/. /mnt/x/ || { echo FAIL copy; exit 0; }
(cd /locked && find . -printf "%p %s\n" | sort) > /tmp/a
(cd /mnt/x && find . -printf "%p %s\n" | sort) > /tmp/b
longest=$(cd /locked && find . -type f | awk "{ if (length(\$0) > m) m = length(\$0) } END { print m }")
if diff /tmp/a /tmp/b >/dev/null && (cd /locked && find . -type f -exec sha256sum {} + | sort) | (cd /mnt/x && sha256sum -c --quiet >/dev/null 2>&1); then echo "OK longest name $longest"; else echo FAIL differs; fi
fusermount3 -u /mnt/x 2>/dev/null || umount /mnt/x 2>/dev/null' 2>&1 | tail -1)"
case "$exfat" in
  OK*) pass "5a. a copy on exFAT keeps all the encrypted names and contents ($exfat)";;
  SKIP*) note "SKIPPED: exFAT could not be tried inside a throw-away container ($exfat)";;
  *) fail "5a. a copy on exFAT ($exfat)";;
esac

echo
echo "restore integration: $PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
