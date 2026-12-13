"""The Keeper's backup jobs, one for each folder the Sender offers.

At start (after the share is mounted) and then every 10 minutes from a watched child process,
the Keeper asks the Sender for its folder list (`GET /v1/folders` on the tunnel), checks it
(`folderlist.check_list`: anything wrong refuses the whole list and leaves the settings alone)
and makes Backup Controller's settings match:

- a new folder gets a new job, `f-` and ten letters of the encrypted name's hash, named after
  the plain folder, with the default rules (snapshot, 7 daily, 4 weekly, 12 monthly);
- a job's display name is only changed back to the Sender's folder name while it is still
  what this program set (a name the owner changed on the screen stays);
- a job the owner removed on the remote screen is not added again while its folder exists;
- this program never removes an `f-` job, and never changes a job's rules, schedule or
  exclusions after making it;
- the old single job, `sender`, is removed (its backups stay in `/backups/sender`) once a
  folder job exists. Backup Controller needs at least one job, so a Keeper whose Sender has
  nothing to back up yet keeps a switched-off `sender` job as a place holder.

The settings are only written when something changed (a write cancels a change that is waiting
for the owner's emailed code). They are written through Backup Controller's own editor, which
takes its lock, checks the result and refuses if the file changed since it was read here (an
edit the owner made in the menu meanwhile is never lost: the round is skipped and tried again
10 minutes later).
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Collection
from pathlib import Path
from urllib.parse import urlencode

import yaml

from rbs import folderlist as fl
from rbs import logs, proc
from rbs import state as st
from rbs.keeper import commands, endpoint, render, watch
from rbs.proc import run

APPLIED = "folders-applied.json"
SEED = "folders-seed.json"
OLD_JOB = "sender"
EVERY_SECONDS = 600
REOPEN_GAP_SECONDS = 1800  # at most one new mount in this time for a missing folder
ASK_SECONDS = 10.0
DEFAULT_RETENTION = {"daily": 7, "weekly": 4, "monthly": 12}
PLACEHOLDER_NAME = "Waiting for folders"


def log(message: str) -> None:
    logs.log("keeper", message)


def fetch(state: st.KeeperState, seconds: float = ASK_SECONDS) -> tuple[object, int]:
    """The Sender's raw answer and its size. Raises OSError or ValueError."""
    url = f"http://{state.sender_addr}:{fl.PORT}{fl.PATH}"
    try:
        with urllib.request.urlopen(url, timeout=seconds) as reply:  # noqa: S310 - the tunnel
            data = reply.read(fl.MAX_BYTES + 1)
    except urllib.error.URLError as exc:
        raise OSError(str(exc)) from exc
    return json.loads(data) if len(data) <= fl.MAX_BYTES else None, len(data)


def sync_sender(directory: Path, state: st.KeeperState) -> None:
    shake = watch.handshake_time()
    now = time.time()
    timing = watch.Timing.from_env()
    if not shake or now - shake >= timing.healthy:
        return
    state = st.load(directory)
    record = endpoint.load(directory)
    have = record.next or record.effective(state.endpoint)
    params = {"have": have}
    if digest := commands.installed_hash(directory, state):
        params["commands"] = digest
    query = urlencode(params)
    conn = http.client.HTTPConnection(state.sender_addr, fl.PORT, timeout=ASK_SECONDS)
    try:
        conn.request("GET", f"{fl.SENDER_PATH}?{query}")
        reply = conn.getresponse()
        if reply.status != 200:  # an older Sender has no address service
            return
        data = json.loads(reply.read(1024))
        if isinstance(data, dict) and data.get("format") == 1:
            commands.receive(directory, state, data.get("commands_key"))
            endpoint.announce(
                directory,
                data.get("endpoint"),
                now,
                log,
                lambda host: watch.resolve(host, timing.dns_timeout),
                reply.getheader(fl.TUNNEL_SUBNET_HEADER, ""),
            )
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        conn.close()


def mount_listing(root: str = render.SOURCE_DIR) -> list[str]:
    try:
        return os.listdir(root)
    except OSError:
        return []


def new_job(item: fl.Item) -> dict:
    return {
        "enabled": True,
        "display_name": item.name,
        "source": f"{render.SOURCE_DIR}/{item.enc}",
        "destination": item.enc,
        "mode": "snapshot",
        "retention": dict(DEFAULT_RETENTION),
    }


def placeholder() -> dict:
    return {
        "enabled": False,
        "display_name": PLACEHOLDER_NAME,
        "source": render.SOURCE_DIR,
        "destination": OLD_JOB,
        "mode": "snapshot",
        "retention": dict(DEFAULT_RETENTION),
    }


def load_applied(directory: Path) -> dict[str, dict]:
    """Job id -> {"enc", "name"}: what this program made and the display name it last set."""
    try:
        raw = json.loads((directory / APPLIED).read_text(encoding="utf-8"))
        jobs = raw["jobs"]
        return {
            k: {"enc": str(v["enc"]), "name": str(v["name"])}
            for k, v in jobs.items()
            if isinstance(v, dict)
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def save_applied(directory: Path, applied: dict[str, dict]) -> None:
    st.write_atomic(
        directory / APPLIED, json.dumps({"format": 1, "jobs": applied}, indent=2) + "\n"
    )


def plan(
    config: dict, items: list[fl.Item], applied: dict[str, dict]
) -> tuple[dict, dict[str, dict], list[str]]:
    """The settings and the record after the list is applied, and plain notes of what changed.
    `config` is not changed."""
    out = json.loads(json.dumps(config))  # a deep copy of plain data
    jobs = out.get("jobs")
    if not isinstance(jobs, dict):
        jobs = out["jobs"] = {}
    record = {k: dict(v) for k, v in applied.items()}
    notes: list[str] = []
    for item in items:
        jid = fl.job_id(item.enc)
        job = jobs.get(jid)
        if job is None:
            if jid in record:
                continue  # the owner removed it on the screen
            jobs[jid] = new_job(item)
            record[jid] = {"enc": item.enc, "name": item.name}
            notes.append(f"added a backup job for '{item.name}'")
        elif isinstance(job, dict):
            last = record.get(jid, {}).get("name")
            shown = job.get("display_name")
            if last is not None and shown == last and last != item.name:
                job["display_name"] = item.name
                notes.append(f"renamed a backup job to '{item.name}'")
                shown = item.name
            # The name this program last set; "" when the owner has chosen another one.
            record[jid] = {"enc": item.enc, "name": item.name if shown == item.name else ""}
    if any(j.startswith(fl.JOB_PREFIX) for j in jobs):
        if OLD_JOB in jobs:
            del jobs[OLD_JOB]
            notes.append("removed the old single backup job (its backups are kept)")
    elif not jobs:
        jobs[OLD_JOB] = placeholder()
    return out, record, notes


class EditRefused(Exception):
    """The settings were not changed (Backup Controller refused, or the file changed in the
    meantime). `str(exc)` is plain text."""


def backup_controller_edit(
    path: Path, change: Callable[[dict], None], run_cmd: Callable, expect_hash: str
) -> None:
    """Change the settings through Backup Controller's own editor: it takes its lock file,
    checks the result is valid and that the file is still the one `expect_hash` was taken from,
    and writes it with the right owner."""
    from backup_controller.config import edit  # in the Keeper image only

    try:
        edit.edit_config(path, change, run_cmd, expect_hash=expect_hash)
    except edit.EditError as exc:
        raise EditRefused(str(exc)) from None


def dump(config: dict) -> str:
    return yaml.safe_dump(config, sort_keys=False, default_flow_style=False, allow_unicode=True)


def apply(
    directory: Path,
    items: list[fl.Item],
    config_path: Path,
    run_cmd: Callable = run,
    edit: Callable[[Path, Callable[[dict], None], Callable, str], None] | None = None,
) -> list[str]:
    """Make the settings match the list. Returns the notes of what changed (empty: nothing)."""
    try:
        raw = config_path.read_bytes()
        config = yaml.safe_load(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise fl.ListError(
            "The backup settings could not be read, so they were left alone."
        ) from exc
    if not isinstance(config, dict):
        raise fl.ListError("The backup settings could not be read, so they were left alone.")
    applied = load_applied(directory)
    new, record, notes = plan(config, items, applied)
    if new != config:

        def change(target: dict) -> None:
            target.clear()
            target.update(new)

        try:
            (edit or backup_controller_edit)(
                config_path, change, run_cmd, hashlib.sha256(raw).hexdigest()
            )
        except EditRefused as exc:
            raise fl.ListError(
                f"The backup settings were left alone ({exc}); it will try again in 10 minutes."
            ) from None
    if record != applied:
        save_applied(directory, record)
    return notes


def seed_items(directory: Path, listing: Callable[[], Collection[str]]) -> list[fl.Item] | None:
    """The list the Sender gave at pairing, for a Keeper that has not applied one yet."""
    try:
        data = json.loads((directory / SEED).read_text(encoding="utf-8"))
        return fl.check_list(data, listing)
    except (OSError, ValueError, fl.ListError, fl.MissingFolders):
        return None


def backup_run_lock() -> tuple[Callable, type[Exception]] | None:
    """Backup Controller's run lock and the error it raises when a backup holds it; None when
    Backup Controller cannot be loaded (the share is then never opened again)."""
    try:
        from backup_controller.core.lock import LockHeld, held_run_lock

        return held_run_lock, LockHeld
    except Exception:
        return None


class Reopener:
    """Opens the share again when the Sender's list names a folder the share does not show, at
    most once in `gap` seconds: a Sender that really lacks the folder must not be hammered."""

    def __init__(
        self,
        directory: Path,
        state: st.KeeperState,
        *,
        gap: float = REOPEN_GAP_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        run_cmd: Callable = proc.run_captured,
        lock: Callable[[], tuple[Callable, type[Exception]] | None] = backup_run_lock,
    ) -> None:
        self.directory, self.state, self.gap = directory, state, gap
        self.clock, self.run_cmd, self.lock = clock, run_cmd, lock
        self.last: float | None = None

    def __call__(self) -> bool:
        """True when the share was opened again (so the listing is worth looking at again)."""
        now = self.clock()
        if self.last is not None and now - self.last < self.gap:
            return False
        found = self.lock()
        if found is None:
            return False
        held_run_lock, lock_held = found
        try:
            # Held while the share is mounted again: a running backup must never see it go.
            with held_run_lock():
                self.last = now
                return self._reopen()
        except lock_held:
            return False  # a backup is running; the next folder check tries again

    def _reopen(self) -> bool:
        from rbs.keeper import start  # start imports this module

        log(
            "The Sender's list names a folder the share does not show, so the share is being "
            "opened again."
        )
        self.run_cmd(["umount", "-l", render.SOURCE_DIR], check=False)
        return start.mount_share(self.state, self.directory, self.run_cmd, attempts=1)


_REPORTED: list[str] = [""]  # the last "folder missing" line, so a lasting problem is said once


def _say_missing(names: list[str]) -> None:
    listed = ", ".join(repr(n) for n in names)
    line = (
        f"The Sender lists the folder {listed}, but the share does not show it yet, so no "
        "backup job was added for it. It will try again."
        if len(names) == 1
        else f"The Sender lists the folders {listed}, but the share does not show them yet, so "
        "no backup jobs were added for them. It will try again."
    )
    if line != _REPORTED[0]:
        _REPORTED[0] = line
        log(line)


def sync(
    directory: Path,
    state: st.KeeperState,
    config_path: Path,
    *,
    ask: Callable[[st.KeeperState], tuple[object, int]] = fetch,
    listing: Callable[[], Collection[str]] = mount_listing,
    run_cmd: Callable = run,
    edit: Callable[[Path, Callable[[dict], None], Callable, str], None] | None = None,
    reopen: Callable[[], bool] | None = None,
) -> bool:
    """One round. Returns True when the list was applied (or needed nothing). A problem is one
    plain log line and the settings stay as they are. When the list names a folder the share
    does not show, `reopen` (if given) opens the share again once and the list is checked again."""
    try:
        try:
            data, size = ask(state)
            try:
                items = fl.check_list(data, listing, size)
            except fl.MissingFolders:
                if reopen is None or not reopen():
                    raise
                items = fl.check_list(data, listing, size)
        except (OSError, ValueError) as exc:
            items = None if (directory / APPLIED).exists() else seed_items(directory, listing)
            if items is None:
                raise fl.ListError(
                    "Could not get the folder list from the Sender yet; it will try again."
                ) from exc
        notes = apply(directory, items, config_path, run_cmd, edit)
    except fl.MissingFolders as exc:
        _say_missing(exc.names)
        return False
    except fl.ListError as exc:
        log(str(exc))
        return False
    except (OSError, st.StateError) as exc:
        log(f"The backup jobs could not be updated ({type(exc).__name__}); it will try again.")
        return False
    _REPORTED[0] = ""
    for note in notes:
        log(f"Backup jobs: {note}.")
    return True


# --- a share that has gone stale ----------------------------------------------------------------


def share_is_stale(root: str = render.SOURCE_DIR) -> bool:
    """True when the mounted share answers "stale file handle". That happens when the Sender's
    container was created again: its folder in /data is then a new folder with new numbers, and
    the old mount no longer finds it. It needs mounting again."""
    try:
        os.listdir(root)
    except OSError as exc:
        return exc.errno == errno.ESTALE
    return False


def heal_share(
    directory: Path,
    state: st.KeeperState,
    stale: Callable[[], bool] = share_is_stale,
    run_cmd: Callable = proc.run_captured,
) -> bool:
    """Mount the share again if it went stale. Returns True when it did."""
    if not stale():
        return False
    from rbs.keeper import start  # start imports this module

    log("The Sender's files were set up again, so the share is being opened again.")
    run_cmd(["umount", "-l", render.SOURCE_DIR], check=False)
    start.mount_share(state, directory, run_cmd, attempts=1)
    return True


# --- the watched child ------------------------------------------------------------------------


def run_worker(
    directory: Path,
    config_path: Path,
    *,
    sleep: Callable[[float], None] = time.sleep,
    once: bool = False,
) -> None:
    """Every 10 minutes: ask for the list and apply it. A failure is logged; the next round
    carries on."""
    state = st.load(directory)
    reopen = Reopener(directory, state)
    while True:
        try:
            heal_share(directory, state)
            sync(directory, state, config_path, reopen=reopen)
        except Exception as exc:  # the watcher must keep going, whatever happens
            log(f"The folder check hit a problem and will try again ({type(exc).__name__}).")
        if once:
            return
        sleep(watch.Timing.from_env().folders)
