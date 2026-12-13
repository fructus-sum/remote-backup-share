"""Pure functions that turn the saved Keepers into file contents (WireGuard, Samba, firewall)."""

from __future__ import annotations

from rbs.sender.store import Keeper, Network, Waiting

WG_INTERFACE = "wg0"
ENC_DIR = "/enc"
DATA_DIR = "/data"
READER = "rbs-reader"  # every share reads the view as this one account
SMB_PORT = 445
REMOTE_SCREEN_PORT = 22
NAMES_PORT = 8091
PAIRING_PORT = 7480
FOLDERS_PORT = 7481  # the folder list a paired Keeper asks for (see sender/folders.py)
WEB_PORT = 8080  # the web page, reachable from the home network only (never from the tunnel)


# Classic BPF that accepts every packet: for kernels without the `tbf` queue.
BPF_ACCEPT_ALL = "1,6 0 0 4294967295,"


def upload_limit_commands(
    mbps: int | None,
) -> tuple[list[list[str]], list[list[list[str]]]]:
    """The `tc` lines for wg0: the commands that clear any old cap, and the ways to cap
    everything the Sender sends into the tunnel to `mbps`, to try in turn (kernels differ in
    which parts they have). The first shapes: it queues what is too fast instead of dropping
    it. The second drops what is too fast. The burst is about 250 ms of data (at least 32 KB)."""
    dev = WG_INTERFACE
    clears = [
        ["tc", "qdisc", "del", "dev", dev, "root"],
        ["tc", "qdisc", "del", "dev", dev, "clsact"],
    ]
    if not mbps:
        return clears, []
    burst = max(32768, mbps * 31250)
    police = ["action", "police", "rate", f"{mbps}mbit", "burst", str(burst), "drop"]
    shape = [
        *("tc", "qdisc", "add", "dev", dev, "root", "tbf"),
        *("rate", f"{mbps}mbit", "burst", str(burst), "latency", "400ms"),
    ]
    filt = ["tc", "filter", "add", "dev", dev, "egress", "protocol", "all", "prio", "1"]
    return clears, [
        [shape],
        [
            ["tc", "qdisc", "add", "dev", dev, "clsact"],
            [*filt, "bpf", "bytecode", BPF_ACCEPT_ALL, *police],
        ],
    ]


def render_wg_conf(
    private_key: str,
    net: Network,
    keepers: list[Keeper],
    endpoints: dict[str, str] | None = None,
    waiting: list[Waiting] | None = None,
) -> str:
    """For `wg setconf` and `wg syncconf`. Keepers dial in, so a new Keeper has no endpoint.

    `endpoints` maps a Keeper's public key to the address it was last seen at. After a restart
    the Sender uses it to reach out at once (the keepalive starts a handshake), so a Keeper
    does not sit on a dead session for about 20 seconds waiting to notice the restart.

    `waiting` are the pairing codes not used yet: each gets a one-time peer on the address
    reserved for it (its own key and preshared key, never an endpoint)."""
    out = f"[Interface]\nPrivateKey = {private_key}\nListenPort = {net.port}\n"
    for k in keepers:
        out += (
            "\n[Peer]\n"
            f"PublicKey = {k.public_key}\n"
            f"PresharedKey = {k.preshared_key}\n"
            f"AllowedIPs = {k.addr}/32\n"
        )
        seen = (endpoints or {}).get(k.public_key)
        if seen:
            out += f"Endpoint = {seen}\nPersistentKeepalive = 25\n"
    for w in waiting or []:
        out += (
            "\n[Peer]\n"
            f"PublicKey = {w.bootstrap_pub}\n"
            f"PresharedKey = {w.bootstrap_psk}\n"
            f"AllowedIPs = {w.addr}/32\n"
        )
    return out


def render_smb_conf(
    net: Network, keepers: list[Keeper], withheld: frozenset[str] = frozenset()
) -> str:
    """SMB3 only, on the tunnel address only, one read-only share per Keeper.

    The ACL, extended-attribute and DOS-attribute features are off: the files are served
    as they are, and Backup Controller's rsync reads only names, sizes, dates and contents.

    Links: the Sender never follows one (`follow symlinks = no`, `wide links = no`), so a link
    can never lead a Keeper outside the view. With the SMB3 POSIX extensions a Keeper whose
    kernel supports them gets the link itself (its target is encrypted too) and decides what
    to do with it on its own side; without them the link is hidden.

    `withheld` are the ids of Keepers whose share is not offered (their backups were made with
    other encryption keys)."""
    out = f"""\
[global]
  server role = standalone server
  workgroup = WORKGROUP
  server string = Sender
  interfaces = {net.sender_cidr}
  bind interfaces only = yes
  server min protocol = SMB3
  smb ports = {SMB_PORT}
  disable netbios = yes
  map to guest = never
  restrict anonymous = 2
  security = user
  passdb backend = tdbsam
  idmap config * : backend = tdb
  idmap config * : range = 60001-65000
  load printers = no
  printing = bsd
  printcap name = /dev/null
  disable spoolss = yes
  usershare allow guests = no
  logging = file
  log file = /dev/stderr
  max log size = 0
  log level = 1
  follow symlinks = no
  wide links = no
  unix extensions = no
  smb3 unix extensions = yes
  ea support = no
  store dos attributes = no
  map archive = no
  map hidden = no
  map system = no
  map readonly = no
  nt acl support = no
  inherit acls = no
  vfs objects =
"""
    for k in keepers:
        if k.id in withheld:
            continue
        out += f"""
[{k.share}]
  path = {ENC_DIR}
  read only = yes
  guest ok = no
  browseable = no
  valid users = {k.smb_user}
  force user = {READER}
  hosts allow = {k.addr}
  hosts deny = ALL
"""
    return out


def render_nft(
    net: Network,
    keepers: list[Keeper],
    pairing_addrs: list[str] | None = None,
    withheld: frozenset[str] = frozenset(),
) -> str:
    """Nothing is forwarded. From the tunnel only a paired Keeper's own address may reach
    SMB and the folder list; towards the tunnel only the remote screen and the names service
    may be reached.
    From other interfaces only the WireGuard port and the web page's port are open.

    `pairing_addrs` are the addresses of Keepers in the middle of pairing: only they may reach
    the pairing port, and only until their pairing ends. A Keeper in `withheld` gets no SMB
    access (its share is not offered); everything else about it is unchanged."""
    w = WG_INTERFACE
    addrs = ", ".join(k.addr for k in keepers)
    smb_addrs = ", ".join(k.addr for k in keepers if k.id not in withheld)
    smb_rule = (
        f'iifname "{w}" ip saddr {{ {smb_addrs} }} tcp dport {SMB_PORT} accept' if smb_addrs else ""
    )
    folders_rule = (
        f'iifname "{w}" ip saddr {{ {smb_addrs} }} tcp dport {FOLDERS_PORT} accept'
        if smb_addrs
        else ""
    )
    out_rule = (
        f'oifname "{w}" ip daddr {{ {addrs} }} tcp dport '
        f"{{ {REMOTE_SCREEN_PORT}, {NAMES_PORT} }} accept"
        if addrs
        else ""
    )
    pair = ", ".join(pairing_addrs or [])
    pair_rule = (
        f'iifname "{w}" ip saddr {{ {pair} }} tcp dport {PAIRING_PORT} accept' if pair else ""
    )
    return f"""\
table inet rbs
delete table inet rbs
table inet rbs {{
  chain input {{
    type filter hook input priority 0; policy drop;
    iifname "lo" accept
    ct state established,related accept
    iifname != "{w}" udp dport {net.port} accept
    iifname != "{w}" tcp dport {WEB_PORT} accept
    {smb_rule}
    {folders_rule}
    {pair_rule}
  }}
  chain forward {{
    type filter hook forward priority 0; policy drop;
  }}
  chain output {{
    type filter hook output priority 0; policy drop;
    oifname "lo" accept
    ct state established,related accept
    oifname != "{w}" accept
    {out_rule}
  }}
}}
"""
