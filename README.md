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

`tests/test_repo_hygiene.py` fails if a tracked file holds a private key, a personal email address,
a public IP address or a tool name. To also guard personal names, list them one per line in the
untracked file `.git/info/personal-words`.
