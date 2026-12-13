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
from urllib.parse import parse_qs, urlsplit

from rbs import folderlist as fl
from rbs import pairing_code
from rbs import state as st
from rbs.sender import commands, render, store, web_stops

FILE = "folders.json"
CONFIRMED_FILE = "sender-addresses.json"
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
    file_names: list[str] = field(default_factory=list)  # encrypted names of loose files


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
            out.file_names.append(name)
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


class SenderAddress:
    def __init__(
        self,
        directory: Path,
        endpoint: str = "",
        log: Callable[[str], None] = print,
        *,
        now: Callable[[], float] = time.time,
    ):
        self.path = directory / CONFIRMED_FILE
        self.endpoint = endpoint
        self.log = log
        self.now = now
        self.lock = threading.Lock()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if raw["format"] != 1:
                raw = {}
            self.confirmed = dict(raw.get("keepers", {}))
            self.confirmed_at = {
                keeper: timestamp
                for keeper, timestamp in dict(raw.get("confirmed_at", {})).items()
                if type(timestamp) in (int, float)
            }
        except (OSError, ValueError, TypeError, KeyError):
            raw = {}
            self.confirmed = {}
            self.confirmed_at = {}
        previous = raw.get("endpoint")
        self.changed = raw.get("changed") is True
        if endpoint and endpoint != previous:
            self.changed = bool(
                previous or any(have != endpoint for have in self.confirmed.values())
            )
            if self.changed:
                self.log("The Sender's address changed; the Keepers will be told the new one.")
                self.confirmed = {k: have for k, have in self.confirmed.items() if have != endpoint}
            self.confirmed_at = {}
            self._save(self.confirmed, self.confirmed_at)

    def _save(self, confirmed, confirmed_at) -> bool:
        try:
            st.write_atomic(
                self.path,
                json.dumps(
                    {
                        "format": 1,
                        "keepers": confirmed,
                        "endpoint": self.endpoint,
                        "changed": self.changed,
                        "confirmed_at": confirmed_at,
                    }
                ),
            )
        except OSError:
            self.log("Could not save which Sender address the Keeper has.")
            return False
        return True

    def reply(self, keeper_id: str | None, have: str) -> dict:
        if self.endpoint and keeper_id and have:
            try:
                have = pairing_code.parse_endpoint(have)
            except ValueError:
                have = ""
            with self.lock:
                if have and self.confirmed.get(keeper_id) != have:
                    updated = {**self.confirmed, keeper_id: have}
                    confirmed_at = {**self.confirmed_at, keeper_id: self.now()}
                    if self._save(updated, confirmed_at):
                        self.confirmed = updated
                        self.confirmed_at = confirmed_at
        return {"format": 1, "endpoint": self.endpoint} if self.endpoint else {"format": 1}

    def status(self, keepers: list[store.Keeper]) -> tuple[dict[str, bool], bool]:
        """Whether each Keeper has the current address, and whether any still needs it."""
        with self.lock:
            status = {
                k.id: bool(self.endpoint and self.confirmed.get(k.id) == self.endpoint)
                for k in keepers
            }
        return status, bool(self.endpoint and not all(status.values()))

    def change_status(
        self, keepers: list[store.Keeper], now: float, *, include_finished=False
    ) -> dict[str, bool]:
        """Report a recent change, or include older finished changes for the home page."""
        if not self.endpoint or not self.changed:
            return {}
        with self.lock:
            status = {k.id: self.confirmed.get(k.id) == self.endpoint for k in keepers}
            last = max(
                (t for k, t in self.confirmed_at.items() if self.confirmed.get(k) == self.endpoint),
                default=None,
            )
        recent = last is not None and 0 <= now - last < 7 * 86400
        return status if include_finished or recent or not all(status.values()) else {}


class Folders:
    """The latest scan, kept in memory and in `folders.json`."""

    def __init__(
        self,
        directory: Path,
        log: Callable[[str], None] = print,
        *,
        endpoint: str = "",
        tunnel_subnet: str = "",
    ) -> None:
        self.directory = directory
        self.log = log
        self.lock = threading.Lock()
        self.record = load_record(directory)
        self.last = Scan()
        self.ready = False  # a scan has finished since this start
        self.wake = threading.Event()
        self.sender_address = SenderAddress(directory, endpoint, log)
        self.tunnel_subnet = tunnel_subnet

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
    folders: Folders, allowed: Callable[[str], str | bool | None], address: str, port: int = fl.PORT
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
            if self.path.partition("?")[0] == fl.SENDER_PATH and status == 200:
                if folders.tunnel_subnet:
                    self.send_header(fl.TUNNEL_SUBNET_HEADER, folders.tunnel_subnet)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            keeper = allowed(self.client_address[0])
            if not keeper:
                return self._send(403, {"error": "Not allowed."})
            if self.path.partition("?")[0] == fl.SENDER_PATH:
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                keeper_id = keeper if isinstance(keeper, str) else None
                reply = folders.sender_address.reply(keeper_id, query.get("have", [""])[0])
                if keeper_id:
                    key = commands.offer(
                        folders.directory,
                        keeper_id,
                        self.client_address[0],
                        query.get("commands", [""])[0],
                    )
                    if key:
                        reply["commands_key"] = key
                return self._send(200, reply)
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
) -> Callable[[str], str | None]:
    def allowed(client: str) -> str | None:
        keepers = store.load(directory)
        blocked = withheld(keepers)
        return next((k.id for k in keepers if k.addr == client and k.id not in blocked), None)

    return allowed
