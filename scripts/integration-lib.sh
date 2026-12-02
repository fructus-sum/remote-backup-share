#!/usr/bin/env bash
# Shared set-up and helpers for the integration scripts that start a Sender and Keepers
# (integration-pairing.sh, integration-web.sh). Source it after setting REPO and ID:
#   REPO=...; ID="rbsxxx$$"; source "$REPO/scripts/integration-lib.sh"
# It makes the work folder, the container options, the clean-up (Keepers first, then the
# Sender) and the helpers. Nothing runs by itself.
NET="$ID-net"
SENDER="$ID-sender"
SIMG=rbs-sender:dev
KIMG=rbs-keeper:dev
mkdir -p "$REPO/.test-out"
WORK="$(mktemp -d "$REPO/.test-out/pit.XXXXXX")"
LIMITS=(--memory 512m --cpus 1 --label dev.ephemeral=true)
SOPTS=(--cap-add NET_ADMIN --cap-add SYS_ADMIN --device /dev/fuse --device /dev/net/tun)
KOPTS=(--cap-add NET_ADMIN --cap-add SYS_ADMIN --cap-add DAC_READ_SEARCH --device /dev/net/tun)
if [ "$(cat /sys/module/apparmor/parameters/enabled 2>/dev/null)" = "Y" ]; then
  SOPTS+=(--security-opt apparmor=unconfined)
  KOPTS+=(--security-opt apparmor=unconfined)
fi
PASSES=0
FAILS=0

cleanup() {
  # Safe order: unmount on the Keepers first, then remove the Keepers, then the Sender.
  for k in $(docker ps -aq --filter "name=$ID-k"); do docker exec "$k" umount -l /mnt/sources/sender >/dev/null 2>&1; done
  docker ps -aq --filter "name=$ID-k" | xargs -r docker rm -f >/dev/null 2>&1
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
tool() { docker run --rm --label dev.ephemeral=true --memory 512m --cpus 1 "$@"; }
wait_for() { local n="$1"; shift; for _ in $(seq "$n"); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done; return 1; }
connects() { # container host port: does a TCP connection open within 3 seconds?
  docker exec "$1" python -c "
import socket, sys
s = socket.socket(); s.settimeout(3)
try:
    s.connect((sys.argv[1], int(sys.argv[2])))
except OSError:
    sys.exit(1)" "$2" "$3"
}
handshake() {
  local t
  t="$(docker exec "$1" wg show wg0 latest-handshakes 2>/dev/null | awk 'NR==1{print $2}')"
  [ -n "$t" ] && [ "$t" != 0 ]
}
init_keys() { # appdata-volume-name (like app): make the encryption keys, as "Start fresh" does.
  # A fresh Sender waits for the owner's choice on its web page; scripts that are not about that
  # choice make the keys the same way before they start it (the existing keys are never touched).
  tool -v "$ID-data:/data:ro" -v "$ID-$1:/appdata" --entrypoint python "$SIMG" -c \
    'from pathlib import Path; from rbs.sender import start; start.init_view(Path("/appdata"))'
}
# The log is read into a variable first: with pipefail, "docker logs | grep -q" fails by chance when
# grep stops reading before docker logs has finished writing.
sender_ready() { local l; l="$(docker logs "$SENDER" 2>&1)"; grep -q "The pairing service is ready" <<<"$l" && connects "$SENDER" 10.254.0.1 445; }
kname() { echo "$ID-k$1"; }
kvol() { # keeper-name: its five volumes as docker options
  local c="$ID-k$1"
  echo "-v $c-cfg:/etc/backup-controller -v $c-state:/var/lib/backup-controller -v $c-log:/var/log/backup-controller -v $c-backups:/backups -v $c-rbs:/var/lib/rbs"
}
run_keeper() { # name [env/options...]: start (detached) a Keeper container with its volumes
  local n="$1"; shift
  # shellcheck disable=SC2046
  docker run -d --name "$(kname "$n")" --network "$NET" "${LIMITS[@]}" "${KOPTS[@]}" "$@" $(kvol "$n") "$KIMG" >/dev/null
}
pair() { # name code [options...]: run a Keeper with a code to its end. Sets PAIR_RC and PAIR_OUT.
  local n="$1" code="$2"; shift 2
  run_keeper "$n" -e "RBS_PAIRING_CODE=$code" "$@"
  PAIR_RC="$(timeout 240 docker wait "$(kname "$n")")"
  PAIR_OUT="$(docker logs "$(kname "$n")" 2>&1)"
  docker rm -f "$(kname "$n")" >/dev/null 2>&1
}
invite() { sx rbs-sender keeper invite "$1" 2>"$WORK/invite.err"; }
peers() { sx sh -c 'wg show wg0 peers | wc -l'; }
smbusers() { sx sh -c 'pdbedit -L | grep -c "^k-"'; }
shares() { sx sh -c 'testparm -s 2>/dev/null | grep -c "^\[k-"'; }
keeper_count() { sx python -c 'import json;print(len(json.load(open("/appdata/keepers.json"))["keepers"]))' 2>/dev/null || echo 0; }
screen_keys() { sx sh -c 'ls /appdata/screen 2>/dev/null | wc -l'; }
waiting_entries() { # codes not used up yet (a finished pairing's entry stays, marked "done", until the code runs out)
  sx python -c 'import json,glob;print(sum(json.load(open(f)).get("state") != "done" for f in glob.glob("/appdata/pairing/*.json")))'
}
done_entries() { sx python -c 'import json,glob;print(sum(json.load(open(f)).get("state") == "done" for f in glob.glob("/appdata/pairing/*.json")))'; }
field() { # keeper-name field
  sx python -c "
import json, sys
for k in json.load(open('/appdata/keepers.json'))['keepers']:
    if k['name'] == sys.argv[1]:
        print(k[sys.argv[2]])" "$1" "$2"
}
rbs_files() { tool -v "$ID-k$1-rbs:/var/lib/rbs:ro" --entrypoint sh "$KIMG" -c 'ls -A /var/lib/rbs | grep -v "^ssh$" | tr "\n" " "'; }
kx() { docker exec -i "$(kname "$1")" "${@:2}"; }
tamper() { # change one letter in the middle of a code
  local c="$1" n=$(( ${#1} / 2 ))
  local ch="${c:$n:1}" new=A
  [ "$ch" = A ] && new=B
  echo "${c:0:$n}$new${c:$((n + 1))}"
}

# --- one backup job per folder (0.1.10) -------------------------------------------------------
# The scripts map their test data as ONE folder, /data/files, so the Sender makes one job per
# Keeper. DATA_MOUNT is the Sender's option for it. `denc` is that folder's encrypted name (also
# the Keeper's backup folder) and `jid` the job id (f- and 10 hex digits of the name's SHA-256).
DATA_MOUNT="$ID-data:/data/files:ro"
denc() { sx sh -c 'ls /enc | grep -v "^gocryptfs.diriv$" | head -1' | tr -d '\r'; }
jid() { printf 'f-%s' "$(printf '%s' "${1:-$(denc)}" | sha256sum | cut -c1-10)"; }
job_ready() { # keeper-letter: its settings hold the job for the folder
  docker exec "$(kname "$1")" grep -q "$(jid)" /etc/backup-controller/config.yaml 2>/dev/null
}
