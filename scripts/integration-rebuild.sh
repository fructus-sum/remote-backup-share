#!/usr/bin/env bash
# Integration test for rebuilding a lost Sender from its recovery kit: a real Sender with data,
# one real Keeper, throw-away containers on one Docker network, nothing published; all removed
# on exit. The test:
#   1. a new Sender waits for the owner's choice (no keys, no file share, no restart loop);
#      "Start fresh" makes the keys and opens the share without a restart
#   2. pair a Keeper, back up once, save the recovery kit from the page
#   3. remove the Sender and its settings folder; a new Sender on the same /data waits again
#   4. bad kits are refused with plain messages; a kit from a different Sender is accepted by
#      the page but the Keeper refuses to pair with it
#   5. rebuild from the real kit; add the Keeper again with a new code: accepted; the next
#      backup copies only what changed (same encrypted names, unchanged files hard-linked)
# usage: scripts/integration-rebuild.sh   (builds the images first if they are missing)
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ID="rbsrbt$$"
source "$REPO/scripts/integration-lib.sh"

export LC_ALL=C  # one sort order for sort, comm and join, here and in the containers
PW="rebuild test password"
KID_HEX='^[0-9a-f]{16}$'

# --- helpers ----------------------------------------------------------------------------------

start_sender() { # app-volume: a Sender on the shared /data with that settings folder, logged in
  docker stop -t 30 "$SENDER" >/dev/null 2>&1; docker rm -f "$SENDER" >/dev/null 2>&1
  docker volume create "$ID-$1" >/dev/null
  docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" --restart unless-stopped \
    -e SENDER_ENDPOINT="$SENDER:51820" -e TZ=Europe/Berlin -e "SENDER_PASSWORD=$PW" \
    -v "$DATA_MOUNT" -v "$ID-$1:/appdata" "$SIMG" >/dev/null
  wait_for 90 sender_up || return 1
  docker cp "$REPO/docker/test/web_client.py" "$SENDER:/tmp/web_client.py" >/dev/null
  wcl POST /login "password=$PW" >/dev/null
}
sender_up() { docker logs "$SENDER" 2>&1 | grep -c "The pairing service is ready" >/dev/null && docker logs "$SENDER" 2>&1 | grep -c "The web page is ready" >/dev/null; }
wcl() { sx python /tmp/web_client.py http://127.0.0.1:8080 /tmp/jar "$@" 2>&1; }
restarts() { docker inspect -f '{{.RestartCount}}' "$SENDER"; }
share_open() { connects "$SENDER" 10.254.0.1 445; }
kit_form() { # the kit file as one form field: prints STATUS and the page
  wcl POST /setup/rebuild "kit=$1" --token-from /setup/rebuild
}
kx_folders() { tool -v "$(kbackups):/backups:ro" --entrypoint sh "$KIMG" -c "ls /backups | grep -vc \"^$ENC\$\""; }
kbackups() { echo "$ID-kK-backups"; }
snaps() { tool -v "$(kbackups):/backups:ro" --entrypoint sh "$KIMG" -c "ls /backups/$1/snapshots 2>/dev/null | grep -v latest"; }
snap_names() { # snapshot: every name in it
  tool -v "$(kbackups):/backups:ro" --entrypoint sh "$KIMG" -c "cd /backups/$ENC/snapshots/$1 && find . -printf '%P\n' | LC_ALL=C sort"
}
snap_inodes() { # snapshot: "name inode" for every file
  tool -v "$(kbackups):/backups:ro" --entrypoint sh "$KIMG" -c "cd /backups/$ENC/snapshots/$1 && find . -type f -printf '%P %i\n' | LC_ALL=C sort"
}
back_up() { # Keeper K: start it, clear the email hold, back up once, stop it
  ENC="${ENC:-$(denc)}"
  run_keeper K
  wait_for 90 sh -c "docker logs $(kname K) 2>&1 | grep -q 'Starting the backup program'" || return 1
  wait_for 30 handshake "$(kname K)" || return 1
  printf "yes\n" | kx K backupctl resume --all >/dev/null 2>&1
  sleep 10; wait_for 120 sh -c "! docker exec $(kname K) pgrep -x rsync"
  kx K backupctl run "$(jid "$ENC")" >"$WORK/k.log" 2>&1
  local rc=$?
  docker stop -t 30 "$(kname K)" >/dev/null 2>&1; docker rm -f "$(kname K)" >/dev/null 2>&1
  return $rc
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
docker volume create "$ID-data" >/dev/null
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'mkdir -p /data/docs && for i in 1 2 3 4 5 6; do head -c 20000 /dev/urandom > /data/docs/f$i.bin; done && echo hello > /data/docs/note.txt'

# --- 1. a new Sender waits; "Start fresh" ---------------------------------------------------

echo "== 1. a new Sender waits for the choice"
start_sender app1 && pass "1a. a new Sender starts (tunnel, pairing service, web page)" || { fail "1a. a new Sender starts"; docker logs "$SENDER" 2>&1 | tail -15; exit 1; }
sleep 3
share_open && fail "1b. no file share while it waits" || pass "1b. no file share while it waits"
sx sh -c 'test ! -e /appdata/gocryptfs.conf && test ! -e /appdata/gocryptfs.pass' && pass "1c. no encryption keys were made by itself" || fail "1c. no encryption keys were made by itself"
[ "$(restarts)" = 0 ] && [ "$(docker inspect -f '{{.State.Running}}' "$SENDER")" = true ] && pass "1d. the container is running and has not restarted" || fail "1d. the container is running and has not restarted"
sx rbs-sender health | grep -q '"view": "waiting"' && pass "1e. health reports waiting, not failing" || fail "1e. health reports waiting"
out="$(wcl GET /)"
[[ "$out" == *"Is this your first time setting up Remote Backup Share?"* && "$out" == *"No, I am replacing a lost Sender"* && "$out" != *"Add a Keeper"* ]] && pass "1f. the page offers the choice and no Add a Keeper" || fail "1f. the page offers the choice and no Add a Keeper"
out="$(wcl GET /add)"; [[ "$out" == "STATUS 303"* || "$out" == *$'\nSTATUS 303'* ]] && pass "1g. Add a Keeper is not reachable" || fail "1g. Add a Keeper is not reachable"
out="$(wcl GET /setup/fresh)"
[[ "$out" == *"Create new keys"* ]] && pass "1g2. the page asks for confirmation" || fail "1g2. the page asks for confirmation"
out="$(wcl POST /setup/fresh --token-from /setup/fresh)"
[[ "$out" == *"STATUS 303"* && "$out" == *"LOCATION /kit"* ]] && pass "1h. 'Start fresh' is accepted" || { fail "1h. 'Start fresh' is accepted"; echo "$out" | head -5 | sed 's/^/      | /'; }
wait_for 60 share_open && [ "$(restarts)" = 0 ] && pass "1i. the encrypted view and the share open without a restart" || { fail "1i. the share opens without a restart"; docker logs "$SENDER" 2>&1 | tail -10 | sed 's/^/      | /'; }
KID1="$(sx cat /run/rbs/key-id 2>/dev/null)"
[[ "$KID1" =~ $KID_HEX ]] && pass "1j. the key fingerprint is worked out right after" || fail "1j. the key fingerprint is worked out right after"
out="$(wcl GET /)"
[[ "$out" == *"Add a Keeper"* && "$out" == *"Save your recovery kit"* ]] && pass "1k. the page now shows Add a Keeper and the save-your-kit task" || fail "1k. the page shows Add a Keeper"
sx rbs-sender health | grep -q '"view": "ok"' && pass "1l. health is ok" || fail "1l. health is ok"

# --- 2. a Keeper, one backup, the kit ---------------------------------------------------------

echo "== 2. pair a Keeper, back up, save the kit"
CODE="$(invite K)"
pair K "$CODE"
[ "$PAIR_RC" = 0 ] && pass "2a. Keeper K pairs" || { fail "2a. Keeper K pairs"; echo "$PAIR_OUT" | tail -8 | sed 's/^/      | /'; }
[ "$(field K key_id)" = "$KID1" ] && pass "2b. the Sender recorded the fingerprint for K" || fail "2b. the Sender recorded the fingerprint for K"
back_up && [ "$(snaps "$ENC" | wc -l)" = 1 ] && pass "2c. K backs up once" || { fail "2c. K backs up once"; tail -6 "$WORK/k.log" | sed 's/^/      | /'; }
OLD="$(snaps "$ENC" | head -1)"
snap_names "$OLD" >"$WORK/old.names"; snap_inodes "$OLD" >"$WORK/old.inodes"
[ -s "$WORK/old.names" ] && note "$(wc -l <"$WORK/old.names") names, $(wc -l <"$WORK/old.inodes") files in the first snapshot"
out="$(wcl POST /kit "password=$PW" --token-from /kit)"
printf '%s\n' "$out" | python3 -c '
import html, re, sys
m = re.search(r"<pre id=\"kit\">(.*?)</pre>", sys.stdin.read(), re.S)
sys.stdout.write(html.unescape(m[1]) if m else "")' >"$WORK/kit.txt"
grep -q "^MASTER KEY$" "$WORK/kit.txt" && grep -q "^SETTINGS FILE" "$WORK/kit.txt" && pass "2d. the recovery kit is saved from the page" || { fail "2d. the recovery kit is saved from the page"; exit 1; }
OLD_CONF_SUM="$(sx sha256sum /appdata/gocryptfs.conf | cut -c1-16)"

# --- 3. the Sender is lost; its files change meanwhile ---------------------------------------

echo "== 3. the Sender and its settings folder are gone"
docker stop -t 30 "$SENDER" >/dev/null 2>&1; docker rm -f "$SENDER" >/dev/null 2>&1
docker volume rm "$ID-app1" >/dev/null 2>&1
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'echo more >> /data/docs/f1.bin; echo new > /data/docs/new.txt'
# A kit from a different Sender (made in a throw-away settings folder), for the refusal test.
docker volume create "$ID-other" >/dev/null
init_keys other
tool -v "$ID-other:/appdata" --entrypoint python "$SIMG" -c '
import time
from pathlib import Path
from rbs.sender import web_kit
print(web_kit.kit_text(web_kit.build(Path("/appdata"), time.time())))' >"$WORK/other-kit.txt"
start_sender app2 && pass "3a. a new Sender on the same /data starts" || { fail "3a. a new Sender on the same /data starts"; exit 1; }
sleep 3
share_open && fail "3b. it waits: no file share" || pass "3b. it waits: no file share"
wcl GET / | grep -q "Is this your first time setting up Remote Backup Share?" && pass "3c. the page asks for the choice" || fail "3c. the page asks for the choice"

# --- 4. bad kits ------------------------------------------------------------------------------

echo "== 4. kits that are refused"
kit="$(cat "$WORK/kit.txt")"
refused() { # name text expected-words
  local out
  out="$(kit_form "$2")"
  if [[ "$out" == *"STATUS 400"* && "$out" == *"$3"* ]] && sx test ! -e /appdata/gocryptfs.conf && sx test ! -e /appdata/gocryptfs.pass && ! share_open; then pass "$1"; else fail "$1"; echo "$out" | head -3 | sed 's/^/      | /'; fi
}
refused "4a. a damaged kit is refused plainly and nothing is saved" "${kit%%SETTINGS FILE*}SETTINGS FILE (gocryptfs.conf)
{ broken" "damaged or incomplete"
PASS_LINE="$(awk '/^PASSWORD$/{getline; print; exit}' "$WORK/kit.txt")"
refused "4b. a wrong password is refused plainly" "${kit/$PASS_LINE/not the password}" "does not open"
MK_LINE="$(awk '/^MASTER KEY$/{getline; print; exit}' "$WORK/kit.txt")"
refused "4c. a master key that does not match is refused plainly" "${kit/$MK_LINE/00000000-00000000-00000000-00000000-00000000-00000000-00000000-00000000}" "does not match"
refused "4d. a kit with only the master key says the whole file is needed" "MASTER KEY
$MK_LINE
" "only the master key"
refused "4e. an empty kit asks for one" " " "Choose your recovery kit file"
[ "$(restarts)" = 0 ] && pass "4f. the Sender still waits and has not restarted" || fail "4f. the Sender still waits"

# A kit from a different Sender is a good kit, so the page takes it; the Keeper then refuses the pairing.
out="$(kit_form "$(cat "$WORK/other-kit.txt")")"
[[ "$out" == *"STATUS 303"* ]] && wait_for 60 share_open && pass "4g. a good kit from another Sender is accepted by the page (it cannot know)" || { fail "4g. a good kit from another Sender is accepted"; echo "$out" | head -5 | sed 's/^/      | /'; }
KFIND_BEFORE="$(snaps "$ENC" | wc -l)"
CODE_X="$(invite K)"
pair K "$CODE_X"
if [ "$PAIR_RC" = 2 ] && echo "$PAIR_OUT" | grep -q "encryption keys are different from the ones the backups here were made with"; then pass "4h. K refuses to pair with the other Sender's keys, with the plain message"; else fail "4h. K refuses the other Sender's keys"; echo "$PAIR_OUT" | tail -6 | sed 's/^/      | /'; fi
[ "$(snaps "$ENC" | wc -l)" = "$KFIND_BEFORE" ] && [ "$(kx_folders)" = 0 ] && pass "4i. K's backups are untouched" || fail "4i. K's backups are untouched"

# --- 5. the real kit ---------------------------------------------------------------------------

echo "== 5. rebuild from the real kit"
start_sender app3 && pass "5a. another new Sender on the same /data starts" || { fail "5a. another new Sender starts"; exit 1; }
sleep 3
out="$(kit_form "$kit")"
[[ "$out" == *"STATUS 303"* && "$out" == *"LOCATION /?done=rebuilt"* ]] && pass "5b. the real kit is accepted" || { fail "5b. the real kit is accepted"; echo "$out" | head -6 | sed 's/^/      | /'; }
wait_for 60 share_open && [ "$(restarts)" = 0 ] && pass "5c. the view and the share open without a restart" || { fail "5c. the share opens without a restart"; docker logs "$SENDER" 2>&1 | tail -10 | sed 's/^/      | /'; }
[ "$(sx sha256sum /appdata/gocryptfs.conf | cut -c1-16)" = "$OLD_CONF_SUM" ] && pass "5d. the saved settings file is the old one, byte for byte" || fail "5d. the saved settings file is the old one"
sx stat -c %a /appdata/gocryptfs.conf /appdata/gocryptfs.pass | tr '\n' ' ' | grep -qx "600 600 " && pass "5e. the saved secrets are root-only" || fail "5e. the saved secrets are root-only"
[ "$(sx cat /run/rbs/key-id)" = "$KID1" ] && pass "5f. the fingerprint is the same as before" || fail "5f. the fingerprint is the same as before"
out="$(wcl GET "/?done=rebuilt")"
[[ "$out" == *"Add each Keeper again with a new code. Their backups continue where they left off."* && "$out" == *"Add a Keeper"* ]] && pass "5g. the page says to add each Keeper again, and offers Add a Keeper" || fail "5g. the page says to add each Keeper again"
sx rbs-sender health | grep -q '"view": "ok"' && pass "5h. health is ok" || fail "5h. health is ok"

CODE2="$(invite K)"
pair K "$CODE2"
[ "$PAIR_RC" = 0 ] && pass "5i. K is added again with a new code and accepts the Sender" || { fail "5i. K accepts the rebuilt Sender"; echo "$PAIR_OUT" | tail -8 | sed 's/^/      | /'; }
[ "$(field K key_id)" = "$KID1" ] && pass "5j. K carries the same key fingerprint" || fail "5j. K carries the same key fingerprint"
back_up && pass "5k. K backs up again" || { fail "5k. K backs up again"; tail -6 "$WORK/k.log" | sed 's/^/      | /'; }
# BC's own retention may already have pruned the first snapshot (it is minutes old); the history is
# the same folder 'sender', and the hard links below prove the new snapshot reused the old files.
[ -n "$(snaps "$ENC")" ] && [ "$(kx_folders)" = 0 ] && pass "5l. the backup continues the same history (folder 'sender', no new folder)" || { fail "5l. the same history continues"; note "snapshots in sender: $(snaps "$ENC" | tr '\n' ' ')| sender-2: $(snaps sender-2 | tr '\n' ' ')"; }
NEW="$(snaps "$ENC" | tail -1)"
snap_names "$NEW" >"$WORK/new.names"; snap_inodes "$NEW" >"$WORK/new.inodes"
[ -z "$(comm -23 "$WORK/old.names" "$WORK/new.names")" ] && pass "5m. every encrypted name of the first snapshot is still there, unchanged" || fail "5m. the encrypted names match"
ADDED="$(comm -13 "$WORK/old.names" "$WORK/new.names" | wc -l)"
[ "$ADDED" = 1 ] && pass "5n. only the one new file added a name" || { fail "5n. only the one new file added a name ($ADDED)"; comm -13 "$WORK/old.names" "$WORK/new.names" | sed 's/^/      | /'; }
TOTAL="$(wc -l <"$WORK/old.inodes")"
SAME="$(join "$WORK/old.inodes" "$WORK/new.inodes" | awk '$2==$3' | wc -l)"
note "$SAME of $TOTAL files from the first snapshot are hard links in the second"
[ "$SAME" -ge $((TOTAL - 3)) ] && [ "$SAME" -lt "$TOTAL" ] && pass "5o. unchanged files are shared (hard links) with the old snapshot; the changed one is copied" || fail "5o. unchanged files are shared with the old snapshot"
grep -E "Number of (regular )?files transferred|transferred" "$WORK/k.log" | head -3 | sed 's/^/      /'

echo
echo "passed: $PASSES, failed: $FAILS"
[ "$FAILS" = 0 ]
