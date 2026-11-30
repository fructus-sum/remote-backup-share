# Remote Backup Share

Encrypted off-site backups between friends, using two Docker containers:

- **Sender**: runs where your files are. It encrypts them on the fly and shares the encrypted view over a private WireGuard tunnel.
- **Keeper**: runs on a friend's computer or NAS. It keeps dated, encrypted backups of the Sender's files using Backup Controller. The friend can never read the files.

This project is in development and not ready for use.

**Lost your NAS? [How to get your files back](docs/restore.md).** The same guide is on the Sender's
web page ("Getting files back", open without a login) and inside the downloaded `recovery-kit.txt`.

## Install

Both containers come from the GitHub container registry:
`ghcr.io/fructus-sum/rbs-sender:latest` and `ghcr.io/fructus-sum/rbs-keeper:latest`. Use the
Compose files below with `docker compose up -d`, or paste them into your NAS's Compose or
"Project" screen (UGREEN's "Project" screen takes the same file). On Unraid, use the
[ready-made templates](#unraid). Replace everything in `<angle brackets>` or marked as an example.
The images work on x86 (amd64) and ARM (arm64) machines. ARM is new: the images start
and restore correctly there, but a full backup on a real ARM NAS has not been tested yet.

### The Sender (where your files are)

```yaml
services:
  rbs-sender:
    image: ghcr.io/fructus-sum/rbs-sender:latest
    container_name: rbs-sender
    restart: unless-stopped
    cap_add:
      - NET_ADMIN
      - SYS_ADMIN
    devices:
      - /dev/fuse:/dev/fuse
      - /dev/net/tun:/dev/net/tun
    # Only on hosts that use AppArmor (for example Debian and Ubuntu; Unraid does not use it).
    # Docker's default profile would block the encrypted view. Remove the '#' marks there.
    # security_opt:
    #   - apparmor=unconfined
    ports:
      # The WireGuard port: the left number is the port on this NAS. Change it if 51820 is
      # already used, and then use the same number in SENDER_ENDPOINT below.
      - "51820:51820/udp"
      # The web page, for your home network only. Never forward this port on your router.
      - "8080:8080"
    environment:
      TZ: "Europe/London"  # your time zone, for example Europe/Berlin
      # The public name and WireGuard port that the Keepers connect to. Needed to add a Keeper.
      SENDER_ENDPOINT: "backup.example.org:51820"
      # First start only. At least 10 characters. Remove this line after the first start.
      SENDER_PASSWORD: "choose-a-long-password"
    volumes:
      - /path/to/your/files:/data:ro
      - /path/to/rbs-sender-settings:/appdata
```

- **Router:** forward the WireGuard port (UDP) to this NAS. Do not forward the web page.
- **Web page:** open `http://<your NAS>:8080` and log in with `SENDER_PASSWORD`. After the first
  start, remove `SENDER_PASSWORD` and start the container again (the page reminds you).
- **Keep `/appdata`:** it holds the keys and the recovery kit's secrets. Back it up, but not
  into the folder that is being backed up.
- **Changing the Sender's address or its WireGuard port later** (`SENDER_ENDPOINT`) means every
  Keeper has to be paired again with a new code. Choose them carefully the first time.

### The Keeper (at your friend's)

The friend starts the Keeper after you have made a pairing code for them (on the Sender's web
page: "Add a Keeper").

```yaml
services:
  rbs-keeper:
    image: ghcr.io/fructus-sum/rbs-keeper:latest
    container_name: rbs-keeper
    restart: unless-stopped
    cap_add:
      - NET_ADMIN
      - SYS_ADMIN
      - DAC_READ_SEARCH
    devices:
      - /dev/net/tun:/dev/net/tun
    # Only on hosts that use AppArmor (for example Debian and Ubuntu; Unraid does not use it).
    # Docker's default profile would block the share. Remove the '#' marks there.
    # security_opt:
    #   - apparmor=unconfined
    environment:
      TZ: "Europe/London"  # your time zone, for example Europe/Berlin
      # First start only: the pairing code from the Sender. The Keeper pairs, says "Paired" and
      # stops. Then remove this line and start the container again.
      RBS_PAIRING_CODE: "RBS1-paste-the-code-here"
      # The most the backups may use, in whole gigabytes. Empty means no limit.
      KEEPER_LIMIT_GB: ""
      # Most backup speed in megabits per second (like your broadband speed), e.g. 20.
      # Empty means no limit. Change it and restart the container to try another value.
      MAX_TRANSFER_SPEED_MBPS: ""
    volumes:
      - /path/to/rbs-keeper/config:/etc/backup-controller
      - /path/to/rbs-keeper/state:/var/lib/backup-controller
      - /path/to/rbs-keeper/log:/var/log/backup-controller
      - /path/to/rbs-keeper/backups:/backups
      - /path/to/rbs-keeper/pairing:/var/lib/rbs
```

- The Keeper publishes no ports. It connects out to the Sender.
- `MAX_TRANSFER_SPEED_MBPS` caps how fast backups arrive, so a first backup does not swamp your
  internet or NAS. Try one value; if it is still too much, change it and restart the container.
- `/backups` is where the dated, locked copies are kept. `/var/lib/rbs` holds the Keeper's keys
  from pairing; keep it, or the Keeper must be paired again.
- Neither container may be run with `--privileged`, on the host network, or with a `hard` SMB
  mount; the files above need none of that.

### Unraid

Two ready-made templates are in `templates/unraid/`: `rbs-sender.xml` and `rbs-keeper.xml`. Every
field has a plain description; the WireGuard port is its own field. On the Unraid terminal:

```
cd /boot/config/plugins/dockerMan/templates-user
wget https://raw.githubusercontent.com/fructus-sum/remote-backup-share/main/templates/unraid/rbs-sender.xml
wget https://raw.githubusercontent.com/fructus-sum/remote-backup-share/main/templates/unraid/rbs-keeper.xml
```

Then open the Docker tab, choose "Add Container" and pick `rbs-sender` or `rbs-keeper` under
"Select a template" (you can also paste the raw address into "Template repositories"). Fill in
the fields and press Apply. Unraid does not use AppArmor, so the templates leave that line out.
The same rules apply: the password and the pairing code are for the first start only, and
changing the Sender's address or port later means pairing each Keeper again.

## Getting files back

`rbs-sender restore` is for the owner whose NAS is gone. It needs only Docker, one dated backup
folder copied from a Keeper, and the recovery kit. It starts no Sender service and needs no
network:

```
docker run --rm -it --device /dev/fuse --cap-add SYS_ADMIN \
  -v /path/to/locked/2026-11-27_020000:/locked:ro \
  -v /path/to/kit:/kit:ro \
  -v /path/to/restored:/restored \
  <sender image> restore
```

`/kit` holds the `recovery-kit.txt` saved from the web page, or `gocryptfs.conf` with
`password.txt`, or `masterkey.txt` alone (checked in that order; if the password does not work
the master key is tried). `/restored` must be empty. The locked folder is opened read-only, the
files are copied out with their names, dates and permissions, and the copy is checked by hash.
It exits 0 only when everything came back and was checked; 1 otherwise (for example when some
names could not be unlocked).

The Sender needs `NET_ADMIN`, `SYS_ADMIN`, `/dev/fuse` and `/dev/net/tun`, and on hosts that use
AppArmor also `--security-opt apparmor=unconfined` (Docker's default profile blocks the FUSE
mount). Settings: `SENDER_ENDPOINT` (needed to add a Keeper), `SENDER_PASSWORD` (the web page), `SENDER_WG_PORT`, `SENDER_SUBNET`,
`TZ`; volumes `/data` (read-only) and `/appdata`.

Run it with a restart policy (`--restart unless-stopped`): if the encrypted view or the file share
stops, the Sender stops its other part and exits with an error, so Docker starts it again.
`docker stop` stops both cleanly. `docker exec sender rbs-sender health` prints one line of JSON
(`view`, and `links_not_backed_up`).

## The Sender's web page

Open `http://<your NAS>:8080` on your home network (map the container's port 8080; never forward it
on your router). It is plain HTTP, so keep it on the home network. The page is not reachable through
the tunnel, so a Keeper cannot open it.

- **Password:** set `SENDER_PASSWORD` (at least 10 characters) in the container settings and start
  the container. The Sender saves a hash of it (`/appdata/web/password.json`); after that, remove
  the setting and restart (the page reminds you while it is still set). A different
  `SENDER_PASSWORD` later replaces the saved password and logs everyone out. Five wrong passwords
  in a row lock the login for 15 minutes (kept across restarts). A session ends after 2 hours
  without use or 12 hours in all.
- **Your Keepers:** one line each in plain words ("Backing up normally. Last copy 3 hours ago.",
  "Waiting for you to set up email.", "Can't reach this Keeper since 28 Nov, 14:05." and so on),
  checked in the background every minute. Codes that are waiting are listed with a Cancel button.
- **Add a Keeper** makes a pairing code (shown once, with a Copy button) and **Remove** asks first,
  then does what `rbs-sender keeper remove` does.
- **Remote screen:** each Keeper has a "Remote screen" button. It opens the Keeper's own backup
  screen in the browser (a terminal that runs `ssh` to the Keeper with that Keeper's key and pinned
  host key; the Keeper's forced command allows nothing but that screen). It needs your login, and
  closes after 30 minutes without typing, on log-out, or when the Keeper stops answering. One
  screen per Keeper at a time. Nothing typed or shown is logged. The terminal is xterm.js 6.0.0 with
  its fit add-on (MIT licence), copied into `third_party/xterm/` and checked against `SHA256SUMS`
  when the Sender starts.
- **Safety stops:** a Keeper row with a waiting safety stop has "See the files": the file names,
  decrypted by the running encrypted view (`gocryptfs -ctlsock`, in `/run/rbs`). Names that cannot be
  read show as "(a file name that could not be read)".
- **Getting files back** (`/restore-help`, open without a login, linked from the login page and
  the home page): the guide in `docs/restore.md`, drawn at run time from the copy in the image
  (`/usr/share/rbs/restore.md`; a plain message if the file is missing). The small Markdown
  converter (`web_guide.py`) escapes everything and keeps only http, https and same-site links.
- **Recovery kit** (asks for the web password again): the settings file, the password and the master
  key, to download or print. The downloaded `recovery-kit.txt` ends with the full restore
  instructions under a `RESTORE INSTRUCTIONS` heading (`rbs-sender restore` stops reading the
  settings file there). "Print kit with instructions" opens a print view in a new tab: page 1 has
  the date, a warning to keep it away from this NAS, the master key in large print, the password
  and the settings file; the instructions start on page 2; plain black on white. The button's
  one-time ticket exists only after the password was typed again (10 minutes, one use, only for
  that login), so the print view cannot be opened by a link. It never changes, so one save is enough. "I've saved it somewhere safe"
  stores the date in `/appdata/web/kit.json`. Until then the home page shows a notice, and "Set up
  email" is not offered (the Keeper itself is not locked by this).
- **Email step:** a Keeper that waits for email gets "Set up email": numbered steps and the remote
  screen. In the screen: More > Settings > Email > Set up email; then Confirm this address and type in
  the code from the mailbox; then Backups > Resume all frozen jobs (type `yes`).
- **Silent Keeper:** a Keeper that has not answered for more than 2 days gets a notice on the home
  page and a line in the log once a day. Nothing is emailed. Time while the Sender itself was
  stopped is not counted. (`/appdata/web/seen.json` keeps the times.)

Symbolic links in `/data` are backed up as links (the SMB3 POSIX extensions). The Sender never
follows a link. A Keeper whose computer cannot do this still backs up everything else; its links
are counted, logged ("N links are not backed up") and shown as `links_not_backed_up`.

## Pairing a Keeper

On the Sender (it needs `SENDER_ENDPOINT`, the public name and port the Keepers dial):

    docker exec sender rbs-sender keeper invite "Sam"

This prints one line, `RBS1-...`: the pairing code. It works once and runs out after 24 hours. It
holds one-time keys, so treat it like a password. Give it to the friend, who starts the Keeper
with only that one setting (plus the usual folders):

    docker run -d --name keeper --cap-add NET_ADMIN --cap-add SYS_ADMIN --cap-add DAC_READ_SEARCH \
      --device /dev/net/tun -e RBS_PAIRING_CODE=RBS1-... <the usual volumes> rbs-keeper

The Keeper connects with the one-time keys, swaps in permanent keys and its own SMB login, tests
everything (the tunnel on the new keys, a read-only share it can read, a refused write, only the
share answering on the Sender, then the Sender opens the remote screen and reads the status) and
stops with "Paired. Remove the pairing settings and start the container again." If a test fails,
nothing is kept on either side, the failed step is shown in plain words, and the same code works
again until it runs out. Starting again with the same code set is refused; a different new code is
a new pairing (the older settings are first copied to `previous/` in `/var/lib/rbs`).

At its first normal start a Keeper holds its backups ("Waiting for the owner to confirm the email
address") until its email address is set up and confirmed. The Sender's web page walks you through
it: save the recovery kit, then "Set up email" on the Keeper's row (see "The Sender's web page").

Other commands: `rbs-sender keeper list` (also shows waiting codes), `rbs-sender keeper remove <id or name>` (this also
deletes the Keeper's remote-screen key, pinned host key and names key). The older way, a tar file
with the Keeper's saved settings, is still there for emergencies:

    docker exec sender rbs-sender keeper add "Sam" --out /tmp/sam.tar --remote-screen-key "ssh-ed25519 AAAA..."
    docker cp sender:/tmp/sam.tar . && tar -xf sam.tar -C <the Keeper's /var/lib/rbs volume>

The bundle holds the Keeper's private WireGuard key and SMB password, so treat it like a password.

The pairing service listens on the tunnel address only (port 7480), and the Sender's firewall opens
that port only to a Keeper whose code is waiting or in the middle of pairing.

`tests/test_repo_hygiene.py` fails if a tracked file holds a private key, a personal email address,
a public IP address or a tool name. To also guard personal names, list them one per line in the
untracked file `.git/info/personal-words`.

## Development

You need Python 3.11 or newer, Docker and a signed-in `gh` (to fetch Backup Controller).

- Set up: `python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'`
- Checks: `.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest`
- Build the Keeper image (Backup Controller v0.5.0, as `rbs-keeper:dev`): `scripts/build-keeper.sh`
- Test the Keeper end to end against a stand-in Sender: `scripts/integration-keeper.sh`.
  It starts short-lived containers, needs `NET_ADMIN` and the right to mount shares, and removes
  everything when it ends.
- Test pairing (real Sender, real Keepers, one-time codes, forced failures and roll-backs):
  `scripts/integration-pairing.sh`. `scripts/integration-sender.sh` pairs its Keepers the same way.
- Test the Sender's web page (password, lock-out, Add, Cancel, Remove, the Keeper list, the
  recovery kit, the email step, the remote screen, safety-stop names, the silent notice):
  `scripts/integration-web.sh` (about 20 minutes; one Sender and up to two Keepers). The three
  integration scripts that use a Sender and real Keepers share `scripts/integration-lib.sh`.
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
- Test getting files back (`rbs-sender restore`): `scripts/integration-restore.sh`. One Sender with
  awkward file names, one Keeper, one backup; then each kit form, the refusals, and the restore
  guide's Linux options on a copy of one dated folder (about 10 minutes, needs about 500 MB).
