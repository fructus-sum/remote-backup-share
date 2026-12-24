"""Pure functions that turn the saved state (and a few settings) into file contents.

Nothing here touches the disk or runs a program, so each one is easy to test.
"""

from __future__ import annotations

import json

from rbs.speed import parse_speed  # noqa: F401  (the Keeper's setting, shared with the Sender)
from rbs.state import KeeperState, StateError

WG_INTERFACE = "wg0"
NAMES_PORT = 8091
SOURCES_ROOT = "/mnt/sources"
SOURCE_DIR = f"{SOURCES_ROOT}/sender"
FOLDERS_PORT = 7481  # the Sender's folder list
SMB_CREDENTIALS = "/var/lib/rbs/smb.credentials"
BACKUPCTL = "/usr/local/bin/backupctl"
KEEPER_BIN = "/usr/local/bin/rbs-keeper"  # where pip puts the Keeper's own program
REMOTE_COMMAND = f"{KEEPER_BIN} remote-command"  # the Sender's command key and its sudo rule
REMOTE_USER = "rbs-remote"
SCREEN_DIR = "/run/rbs-screen"
SCREEN_SOCKET = f"{SCREEN_DIR}/screen.sock"
SSH_DIR = "/var/lib/rbs/ssh"
SSH_HOST_KEY = f"{SSH_DIR}/ssh_host_ed25519_key"
SSHD_CONFIG = "/etc/ssh/rbs_sshd_config"
AUTHORIZED_KEYS = "/etc/ssh/rbs_authorized_keys"
SUDOERS_FILE = "/etc/sudoers.d/rbs-remote"


def parse_limit(value: str | None) -> str:
    """The argument for `backupctl storage set-limit`: `<N>GB`, or `none` when empty."""
    text = (value or "").strip()
    if not text:
        return "none"
    if not text.isascii() or not text.isdigit() or int(text) < 1:
        raise StateError(
            "KEEPER_LIMIT_GB must be a whole number of gigabytes, such as 500, "
            "or empty for no limit."
        )
    return f"{int(text)}GB"


# Classic BPF that accepts every packet: for kernels without the `matchall` filter.
BPF_ACCEPT_ALL = "1,6 0 0 4294967295,"


def speed_limit_commands(
    mbps: int | None,
) -> tuple[list[list[str]], list[list[list[str]]]]:
    """The `tc` lines for wg0: the commands that clear any old limit, and the ways to cap
    everything arriving through the tunnel, to try in turn (kernels differ in which filter
    they have). The burst is about 250 ms of data (a smaller one made TCP back off, so
    8 Mbit/s gave only about 4), at least 32 KB."""
    clears = [["tc", "qdisc", "del", "dev", "wg0", "ingress"]]
    if not mbps:
        return clears, []
    burst = max(32768, mbps * 31250)
    qdisc = ["tc", "qdisc", "add", "dev", "wg0", "handle", "ffff:", "ingress"]
    police = ["action", "police", "rate", f"{mbps}mbit", "burst", str(burst), "drop"]
    base = ["tc", "filter", "add", "dev", "wg0", "parent", "ffff:", "protocol", "all", "prio", "1"]
    return clears, [
        [qdisc, [*base, "matchall", *police]],
        [qdisc, [*base, "bpf", "bytecode", BPF_ACCEPT_ALL, *police]],
    ]


def render_bc_config(state: KeeperState, timezone: str = "Europe/London") -> str:
    """Backup Controller's settings for a first start. JSON strings are valid YAML.

    Backup Controller needs at least one job, so the settings start with a switched-off place
    holder, `sender`. The jobs for the Sender's folders replace it (keeper/folders.py)."""
    q = json.dumps
    return f"""\
version: 1
host:
  role: frequent-host
  display_name: Keeper
  timezone: {q(timezone)}
  container: true
  allowed_sources: ["{SOURCES_ROOT}"]
destination:
  root: /backups
  expected_filesystem_id: configured-during-install
storage:
  warning_free_percent: 10
  critical_free_percent: 5
  minimum_free: 1GB
schedule:
  type: daily
  time: "02:00"
  shutdown_after_backup: false
  retry_missed: true
  retry_alert_after: 3h
maintenance:
  package_updates:
    enabled: false
    day_of_month: 5
    time: "04:00"
reports:
  monthly:
    enabled: true
    day_of_month: 1
    time: "08:00"
notifications:
  email:
    enabled: false
    to: configured-during-install
    smtp_credentials_file: /etc/backup-controller/smtp.credentials
remote:
  enabled: true
  policy: backup
web:
  enabled: false
names_endpoint:
  enabled: true
  listen: {q(state.keeper_addr)}
  port: {NAMES_PORT}
safety_defaults:
  snapshot:
    modified: {{percent: 20, minimum_files: 100}}
    deleted: {{percent: 10, minimum_files: 50}}
    combined: {{percent: 20, minimum_files: 150}}
    affected_bytes_percent: 25
  mirror:
    modified: {{percent: 10, minimum_files: 100}}
    deleted: {{percent: 5, minimum_files: 50}}
    combined: {{percent: 10, minimum_files: 100}}
    affected_bytes_percent: 10
  new_files_warning: {{percent: 20, minimum_files: 1000, bytes_percent: 20}}
jobs:
  sender:
    enabled: false
    display_name: "Waiting for folders"
    source: {SOURCE_DIR}
    destination: sender
    mode: snapshot
    retention: {{daily: 7, weekly: 4, monthly: 12}}
"""


def render_fstab(state: KeeperState, posix: bool = False) -> str:
    """The share's mount line (BC's own re-mount uses it too).

    Not `hard`: on a host with the built-in WireGuard, a hard mount can leave processes stuck
    for good when the container is stopped while the Sender is out of reach.

    `posix`: the SMB3 POSIX extensions, so a symbolic link reaches the Keeper as a link (the
    Sender never follows one). Off by default; see POSIX_ENV in keeper/start.py.

    `nohandlecache`: without it the Linux client keeps a folder's listing, with every file's
    size and date, for up to a minute and the Sender cannot tell it that a file has changed
    (the files change underneath the encrypted view, not through Samba). Backup Controller's
    scan then sees an old size or date while rsync sees the new one, copies the file instead of
    linking it, and the run fails its link check."""
    options = "ro," + ("posix," if posix else "")
    return (
        f"//{state.sender_addr}/{state.share} {SOURCE_DIR} cifs "
        f"{options}vers=3.1.1,credentials={SMB_CREDENTIALS},"
        "uid=backup-controller,gid=backup-controller,noperm,nohandlecache 0 0\n"
    )


def render_wg_conf(state: KeeperState, private_key: str, preshared_key: str) -> str:
    """For `wg setconf`. The endpoint is set separately so a name that does not resolve yet
    cannot stop the tunnel from coming up."""
    return (
        "[Interface]\n"
        f"PrivateKey = {private_key}\n"
        "\n[Peer]\n"
        f"PublicKey = {state.sender_pub}\n"
        f"PresharedKey = {preshared_key}\n"
        f"AllowedIPs = {state.sender_addr}/32\n"
        "PersistentKeepalive = 25\n"
    )


def render_nft(state: KeeperState, pairing: bool = False) -> str:
    """The Keeper's firewall. While pairing, every connection to the Sender is let out, so the
    Sender's own firewall is what the pairing tests probe (the Keeper's own rules would hide a
    mistake there)."""
    s = state.sender_addr
    w = WG_INTERFACE
    to_sender = (
        f'oifname "{w}" ip daddr {s} tcp dport 445 accept\n'
        f'    oifname "{w}" ip daddr {s} tcp dport {FOLDERS_PORT} accept'
        if not pairing
        else f'oifname "{w}" ip daddr {s} accept'
    )
    return f"""\
table inet rbs
delete table inet rbs
table inet rbs {{
  chain input {{
    type filter hook input priority 0; policy drop;
    iifname "lo" accept
    ct state established,related accept
    iifname "{w}" ip saddr {s} tcp dport {{ 22, {NAMES_PORT} }} accept
  }}
  chain forward {{
    type filter hook forward priority 0; policy drop;
  }}
  chain output {{
    type filter hook output priority 0; policy drop;
    ip daddr {state.sender_addr} oifname != "{w}" drop
    oifname "lo" accept
    ct state established,related accept
    oifname != "{w}" accept
    {to_sender}
  }}
}}
"""


def render_sshd_config(state: KeeperState) -> str:
    return f"""\
ListenAddress {state.keeper_addr}
Port 22
HostKey {SSH_HOST_KEY}
AuthorizedKeysFile {AUTHORIZED_KEYS}
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers {REMOTE_USER}
AuthenticationMethods publickey
PubkeyAuthentication yes
UsePAM no
X11Forwarding no
AllowTcpForwarding no
DisableForwarding yes
PermitUserEnvironment no
PermitTunnel no
PrintMotd no
StrictModes yes
LogLevel ERROR
PidFile /run/rbs-sshd.pid
"""


def forced_command() -> str:
    """The screen runs inside dtach: closing the connection only detaches, so whatever it started
    keeps running and the next connection attaches to the same screen. The sudo line is the same."""
    return f"dtach -A {SCREEN_SOCKET} -E -z -r ctrl_l sudo -n {BACKUPCTL} tui --remote"


def render_authorized_keys(state: KeeperState, commands_key: str = "") -> str:
    screen = f'command="{forced_command()}",restrict,pty {state.remote_screen_key}\n'
    if not commands_key:
        return screen
    return screen + f'command="sudo -n {REMOTE_COMMAND}",restrict {commands_key}\n'


def render_sudoers() -> str:
    rule = f"{REMOTE_USER} ALL=(root) NOPASSWD:"
    return f"{rule} {BACKUPCTL} tui --remote\n{rule} {REMOTE_COMMAND}\n"
