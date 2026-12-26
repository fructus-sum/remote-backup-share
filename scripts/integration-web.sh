#!/usr/bin/env bash
# Integration test for the Sender web page: password, lock-out, sessions, Add / Cancel / Remove,
# the Keeper list, the page's port, the recovery kit, the email step, the remote screen in the
# browser (over a WebSocket), safety-stop file names and the "Keeper silent" notice. A real Sender and one real Keeper, throw-away containers
# on one Docker network, nothing published; all removed on exit.
# The lock-out is shortened with the test-only setting RBS_TEST_LOCKOUT_SECONDS, and the silent
# limit with RBS_TEST_SILENT_SECONDS. The email form and stop approval use the Keeper's
# mail catcher over TLS. The remote screen is also checked in the browser.
# usage: scripts/integration-web.sh   (builds the images first if they are missing)
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ID="rbswit$$"
source "$REPO/scripts/integration-lib.sh"

LOCK=60                 # seconds the lock-out lasts in this test
SILENT=90               # seconds without an answer before a Keeper counts as silent (test only)
PW1="first test password"
PW2="second test password"
JAR="$WORK/jar"

# --- helpers ----------------------------------------------------------------------------------

start_sender() { # [docker env options...]: (re)start the Sender on the same volumes
  docker stop -t 30 "$SENDER" >/dev/null 2>&1; docker rm -f "$SENDER" >/dev/null 2>&1
  init_keys app
  docker run -d --name "$SENDER" --network "$NET" "${LIMITS[@]}" "${SOPTS[@]}" --restart unless-stopped \
    -e SENDER_ENDPOINT="$SENDER:51820" -e TZ=Europe/Berlin -e RBS_TEST_LOCKOUT_SECONDS=$LOCK -e RBS_TEST_SILENT_SECONDS=$SILENT "$@" \
    -v "$DATA_MOUNT" -v "$ID-app:/appdata" "$SIMG" >/dev/null
  wait_for 90 sender_ready_web
  SENDER_IP="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$SENDER")"
}
sender_ready_web() { local l; l="$(docker logs "$SENDER" 2>&1)"; grep -q "The web page is ready" <<<"$l" && connects "$SENDER" 10.254.0.1 445; }
web_reply() { # OUTPUT of web_client.py: sets W_STATUS, W_BODY, W_TIME, W_COOKIE
  local out="$1"
  W_STATUS="$(printf '%s\n' "$out" | sed -n 's/^STATUS //p' | head -1)"
  W_TIME="$(printf '%s\n' "$out" | sed -n 's/^TIME //p' | head -1)"
  W_COOKIE="$(printf '%s\n' "$out" | sed -n 's/^COOKIE //p' | head -1)"
  W_BODY="$out"
}
web() { # METHOD PATH [args...]
  web_reply "$(docker exec "$ID-web" python /t/web_client.py "http://$SENDER_IP:8080" "/w/$(basename "$JAR")" "$@" 2>&1)"
}
command_web() { # PATH, with form fields on stdin
  local path="$1"
  web_reply "$(docker exec -i "$ID-web" python -c '
import runpy, sys
path, base, jar = sys.argv[1:]
fields = sys.stdin.read().splitlines()
sys.argv = ["/t/web_client.py", base, jar, "POST", path, "--token-from", path, *fields]
runpy.run_path("/t/web_client.py", run_name="__main__")
' "$path" "http://$SENDER_IP:8080" "/w/$(basename "$JAR")" 2>&1)"
}
ws() { # KEEPER_ID [client options] [steps]: the remote screen over a WebSocket
  docker exec "$ID-web" python /t/web_client.py "http://$SENDER_IP:8080" "/w/$(basename "$JAR")" WS "$@" 2>&1
}
poll_gone() { # seconds text: poll the home page until it no longer shows the text
  local n="$1" text="$2"
  for _ in $(seq "$n"); do web GET /; has "$text" || return 0; sleep 2; done
  return 1
}
has() { [[ "$W_BODY" == *"$1"* ]]; }
login() { web POST /login "password=$1"; }
code_from_page() { printf '%s\n' "$W_BODY" | sed -n 's/.*<pre>\([^<]*\)<\/pre>.*/\1/p' | head -1; }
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
wait_for 90 sender_ready_web && pass "0b. the Sender starts, with its web page" || { fail "0b. the Sender starts"; docker logs "$SENDER" 2>&1 | tail -15; exit 1; }

# --- 1. no password, then the password and the lock-out ---------------------------------------

echo "== 1. password and lock-out"
web GET /
[ "$W_STATUS" = 200 ] && has "SENDER_PASSWORD" && has "No password has been set yet" && ! has 'name="password"' && pass "1a. with no password set, the login page says how to set one" || fail "1a. the login page without a password"
web POST /login password=whatever
[ "$W_STATUS" = 200 ] && ! has '<h1>Home</h1>' && pass "1b. nobody gets in without a password" || fail "1b. nobody gets in without a password"

start_sender -e "SENDER_PASSWORD=short"
web GET /
has "too short" && pass "1c. a too-short password is not saved, and the login page says so" || fail "1c. a too-short password is refused"
sx sh -c 'test ! -e /appdata/web/password.json' && pass "1d. nothing was stored for it" || fail "1d. nothing was stored for it"

start_sender -e "SENDER_PASSWORD=$PW1"
sx sh -c 'test "$(stat -c %a /appdata/web/password.json)" = 600 && ! grep -q "first test" /appdata/web/password.json' && pass "1e. the password is saved as a root-only hash" || fail "1e. the password is saved as a root-only hash"
grep -q "$PW1" <<<"$(docker logs "$SENDER" 2>&1)" && fail "1f. the password is not in the log" || pass "1f. the password is not in the log"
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
has '<h1>Home</h1>' && has "Your password is saved. Now delete SENDER_PASSWORD from the container settings and restart once." && pass "1l. the home page loads, with the 'remove the password' notice" || fail "1l. the home page and the notice"
sx sh -c 'grep -q . /appdata/web/sessions.json' && ! sx sh -c "grep -q \"$(cut -d= -f2 "$JAR")\" /appdata/web/sessions.json" && pass "1m. only a hash of the session is stored" || fail "1m. only a hash of the session is stored"

# --- 2. forms are protected -------------------------------------------------------------------

echo "== 2. forms are protected"
web POST /keepers/add name=NoToken
[ "$W_STATUS" = 403 ] && pass "2a. a POST without the form token is refused" || fail "2a. a POST without the form token is refused"
web POST /keepers/add name=Foreign --token-from /keepers/add --header "Origin: http://evil.example"
[ "$W_STATUS" = 403 ] && pass "2b. a POST with a foreign Origin is refused" || fail "2b. a POST with a foreign Origin is refused"
web POST /keepers/add name=Foreign2 --token-from /keepers/add --header "Referer: http://evil.example/x"
[ "$W_STATUS" = 403 ] && pass "2c. a POST with a foreign Referer is refused" || fail "2c. a POST with a foreign Referer is refused"
[ "$(waiting_entries)" = 0 ] && pass "2d. none of them made a code" || fail "2d. none of them made a code"

# --- 4. cancel a waiting code -----------------------------------------------------------------

echo "== 4. cancel a waiting code"
web POST /keepers/add name=Cancelled --token-from /keepers/add
CODE_C="$(code_from_page)"
[[ "$CODE_C" =~ ^RBS1-[A-Za-z0-9_-]+$ ]] && pass "4a. Add shows a pairing code once, with a Copy button" || fail "4a. Add shows a pairing code once"
has "Copy the message for your friend" && has "RBS_PAIRING_CODE" && has "works once and only for 24 hours" || fail "4a2. the page has the Copy button and the steps"
web GET /
has "Waiting for Cancelled to pair." && has "Code runs out" && ! has "$CODE_C" && pass "4b. the home page lists it as waiting, without the code" || fail "4b. the waiting row"
sx rbs-sender keeper list | grep -q "waiting" && pass "4c. keeper list shows it too" || fail "4c. keeper list shows the waiting code"
[ "$(waiting_entries)" = 1 ] && [ "$(peers)" = 1 ] || fail "4d. one entry and one one-time peer before cancelling"
CID="$(printf '%s\n' "$W_BODY" | sed -n 's/.*action="\/cancel\/\([0-9a-f]*\)".*/\1/p' | head -1)"
web POST "/cancel/$CID" --token-from /
[ "$W_STATUS" = 303 ] && [ "$(waiting_entries)" = 0 ] && [ "$(peers)" = 0 ] && pass "4d. Cancel removes the entry and its one-time peer" || fail "4d. Cancel removes the entry and its one-time peer"
[[ "$(sx nft list table inet rbs 2>&1)" == *"7480"* ]] && fail "4e. the pairing port is closed again" || pass "4e. the pairing port is closed again"
web POST /keepers/add name=Cancelled --token-from /keepers/add
CODE_C2="$(code_from_page)"; web POST /keepers/add name=Cancelled --token-from /keepers/add
has "already exists or has a code waiting" && pass "4f. a used name gives a plain error" || fail "4f. a used name gives a plain error"
CID="$(sx python -c 'import json,glob;print(json.load(open(glob.glob("/appdata/pairing/*.json")[0]))["id"])')"
web POST "/cancel/$CID" --token-from /

# --- 3. add through the page, pair a real Keeper ----------------------------------------------

echo "== 3. add through the page, a real Keeper pairs"
web POST /keepers/add name=Alpha --token-from /keepers/add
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

# --- 9. recovery kit ---------------------------------------------------------------------------

echo "== 9. recovery kit"
AID="$(field Alpha id)"
web GET /kit
[ "$W_STATUS" = 200 ] && has "Type your web page password again" && ! has "MASTER KEY" && pass "9a. the kit page asks for the password and shows no kit" || fail "9a. the kit page asks for the password"
web POST /kit "password=wrong" --token-from /kit
[ "$W_STATUS" = 401 ] && ! has "MASTER KEY" && has "not right" && pass "9b. a wrong password is refused and shows no kit" || fail "9b. a wrong password is refused"
[ "$(sx python -c 'import json;print(json.load(open("/appdata/web/lockout.json"))["fails"])')" = 1 ] && pass "9c. the wrong try counts towards the lock-out" || fail "9c. the wrong try counts towards the lock-out"
web POST /kit "password=$PW1" --token-from /kit
[ "$W_STATUS" = 200 ] && has "MASTER KEY" && has "It never changes" && pass "9d. the right password shows the kit" || fail "9d. the right password shows the kit"
printf '%s' "$W_BODY" | python3 -c '
import html, re, sys
text = html.unescape(re.search(r"<pre id=\"kit\">(.*?)</pre>", sys.stdin.read(), re.S)[1])
out = sys.argv[1]
parts = re.split(r"^(PASSWORD|MASTER KEY|SETTINGS FILE \(gocryptfs.conf\)|RESTORE INSTRUCTIONS)\n", text, flags=re.M)
open(out + "/kit.txt", "w").write(text)
for name, body in zip(parts[1::2], parts[2::2]):
    if name == "RESTORE INSTRUCTIONS":
        continue
    fn = {"PASSWORD": "password.txt", "MASTER KEY": "masterkey.txt"}.get(name, "gocryptfs.conf")
    open(out + "/" + fn, "w").write(body.strip() + "\n")' "$(mkdir -p "$WORK/kit" && echo "$WORK/kit")"
MK="$(sx sh -c 'gocryptfs-xray -dumpmasterkey /appdata/gocryptfs.conf < /appdata/gocryptfs.pass')"
[ "$(tr -d '\n-' < "$WORK/kit/masterkey.txt")" = "$MK" ] && [ "$(cat "$WORK/kit/password.txt")" = "$(sx cat /appdata/gocryptfs.pass)" ] && pass "9e. the kit holds the real master key and password" || fail "9e. the kit holds the real master key and password"
grep -q -e "$MK" -e "$(cat "$WORK/kit/password.txt")" <<<"$(docker logs "$SENDER" 2>&1)" && fail "9f. the kit is not in the log" || pass "9f. the kit is not in the log"
web GET /
has "Save your recovery kit" && has "Save your recovery kit first" && has "Set up email for Alpha" && pass "9g. Home puts saving the kit first" || fail "9g. the kit and email tasks"
web GET "/email/$AID"
has "Save your recovery kit first" && ! has 'id="term"' && pass "9h. the email page itself waits for the kit" || fail "9h. the email page waits for the kit"
web POST /kit/saved --token-from /kit
[ "$W_STATUS" = 303 ] && sx sh -c 'test "$(stat -c %a /appdata/web/kit.json)" = 600 && grep -q saved /appdata/web/kit.json' && pass "9i. 'I've saved it' stores the date (root-only)" || fail "9i. saving stores the date"
web GET /
! has "Save your recovery kit" && pass "9j. the notice is gone after saving" || fail "9j. the notice is gone after saving"

echo "== 9k. the guide and the print view"
grep -q "^RESTORE INSTRUCTIONS$" "$WORK/kit/kit.txt" && grep -q "Option A" "$WORK/kit/kit.txt" && [ "$(grep -n '^SETTINGS FILE' "$WORK/kit/kit.txt" | cut -d: -f1)" -lt "$(grep -n '^RESTORE INSTRUCTIONS$' "$WORK/kit/kit.txt" | cut -d: -f1)" ] && python3 -c 'import json,sys;json.load(open(sys.argv[1]))' "$WORK/kit/gocryptfs.conf" && pass "9k. the kit file carries the instructions after the settings file, which is still intact" || fail "9k. the kit file carries the instructions"
rm -f "$JAR"
web GET /restore-help
[ "$W_STATUS" = 200 ] && has "Restore your files with Docker" && has "Option C" && ! has "MASTER KEY" && pass "9l. the guide page opens without a login and holds no kit" || fail "9l. the guide page opens without a login"
web GET /
has 'href="/restore-help"' && pass "9m. the login page links to the guide" || fail "9m. the login page links to the guide"
web POST /login "password=$PW1"
web GET /
has 'href="/restore-help"' && pass "9n. the home page links to the guide" || fail "9n. the home page links to the guide"
web GET /kit/print
[ "$W_STATUS" = 404 ] && pass "9o. the print view cannot be opened as a link" || fail "9o. the print view cannot be opened as a link"
web POST /kit/print "ticket=none" --token-from /kit
[ "$W_STATUS" = 403 ] && ! has "MASTER KEY" && ! has "$MK" && pass "9p. the print view is refused without the password step" || fail "9p. the print view is refused without the password step"
web POST /kit "password=$PW1" --token-from /kit
TICKET="$(printf '%s\n' "$W_BODY" | sed -n 's/.*action="\/kit\/print"[^>]*>[^<]*<input[^>]*>[^<]*<input[^>]*name="ticket" value="\([^"]*\)".*/\1/p' | head -1)"
web POST /kit/print "ticket=$TICKET" --token-from /kit
[ "$W_STATUS" = 200 ] && has "Keep this safe and away from this NAS" && has "$(tr -d '\n' < "$WORK/kit/masterkey.txt")" && has "Option A: any computer with Docker" && pass "9q. after the password step the print view shows the master key and the instructions" || fail "9q. the print view after the password step"
web POST /kit/print "ticket=$TICKET" --token-from /kit
[ "$W_STATUS" = 403 ] && ! has "$(tr -d '\n' < "$WORK/kit/masterkey.txt")" && pass "9r. the print ticket works once" || fail "9r. the print ticket works once"

# --- 9s. check my recovery kit ------------------------------------------------------------------

echo "== 9s. check my recovery kit"
web GET /recovery
has 'href="/kit/check"' && has "Test my kit" && pass "9s. Recovery offers Test my kit" || fail "9s. Recovery offers the check"
web POST /kit/check "kit=$(cat "$WORK/kit/kit.txt")" --token-from /kit/check
[ "$W_STATUS" = 200 ] && has "Your recovery kit matches this Sender. Keep it safe, away from this NAS." && pass "9t. the kit saved from the page matches" || fail "9t. the kit saved from the page matches"
web POST /kit/check "kit=$(tr -d '\n' < "$WORK/kit/masterkey.txt")" --token-from /kit/check
[ "$W_STATUS" = 200 ] && has "The master key matches. This kit has no settings file or password" && pass "9u. the master key line alone matches, and the page says only it was checked" || fail "9u. the master key line alone"
# A kit from another Sender: a new set of keys made in a throw-away container.
tool --user "$(id -u):$(id -g)" -v "$ID-data:/data:ro" -v "$WORK:/w" --entrypoint sh "$SIMG" -c '
  set -e; d=/w/other; mkdir -p $d; echo "another sender password" > $d/pw
  gocryptfs -init -reverse -q -config $d/conf -passfile $d/pw /data
  key="$(gocryptfs-xray -dumpmasterkey $d/conf < $d/pw)"
  { printf "PASSWORD\nanother sender password\n\nMASTER KEY\n%s\n\nSETTINGS FILE (gocryptfs.conf)\n" "$key"; cat $d/conf; } > $d/kit.txt'
web POST /kit/check "kit=$(cat "$WORK/other/kit.txt")" --token-from /kit/check
[ "$W_STATUS" = 200 ] && has "This kit does not match this Sender" && has "Not matching: the settings file, password and master key." && pass "9v. a kit from another Sender does not match" || fail "9v. a kit from another Sender"
python3 - "$WORK/kit/kit.txt" "$WORK/kit/kit-typo.txt" <<'PY'
import sys
lines = open(sys.argv[1]).read().split("\n")
i = lines.index("PASSWORD") + 1
lines[i] = lines[i][:-1] + ("a" if lines[i][-1] != "a" else "b")
open(sys.argv[2], "w").write("\n".join(lines))
PY
web POST /kit/check "kit=$(cat "$WORK/kit/kit-typo.txt")" --token-from /kit/check
[ "$W_STATUS" = 200 ] && has "This kit does not match this Sender" && has "Not matching: the password." && pass "9w. one changed character in the password says the password is wrong" || fail "9w. one changed character in the password"
MKTXT="$(tr -d '\n' < "$WORK/kit/masterkey.txt")"
! has "$MKTXT" && ! has "$(cat "$WORK/kit/password.txt")" && pass "9x. no secret is shown in the reply" || fail "9x. no secret is shown in the reply"
grep -q "A recovery kit was checked: it matched." <<<"$(docker logs "$SENDER" 2>&1)" && grep -q "A recovery kit was checked: it did not match." <<<"$(docker logs "$SENDER" 2>&1)" && ! grep -q -e "$MKTXT" -e "$(cat "$WORK/kit/password.txt")" <<<"$(docker logs "$SENDER" 2>&1)" && pass "9y. the log says only that a kit was checked" || { fail "9y. the log"; for w in "it matched." "it did not match."; do docker logs "$SENDER" 2>&1 | grep -c "A recovery kit was checked: $w" | sed "s/^/      | lines with '$w': /"; done; docker logs "$SENDER" 2>&1 | grep -c -e "$MKTXT" -e "$(cat "$WORK/kit/password.txt")" | sed 's/^/      | lines with a secret: /'; }
sx sh -c 'ls -A /appdata | grep -q "gocryptfs.conf.check"' && fail "9z. no temp file is left" || pass "9z. no temp file is left"
web GET /

# --- 10. the email step ------------------------------------------------------------------------

echo "== 10. the email step"
page_has_soon 40 'href="/email/' && pass "10a. after the kit is saved, Home offers Set up email" || fail "10a. Home offers Set up email"
for _ in $(seq 40); do
  web GET "/email/$AID"
  has 'name="security" value="ssl"' && break
  sleep 2
done
has 'name="security" value="ssl"' && has "Use the remote screen instead" && ! has 'value="none"' && pass "10b. commands key confirmed and the email form is ready" || fail "10b. email form with confirmed commands key"
web GET "/email/$AID?screen=1"
has 'id="term"' && has "Confirm this address" && has "Backups start by themselves" && pass "10h. the remote screen is still available for email" || fail "10h. the remote screen fallback"
# Use BC's existing mail catcher with TLS and a test-only SMTP login.
git -C "$HOME/code/BackupController" show v0.7.0:scripts/container-test/mailsink.py > "$WORK/mailsink.py"
python3 - "$WORK/mailsink.py" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
source = path.read_text().replace("import socketserver", "import socketserver\nimport ssl")
source = source.replace(
    'self.reply("250 sink")',
    'self.reply("250-sink\\r\\n250 AUTH PLAIN")\n'
    '            elif word.startswith("AUTH PLAIN "):\n'
    '                self.reply("235 authenticated")',
)
source = source.replace(
    "        server.serve_forever()",
    '        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)\n'
    '        context.load_cert_chain("/tmp/mail-cert.crt", "/tmp/mail-cert.key")\n'
    "        server.socket = context.wrap_socket(server.socket, server_side=True)\n"
    "        server.serve_forever()",
)
path.write_text(source)
PY
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
  -addext subjectAltName=DNS:localhost -keyout "$WORK/mail-cert.key" -out "$WORK/mail-cert.crt" >/dev/null 2>&1
docker cp "$WORK/mailsink.py" "$(kname A):/tmp/mailsink.py"
docker cp "$WORK/mail-cert.key" "$(kname A):/tmp/mail-cert.key"
docker cp "$WORK/mail-cert.crt" "$(kname A):/tmp/mail-cert.crt"
kx A sh -c 'cp /tmp/mail-cert.crt /usr/local/share/ca-certificates/rbs-test-mail.crt && update-ca-certificates' >"$WORK/mail-trust.log" 2>&1
docker exec -d "$(kname A)" python3 /tmp/mailsink.py
sleep 1
MAIL_PW="test-only mail password"
{
  printf '%s\n' "action=save" "server=localhost" "port=2525" "security=ssl" "user=backup@example.org"
  printf '%s\n' "password=$MAIL_PW" "to=owner@example.org" "web_password=$PW1"
} | {
  command_web "/email/$AID"
  # command_web runs in a pipeline subshell, so check the response here.
  [ "$W_STATUS" = 200 ] && has "Saved. Send a test email" && ! has "$MAIL_PW" && ! has "$PW1"
} && pass "10i. web email settings saved without refilling either password" || fail "10i. web email settings saved"
out="$(ws "$AID" "expect:Backup Controller" "send:m" "expect:Recent activity" "send:jjjjj" "sleep:1" "send:\r" "expect:Choose a job to change" "send:jjj" "sleep:1" "send:\r" "expect:Confirm this address" close)"
[ "$(printf '%s\n' "$out" | grep -c '^EXPECT ok')" = 4 ] && pass "10e. in the remote screen, More > Settings > Email > Confirm this address exists" || { fail "10e. More > Settings > Email > Confirm this address"; printf '%s\n' "$out" | grep -E '^(EXPECT|WSSTATUS)'; }
web POST "/email/$AID" action=test --token-from "/email/$AID"
has "Test email sent." && pass "10j. web test email sent" || fail "10j. web test email sent"
web POST "/email/$AID" action=send --token-from "/email/$AID"
has "We sent a code to o***@example.org." && pass "10k. email confirmation code sent" || fail "10k. email confirmation code sent"
mail_code() {
  docker exec -i "$(kname A)" python3 - <<'PY'
import email, glob, re
for path in sorted(glob.glob("/marks/mail/*.eml"), reverse=True):
    with open(path, "rb") as handle:
        msg = email.message_from_binary_file(handle)
    match = re.search(r"(?:enter this code|Your code): (\d{4}) ?(\d{4})", msg.get_payload(decode=True).decode())
    if match:
        print(f"{match[1]} {match[2]}")
        break
else:
    raise SystemExit(1)
PY
}
EMAIL_CODE="$(mail_code)"
printf '%s\n' "action=confirm" "code=$EMAIL_CODE" | {
  command_web "/email/$AID"
  has "Address confirmed." && has "Backups start by themselves once the address is confirmed"
} && pass "10c. web address confirmed with the mail catcher's code" || fail "10c. web address confirmed"
wait_for 120 sh -c "! docker exec $(kname A) backupctl status 2>&1 | grep -q FROZEN" && pass "10f. the Keeper clears the email hold itself" || fail "10f. the Keeper clears the email hold"
wait_for 180 sh -c "! docker exec $(kname A) pgrep -x rsync"
if poll_gone 60 "finish the email step" && ! has 'href="/email/'; then pass "10g. the row goes back to the normal wording"; else fail "10g. the row goes back to the normal wording"; fi

# --- 11. safety stop with real file names -----------------------------------------------------

echo "== 11. safety-stop file names"
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'mkdir -p /data/many && for i in $(seq -w 1 200); do f="/data/many/stopfile-$i-ünï.txt"; echo "original $i" > "$f"; touch -d @1700000000 "$f"; done'
wait_for 180 sh -c "! docker exec $(kname A) pgrep -x rsync"
kx A backupctl container run-now >"$WORK/r1.log" 2>&1
tool -v "$ID-data:/data" --entrypoint sh "$SIMG" -c 'cd /data/many && for i in $(seq -w 1 130); do echo "changed $i" > "stopfile-$i-ünï.txt"; touch -d @1700100000 "stopfile-$i-ünï.txt"; done; rm -f stopfile-19[0-2]-*'
for _ in 1 2 3 4; do
  kx A backupctl incidents 2>&1 | grep -Eq '^ +[^ ]+ +[^ ]+ +open ' && break
  wait_for 120 sh -c "! docker exec $(kname A) pgrep -x rsync"
  kx A backupctl container run-now >"$WORK/r2.log" 2>&1
done
if wait_for 40 sh -c "docker exec $(kname A) backupctl incidents 2>&1 | grep -Eq '^ +[^ ]+ +[^ ]+ +open '"; then pass "11a. a real safety stop was raised on the Keeper"; else fail "11a. a real safety stop was raised"; head -8 "$WORK/r2.log" | sed 's/^/      | /'; kx A sh -c 'tail -n 4 /var/log/backup-controller/events-current.jsonl | cut -c1-250' | sed 's/^/      | /'; fi
if page_has_soon 90 "Review the stop"; then pass "11b. Home says a safety stop needs you, with Review the stop"; else fail "11b. Home has Review the stop"; fi
web GET "/stops/$AID"
n="$(printf '%s\n' "$W_BODY" | grep -o '<li>files/many/stopfile-[0-9]*-ünï.txt</li>' | wc -l)"
[ "$W_STATUS" = 200 ] && [ "$n" -ge 100 ] && has "Deleted (3)" && has "Changed (131)" && pass "11c. the page shows the real, decrypted file names ($n of them)" || { fail "11c. the page shows the decrypted names ($n)"; printf '%s\n' "$W_BODY" | grep -o '<summary[^>]*>[^<]*</summary>' | head -8; printf '%s\n' "$W_BODY" | grep -o 'does not say which[^<]*\|cut short[^<]*\|must be updated[^<]*' | head -3; }
printf '%s\n' "$W_BODY" | grep -q '<li>[A-Za-z0-9_-]\{20,\}' && fail "11d. no encrypted name is shown" || pass "11d. no encrypted name is shown"
STOP_ID="$(printf '%s' "$W_BODY" | sed -n 's/.*name="stop" value="\([^"]*\)".*/\1/p' | head -1)"
web POST "/stops/$AID" action=send "stop=$STOP_ID" --token-from "/stops/$AID"
has "We sent a code to o***@example.org." && pass "11i. sends a stop approval code" || fail "11i. sends a stop approval code"
APPROVE_CODE="$(mail_code)"
WRONG_CODE="0000 0000"
[ "$APPROVE_CODE" != "$WRONG_CODE" ] || WRONG_CODE="1111 1111"
printf '%s\n' "action=approve" "stop=$STOP_ID" "code=$WRONG_CODE" | {
  command_web "/stops/$AID"
  has "That code is not right." && has "tries left."
} && pass "11j. wrong code leaves the stop in place" || fail "11j. wrong code leaves the stop in place"
printf '%s\n' "action=approve" "stop=$STOP_ID" "code=$APPROVE_CODE" | {
  command_web "/stops/$AID"
  has "Approved. Backups for" && has "This Keeper has no safety stops waiting."
} && pass "11k. the emailed code approves the stop immediately" || fail "11k. stop approval"
# A stand-in names service with bad paths: a Keeper entry on the Sender's own tunnel address.
docker cp "$REPO/docker/test/standin_names.py" "$SENDER:/tmp/standin_names.py"
sx python - <<'PY'
import json
f = "/appdata/keepers.json"
d = json.load(open(f))
k = dict(d["keepers"][0])
k.update(id="ab12cd", name="Stand-in", addr="10.254.0.1", public_key="standin", names_key="standinkey" * 4)
d["keepers"].append(k)
json.dump(d, open(f, "w"))
PY
docker exec -d "$SENDER" python /tmp/standin_names.py 10.254.0.1
sleep 2
web GET /stops/ab12cd
if [ "$W_STATUS" = 200 ] && has "(a file name that could not be read)" && ! has "Something went wrong" && ! has "etc/passwd" && ! has "<script>alert"; then pass "11e. bad paths from a Keeper show the plain fallback, not an error"; else fail "11e. bad paths show the plain fallback ($W_STATUS)"; fi
has "The Keeper does not say which of these were deleted." && has "Open the remote screen" && ! has "Email me a code" && pass "11l. older Keeper stops keep the remote-screen route" || fail "11l. older Keeper fallback"
sx sh -c 'kill $(cat /tmp/standin.pid)'
sx python - <<'PY'
import json
f = "/appdata/keepers.json"
d = json.load(open(f))
d["keepers"] = [k for k in d["keepers"] if k["id"] != "ab12cd"]
json.dump(d, open(f, "w"))
PY
[ "$(keeper_count)" = 1 ] && pass "11f. the stand-in is removed again" || fail "11f. the stand-in is removed again"
# The kit opens a copy of the Keeper's backup (the restore guide's Linux steps).
decrypt_kit() { # config|masterkey
  tool "${SOPTS[@]}" -e "ENC=$(denc)" -v "$ID-kA-backups:/backups:ro" -v "$WORK/kit:/kit:ro" -v "$ID-data:/data:ro" --entrypoint sh "$SIMG" -c '
set -e
snap=$(ls -1d /backups/$ENC/snapshots/* | sort | tail -1)
mkdir /plain
if [ "$1" = config ]; then
  gocryptfs -ro -nosyslog -config /kit/gocryptfs.conf -passfile /kit/password.txt "$snap" /plain
else
  gocryptfs -ro -nosyslog -aessiv -masterkey="$(cat /kit/masterkey.txt)" "$snap" /plain
fi
diff -r /data/docs /plain/docs
test -f "/plain/many/stopfile-199-ünï.txt"
fusermount3 -u /plain' sh "$1"
}
out="$(decrypt_kit config 2>&1)"; [ $? = 0 ] && pass "11g. the kit (settings file and password) opens a copy of the Keeper's backup" || { fail "11g. the kit opens a copy of the backup"; echo "$out" | tail -5; }
out="$(decrypt_kit masterkey 2>&1)"; [ $? = 0 ] && pass "11h. the kit's master key alone opens it too" || { fail "11h. the master key opens the backup"; echo "$out" | tail -5; }

# --- 14. download the Keeper's logs -----------------------------------------------------------

echo "== 14. download the Keeper's logs"
logs_get() { # RANGE OUT: sets W_STATUS and W_BODY; the files go to $WORK/OUT
  web_reply "$(docker exec "$ID-web" python /t/logs_client.py "http://$SENDER_IP:8080" "/w/$(basename "$JAR")" "$AID" "$1" "/w/$2" 2>&1)"
}
restart_keeper_a() { # [docker env options...]: a new container on the same folders, like an update
  docker stop -t 30 "$(kname A)" >/dev/null 2>&1; docker rm -f "$(kname A)" >/dev/null 2>&1
  run_keeper A "$@"
  wait_for 90 sh -c "docker logs $(kname A) 2>&1 | grep 'Starting the backup program' >/dev/null"
  wait_for 60 handshake "$(kname A)"
  wait_for 60 connects "$SENDER" "$A_ADDR" 22
}
A_ADDR="$(sx python -c 'import json, sys; print(next(k["addr"] for k in json.load(open("/appdata/keepers.json"))["keepers"] if k["id"] == sys.argv[1]))' "$AID")"
ENC_A="$(denc)"
# Real secrets and a real encrypted path, put into both logs: the first must not arrive, the second
# must arrive with its real name.
kx A env "ENC=$ENC_A" python3 - <<'PY'
import os
import time
from pathlib import Path

folder = Path("/backups") / os.environ["ENC"] / "snapshots"
snap = sorted(p for p in folder.iterdir() if not p.name.startswith("."))[-1]
inside = sorted(p.name for p in snap.iterdir() if p.is_dir())
names_key = Path("/etc/backup-controller/names-endpoint.key").read_text().strip()
private = Path("/var/lib/rbs/wg/private.key").read_text().strip()
share = next(
    line.partition("=")[2]
    for line in Path("/var/lib/rbs/smb.credentials").read_text().splitlines()
    if line.startswith("password=")
)
text = [f"planted path {snap}/{name}" for name in inside]
text += [f"planted {value} end" for value in (names_key, private, share)]
text += ["planted from 192.168.77.5 and planted-person@example.org"]
own = Path("/var/lib/rbs/logs/keeper.log")
service = Path("/var/log/backup-controller/service.log")
like = next(
    line for line in reversed(service.read_text().splitlines()) if line[:4].isdigit() and " " in line
)
with own.open("a") as f:
    f.writelines(f"{time.strftime('%Y-%m-%d %H:%M:%S')} keeper: {line}\n" for line in text)
with service.open("a") as f:
    f.writelines(f"{like} {line}\n" for line in text)
PY
kx A sh -c 'cat /etc/backup-controller/names-endpoint.key /var/lib/rbs/wg/private.key /var/lib/rbs/wg/preshared.key; sed -n "s/^password=//p" /var/lib/rbs/smb.credentials' | grep . >"$WORK/secrets"
web GET "/keeper/$AID"
has "Open logs" && pass "14a. the Keeper's page has Open logs" || fail "14a. the Keeper's page has Open logs"
web GET "/logs/$AID"
has "How far back?" && has "Download logs" && pass "14b. the Logs page has the choice and the button" || fail "14b. the Logs page"
logs_get 24h logs1
if [ "$W_STATUS" = 200 ] && has "TYPE application/zip" && has "MEMBERS backup-program.txt keeper.txt" && has "Alpha-logs-$(date +%Y)"; then pass "14c. a zip with both logs arrives, named after the Keeper"; else fail "14c. the zip arrives ($W_STATUS)"; printf '%s\n' "$W_BODY" | grep -o 'role="alert".*' | head -3; fi
[ "$(grep -c 'planted path /backups/files/snapshots/[^/]*/\(docs\|many\)$' "$WORK/logs1/keeper.txt")" -ge 2 ] && pass "14d. the Keeper's log shows real names" || { fail "14d. real names in the Keeper's log"; grep "planted path" "$WORK/logs1/keeper.txt" | head -4; }
[ "$(grep -c 'planted path /backups/files/snapshots/[^/]*/\(docs\|many\)$' "$WORK/logs1/backup-program.txt")" -ge 2 ] && pass "14e. the backup program's log shows real names" || { fail "14e. real names in the backup program's log"; grep "planted path" "$WORK/logs1/backup-program.txt" | head -4; tail -n 3 "$WORK/logs1/backup-program.txt"; }
if [ "$(wc -l <"$WORK/secrets")" -ge 4 ] && [ "$(grep -h '^.*planted .* end' "$WORK"/logs1/*.txt | wc -l)" -ge 6 ] && ! grep -qFf "$WORK/secrets" "$WORK"/logs1/*.txt; then pass "14f. no key or password is in the files"; else fail "14f. no key or password is in the files"; fi
! grep -q -e "192.168.77.5" -e "planted-person" "$WORK"/logs1/*.txt && pass "14g. local addresses and emails are hidden" || fail "14g. local addresses and emails are hidden"
kx A grep -q "Your friend downloaded the logs (last 24 hours)" /var/lib/rbs/logs/keeper.log && grep "Your friend downloaded the logs (last 24 hours)" <<<"$(docker logs "$(kname A)" 2>&1)" >/dev/null && pass "14h. the Keeper notes the download, also in the container's log" || fail "14h. the Keeper notes the download"
restart_keeper_a -e ALLOW_LOG_DOWNLOAD=no
logs_get all logs2
has "The Keeper&#x27;s owner has turned off log downloads." && [ ! -e "$WORK/logs2" ] && pass "14i. the owner's off switch is respected" || { fail "14i. the off switch"; printf '%s\n' "$W_BODY" | grep -o 'role="alert".*' | head -3; }
restart_keeper_a
logs_get all logs3
[ "$W_STATUS" = 200 ] && grep -q "planted path" "$WORK/logs3/keeper.txt" && pass "14j. the log from before the new container is still there" || fail "14j. the older log is still there"
# A Keeper from before this feature: its key runs the backup program's own command.
kx A sh -c 'sed -i "s#/usr/local/bin/rbs-keeper remote-command#/usr/local/bin/backupctl remote-command#" /etc/sudoers.d/rbs-remote && for f in $(grep -rl "rbs-keeper remote-command" /etc/ssh /var/lib/rbs /run /home 2>/dev/null); do sed -i "s#/usr/local/bin/rbs-keeper remote-command#/usr/local/bin/backupctl remote-command#" "$f"; done'
logs_get 24h logs4
has "This Keeper needs an update before you can download its logs." && pass "14k. an older Keeper says it needs an update" || { fail "14k. an older Keeper"; printf '%s\n' "$W_BODY" | grep -o 'role="alert".*' | head -3; }
restart_keeper_a
page_has_soon 60 "Alpha" >/dev/null

# --- 12. the remote screen in the browser -----------------------------------------------------

echo "== 12. the remote screen"
# The screen keeps running when closed, so start from a clean one: quit whatever earlier steps left.
ws "$AID" "sleep:2" "key:esc" "key:esc" "key:esc" "send:q" "sleep:3" close >/dev/null
sleep 6
out="$(ws "$AID" "expect:Backup Controller" "send:b" "expect:Start the scheduled backup now" "key:esc" "sleep:1" close)"
[ "$(printf '%s\n' "$out" | grep -c '^EXPECT ok')" = 2 ] && grep -q '^WSSTATUS 101' <<<"$out" && pass "12a. the screen opens for Alpha, shows BC's screen, takes a key, closes" || { fail "12a. the screen opens"; printf '%s\n' "$out" | tail -5; }
out="$(ws "$AID" "expect:Backup Controller" "key:enter" "sleep:2" "key:down" "key:esc" "sleep:1" "send:b" "expect:Start the scheduled backup now" "key:esc" "sleep:1" close)"
[ "$(printf '%s\n' "$out" | grep -c '^EXPECT ok')" = 2 ] && pass "12a2. the key bar's Enter, Down and Esc bytes reach BC and its screen reacts" || { fail "12a2. the key bar's bytes reach BC"; printf '%s\n' "$out" | tail -8; }
sleep 6
out="$(ws "$AID" --no-cookie)"; grep -q '^WSSTATUS 401' <<<"$out" && pass "12b. without a session the upgrade is refused" || fail "12b. without a session the upgrade is refused"
out="$(ws "$AID" --origin http://evil.example)"; grep -q '^WSSTATUS 403' <<<"$out" && pass "12c. with a foreign Origin the upgrade is refused" || fail "12c. with a foreign Origin the upgrade is refused"
out="$(ws "$AID" close)"; T="$(printf '%s\n' "$out" | sed -n 's/^TICKET //p')"
out="$(ws "$AID" --ticket "$T")"; grep -q '^WSSTATUS 403' <<<"$out" && pass "12d. a used ticket is refused" || fail "12d. a used ticket is refused"
sleep 6  # the last screen needs a moment to be given up
ws "$AID" "sleep:14" close >"$WORK/long.out" &
LONG=$!
sleep 4
out="$(ws "$AID" close)"
grep -q '^CLOSED in_use' <<<"$out" && pass "12e. a second screen for the same Keeper says it is in use" || { fail "12e. a second screen says it is in use"; printf '%s\n' "$out" | tail -3; }
wait "$LONG"
web POST /keepers/add name=Beta --token-from /keepers/add
CODE_B="$(code_from_page)"
pair B "$CODE_B"
run_keeper B
wait_for 90 sh -c "docker logs $(kname B) 2>&1 | grep -q 'Starting the backup program'" || true
wait_for 30 handshake "$(kname B)" || true
BID="$(field Beta id)"
out="$(ws "$BID" "expect:paused by you" close)"
grep -q '^EXPECT ok' <<<"$out" && pass "12f. Beta's screen is Beta's own (still paused for email)" || { fail "12f. Beta's screen is Beta's own"; printf '%s\n' "$out" | tail -4; }
out="$(ws "$AID" "sleep:3" close)"
grep -q "paused by you" <<<"$out" && fail "12g. Alpha's screen does not show Beta's pause" || pass "12g. Alpha's screen does not show Beta's pause"
screen_pids() { kx A sh -c "pgrep -f '[t]ui --remote' | sort | tr '\\n' ' '"; }
sleep 6  # the last screen needs a moment to be given up
out="$(ws "$AID" "expect:Backup Controller" "key:esc" "key:esc" close)"
P1="$(screen_pids)"; sleep 6
out="$(ws "$AID" "expect:Backup Controller" close)"
P2="$(screen_pids)"
[ -n "$P1" ] && [ "$P1" = "$P2" ] && grep -q '^EXPECT ok' <<<"$out" && pass "12h. closing the screen leaves it running; opening it again shows the same screen" || { fail "12h. the screen keeps running after the connection closes"; echo "before: $P1 / after: $P2"; }
sleep 6
out="$(ws "$AID" "expect:Backup Controller" "key:esc" "key:esc" "send:q" "sleep:3" close)"
sleep 3
P3="$(screen_pids)"
[ -z "$P3" ] && pass "12i. quitting the screen normally ends it" || fail "12i. quitting the screen ends it (still running: $P3)"
sleep 6
out="$(ws "$AID" "expect:Backup Controller" close)"
P4="$(screen_pids)"
grep -q '^EXPECT ok' <<<"$out" && [ -n "$P4" ] && [ "$P4" != "$P1" ] && pass "12j. the next screen starts fresh" || { fail "12j. the next screen starts fresh"; echo "now: $P4 / first: $P1"; }
kx B umount -l /mnt/sources/sender >/dev/null 2>&1; docker rm -f "$(kname B)" >/dev/null 2>&1
web POST "/remove/$BID" --token-from "/remove/$BID"
[ "$(keeper_count)" = 1 ] && pass "12h. Beta is removed again" || fail "12h. Beta is removed again"

# --- 5. a stopped Keeper -----------------------------------------------------------------------

echo "== 5. a stopped Keeper"
docker stop -t 30 "$(kname A)" >/dev/null 2>&1
t0=$(date +%s)
if page_has_soon 40 "Can&#x27;t reach this Keeper"; then pass "5a. the page says 'Can't reach this Keeper' $(( $(date +%s) - t0 )) s after the stop"; else fail "5a. the page shows the Keeper as unreachable"; fi
web GET /
printf '%s\n' "$W_BODY" | grep -o "Can&#x27;t reach this Keeper[^<]*" | head -1 | sed 's/^/      /'
[ "${W_TIME%.*}" -lt 2 ] && pass "5b. the page still loads quickly ($W_TIME s)" || fail "5b. the page loads quickly ($W_TIME s)"
if page_has_soon 90 "Alpha has not been in touch for"; then pass "5c. after the silent limit the home page has the notice"; else fail "5c. the silent notice"; fi
has "Ask its owner to check that the NAS and the Keeper container are on." && pass "5d. the notice says what to ask" || fail "5d. the notice says what to ask"
grep -q "Alpha has not been in touch for" <<<"$(docker logs "$SENDER" 2>&1)" && pass "5e. the log says it too" || fail "5e. the log says it"

# --- 6. remove through the page ---------------------------------------------------------------

echo "== 6. remove through the page"
AID="$(field Alpha id)"; ANAMES="$(field Alpha names_key)"; AHOST="$(field Alpha ssh_host_key | cut -d' ' -f2)"; APUB="$(field Alpha public_key)"
web GET "/keeper/$AID"
[ "$W_STATUS" = 200 ] && has "href=\"/remove/$AID\">Remove this Keeper" && pass "6a1. the Keeper page offers removal" || fail "6a1. the Keeper page offers removal"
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
! has "Your password is saved." && pass "7b. without SENDER_PASSWORD the notice is gone" || fail "7b. the notice is gone"
sleep $((LOCK + 2))
login "$PW1"
[ "$W_STATUS" = 303 ] && pass "7c. the saved password still works after a restart with no password setting" || fail "7c. the saved password works after a restart"
cp "$JAR" "$OLDJAR"
web GET /
has '<h1>Home</h1>' && pass "7d. the session works" || fail "7d. the session works"
for i in 1 2; do web POST /login password=wrong; done
start_sender -e "SENDER_PASSWORD=$PW2"
web GET /
has 'name="password"' && ! has '<h1>Home</h1>' && pass "7e. a new SENDER_PASSWORD ends the old session" || fail "7e. a new SENDER_PASSWORD ends the old session"
rm -f "$JAR"; login "$PW1"
[ "$W_STATUS" = 401 ] && pass "7f. the old password no longer works" || fail "7f. the old password no longer works ($W_STATUS)"
login "$PW2"
[ "$W_STATUS" = 303 ] && pass "7g. the new password works" || fail "7g. the new password works ($W_STATUS)"
grep -q -e "$PW1" -e "$PW2" <<<"$(docker logs "$SENDER" 2>&1)" && fail "7h. no password is in the log" || pass "7h. no password is in the log"

# --- 13. change the password on the page ------------------------------------------------------

echo "== 13. change the password on the page"
PW3="third test password"
start_sender -e "SENDER_PASSWORD=$PW2"
rm -f "$JAR"; login "$PW2"
cp "$JAR" "$OLDJAR"
web POST /password "current=$PW2" "new=$PW3" "again=$PW3" --token-from /account
[ "$W_STATUS" = 200 ] && has "Your password has been changed. Log in with the new one." && has 'name="password"' && pass "13a. the password is changed on the page" || fail "13a. the password is changed on the page ($W_STATUS)"
cp "$OLDJAR" "$JAR"; web GET /
has 'name="password"' && ! has '<h1>Home</h1>' && pass "13b. the old session is refused" || fail "13b. the old session is refused"
rm -f "$JAR"; login "$PW2"
[ "$W_STATUS" = 401 ] && pass "13c. the old password is refused" || fail "13c. the old password is refused ($W_STATUS)"
login "$PW3"
[ "$W_STATUS" = 303 ] && pass "13d. the new password works" || fail "13d. the new password works ($W_STATUS)"
start_sender -e "SENDER_PASSWORD=$PW2"
rm -f "$JAR"; login "$PW2"
[ "$W_STATUS" = 401 ] && login "$PW3"
[ "$W_STATUS" = 303 ] && pass "13e. a restart with the old SENDER_PASSWORD keeps the new password" || fail "13e. a restart keeps the new password ($W_STATUS)"
start_sender -e "SENDER_PASSWORD=$PW1"
rm -f "$JAR"; login "$PW3"
[ "$W_STATUS" = 401 ] && login "$PW1"
[ "$W_STATUS" = 303 ] && pass "13f. a different SENDER_PASSWORD resets the password" || fail "13f. a different SENDER_PASSWORD resets it ($W_STATUS)"
grep -q -e "$PW1" -e "$PW2" -e "$PW3" <<<"$(docker logs "$SENDER" 2>&1)" && fail "13g. no password is in the log" || pass "13g. no password is in the log"

echo
echo "TOTAL: $PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
