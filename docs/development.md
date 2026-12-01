# Development notes

For people changing the code. The user guide is the [README](../README.md).

## Setting up and checking

You need Python 3.11 or newer, Docker and a signed-in `gh` (to fetch Backup Controller).

- Set up: `python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'`
- Checks: `.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest`
- Build the Keeper image (Backup Controller v0.5.9, as `rbs-keeper:dev`): `scripts/build-keeper.sh`
- Test the Keeper end to end against a stand-in Sender: `scripts/integration-keeper.sh`.
  It starts short-lived containers, needs `NET_ADMIN` and the right to mount shares, and removes
  everything when it ends.
- Test pairing (real Sender, real Keepers, one-time codes, forced failures and roll-backs):
  `scripts/integration-pairing.sh`. `scripts/integration-sender.sh` pairs its Keepers the same way.
- Test the Sender's web page (password, lock-out, Add, Cancel, Remove, the Keeper list, the
  recovery kit, the email step, the remote screen, safety-stop names, the silent notice):
  `scripts/integration-web.sh` (about 20 minutes; one Sender and up to two Keepers). The three
  integration scripts that use a Sender and real Keepers share `scripts/integration-lib.sh`.
- Test rebuilding a lost Sender from its recovery kit (the first-run choice, refused kits, the
  Keeper added again, only changed files copied): `scripts/integration-rebuild.sh` (about 10
  minutes). A fresh Sender waits for that choice, so the other scripts make the keys first with
  `init_keys` from `scripts/integration-lib.sh` (the same code "Start fresh" runs).
- Build the Sender image (as `rbs-sender:dev`): `scripts/build-sender.sh`. gocryptfs 2.7.0 is built
  from its official source release (pinned by checksum, with its Go dependencies included, so the
  build needs no network after the download) in a pinned Go image on the build machine, static and
  without OpenSSL, the same way for both architectures.
- Both images build for amd64 and arm64 from the same Dockerfiles: `scripts/build-sender.sh --arch arm64`
  and `scripts/build-keeper.sh --arch arm64` make `rbs-sender:dev-arm64` and `rbs-keeper:dev-arm64`
  (the default is this machine's, tagged `:dev`). They are loaded into the local Docker only; nothing
  is pushed.
- Run everything before a merge (there is no CI): `scripts/check-all.sh`. It runs ruff, pytest, the
  image builds and then each integration script one after another, waits while the machine load is
  over 4, stops early on a lint or unit-test failure, and ends with one table (script, passed,
  failed, minutes, log file). Add `--arm64` to include the arm64 checks (slow, off by default).
- arm64 on an x86 machine: install `qemu-user-static` (`sudo apt-get install -y qemu-user-static`;
  it only registers the arm64 handler), then `scripts/integration-arm64.sh`. It checks that both
  arm64 images start, that gocryptfs, `gocryptfs-xray`, `wg`, `wireguard-go`, `smbd`, `rsync` and
  `backupctl` run, and that `rbs-sender restore` opens a folder and kit made by the amd64 Sender.
  The pairing and backup checks between the two architectures need a real arm64 machine: under
  emulation the firewall can't start, so the script skips them and says why. Emulation is slow, so
  it is not the whole suite.
- Test the Sender end to end with two real Keepers: `scripts/integration-sender.sh`. It makes a test
  folder (nested folders, 200 small files, a 50 MB file, unusual names), backs it up through the
  encrypted view, decrypts the copy and compares it, renames folders, and checks the firewall,
  removal and a restart. It needs about 1 GB of free disk and removes everything when it ends.
- Test a WireGuard port that is not 51820 (the install files' `<host port>:51820/udp`):
  `scripts/integration-port.sh` (about 1 minute). The Sender's port 51820 is published as 51999 on the
  test network's own address only (never `0.0.0.0`), `SENDER_ENDPOINT` uses 51999, and a Keeper
  pairs and makes one backup through it.
- Test the Sender's upload speed limit: `scripts/integration-upload.sh` (about 5 minutes). One
  Sender and one Keeper: the limit on the tunnel, a 20 MB copy at 8 Mbit/s, a restart with another
  value or none, a bad value, the lower of the two sides' limits winning, and the limit coming back
  after the built-in WireGuard is started again.
- Test one backup job per folder (`scripts/integration-folders.sh`, about 15 minutes): gocryptfs with
  several bind mounts, the switch from the old single job, a new and a renamed folder, the port 7481
  refusal, copies lowered on the remote screen, restoring one folder.
- Test getting files back (`rbs-sender restore`): `scripts/integration-restore.sh`. One Sender with
  awkward file names, one Keeper, one backup; then each kit form, the refusals, and the restore
  guide's Linux options on a copy of one dated folder (about 10 minutes, needs about 500 MB).

## Repository hygiene test

`tests/test_repo_hygiene.py` fails if a tracked file holds a private key, a personal email
address, a public IP address or a tool name. To also guard personal names, list them one per
line in the untracked file `.git/info/personal-words`.

## Internals

### Settings only for tests and internals

These are read by the code but are not for users. The `RBS_TEST_*` ones exist so the integration
scripts can shorten waits.

| Name | Used by | Meaning |
| --- | --- | --- |
| `RBS_TEST_LOCKOUT_SECONDS` | Sender | Length of the login lock-out (default 15 minutes). |
| `RBS_TEST_SILENT_SECONDS` | Sender | When a Keeper counts as silent (default 2 days). |
| `RBS_TEST_TUNNEL_CHECK_SECONDS` | both | How often the tunnel is checked (default 30). |
| `RBS_TEST_TUNNEL_HEALTHY_SECONDS` | Keeper | Handshake age that counts as lost contact (default 180). |
| `RBS_TEST_FOLDER_SCAN_SECONDS` | Sender | How often `/data` is looked at for folders (default 60). |
| `RBS_TEST_FOLDERS_SECONDS` | Keeper | How often the Sender's folder list is looked at (default 600). |
| `RBS_TEST_TUNNEL_REFRESH_SECONDS` | Keeper | How often the Sender's name is looked up while healthy (default 300). |
| `RBS_TEST_TUNNEL_REAPPLY_SECONDS` | Keeper | Silence before the whole peer is set up again (default 180). |
| `RBS_TEST_TUNNEL_BACKOFF_SECONDS`, `RBS_TEST_TUNNEL_BACKOFF_MAX_SECONDS` | Keeper | First and longest wait between recovery rounds (default 30 and 300). |
| `RBS_TEST_TUNNEL_LOG_GAP_SECONDS` | Keeper | Least time between two logged recovery lines of one kind (default 300). |
| `RBS_APPDATA` | Sender | Where the Sender keeps its settings (default `/appdata`). |
| `RBS_STATE_DIR` | Keeper | Where the Keeper keeps its pairing state (default `/var/lib/rbs`). |
| `SENDER_WG_PORT` | Sender | The Sender's WireGuard port inside the container (default `51820`). Users change the host side of the port mapping instead; changing this needs the mapping changed to match. |
| `RBS_WG_USERSPACE` | both | `1` uses `wireguard-go` instead of the kernel's WireGuard. |
| `RBS_LINKS_POSIX` | Keeper | `1` mounts the share with the `posix` option (off by default). |
| `RBS_XTERM_DIR` | Sender | Where the xterm.js files are (default `third_party/xterm/` in the image). |
| `RBS_RESTORE_GUIDE` | Sender | Where the restore guide is read from (default `/usr/share/rbs/restore.md`). |

### The tunnel watcher (Keeper)

`src/rbs/keeper/watch.py`. Start-up leaves a small supervisor (`python -m rbs.keeper watch-tunnel`,
its own session) next to the backup program; it runs the worker (`watch-tunnel-worker`) and starts
it again after 5 seconds or more whenever it ends. The worker looks at `wg show wg0
latest-handshakes` every 30 s. Under 3 minutes old is healthy (and the name is looked up again
every 5 minutes). Otherwise, in rounds with a doubling wait (30 s up to 5 minutes): look the name up
(5 s limit, last good address kept on failure) and set `address:port`; after 3 minutes of silence
also `wg setconf` again; with the built-in WireGuard and a dead process, clear `wg0`, start
`wireguard-go` and apply everything again. The Sender dials nobody: it only restarts a dead built-in
WireGuard (a thread in `sender/start.py`); a Keeper's new address is followed by WireGuard itself.
`scripts/integration-reconnect.sh` tests it with no container restarted.

### One job per folder

`src/rbs/folderlist.py` (shared) holds the job id (`f-` and the first 10 hex digits of the SHA-256 of
the encrypted name: Backup Controller's ids cannot hold plain names), the name rules and the Keeper's
checks of the list. Sender, `sender/folders.py`: every 60 s it lists the top level of `/enc`, decrypts
each name through the control socket (`web_stops.Decryptor`) and keeps `/appdata/folders.json` (plain
name, encrypted name, `st_dev`/`st_ino`, first seen; folders that went away, told apart as renamed by
the inode). A small server on the tunnel address, port 7481, answers `GET /v1/folders` with
`{"format":1,"folders":[{"enc":"...","name":"images"}]}`; the caller is its tunnel address in
`keepers.json`, and a withheld Keeper (0.1.4) gets 403. The `/pair/start` reply carries the same list
(saved as `/var/lib/rbs/folders-seed.json`, used only until a list has been applied). Keeper,
`keeper/folders.py`: at start (after the mount) and every 10 min from a supervised child
(`watch-folders`, the same supervisor as the tunnel watcher) it fetches the list, checks it (at most
64 KB and 200 folders, `enc` one name that exists in the Keeper's own mount listing, name 1-80 characters
without control characters, no duplicates; any failure refuses the whole list) and edits
`/etc/backup-controller/config.yaml` with `yaml.safe_load`/`safe_dump`: new folder, new job (snapshot,
7/4/12); display name only re-set while it is still the one this program set; a job the owner removed
is not added again (`/var/lib/rbs/folders-applied.json`); `f-` jobs are never removed by us; the old
`sender` job is removed once a folder job exists. The result is checked with `backupctl --file <tmp>
config validate` and written only when it changed (a write cancels a change waiting for BC's emailed
code). Backup Controller refuses `jobs: {}`, so a Keeper with no folders yet keeps a switched-off
`sender` job as a place holder. A new history (`RBS_START_NEW_HISTORY`) takes the `f-` and `sender`
jobs out of the settings (backups stay) and puts the place holder back; the new keys give new
encrypted names, so new jobs follow. `rbs-sender restore --name images` restores into
`/restored/images`. `scripts/integration-folders.sh` tests all of it. Not done yet: the master skip
list (a separate step).

### The Sender's web page

- Plain HTTP on port 8080 inside the container. It is not reachable through the tunnel, so a
  Keeper cannot open it.
- **Password:** the Sender saves a hash of `SENDER_PASSWORD` in `/appdata/web/password.json`. A
  different `SENDER_PASSWORD` later replaces it and logs everyone out. Five wrong passwords in a
  row lock the login for 15 minutes (kept across restarts). A session ends after 2 hours without
  use or 12 hours in all.
- **First run:** with no `gocryptfs.conf` and no `gocryptfs.pass` in `/appdata` the Sender makes
  no keys. It starts the tunnel, the pairing service and the web page, and waits (health reports
  `waiting`, not a failure). "Start fresh" (`init_view`) or "Rebuild" (`rebuild.check`, then
  `rebuild.save`) is run by `start.Starter`, which then works out the key fingerprint and opens
  the encrypted view and Samba on the running container. A master-key-only kit is refused:
  gocryptfs cannot make a settings file for a given master key and a password file together.
- **Keeper list:** one plain-words line per Keeper, checked in the background every minute.
- **Remote screen:** a terminal in the browser that runs `ssh` to the Keeper with that Keeper's
  key and pinned host key; the Keeper's forced command allows nothing but its backup screen. It
  needs the login, closes after 30 minutes without typing, on log-out, or when the Keeper stops
  answering. One screen per Keeper at a time. Nothing typed or shown is logged. The terminal is
  xterm.js 6.0.0 with its fit add-on (MIT licence), copied into `third_party/xterm/` and checked
  against `SHA256SUMS` when the Sender starts.
- **Safety stops, "See the files":** names are decrypted by the running encrypted view
  (`gocryptfs -ctlsock`, in `/run/rbs`). Names that cannot be read show as "(a file name that
  could not be read)".
- **Getting files back** (`/restore-help`, open without a login): the guide in `docs/restore.md`,
  drawn at run time from the copy in the image (`/usr/share/rbs/restore.md`; a plain message if
  the file is missing). The small Markdown converter (`web_guide.py`) escapes everything and
  keeps only http, https and same-site links.
- **Recovery kit** (asks for the web password again): the downloaded `recovery-kit.txt` ends with
  the full restore instructions under a `RESTORE INSTRUCTIONS` heading (`rbs-sender restore`
  stops reading the settings file there). The print view opens in a new tab through a one-time
  ticket that exists only after the password was typed again (10 minutes, one use, only for that
  login), so it cannot be opened by a link. "I've saved it somewhere safe" stores the date in
  `/appdata/web/kit.json`. Until then "Set up email" is not offered (the Keeper itself is not
  locked by this).
- **Silent Keeper:** more than 2 days without an answer gives a notice on the home page and a log
  line once a day. Nothing is emailed. Time while the Sender was stopped is not counted.
  `/appdata/web/seen.json` keeps the times.
- **Files in `/appdata/web/`:** `password.json`, `kit.json`, `seen.json`.

### Container behaviour

- If the encrypted view or the file share stops, the Sender stops its other part and exits with
  an error, so Docker starts it again. `docker stop` stops both cleanly.
- `docker exec sender rbs-sender health` prints one line of JSON (`view`, and
  `links_not_backed_up`).
- Symbolic links in `/data` are backed up as links only on a Keeper started with
  `RBS_LINKS_POSIX=1` (the SMB3 POSIX extensions; off by default, see `keeper/start.py`). The
  Sender never follows a link. Any other Keeper still backs up everything else; its
  links are counted, logged ("N links are not backed up") and shown as `links_not_backed_up`.
- The restore helper `rbs-sender restore` takes `/locked`, `/kit` (`recovery-kit.txt`, or
  `gocryptfs.conf` with `password.txt`, or `masterkey.txt`, checked in that order, falling back to
  the master key if the password fails) and an empty `/restored`. It copies with names, dates and
  permissions, checks by hash, and exits 0 only when everything came back, 1 otherwise.

### Pairing

Commands on the Sender (it needs `SENDER_ENDPOINT`):

    docker exec sender rbs-sender keeper invite "Sam"
    docker exec sender rbs-sender keeper list
    docker exec sender rbs-sender keeper remove <id or name>

- `invite` prints one line, `RBS1-...`. It works once and runs out after 24 hours. It holds
  one-time keys, so treat it like a password. `list` also shows waiting codes. `remove` also
  deletes the Keeper's remote-screen key, pinned host key and names key.
- Key fingerprint: `rbs.sender.keyid` (first 16 hex characters of SHA-256 of `rbs-key-id-v1` and
  the master key, read as the recovery kit does). The Sender keeps it in `/run/rbs/key-id`, records
  it in `keepers.json` (`key_id`) for Keepers without one, withholds a mismatching Keeper's share
  (no Samba share, no SMB firewall rule), and sends it in the `/pair/start` reply. The Keeper keeps
  it in `/var/lib/rbs/key-id` and runs it as the `same_keys` pairing test (see `keeper/pairing.py`).
- The Keeper connects with the one-time keys, swaps in permanent keys and its own SMB login, tests
  everything (the tunnel on the new keys, a read-only share it can read, a refused write, only the
  share answering on the Sender, then the Sender opens the remote screen and reads the status) and
  stops with "Paired. Remove the pairing settings and start the container again." If a test
  fails, nothing is kept on either side and the same code works again until it runs out. Starting
  again with the same code is refused; a different new code is a new pairing (the older settings
  are first copied to `previous/` in `/var/lib/rbs`).
- At its first normal start a Keeper holds its backups ("Waiting for the owner to confirm the
  email address") until its email address is set up and confirmed.
- The pairing service listens on the tunnel address only (port 7480), and the Sender's firewall
  opens that port only to a Keeper whose code is waiting or in the middle of pairing.
- The older way, a tar file with the Keeper's saved settings, is still there for emergencies. The
  bundle holds the Keeper's private WireGuard key and SMB password, so treat it like a password:

      docker exec sender rbs-sender keeper add "Sam" --out /tmp/sam.tar --remote-screen-key "ssh-ed25519 AAAA..."
      docker cp sender:/tmp/sam.tar . && tar -xf sam.tar -C <the Keeper's /var/lib/rbs volume>

### Versions and releases

The version is written once, in `pyproject.toml`. The code reads it from the installed package
(`rbs.version`), and the build scripts pass it to the images as the
`org.opencontainers.image.version` label (local builds add `-dev`) next to the
`org.opencontainers.image.revision` label (the git commit).

To cut a release:

1. On a branch, set the version in `pyproject.toml` and add a `## [x.y.z]` section to
   `CHANGELOG.md`. Merge it to `main` and push `main`.
2. On `main`, equal to `origin/main` with a clean tree, run `scripts/release.sh x.y.z --dry-run`
   to see every step, then `scripts/release.sh x.y.z`.

The script refuses unless the tree is clean, you are on `main`, `main` equals `origin/main`,
`pyproject.toml` has that version, the changelog has a section for it and the tag `vx.y.z` does
not exist. Older tags are never needed. It then runs `scripts/check-all.sh --arm64` (skip with
`--skip-checks`; it prints a loud warning), asks you to type `yes`, and only then makes the
annotated tag, builds amd64 and arm64 of both images, pushes `x.y.z-amd64` and `x.y.z-arm64`,
joins them as `x.y.z`, `x.y` and `latest`, pushes the tag, creates the GitHub release with the
changelog text and logs out of the registry. It signs in with the GitHub CLI's token, which needs
the package write permission.

### Not published and not to be forwarded

The Sender's web page is port 8080 and its pairing service is port 7480 (tunnel only). Neither
may be forwarded on a router. Only the WireGuard UDP port is.
