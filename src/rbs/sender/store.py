"""The Sender's saved Keepers, kept in `/appdata` (root only, every write atomic).

Layout:

    gocryptfs.conf, gocryptfs.pass   the encrypted view's settings and password (outside the view)
    wg/private.key, wg/public.key    the Sender's own WireGuard key
    keepers.json                     the list below
    pairing/<id>.json                waiting one-time pairing codes (see `Waiting`)
    screen/<id>.key                  the private half of a Keeper's remote-screen key
    .lock                            held while the list is changed

`keepers.json` (format 1): `{"format": 1, "keepers": [ ... ]}`, one object per Keeper:

    id                 short random id, e.g. "ab12cd"
    name               the owner's name for it, e.g. "Sam's NAS"
    addr               its tunnel address, e.g. "10.254.0.2"
    public_key         its WireGuard public key (its private key is never kept here)
    preshared_key      the preshared key shared with it
    smb_user           its SMB user, "k-<id>"
    smb_password       the SMB password (needed to set the user up again at every start)
    share              its share name, "k-<id>"
    remote_screen_key  public key allowed to open its remote screen (filled in by pairing)
    ssh_host_key       its SSH host public key (filled in by pairing)
    names_key          its names-service key (filled in by pairing)
    created            ISO date and time (UTC)
    state              "active"
    posix              true when its share mount keeps links as links (said by the Keeper)
    key_id             fingerprint of the encryption keys its backups were made with (see
                       `rbs.sender.keyid`); "" until recorded (at pairing, or the next start)

The bundle written by `keeper add` is a tar file with the same layout as the Keeper's
`/var/lib/rbs` (see `rbs.state`); unpack it there with `tar -xf bundle.tar -C /var/lib/rbs`.
"""

from __future__ import annotations

import fcntl
import ipaddress
import json
import os
import re
import secrets
import tarfile
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from rbs import pairing_code, proc
from rbs import state as st

DEFAULT_DIR = Path("/appdata")
FORMAT = 1
DEFAULT_SUBNET = str(pairing_code.DEFAULT_TUNNEL_SUBNET)
DEFAULT_PORT = 51820

_NAME = re.compile(r"^[^\x00-\x1f\x7f]{1,64}$")


@dataclass
class Keeper:
    id: str
    name: str
    addr: str
    public_key: str
    preshared_key: str
    smb_user: str
    smb_password: str
    share: str
    remote_screen_key: str = ""
    ssh_host_key: str = ""
    names_key: str = ""
    created: str = ""
    state: str = "active"
    # True only when the Keeper's start-up has recorded `mount-mode: posix` (it keeps links as
    # links). Until a Keeper says so, the Sender reports the links as not backed up.
    posix: bool = False
    key_id: str = ""


@dataclass
class Waiting:
    """A one-time pairing code that has been made and not used yet (`pairing/<id>.json`).

    Only a hash of the token is kept. `state` is "waiting" (the one-time WireGuard peer is
    live) or "started" (the Keeper has its permanent entry and is running its tests; it must
    finish before `started_until` or the entry is rolled back) or "done" (pairing finished; kept
    until `started_until`, a quarter of an hour, only so a repeated final call gets the same
    answer). Times are seconds since 1970."""

    id: str
    name: str
    token_hash: str
    bootstrap_pub: str
    bootstrap_psk: str
    addr: str
    expires: float
    state: str = "waiting"
    keeper_id: str = ""
    started_until: float = 0.0


@dataclass(frozen=True)
class Network:
    """The tunnel's address plan: the Sender is the first address, Keepers follow."""

    subnet: ipaddress.IPv4Network
    port: int = DEFAULT_PORT

    @classmethod
    def parse(cls, subnet: str | None, port: str | None) -> Network:
        try:
            net = ipaddress.IPv4Network((subnet or DEFAULT_SUBNET).strip(), strict=True)
        except ValueError as exc:
            raise st.StateError(
                "SENDER_SUBNET must be a network such as 10.254.0.0/24 (the first address "
                "must be the network's own)."
            ) from exc
        if net.prefixlen > 29 or not net.is_private:
            raise st.StateError("SENDER_SUBNET must be a private network of /29 or larger.")
        text = (port or str(DEFAULT_PORT)).strip()
        if not text.isascii() or not text.isdigit() or not 0 < int(text) < 65536:
            raise st.StateError("SENDER_WG_PORT must be a port number.")
        return cls(net, int(text))

    @property
    def sender_addr(self) -> str:
        return str(self.subnet.network_address + 1)

    @property
    def sender_cidr(self) -> str:
        return f"{self.sender_addr}/{self.subnet.prefixlen}"


def parse_endpoint(value: str | None, subnet=pairing_code.DEFAULT_TUNNEL_SUBNET) -> str:
    if not value or not value.strip():
        raise st.StateError("SENDER_ENDPOINT is needed: enter the Sender’s public name and port.")
    try:
        return pairing_code.parse_endpoint(value, subnet)
    except ValueError as exc:
        raise st.StateError(f"SENDER_ENDPOINT: {exc}") from exc


PAIRING_DIR = "pairing"
SCREEN_DIR = "screen"
_ENTRY_ID = re.compile(r"^[0-9a-f]{8}$")


def load_waiting(directory: Path = DEFAULT_DIR) -> list[Waiting]:
    out = []
    for path in sorted((directory / PAIRING_DIR).glob("*.json")):
        try:
            entry = Waiting(**json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError) as exc:
            raise st.StateError("A saved pairing entry is damaged.") from exc
        if not _ENTRY_ID.match(entry.id) or path.stem != entry.id:
            raise st.StateError("A saved pairing entry is damaged.")
        out.append(entry)
    return out


def save_waiting(entry: Waiting, directory: Path = DEFAULT_DIR) -> None:
    st.write_atomic(directory / PAIRING_DIR / f"{entry.id}.json", json.dumps(asdict(entry)) + "\n")


def delete_waiting(entry_id: str, directory: Path = DEFAULT_DIR) -> None:
    if _ENTRY_ID.match(entry_id):
        (directory / PAIRING_DIR / f"{entry_id}.json").unlink(missing_ok=True)


def screen_key_path(keeper_id: str, directory: Path = DEFAULT_DIR) -> Path:
    return directory / SCREEN_DIR / f"{keeper_id}.key"


def commands_key_path(keeper_id: str, directory: Path = DEFAULT_DIR) -> Path:
    return directory / "commands" / f"{keeper_id}.key"


def commands_hash_path(keeper_id: str, directory: Path) -> Path:
    return commands_key_path(keeper_id, directory).with_suffix(".confirmed")


def next_address(net: Network, used: list[str]) -> str:
    """The lowest free Keeper address (the Sender is `.1`, Keepers start at `.2`)."""
    taken = set(used) | {net.sender_addr}
    for host in net.subnet.hosts():
        if str(host) not in taken:
            return str(host)
    raise st.StateError(
        "There is no free tunnel address left. Remove a Keeper or widen the subnet."
    )


def new_id(existing: list[str], token: Callable[[], str] = lambda: secrets.token_hex(3)) -> str:
    for _ in range(100):
        candidate = token()
        if candidate not in existing:
            return candidate
    raise st.StateError("Could not make a new Keeper id.")


def find(keepers: list[Keeper], ref: str) -> Keeper:
    """A Keeper by id, or by name when that is unique."""
    for k in keepers:
        if k.id == ref:
            return k
    named = [k for k in keepers if k.name == ref]
    if len(named) == 1:
        return named[0]
    if len(named) > 1:
        raise st.StateError(f"More than one Keeper is called {ref!r}. Use its id.")
    raise st.StateError(f"There is no Keeper {ref!r}.")


def load(directory: Path = DEFAULT_DIR) -> list[Keeper]:
    path = directory / "keepers.json"
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw["format"] != FORMAT:
            raise st.StateError("The saved Keeper list is from a different version.")
        return [Keeper(**item) for item in raw["keepers"]]
    except (ValueError, KeyError, TypeError) as exc:
        raise st.StateError("The saved Keeper list is damaged.") from exc


def save(keepers: list[Keeper], directory: Path = DEFAULT_DIR) -> None:
    data = {"format": FORMAT, "keepers": [asdict(k) for k in keepers]}
    st.write_atomic(directory / "keepers.json", json.dumps(data, indent=2) + "\n")


@contextmanager
def locked(directory: Path = DEFAULT_DIR) -> Iterator[None]:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def sender_public_key(directory: Path = DEFAULT_DIR) -> str:
    try:
        return (directory / "wg" / "public.key").read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise st.StateError("The Sender has not been set up yet. Start it once first.") from exc


def sender_private_key(directory: Path = DEFAULT_DIR) -> str:
    try:
        value = (directory / "wg" / "private.key").read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise st.StateError("The Sender's WireGuard key is missing.") from exc
    st._check_key32(value, "Sender WireGuard key")
    return value


def add_keeper(
    name: str,
    directory: Path,
    net: Network,
    endpoint: str,
    remote_screen_key: str,
    *,
    genkey: Callable[[], str] = proc.wg_genkey,
    pubkey: Callable[[str], str] = proc.wg_pubkey,
    genpsk: Callable[[], str] = proc.wg_genpsk,
    password: Callable[[], str] = lambda: secrets.token_urlsafe(24),
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    public_key: str | None = None,
    addr: str | None = None,
    ssh_host_key: str = "",
    names_key: str = "",
    key_id: str = "",
) -> tuple[Keeper, str, str]:
    """Add a Keeper to the list. Returns it, with its WireGuard private key and the SMB
    password for the bundle. The caller must hold `locked()`. Nothing is saved on an error.

    Pairing passes the Keeper's own `public_key` (its private key stays on the Keeper, so the
    returned private key is empty), the tunnel `addr` reserved for it by its code, and the SSH
    host key and names-service key it sent. Addresses reserved for waiting pairing codes are
    never handed out to anyone else."""
    if not _NAME.match(name):
        raise st.StateError("The Keeper's name must be 1 to 64 characters on one line.")
    keepers = load(directory)
    if any(k.name == name for k in keepers):
        raise st.StateError(f"A Keeper called {name!r} already exists.")
    sender_pub = sender_public_key(directory)
    kid = new_id([k.id for k in keepers])
    private = ""
    if public_key is None:
        private = genkey()
        public_key = pubkey(private)
    if addr is None:
        reserved = [w.addr for w in load_waiting(directory)]
        addr = next_address(net, [k.addr for k in keepers] + reserved)
    elif addr in {k.addr for k in keepers}:
        raise st.StateError("That tunnel address is already in use.")
    smb_password = password()
    keeper = Keeper(
        id=kid,
        name=name,
        addr=addr,
        public_key=public_key,
        preshared_key=genpsk(),
        smb_user=f"k-{kid}",
        smb_password=smb_password,
        share=f"k-{kid}",
        remote_screen_key=remote_screen_key,
        ssh_host_key=ssh_host_key,
        names_key=names_key,
        key_id=key_id,
        created=now().strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    keeper_state(keeper, sender_pub, net, endpoint).validate()
    save([*keepers, keeper], directory)
    return keeper, private, smb_password


def remove_keeper(ref: str, directory: Path) -> Keeper:
    """Take a Keeper out of the list. The caller must hold `locked()`."""
    keepers = load(directory)
    gone = find(keepers, ref)
    save([k for k in keepers if k.id != gone.id], directory)
    # Its remote-screen key goes too; its pinned SSH host key and names-service key lived in
    # the entry just removed.
    screen_key_path(gone.id, directory).unlink(missing_ok=True)
    key = commands_key_path(gone.id, directory)
    for path in (key, key.with_suffix(".key.pub"), commands_hash_path(gone.id, directory)):
        path.unlink(missing_ok=True)
    return gone


def keeper_state(keeper: Keeper, sender_pub: str, net: Network, endpoint: str) -> st.KeeperState:
    return st.KeeperState(
        endpoint=endpoint,
        sender_pub=sender_pub,
        sender_addr=net.sender_addr,
        keeper_addr=keeper.addr,
        share=keeper.share,
        smb_user=keeper.smb_user,
        remote_screen_key=keeper.remote_screen_key,
    )


def write_bundle(
    out: Path, keeper: Keeper, private_key: str, smb_password: str, sender_pub: str,
    net: Network, endpoint: str,
) -> None:  # fmt: skip
    """Write the Keeper's state as a tar file, in the layout of the Keeper's `/var/lib/rbs`."""
    state = keeper_state(keeper, sender_pub, net, endpoint)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".bundle-") as tmp:
        root = Path(tmp) / "rbs"
        st.save(state, private_key, keeper.preshared_key, smb_password, root)

        def clean(info: tarfile.TarInfo) -> tarfile.TarInfo:
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            info.mtime = 0
            return info

        part = Path(tmp) / "bundle.tar"
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh, tarfile.open(fileobj=fh, mode="w") as tar:
            for rel in ("keeper.json", "smb.credentials", "wg"):
                tar.add(root / rel, arcname=rel, filter=clean)
        os.replace(part, out)
        os.chmod(out, 0o600)
