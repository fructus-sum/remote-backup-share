"""The Logs page and the file a Keeper's logs are handed over in.

The Keeper's text is not trusted: it is read as UTF-8 with replacement, control and direction
characters are removed, and the real names of files are put back only where a full path can be
tied to a folder we know. Names that cannot be read stay as they were."""

from __future__ import annotations

import io
import re
import time
import zipfile
from collections.abc import Callable
from html import escape
from pathlib import Path

from rbs.sender import store, web_stops
from rbs.sender import web_ui as ui

CHOICES = (("24h", "Last 24 hours"), ("7d", "Last 7 days"), ("all", "Everything"))
RANGE_WORDS = frozenset(key for key, _ in CHOICES)
KEEPER_FILE = "keeper.txt"
PROGRAM_FILE = "backup-program.txt"
MAX_PATHS = 20_000
MAX_LONG = 200
DECODE_SECONDS = 30.0
LONG_PREFIX = "gocryptfs.longname."

PROBLEMS = {
    "unreachable": "The Keeper can't be reached right now.",
    "old": "This Keeper needs an update before you can download its logs.",
    "logs_off": "The Keeper's owner has turned off log downloads.",
    "remote_off": "The Keeper's owner has turned off remote access.",
    "slow": "The download took too long. Try a shorter time range.",
    "busy": "A download is already running. Wait for it to finish.",
    "refused": "The Keeper did not accept the request. Try again later.",
    "unreadable": "The logs could not be read. Try again, or try a shorter time range.",
}

_UNSAFE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]"
)
_PART = r"[A-Za-z0-9_.=-]{1,255}"
_PATH = rf"{_PART}(?:/{_PART}){{0,40}}"
_SOURCE = re.compile(rf"/mnt/sources/sender/({_PATH})")
_BACKUP = re.compile(rf"/backups/({_PATH})")
# What Backup Controller puts between a folder's place and its files.
_COPY = re.compile(
    r"(snapshots/(?:\.incomplete-)?[0-9][0-9A-Za-z_.-]{0,40}|latest|current)(?:/(.+))?"
)
OLD_JOB = "sender"  # the first Keepers kept everything in one place, under this plain name


def clean_text(data: bytes) -> str:
    """The Keeper's bytes as text we can show: no control or direction characters, except
    newlines and tabs."""
    return _UNSAFE.sub("", data.decode("utf-8", "replace"))


class Names:
    """Puts real names into the text. Every limit is a plain stop: past it, names stay as they
    were. Nothing here is logged or sent to the Keeper."""

    def __init__(
        self,
        decrypt: Callable[[str], str | None],
        folders: dict[str, str],
        *,
        max_paths: int = MAX_PATHS,
        max_long: int = MAX_LONG,
        seconds: float = DECODE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.decrypt = decrypt
        # Longest first: a folder inside another one is tried before the one around it.
        self.fronts = sorted({*folders.values(), OLD_JOB}, key=len, reverse=True)
        self.max_paths = max_paths
        self.max_long = max_long
        self.clock = clock
        self.deadline = clock() + seconds
        self.cache: dict[str, str | None] = {}
        self.longs = 0

    def lookup(self, encrypted: str) -> str | None:
        if encrypted in self.cache:
            return self.cache[encrypted]
        if not web_stops.encrypted_ok(encrypted):
            return None
        long = any(part.startswith(LONG_PREFIX) for part in encrypted.split("/"))
        if (
            len(self.cache) >= self.max_paths
            or (long and self.longs >= self.max_long)
            or self.clock() > self.deadline
        ):
            return None  # not remembered: the limit decides, not the name
        self.longs += long
        plain = self.decrypt(encrypted)
        found = plain if web_stops.plain_ok(plain) else None
        self.cache[encrypted] = found
        return found

    def _source(self, match: re.Match[str]) -> str:
        path = match[1].rstrip(".")
        plain = self.lookup(path)
        if plain is None:
            return match[0]
        return f"/mnt/sources/sender/{plain}{match[1][len(path) :]}"

    def _backup(self, match: re.Match[str]) -> str:
        """`/backups/<folder>/<copy>/<file>`: the folder must be one of ours, by its encrypted
        name. The file is looked up below its folder, as names only make sense there."""
        path = match[1].rstrip(".")
        tail = match[1][len(path) :]
        front = next((f for f in self.fronts if path == f or path.startswith(f + "/")), None)
        if front is None:
            return match[0]
        top = front if front == OLD_JOB else self.lookup(front)
        if top is None:
            return match[0]
        rest = path[len(front) + 1 :]
        copy = _COPY.fullmatch(rest)
        if copy and copy[2]:
            if front == OLD_JOB:
                plain = self.lookup(copy[2])
            else:
                whole = self.lookup(f"{front}/{copy[2]}")
                inside = whole is not None and whole.startswith(top + "/")
                plain = whole[len(top) + 1 :] if whole is not None and inside else None
            if plain is not None:
                rest = f"{copy[1]}/{plain}"
        return f"/backups/{top}" + (f"/{rest}" if rest else "") + tail

    def decode(self, text: str) -> str:
        text = _SOURCE.sub(self._source, text)
        text = _BACKUP.sub(self._backup, text)
        return _UNSAFE.sub("", text)


def file_name(keeper_name: str, when: float) -> str:
    """`<keeper>-logs-<date>.zip`, with the name cut down to letters, numbers, `-` and `_`."""
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", keeper_name).strip("-")[:40].strip("-") or "keeper"
    return f"{name}-logs-{time.strftime('%Y-%m-%d', time.localtime(when))}.zip"


def make_zip(keeper_text: str, program_text: str, when: float) -> bytes:
    stamp = time.localtime(when)[:6]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in ((KEEPER_FILE, keeper_text), (PROGRAM_FILE, program_text)):
            info = zipfile.ZipInfo(name, (max(stamp[0], 1980), *stamp[1:]))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, text.encode("utf-8"))
    return out.getvalue()


def build_file(
    keeper_bytes: bytes,
    program_bytes: bytes,
    when: float,
    *,
    socket: Path = web_stops.SOCKET,
    folders: Callable[[], dict[str, str]] = web_stops.folder_encs,
) -> bytes:
    """The zip for the two texts, with real names where they can be read."""
    texts = [clean_text(keeper_bytes), clean_text(program_bytes)]
    if socket.exists():
        try:
            known = folders()
        except Exception:
            known = {}
        with web_stops.Decryptor(socket) as decryptor:
            names = Names(decryptor.decrypt, known)
            texts = [names.decode(text) for text in texts]
    return make_zip(texts[0], texts[1], when)


def logs_page(
    k: store.Keeper, csrf: str, *, chosen: str = "24h", problem: str | None = None
) -> str:
    from rbs.sender import web_commands

    url = f"/logs/{k.id}"
    fields = (
        str(ui.radios("How far back?", "range", CHOICES, value=chosen))
        + "<p>Getting the logs can take up to 3 minutes. Keep this page open until the file "
        "arrives.</p>"
    )
    body = ui.HTML(
        "<p>The file holds this Keeper's logs with passwords and keys taken out, but it may "
        "show the real names of your files, so think before you pass it on.</p>"
        + web_commands._form(url, csrf, "download", fields, "Download logs")
    )
    return ui.page(
        f"Logs for {k.name}",
        body,
        nav="Keepers",
        csrf=csrf,
        messages=ui.HTML(ui.message("problem", problem) if problem else ""),
        back=(k.name, f"/keeper/{k.id}"),
    )


def section(keeper: store.Keeper) -> str:
    return ui.section(
        "Logs",
        ui.HTML(
            f"<p>{escape('See why a copy failed or what the Keeper did.')}</p>"
            + str(ui.button("Open logs", f"/logs/{keeper.id}"))
        ),
    )
