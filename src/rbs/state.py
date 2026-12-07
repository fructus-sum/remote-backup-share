"""The Keeper's saved pairing state, kept in `/var/lib/rbs` (root only).

Layout (folders `0700`, files `0600`, every write is a temp file plus a rename):

    keeper.json          the settings below, as one JSON object
    wg/private.key       the Keeper's WireGuard private key (one line)
    wg/preshared.key     the preshared key shared with the Sender (one line)
    smb.credentials      `username=` and `password=` lines, read by mount.cifs
    ssh/                 sshd host keys (made once by the Keeper if missing)

`keeper.json` (format 1), all values are text:

    format             1
    endpoint           the Sender's public name and port, e.g. "home.example.org:51820"
    sender_pub         the Sender's WireGuard public key
    sender_addr        the Sender's tunnel address, e.g. "10.254.0.1"
    keeper_addr        this Keeper's tunnel address, e.g. "10.254.0.2"
    share              the share name on the Sender, e.g. "k-ab12"
    smb_user           the SMB user for that share
    remote_screen_key  the public key (one line, `ssh-ed25519 AAAA...`) allowed to open
                       the remote screen

The pairing step (P1) writes these files; the Keeper start-up only reads them.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_DIR = Path("/var/lib/rbs")
FORMAT = 1

_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
_SSH_KEY = re.compile(r"^(ssh-ed25519|ecdsa-sha2-nistp\d+|ssh-rsa) ([A-Za-z0-9+/=]+)$")


class StateError(Exception):
    """The saved state is missing or wrong. The message is plain language."""


@dataclass(frozen=True)
class KeeperState:
    endpoint: str
    sender_pub: str
    sender_addr: str
    keeper_addr: str
    share: str
    smb_user: str
    remote_screen_key: str
    format: int = FORMAT

    def validate(self) -> None:
        host, sep, port = self.endpoint.rpartition(":")
        if not sep or not _HOST.match(host) or not port.isdigit() or not 0 < int(port) < 65536:
            raise StateError("The saved Sender address is not valid (expected name:port).")
        _check_key32(self.sender_pub, "Sender key")
        for label, value in (("Sender", self.sender_addr), ("Keeper", self.keeper_addr)):
            try:
                ipaddress.IPv4Address(value)
            except ValueError as exc:
                raise StateError(f"The saved {label} tunnel address is not valid.") from exc
        if self.sender_addr == self.keeper_addr:
            raise StateError("The Sender and Keeper tunnel addresses must differ.")
        for label, value in (("share name", self.share), ("SMB user", self.smb_user)):
            if not _NAME.match(value):
                raise StateError(f"The saved {label} is not valid.")
        m = _SSH_KEY.match(self.remote_screen_key)
        if not m:
            raise StateError("The saved remote-screen key is not a valid single-line public key.")
        try:
            base64.b64decode(m.group(2), validate=True)
        except binascii.Error as exc:
            raise StateError("The saved remote-screen key is not valid.") from exc

    @property
    def host(self) -> str:
        return self.endpoint.rpartition(":")[0]


def _check_key32(value: str, label: str) -> None:
    try:
        ok = len(base64.b64decode(value, validate=True)) == 32
    except (binascii.Error, ValueError):
        ok = False
    if not ok:
        raise StateError(f"The saved {label} is not a valid WireGuard key.")


def write_atomic(path: Path, data: str, mode: int = 0o600) -> None:
    """Write `data` to `path` through a temp file and a rename, with the given mode."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _read_secret(path: Path, label: str) -> str:
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise StateError(f"The saved {label} is missing. Pair this Keeper again.") from exc
    _check_key32(value, label)
    return value


def has_state(directory: Path = DEFAULT_DIR) -> bool:
    return (directory / "keeper.json").is_file()


def load(directory: Path = DEFAULT_DIR) -> KeeperState:
    path = directory / "keeper.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise StateError("This Keeper has no saved pairing. Pair it first.") from exc
    except ValueError as exc:
        raise StateError("The saved pairing file is damaged. Pair this Keeper again.") from exc
    if not isinstance(raw, dict) or raw.get("format") != FORMAT:
        raise StateError("The saved pairing file is from a different version.")
    try:
        state = KeeperState(**{k: v for k, v in raw.items()})
    except TypeError as exc:
        raise StateError("The saved pairing file is incomplete. Pair this Keeper again.") from exc
    if not all(isinstance(v, str) for k, v in asdict(state).items() if k != "format"):
        raise StateError("The saved pairing file is not valid.")
    state.validate()
    return state


def load_private_key(directory: Path = DEFAULT_DIR) -> str:
    return _read_secret(directory / "wg" / "private.key", "WireGuard key")


def load_preshared_key(directory: Path = DEFAULT_DIR) -> str:
    return _read_secret(directory / "wg" / "preshared.key", "shared WireGuard key")


def save(
    state: KeeperState,
    private_key: str,
    preshared_key: str,
    smb_password: str,
    directory: Path = DEFAULT_DIR,
) -> None:
    """Write the whole state. Used by pairing."""
    state.validate()
    _check_key32(private_key, "WireGuard key")
    _check_key32(preshared_key, "shared WireGuard key")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    write_atomic(directory / "wg" / "private.key", private_key + "\n")
    write_atomic(directory / "wg" / "preshared.key", preshared_key + "\n")
    os.chmod(directory / "wg", 0o700)
    write_atomic(
        directory / "smb.credentials", render_smb_credentials(state.smb_user, smb_password)
    )
    save_endpoint(directory, state)


def save_endpoint(directory: Path, state: KeeperState) -> None:
    """Save the pairing settings without rewriting the keys or share login."""
    state.validate()
    write_atomic(directory / "keeper.json", json.dumps(asdict(state), indent=2) + "\n")


def render_smb_credentials(user: str, password: str) -> str:
    if "\n" in password or "\r" in password or "\n" in user:
        raise StateError("The SMB login must be on one line.")
    return f"username={user}\npassword={password}\n"
