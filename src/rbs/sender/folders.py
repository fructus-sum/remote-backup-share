"""The folders the Sender backs up: one backup job per folder directly inside `/data`.

`scan` lists the top level of the encrypted view, decrypts each name through the view's control
socket and sorts the entries: folders that become jobs, hidden folders, folders whose name is too
long, and files sitting directly in `/data` (a file there belongs to no folder, so it is not
backed up). `Folders` keeps `/appdata/folders.json` (what was seen, so a renamed or removed
folder can be told apart), re-scans every minute and answers the Keepers' question on port 7481
(`GET /v1/folders`) from the last scan; a Keeper that is not paired, or whose share is withheld,
gets a 403.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from rbs import folderlist as fl
from rbs import state as st
from rbs.sender import render, store, web_stops

FILE = "folders.json"
SCAN_SECONDS = 60
MAX_GONE = 20
DIRIV = "gocryptfs.diriv"


@dataclass
class Folder:
    name: str
    enc: str
    dev: int = 0
    ino: int = 0
    first_seen: str = ""


@dataclass
class Scan:
    folders: list[Folder] = field(default_factory=list)  # become jobs
    hidden: list[str] = field(default_factory=list)  # plain names not backed up (hidden)
    too_long: list[str] = field(default_factory=list)  # plain names over the limit
    files: int = 0  # files directly in /data
    unreadable: int = 0  # entries whose name could not be decrypted


@dataclass
class Gone:
    name: str
    enc: str
    since: str
    renamed_to: str = ""


def scan(
    enc_dir: str,
    data_dir: str,
    decrypt: Callable[[str], str | None],
    now: str = "",
) -> Scan:
    """List the top level of the view. Links are ignored, never followed."""
    out = Scan()
    for entry in sorted(os.scandir(enc_dir), key=lambda e: e.name):
        name = entry.name
        if name == DIRIV or (name.startswith("gocryptfs.longname.") and name.endswith(".name")):
            continue
        if entry.is_symlink():
            continue
        if not entry.is_dir(follow_symlinks=False):
            out.files += 1
            continue
        plain = decrypt(name)
        if plain is None or "/" in plain:
            out.unreadable += 1
            continue
        if fl.hidden(plain):
            out.hidden.append(plain)
        elif len(plain) > fl.MAX_NAME or not fl.name_ok(plain) or not fl.enc_ok(name):
            out.too_long.append(plain)
        else:
            try:
                info = os.stat(os.path.join(data_dir, plain), follow_symlinks=False)
                dev, ino = info.st_dev, info.st_ino
            except OSError:
                dev = ino = 0
            out.folders.append(Folder(plain, name, dev, ino, now))
    out.hidden.sort(key=str.lower)
    out.too_long.sort(key=str.lower)
    return out


@dataclass
class Record:
    folders: list[Folder] = field(default_factory=list)
    gone: list[Gone] = field(default_factory=list)

    def update(self, found: list[Folder], now: str) -> None:
        """Take a new scan: keep each folder's first-seen date, and note the folders that are
        no longer there (renamed when a new name has the same inode)."""
        before = {f.enc: f for f in self.folders}
        for f in found:
            f.first_seen = before[f.enc].first_seen if f.enc in before else now
        current = {f.enc for f in found}
        by_inode = {(f.dev, f.ino): f for f in found if f.ino and f.enc not in before}
        self.gone = [g for g in self.gone if g.enc not in current]
        for enc, old in before.items():
            if enc in current:
                continue
            moved = by_inode.get((old.dev, old.ino)) if old.ino else None
            self.gone.append(Gone(old.name, enc, now, moved.name if moved else ""))
        self.gone = self.gone[-MAX_GONE:]
        self.folders = found

    def names_by_job(self) -> dict[str, str]:
        out = {fl.job_id(g.enc): g.name for g in self.gone}
        out.update({fl.job_id(f.enc): f.name for f in self.folders})
        return out


def load_record(directory: Path) -> Record:
    try:
        raw = json.loads((directory / FILE).read_text(encoding="utf-8"))
        return Record(
            [Folder(**f) for f in raw.get("folders", [])], [Gone(**g) for g in raw.get("gone", [])]
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return Record()


def save_record(directory: Path, record: Record) -> None:
    data = {"format": 1, "folders": [asdict(f) for f in record.folders]}
    data["gone"] = [asdict(g) for g in record.gone]
    st.write_atomic(directory / FILE, json.dumps(data, indent=2) + "\n")


def job_names(directory: Path) -> dict[str, str]:
    """Job id -> plain folder name, for the web page."""
    return load_record(directory).names_by_job()


class Folders:
    """The latest scan, kept in memory and in `folders.json`."""

    def __init__(self, directory: Path, log: Callable[[str], None] = print) -> None:
        self.directory = directory
        self.log = log
        self.lock = threading.Lock()
        self.record = load_record(directory)
        self.last = Scan()
        self.ready = False  # a scan has finished since this start
        self.wake = threading.Event()

    def refresh(
        self,
        decrypt: Callable[[str], str | None] | None = None,
        enc_dir: str = render.ENC_DIR,
        data_dir: str = render.DATA_DIR,
        now: str | None = None,
    ) -> None:
        stamp = now or time.strftime("%Y-%m-%d")
        if decrypt is None:
            with web_stops.Decryptor() as dec:
                found = scan(enc_dir, data_dir, dec.decrypt, stamp)
        else:
            found = scan(enc_dir, data_dir, decrypt, stamp)
        with self.lock:
            before = {f.enc for f in self.record.folders}
            self.record.update(found.folders, stamp)
            self.last = found
            first = not self.ready
            self.ready = True
            changed = before != {f.enc for f in found.folders}
            save_record(self.directory, self.record)
        if changed and not first:
            self.log(f"The folders in /data changed: {len(found.folders)} to back up.")
        if first:
            self.log(f"Found {len(found.folders)} folder(s) to back up in /data.")

    def snapshot(self) -> tuple[bool, Scan, Record]:
        with self.lock:
            return self.ready, self.last, Record(list(self.record.folders), list(self.record.gone))

    def items(self) -> list[fl.Item] | None:
        """What the Keepers are offered; None until the first scan has finished."""
        with self.lock:
            if not self.ready:
                return None
            return [fl.Item(f.enc, f.name) for f in self.record.folders]

    def payload(self) -> dict | None:
        items = self.items()
        return None if items is None else fl.payload(items)

    def run(self, stop: threading.Event, view_ready: Callable[[], bool]) -> None:
        """Scan at once and then every minute (sooner when woken)."""
        while not stop.is_set():
            try:
                if view_ready():
                    self.refresh()
            except (OSError, st.StateError) as exc:
                self.log(f"Could not look at the folders in /data: {exc}")
            # Until the first look has worked (the view may open late), try again soon.
            pause = float(os.environ.get("RBS_TEST_FOLDER_SCAN_SECONDS") or SCAN_SECONDS)
            self.wake.wait(pause if self.ready else min(pause, 3.0))
            self.wake.clear()


def make_server(
    folders: Folders, allowed: Callable[[str], bool], address: str, port: int = fl.PORT
) -> ThreadingHTTPServer:
    """`GET /v1/folders` on the tunnel address. `allowed(client)` is true for a paired Keeper
    whose share is offered."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "rbs"
        sys_version = ""
        timeout = 15

        def _send(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            if not allowed(self.client_address[0]):
                return self._send(403, {"error": "Not allowed."})
            if self.path != fl.PATH:
                return self._send(404, {"error": "Not found."})
            body = folders.payload()
            if body is None:
                return self._send(503, {"error": "Not ready yet."})
            self._send(200, body)

        def log_message(self, fmt: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer((address, port), Handler)
    server.daemon_threads = True
    return server


def keeper_allowed(
    directory: Path, withheld: Callable[[list[store.Keeper]], frozenset[str]]
) -> Callable[[str], bool]:
    def allowed(client: str) -> bool:
        keepers = store.load(directory)
        blocked = withheld(keepers)
        return any(k.addr == client and k.id not in blocked for k in keepers)

    return allowed
