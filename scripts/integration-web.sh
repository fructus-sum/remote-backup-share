#!/usr/bin/env bash
# Integration test for the Sender web page: password, lock-out, sessions, Add / Cancel / Remove,
# the Keeper list, and the page's port. A real Sender and one real Keeper, throw-away containers
# on one Docker network, nothing published; all removed on exit.
# The lock-out is shortened with the test-only setting RBS_TEST_LOCKOUT_SECONDS.
# usage: scripts/integration-web.sh   (builds the images first if they are missing)
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ID="rbswit$$"
source "$REPO/scripts/integration-lib.sh"

LOCK=60                 # seconds the lock-out lasts in this test
PW1="first test password"
PW2="second test password"
JAR="$WORK/jar"

# --- helpers ----------------------------------------------------------------------------------

start_sender() { # [docker env options...]: (re)start the Sender on the same volumes
  docker stop -t 30 "$SENDER" >/dev/null 2>&1; docker rm -f "$SENDER" >/dev/null 2>&1
  docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" --restart unless-stopped \
    -e SENDER_ENDPOINT="$SENDER:51820" -e TZ=Europe/Berlin -e RBS_TEST_LOCKOUT_SECONDS=$LOCK "$@" \
    -v "$ID-data:/data:ro" -v "$ID-app:/appdata" "$SIMG" >/dev/null
  wait_for 90 sender_ready_web
  SENDER_IP="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$SENDER")"
}
sender_ready_web() { docker logs "$SENDER" 2>&1 | grep -q "The web page is ready" && connects "$SENDER" 10.254.0.1 445; }
web() { # METHOD PATH [args...]: sets W_STATUS, W_BODY, W_TIME, W_COOKIE (uses the cookie jar $JAR)
  local out
  out="$(docker exec "$ID-web" python /t/web_client.py "http://$SENDER_IP:8080" "/w/$(basename "$JAR")" "$@" 2>&1)"
  W_STATUS="$(printf '%s\n' "$out" | sed -n 's/^STATUS //p' | head -1)"
  W_TIME="$(printf '%s\n' "$out" | sed -n 's/^TIME //p' | head -1)"
  W_COOKIE="$(printf '%s\n' "$out" | sed -n 's/^COOKIE //p' | head -1)"
  W_BODY="$out"
}
has() { [[ "$W_BODY" == *"$1"* ]]; }
login() { web POST /login "password=$1"; }
code_from_page() { printf '%s\n' "$W_BODY" | sed -n 's/.*<textarea id="code" readonly>\([^<]*\)<\/textarea>.*/\1/p' | head -1; }
page_has_soon() { # seconds text: poll the home page until it shows the text
  local n="$1" text="$2"
  for _ in $(seq "$n"); do web GET /; has "$text" && return 0; sleep 2; done
  return 1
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
for v in data app; do docker volume create "$ID-$v" >/dev/null; done
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'mkdir -p /data/docs && for i in 1 2 3; do head -c 20000 /dev/urandom > /data/docs/f$i.bin; done'
start_sender
# One long-lived "browser" container on the Sender's network (not the Sender itself, not a Keeper).
docker run -d --name "$ID-web" --network "$NET" "${LIMITS[@]}" --user "$(id -u):$(id -g)" \
  -v "$REPO/docker/test:/t:ro" -v "$WORK:/w" --entrypoint sleep "$SIMG" infinity >/dev/null
sender_ready_web && pass "0b. the Sender starts, with its web page" || { fail "0b. the Sender starts"; docker logs "$SENDER" 2>&1 | tail -15; exit 1; }

# --- 1. no password, then the password and the lock-out ---------------------------------------

echo "== 1. password and lock-out"
web GET /
[ "$W_STATUS" = 200 ] && has "SENDER_PASSWORD" && has "No password has been set yet" && ! has 'name="password"' && pass "1a. with no password set, the login page says how to set one" || fail "1a. the login page without a password"
web POST /login password=whatever
[ "$W_STATUS" = 200 ] && ! has "Your Keepers" && pass "1b. nobody gets in without a password" || fail "1b. nobody gets in without a password"

start_sender -e "SENDER_PASSWORD=short"
web GET /
has "too short" && pass "1c. a too-short password is not saved, and the login page says so" || fail "1c. a too-short password is refused"
sx sh -c 'test ! -e /appdata/web/password.json' && pass "1d. nothing was stored for it" || fail "1d. nothing was stored for it"

start_sender -e "SENDER_PASSWORD=$PW1"
sx sh -c 'test "$(stat -c %a /appdata/web/password.json)" = 600 && ! grep -q "first test" /appdata/web/password.json' && pass "1e. the password is saved as a root-only hash" || fail "1e. the password is saved as a root-only hash"
docker logs "$SENDER" 2>&1 | grep -q "$PW1" && fail "1f. the password is not in the log" || pass "1f. the password is not in the log"
web GET /
has 'name="password"' && pass "1g. the login page asks for the password" || fail "1g. the login page asks for the password"
for i in 1 2 3 4; do web POST /login password=wrong; [ "$W_STATUS" = 401 ] || break; done
[ "$W_STATUS" = 401 ] && pass "1h. four wrong passwords are just refused" || fail "1h. four wrong passwords are just refused"
web POST /login password=wrong
[ "$W_STATUS" = 429 ] && has "try again at" && pass "1i. the 5th wrong password locks the login and says until when" || fail "1i. the 5th wrong password locks the login"
rm -f "$JAR"; login "$PW1"
[ "$W_STATUS" = 429 ] && [ ! -s "$JAR" ] && pass "1j. the right password during the lock-out is still refused" || fail "1j. the right password during the lock-out is refused"
note "waiting $((LOCK + 2)) s for the lock-out to end"
sleep $((LOCK + 2))
login "$PW1"
[ "$W_STATUS" = 303 ] && [ -s "$JAR" ] && [[ "$W_COOKIE" == *HttpOnly* ]] && [[ "$W_COOKIE" == *SameSite=Strict* ]] && [[ "$W_COOKIE" != *Secure* ]] && pass "1k. after the lock-out the right password works (HttpOnly, SameSite=Strict cookie)" || fail "1k. after the lock-out the right password works"
web GET /
has "Your Keepers" && has "Remove the password from the container settings and restart. It has been saved." && pass "1l. the home page loads, with the 'remove the password' notice" || fail "1l. the home page and the notice"
sx sh -c 'grep -q . /appdata/web/sessions.json' && ! sx sh -c "grep -q \"$(cut -d= -f2 "$JAR")\" /appdata/web/sessions.json" && pass "1m. only a hash of the session is stored" || fail "1m. only a hash of the session is stored"

# --- 2. forms are protected -------------------------------------------------------------------

echo "== 2. forms are protected"
web POST /add name=NoToken
[ "$W_STATUS" = 403 ] && pass "2a. a POST without the form token is refused" || fail "2a. a POST without the form token is refused"
web POST /add name=Foreign --token-from /add --header "Origin: http://evil.example"
[ "$W_STATUS" = 403 ] && pass "2b. a POST with a foreign Origin is refused" || fail "2b. a POST with a foreign Origin is refused"
web POST /add name=Foreign2 --token-from /add --header "Referer: http://evil.example/x"
[ "$W_STATUS" = 403 ] && pass "2c. a POST with a foreign Referer is refused" || fail "2c. a POST with a foreign Referer is refused"
[ "$(waiting_entries)" = 0 ] && pass "2d. none of them made a code" || fail "2d. none of them made a code"

# --- 4. cancel a waiting code -----------------------------------------------------------------

echo "== 4. cancel a waiting code"
web POST /add name=Cancelled --token-from /add
CODE_C="$(code_from_page)"
[[ "$CODE_C" =~ ^RBS1-[A-Za-z0-9_-]+$ ]] && pass "4a. Add shows a pairing code once, with a Copy button" || fail "4a. Add shows a pairing code once"
has 'id="copy"' && has "RBS_PAIRING_CODE" && has "works once and only for 24 hours" || fail "4a2. the page has the Copy button and the steps"
web GET /
has "Waiting for Cancelled to pair." && has "Code runs out" && ! has "$CODE_C" && pass "4b. the home page lists it as waiting, without the code" || fail "4b. the waiting row"
sx rbs-sender keeper list | grep -q "waiting" && pass "4c. keeper list shows it too" || fail "4c. keeper list shows the waiting code"
[ "$(waiting_entries)" = 1 ] && [ "$(peers)" = 1 ] || fail "4d. one entry and one one-time peer before cancelling"
CID="$(printf '%s\n' "$W_BODY" | sed -n 's/.*action="\/cancel\/\([0-9a-f]*\)".*/\1/p' | head -1)"
web POST "/cancel/$CID" --token-from /
[ "$W_STATUS" = 303 ] && [ "$(waiting_entries)" = 0 ] && [ "$(peers)" = 0 ] && pass "4d. Cancel removes the entry and its one-time peer" || fail "4d. Cancel removes the entry and its one-time peer"
[[ "$(sx nft list table inet rbs 2>&1)" == *"7480"* ]] && fail "4e. the pairing port is closed again" || pass "4e. the pairing port is closed again"
web POST /add name=Cancelled --token-from /add
CODE_C2="$(code_from_page)"; web POST /add name=Cancelled --token-from /add
has "already exists or has a code waiting" && pass "4f. a used name gives a plain error" || fail "4f. a used name gives a plain error"
CID="$(sx python -c 'import json,glob;print(json.load(open(glob.glob("/appdata/pairing/*.json")[0]))["id"])')"
web POST "/cancel/$CID" --token-from /

# --- 3. add through the page, pair a real Keeper ----------------------------------------------

echo "== 3. add through the page, a real Keeper pairs"
web POST /add name=Alpha --token-from /add
CODE_A="$(code_from_page)"
[[ "$CODE_A" =~ ^RBS1-[A-Za-z0-9_-]+$ ]] && pass "3a. a code made on the page" || fail "3a. a code made on the page"
pair A "$CODE_A"
[ "$PAIR_RC" = 0 ] && pass "3b. a real Keeper pairs with the code from the page" || { fail "3b. a real Keeper pairs"; echo "$PAIR_OUT" | tail -12 | sed 's/^/      | /'; }
web GET /
has "Alpha" && ! has "Waiting for Alpha to pair" && pass "3c. the page now lists Alpha as a Keeper" || fail "3c. the page lists Alpha"
run_keeper A
wait_for 90 sh -c "docker logs $(kname A) 2>&1 | grep -q 'Starting the backup program'" || true
wait_for 30 handshake "$(kname A)" || true
if page_has_soon 150 "Waiting for you to set up email."; then pass "3d. the page shows 'Waiting for you to set up email.'"; else fail "3d. the page shows the email wait"; printf '%s\n' "$W_BODY" | grep -A3 "Alpha" | sed 's/^/      | /'; fi
has "Last checked" && pass "3e. the page says when it was last checked" || fail "3e. the last-checked line"

# --- 8. the page's port is not on the tunnel --------------------------------------------------

echo "== 8. port 8080 over the tunnel"
if connects "$(kname A)" 10.254.0.1 8080; then fail "8a. from a Keeper, port 8080 does not answer"; else pass "8a. from a Keeper, port 8080 does not answer"; fi
kx A nft delete table inet rbs >/dev/null 2>&1
if connects "$(kname A)" 10.254.0.1 8080; then fail "8b. with the Keeper's own firewall off, the Sender still blocks 8080"; else pass "8b. with the Keeper's own firewall off, the Sender still blocks 8080"; fi
sx sh -c 'ss -ltn | grep ":8080"' | grep -q '0.0.0.0:8080' && pass "8c. the page listens on the container's network (and is reached from the Docker network)" || fail "8c. the page's listener"

# --- 5. a stopped Keeper -----------------------------------------------------------------------

echo "== 5. a stopped Keeper"
docker stop -t 30 "$(kname A)" >/dev/null 2>&1
t0=$(date +%s)
if page_has_soon 40 "Can&#x27;t reach this Keeper"; then pass "5a. the page says 'Can't reach this Keeper' $(( $(date +%s) - t0 )) s after the stop"; else fail "5a. the page shows the Keeper as unreachable"; fi
web GET /
printf '%s\n' "$W_BODY" | grep -o "Can&#x27;t reach this Keeper[^<]*" | head -1 | sed 's/^/      /'
[ "${W_TIME%.*}" -lt 2 ] && pass "5b. the page still loads quickly ($W_TIME s)" || fail "5b. the page loads quickly ($W_TIME s)"

# --- 6. remove through the page ---------------------------------------------------------------

echo "== 6. remove through the page"
AID="$(field Alpha id)"; ANAMES="$(field Alpha names_key)"; AHOST="$(field Alpha ssh_host_key | cut -d' ' -f2)"; APUB="$(field Alpha public_key)"
web GET "/remove/$AID"
has "Backups to this Keeper stop" && [ "$(keeper_count)" = 1 ] && pass "6a. the confirm page asks first and removes nothing" || fail "6a. the confirm page"
web POST "/remove/$AID" --token-from "/remove/$AID"
[ "$W_STATUS" = 303 ] && [ "$(keeper_count)" = 0 ] && pass "6b. confirming removes the Keeper" || fail "6b. confirming removes the Keeper"
sx sh -c "test ! -e /appdata/screen/$AID.key" && pass "6c. its remote-screen key is deleted" || fail "6c. its remote-screen key is deleted"
sx sh -c "! grep -rq -e '$ANAMES' -e '$AHOST' -e '$AID' /appdata/keepers.json" && pass "6d. its names key, pinned host key and entry are gone" || fail "6d. its names key, host key and entry are gone"
sx sh -c "! wg show wg0 peers | grep -q '$APUB'" && [ "$(smbusers)" = 0 ] && [ "$(shares)" = 0 ] && pass "6e. its peer, SMB user and share are gone" || fail "6e. its peer, SMB user and share are gone"
web GET /
has "You have no Keepers yet" && pass "6f. the page shows no Keepers" || fail "6f. the page shows no Keepers"
docker rm -f "$(kname A)" >/dev/null 2>&1

# --- 7. restart keeps the password and the lock-out -------------------------------------------

echo "== 7. restart"
for i in 1 2 3 4 5; do web POST /login password=wrong; done
[ "$W_STATUS" = 429 ] || fail "7a. (set-up) the login is locked"
OLDJAR="$WORK/oldjar"
start_sender          # no SENDER_PASSWORD now
login "$PW1"
[ "$W_STATUS" = 429 ] && pass "7a. after a restart the lock-out is still there" || fail "7a. after a restart the lock-out is still there ($W_STATUS)"
web GET /
! has "Remove the password from the container settings" && pass "7b. without SENDER_PASSWORD the notice is gone" || fail "7b. the notice is gone"
sleep $((LOCK + 2))
login "$PW1"
[ "$W_STATUS" = 303 ] && pass "7c. the saved password still works after a restart with no password setting" || fail "7c. the saved password works after a restart"
cp "$JAR" "$OLDJAR"
web GET /
has "Your Keepers" && pass "7d. the session works" || fail "7d. the session works"
for i in 1 2; do web POST /login password=wrong; done
start_sender -e "SENDER_PASSWORD=$PW2"
web GET /
has 'name="password"' && ! has "Your Keepers" && pass "7e. a new SENDER_PASSWORD ends the old session" || fail "7e. a new SENDER_PASSWORD ends the old session"
rm -f "$JAR"; login "$PW1"
[ "$W_STATUS" = 401 ] && pass "7f. the old password no longer works" || fail "7f. the old password no longer works ($W_STATUS)"
login "$PW2"
[ "$W_STATUS" = 303 ] && pass "7g. the new password works" || fail "7g. the new password works ($W_STATUS)"
docker logs "$SENDER" 2>&1 | grep -q -e "$PW1" -e "$PW2" && fail "7h. no password is in the log" || pass "7h. no password is in the log"

echo
echo "TOTAL: $PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
