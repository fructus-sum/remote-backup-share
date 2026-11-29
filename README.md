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

Until pairing exists, a Keeper is added inside the running Sender and its saved settings are
written as a tar file in the layout of the Keeper's `/var/lib/rbs`:

    docker exec sender rbs-sender keeper add "Sam" --out /tmp/sam.tar --remote-screen-key "ssh-ed25519 AAAA..."
    docker cp sender:/tmp/sam.tar . && tar -xf sam.tar -C <the Keeper's /var/lib/rbs volume>
    docker exec sender rbs-sender keeper list
    docker exec sender rbs-sender keeper remove <id or name>

The bundle holds the Keeper's private WireGuard key and SMB password, so treat it like a password.

`tests/test_repo_hygiene.py` fails if a tracked file holds a private key, a personal email address,
a public IP address or a tool name. To also guard personal names, list them one per line in the
untracked file `.git/info/personal-words`.
