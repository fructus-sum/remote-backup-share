"""Safety-stop file names, in plain form, for the web page.

A Keeper's `/v1/stops` answer lists the stops with the files they are about. The Keeper only
holds encrypted names, so each one is decrypted here through the control socket of the running
encrypted view (`gocryptfs -ctlsock`, `DecryptPath`), never by code of our own. The Keeper is
not trusted: every field is checked, the numbers are capped, a name that does not decrypt (or
decrypts to something odd) shows as `UNREADABLE`, and everything is escaped when drawn.
"""

from __future__ import annotations

import json
import os
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from rbs import folderlist as fl
from rbs.sender import pairing, store

SOCKET = Path("/run/rbs/gocryptfs.sock")
UNREADABLE = "(a file name that could not be read)"
MAX_STOPS = 20
MAX_NAMES = 500  # names shown over all stops; the rest is counted
MAX_READ = 5000  # names looked at per stop
MAX_ENCRYPTED = 1024  # longest encrypted path taken
MAX_PLAIN = 4096  # longest decrypted path taken
_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_PART = re.compile(r"^[A-Za-z0-9_.=-]{1,255}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_TEXT = re.compile(r"^[^\x00-\x1f\x7f]{0,64}$")


@dataclass
class Stop:
    id: str
    job: str
    created: str
    counts: dict[str, int | float] = field(default_factory=dict)
    names: list[str] = field(default_factory=list)  # plain names or UNREADABLE
    more: int = 0  # names not shown


class Unreadable(Exception):
    """The Keeper's answer is not a list of stops."""


def encrypted_ok(path: object) -> bool:
    if not isinstance(path, str) or not 0 < len(path) <= MAX_ENCRYPTED:
        return False
    if path.startswith("/") or path.endswith("/"):
        return False
    parts = path.split("/")
    return all(_PART.match(p) and p not in (".", "..") for p in parts)


def plain_ok(path: object) -> bool:
    if not isinstance(path, str) or not 0 < len(path) <= MAX_PLAIN or _CONTROL.search(path):
        return False
    if path.startswith("/") or "\\" in path:
        return False
    return all(p not in ("", ".", "..") for p in path.split("/"))


class Decryptor:
    """Asks the encrypted view's control socket, on one connection, to decrypt names."""

    def __init__(self, path: Path = SOCKET, seconds: float = 5.0):
        self.path = path
        self.seconds = seconds
        self._sock: socket.socket | None = None

    def __enter__(self) -> Decryptor:
        return self

    def __exit__(self, *_: object) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def decrypt(self, cipher: str) -> str | None:
        """The plain path, or None when it could not be decrypted."""
        try:
            if self._sock is None:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(self.seconds)
                sock.connect(str(self.path))
                self._sock = sock
            self._sock.sendall(json.dumps({"DecryptPath": cipher}).encode("utf-8"))
            data = b""
            while not data.endswith(b"\n"):
                chunk = self._sock.recv(8192)
                if not chunk or len(data) > 20000:
                    raise OSError("no answer")
                data += chunk
            reply = json.loads(data)
        except (OSError, ValueError):
            self.__exit__()
            return None
        if not isinstance(reply, dict) or reply.get("ErrNo") != 0:
            return None
        result = reply.get("Result")
        return result if plain_ok(result) else None


def clean(
    data: object,
    decrypt: Callable[[str], str | None],
    folders: dict[str, str] | None = None,
) -> list[Stop]:
    """Check a `/v1/stops` answer and make the list to show. Raises `Unreadable` when the
    answer is not a stop list at all.

    A Keeper's paths start inside the job's folder, but the view's names are only readable from
    its top, so `folders` (job id -> the folder's encrypted name) gives the part to put in front.
    The plain name then starts with the folder's own name."""
    if not isinstance(data, dict) or not isinstance(data.get("stops"), list):
        raise Unreadable
    stops: list[Stop] = []
    budget = MAX_NAMES
    for raw in data["stops"][:MAX_STOPS]:
        if not isinstance(raw, dict):
            continue
        stop_id, job, created = raw.get("id"), raw.get("job"), raw.get("created")
        if not isinstance(stop_id, str) or not _ID.match(stop_id):
            continue
        stop = Stop(
            id=stop_id,
            job=job if isinstance(job, str) and _TEXT.match(job) else "",
            created=created if isinstance(created, str) and _TEXT.match(created) else "",
        )
        counts = raw.get("counts")
        if isinstance(counts, dict):
            for key, value in list(counts.items())[:20]:
                if (
                    isinstance(key, str)
                    and _TEXT.match(key)
                    and isinstance(value, int | float)
                    and not isinstance(value, bool)
                ):
                    stop.counts[key] = value
        names = raw.get("paths")
        names = names if isinstance(names, list) else []
        for item in names[:MAX_READ]:
            if budget <= 0:
                stop.more += 1
                continue
            budget -= 1
            front = (folders or {}).get(stop.job)
            full = f"{front}/{item}" if front and isinstance(item, str) else item
            plain = decrypt(full) if encrypted_ok(item) else None
            if plain is not None and not plain_ok(plain):
                plain = None
            stop.names.append(plain if plain is not None else UNREADABLE)
        stop.more += max(0, len(names) - MAX_READ)
        stop.names.sort(key=lambda n: (n == UNREADABLE, n.lower()))
        stops.append(stop)
    return stops


def folder_encs() -> dict[str, str]:
    """Job id -> the encrypted name of its folder, from the Sender's list of folders."""
    from rbs.sender import folders

    record = folders.load_record(Path(os.environ.get("RBS_APPDATA", "/appdata")))
    return {fl.job_id(f.enc): f.enc for f in [*record.folders]} | {
        fl.job_id(g.enc): g.enc for g in record.gone
    }


def fetch(keeper: store.Keeper, decryptor: Decryptor | None = None) -> list[Stop]:
    """The Keeper's open safety stops with readable names. Raises OSError or `Unreadable`
    when the Keeper does not answer properly."""
    try:
        data = pairing.names_get(keeper, "/v1/stops", 8.0)
    except ValueError as exc:
        raise Unreadable from exc
    with decryptor or Decryptor() as dec:
        return clean(data, dec.decrypt, folder_encs())
