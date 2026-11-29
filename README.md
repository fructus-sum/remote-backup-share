# Remote Backup Share

Encrypted off-site backups between friends, using two Docker containers:

- **Sender**: runs where your files are. It encrypts them on the fly and shares the encrypted view over a private WireGuard tunnel.
- **Keeper**: runs on a friend's computer or NAS. It keeps dated, encrypted backups of the Sender's files using Backup Controller. The friend can never read the files.

This project is in development and not ready for use.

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
- Build the Sender image (gocryptfs 2.7.0, pinned by checksum, as `rbs-sender:dev`; amd64 only for
  now): `scripts/build-sender.sh`
- Test the Sender end to end with two real Keepers: `scripts/integration-sender.sh`. It makes a test
  folder (nested folders, 200 small files, a 50 MB file, unusual names), backs it up through the
  encrypted view, decrypts the copy and compares it, renames folders, and checks the firewall,
  removal and a restart. It needs about 1 GB of free disk and removes everything when it ends.

The Sender needs `NET_ADMIN`, `SYS_ADMIN`, `/dev/fuse` and `/dev/net/tun`, and on hosts that use
AppArmor also `--security-opt apparmor=unconfined` (Docker's default profile blocks the FUSE
mount). Settings: `SENDER_ENDPOINT` (needed to add a Keeper), `SENDER_WG_PORT`, `SENDER_SUBNET`,
`TZ`; volumes `/data` (read-only) and `/appdata`.

Run it with a restart policy (`--restart unless-stopped`): if the encrypted view or the file share
stops, the Sender stops its other part and exits with an error, so Docker starts it again.
`docker stop` stops both cleanly. `docker exec sender rbs-sender health` prints one line of JSON
(`view`, and `links_not_backed_up`).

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
address") until the email address is set up and confirmed. Until the Sender web UI does this, use
the Keeper's own screen: open the remote screen, go to More > Settings > Email, set the address,
choose "Confirm this address", type in the code from the mailbox, then clear the hold with
`docker exec -it keeper backupctl resume --all` (type `yes`).

Other commands: `rbs-sender keeper list`, `rbs-sender keeper remove <id or name>` (this also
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
