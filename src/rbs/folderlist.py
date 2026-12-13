"""The list of folders the Sender offers its Keepers, and the checks a Keeper makes on it.

Each folder directly inside `/data` is one backup job on every Keeper. The Sender sends the
encrypted name (what is on disk and on the share) and the plain folder name (the job's display
name). The Keeper trusts neither more than it must: the whole list is refused if anything in it
looks wrong (see `check_list`).

Shared by the Sender and the Keeper, so both agree on the job id and on what a name may be.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass

FORMAT = 1
PORT = 7481
PATH = "/v1/folders"
SENDER_PATH = "/v1/sender"
TUNNEL_SUBNET_HEADER = "X-RBS-Tunnel-Subnet"
MAX_BYTES = 64 * 1024
MAX_FOLDERS = 200
MAX_NAME = 80
JOB_PREFIX = "f-"

_ENC = re.compile(r"^[A-Za-z0-9_=-]{1,255}$")
_LONG = re.compile(r"^gocryptfs\.longname\.[A-Za-z0-9_=-]{1,200}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")


class MissingFolders(Exception):
    """The list is fine, but the Keeper's view of the share does not show some of its folders.
    `names` are the plain folder names."""

    def __init__(self, names: list[str]) -> None:
        super().__init__(", ".join(names))
        self.names = names


class ListError(Exception):
    """The list is not acceptable. The message is a plain sentence for the log."""


@dataclass(frozen=True)
class Item:
    enc: str
    name: str


def job_id(enc: str) -> str:
    """Backup Controller's job ids cannot hold plain names, so the id comes from the encrypted
    name: `f-` and the first 10 hex digits of its SHA-256."""
    return JOB_PREFIX + hashlib.sha256(enc.encode("utf-8")).hexdigest()[:10]


def hidden(plain: str) -> bool:
    """Plain names that are never a job (system and recycle-bin folders)."""
    return plain[:1] in (".", "@", "#") or plain == "lost+found"


def name_ok(name: object) -> bool:
    return isinstance(name, str) and 1 <= len(name) <= MAX_NAME and not _CONTROL.search(name)


def enc_ok(enc: object) -> bool:
    if not isinstance(enc, str) or enc in (".", ".."):
        return False
    return bool(_ENC.match(enc)) or bool(_LONG.match(enc))


def payload(items: Collection[Item]) -> dict:
    return {
        "format": FORMAT,
        "folders": [{"enc": i.enc, "name": i.name} for i in sorted(items, key=lambda i: i.enc)],
    }


def check_list(
    data: object, listing: Callable[[], Collection[str]], size: int | None = None
) -> list[Item]:
    """The Sender's answer, checked. `listing` gives the names in the Keeper's own view of the
    share: an encrypted name that is not there is refused. Raises `ListError` on anything odd."""
    if size is not None and size > MAX_BYTES:
        raise ListError("The Sender's folder list is too large, so it was ignored.")
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ListError("The Sender's folder list is not in a form this Keeper knows.")
    raw = data.get("folders")
    if not isinstance(raw, list) or len(raw) > MAX_FOLDERS:
        raise ListError("The Sender's folder list is not usable (too long or not a list).")
    present = set(listing())
    items: list[Item] = []
    missing: list[str] = []
    seen_enc: set[str] = set()
    seen_name: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            raise ListError("The Sender's folder list has an entry this Keeper cannot read.")
        enc, name = entry.get("enc"), entry.get("name")
        if not enc_ok(enc) or not name_ok(name):
            raise ListError("The Sender's folder list has a folder name that is not allowed.")
        if enc not in present:
            missing.append(name)
        if enc in seen_enc or name in seen_name:
            raise ListError("The Sender's folder list names a folder twice.")
        seen_enc.add(enc)
        seen_name.add(name)
        items.append(Item(enc, name))
    if missing:
        raise MissingFolders(missing)
    return items
