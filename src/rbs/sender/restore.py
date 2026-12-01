"""`rbs-sender restore`: get the files back from one dated backup folder with the recovery kit.

Nothing here starts a Sender service or needs /appdata, /data, WireGuard or the network. The
locked folder is opened read-only with gocryptfs, everything is copied into an empty folder
(names, dates, permissions, links), the copy is checked against the opened view (sizes and
contents by hash), and the view is closed again on every way out, including Ctrl-C.

Secrets (the password, the master key) go to gocryptfs on its standard input, never on a
command line that `ps` could show. Messages are plain words, never tracebacks.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

LOCKED = Path("/locked")
KIT = Path("/kit")
RESTORED = Path("/restored")

KIT_TEXT = "recovery-kit.txt"
CONF = "gocryptfs.conf"
PASSWORD = "password.txt"
MASTERKEY = "masterkey.txt"

_FOLDER_NAME = re.compile(r"^[^/\\\x00-\x1f]{1,80}$")
_DATED = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{6}$")
_HEADING = re.compile(
    r"^(PASSWORD|MASTER KEY|SETTINGS FILE \(gocryptfs\.conf\)|RESTORE INSTRUCTIONS)\r?\n", re.M
)
_HEX = re.compile(r"^[0-9a-f]{64}$")
_SYS_ADMIN_BIT = 1 << 21
_CHUNK = 1024 * 1024
_PROGRESS_SECONDS = 5.0

# gocryptfs exit codes that mean "the password is wrong" and "the settings file is not usable".
_WRONG_PASSWORD = {12}
_BAD_CONFIG = {23, 24}

OLDER_ADVICE = (
    "Keep the locked copy and ask your friend for an older dated folder too, then run this "
    "again with that one."
)


class RestoreError(Exception):
    """A problem to show the user as it is (plain words)."""


class Mismatch(RestoreError):
    """The kit opened the folder, but none of the names could be unlocked."""


@dataclass
class KitParts:
    """What one form of the kit holds."""

    config_text: str | None = None
    config_path: Path | None = None
    password: str | None = None
    master_key: str | None = None  # 64 hex digits, no dashes

    def can_use_password(self) -> bool:
        return self.password is not None and (self.config_text or self.config_path) is not None


@dataclass
class Kit:
    password_route: KitParts | None
    master_key: str | None
    seen_files: bool  # some kit file was there (so "damaged" and not "missing")


@dataclass
class Totals:
    files: int = 0
    size: int = 0
    unreadable: int = 0
    notes: list[str] = field(default_factory=list)


def say(text: str = "") -> None:
    print(text, flush=True)


def complain(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def human(size: int) -> str:
    value = float(size)
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < 1000 or unit == "GB":
            return f"{int(value)} bytes" if unit == "bytes" else f"{value:.2f} {unit}"
        value /= 1000
    return f"{value:.2f} GB"  # pragma: no cover


# --- the kit ----------------------------------------------------------------------------------


def clean_key(text: str | None) -> str | None:
    """A master key as printed (dashes and spaces allowed) -> 64 hex digits, or None."""
    if not text:
        return None
    key = re.sub(r"[\s-]", "", text).lower()
    return key if _HEX.match(key) else None


def parse_kit_text(text: str) -> KitParts:
    """Read the downloaded recovery-kit.txt. Parts that are missing or damaged stay None."""
    pieces = _HEADING.split(text)
    parts = KitParts()
    for name, body in zip(pieces[1::2], pieces[2::2], strict=False):
        lines = body.splitlines()
        first = lines[0].rstrip("\r") if lines else ""
        if name == "PASSWORD" and first:
            parts.password = first
        elif name == "MASTER KEY":
            parts.master_key = clean_key(first)
        elif name != "RESTORE INSTRUCTIONS" and body.strip():
            # The settings file runs to the instructions (or the end of the file); it must be JSON.
            candidate = body.strip() + "\n"
            if candidate.startswith("{") and candidate.rstrip().endswith("}"):
                parts.config_text = candidate
    return parts


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def read_kit(kit_dir: Path) -> Kit:
    """Look in the kit folder, in this order: recovery-kit.txt, gocryptfs.conf + password.txt,
    masterkey.txt. The first form with a usable password route and the first with a usable master
    key are kept. Raises RestoreError when there is nothing usable."""
    seen = False
    password_route: KitParts | None = None
    master_key: str | None = None

    text = _read(kit_dir / KIT_TEXT)
    if text is not None:
        seen = True
        parts = parse_kit_text(text)
        if parts.can_use_password():
            password_route = parts
        master_key = parts.master_key

    conf = kit_dir / CONF
    pw_text = _read(kit_dir / PASSWORD)
    if conf.is_file() or pw_text is not None:
        seen = True
    if password_route is None and conf.is_file() and pw_text is not None:
        password = pw_text.rstrip("\r\n")
        if password:
            password_route = KitParts(config_path=conf, password=password)

    key_text = _read(kit_dir / MASTERKEY)
    if key_text is not None:
        seen = True
        if master_key is None:
            master_key = clean_key(key_text)

    if password_route is None and master_key is None:
        if seen:
            raise RestoreError(
                "The recovery kit in the kit folder can't be used. It looks damaged or "
                "incomplete. Use the recovery-kit.txt you saved from the web page, or "
                f"{CONF} with {PASSWORD}, or {MASTERKEY} with the master key."
            )
        raise RestoreError(
            "There is no recovery kit in the kit folder. Put in it the recovery-kit.txt you "
            f"saved from the web page, or {CONF} with {PASSWORD}, or {MASTERKEY} with the "
            "master key."
        )
    return Kit(password_route, master_key, seen)


# --- checks before starting -------------------------------------------------------------------


def check_fuse(
    device: Path = Path("/dev/fuse"), status_file: Path = Path("/proc/self/status")
) -> None:
    if not device.exists():
        raise RestoreError(
            "This container can't use the locked folder because /dev/fuse is missing. "
            "Add this to the docker command: --device /dev/fuse"
        )
    text = _read(status_file) or ""
    found = re.search(r"^CapEff:\s*([0-9a-fA-F]+)", text, re.M)
    if found and not int(found.group(1), 16) & _SYS_ADMIN_BIT:
        raise RestoreError(
            "This container is not allowed to open the locked folder. "
            "Add this to the docker command: --cap-add SYS_ADMIN"
        )


def check_restored(restored: Path) -> None:
    if not restored.is_dir():
        raise RestoreError(
            "There is no restored folder. Add this to the docker command: "
            "-v /path/to/an/empty/folder:/restored"
        )
    if any(restored.iterdir()):
        raise RestoreError(
            "The restored folder is not empty. Use an empty folder, so nothing is written over."
        )


def find_cipher(locked: Path) -> Path:
    """The dated folder: /locked itself, or the one dated folder inside it."""
    if not locked.is_dir():
        raise RestoreError(
            "There is no locked folder. Add this to the docker command: "
            "-v /path/to/the/dated/folder:/locked:ro"
        )
    try:
        entries = sorted(locked.iterdir())
    except OSError as exc:
        raise RestoreError("The locked folder can't be read.") from exc
    if not entries:
        raise RestoreError(
            "There is nothing in the locked folder. Put the dated backup folder your friend "
            "gave you there."
        )
    if len(entries) == 1 and entries[0].is_dir() and _DATED.match(entries[0].name):
        say(f"The locked folder holds one dated folder ({entries[0].name}). Using that one.")
        return entries[0]
    return locked


# --- opening and closing the locked folder ----------------------------------------------------


def mount(cipher: Path, view: Path, how: str, kit: Kit, runner: Callable, work: Path) -> None:
    """Open the locked folder read-only at `view`. `how` is "password" or "master key".
    Raises RestoreError when it does not open."""
    cmd = ["gocryptfs", "-ro", "-nosyslog"]
    if how == "password":
        route = kit.password_route
        assert route is not None and route.password is not None
        config = route.config_path
        if config is None:
            config = work / CONF
            fd = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(route.config_text or "")
        cmd += ["-config", str(config)]
        secret = route.password + "\n"
    else:
        cmd += ["-aessiv", "-masterkey=stdin"]
        secret = (kit.master_key or "") + "\n"
    cmd += [str(cipher), str(view)]
    log = work / "gocryptfs.log"
    try:
        # gocryptfs keeps running in the background after the mount and holds its output open, so
        # the output goes to a file (a pipe would never close).
        with open(log, "w", encoding="utf-8") as handle:
            result = runner(
                cmd,
                input=secret,
                stdout=handle,
                stderr=handle,
                text=True,
                check=False,
                timeout=120,
            )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RestoreError(
            "The locked folder could not be opened (gocryptfs did not run)."
        ) from exc
    if result.returncode == 0:
        return
    tail = (_read(log) or "").lower()
    if result.returncode in _WRONG_PASSWORD or "password incorrect" in tail:
        raise Mismatch("it does not fit this backup")
    if result.returncode in _BAD_CONFIG:
        raise Mismatch("the settings file in the kit is damaged")
    if "operation not permitted" in tail or ("permission denied" in tail and "fuse" in tail):
        raise RestoreError(
            "This container is not allowed to open the locked folder. "
            "Add this to the docker command: --cap-add SYS_ADMIN"
        )
    if "/dev/fuse" in tail or "fuse: device not found" in tail:
        raise RestoreError(
            "This container can't use the locked folder because /dev/fuse is missing. "
            "Add this to the docker command: --device /dev/fuse"
        )
    raise RestoreError(
        f"The locked folder could not be opened (gocryptfs stopped with code {result.returncode})."
    )


def is_mounted(view: Path) -> bool:
    try:
        return os.path.ismount(view)
    except OSError:
        return False


def unmount(view: Path, runner: Callable) -> None:
    """Close the view. Tries a normal close a few times, then a lazy one."""
    for attempt in range(6):
        for tool in ("fusermount3", "fusermount"):
            try:
                result = runner(
                    [tool, "-u", str(view)], capture_output=True, text=True, check=False
                )
            except (OSError, subprocess.SubprocessError):
                continue
            if result.returncode == 0:
                return
        if not is_mounted(view):
            return
        time.sleep(0.5 * (attempt + 1))
    for tool in ("fusermount3", "fusermount"):
        try:
            runner([tool, "-uz", str(view)], capture_output=True, text=True, check=False)
            return
        except (OSError, subprocess.SubprocessError):
            continue


# --- counting, copying, checking --------------------------------------------------------------


def _cipher_entries(directory: Path, top: bool) -> int:
    """Encrypted names in the folder and below it (not the helper files gocryptfs adds)."""
    total = 0
    try:
        with os.scandir(directory) as it:
            for entry in it:
                name = entry.name
                if name == "gocryptfs.diriv" or name.endswith(".name") and "longname" in name:
                    continue
                if top and name == CONF:
                    continue
                total += 1
                if entry.is_dir(follow_symlinks=False):
                    total += _cipher_entries(Path(entry.path), False)
    except OSError:
        pass
    return total


def _plain_entries(directory: Path) -> int:
    total = 0
    try:
        with os.scandir(directory) as it:
            for entry in it:
                total += 1
                if entry.is_dir(follow_symlinks=False):
                    total += _plain_entries(Path(entry.path))
    except OSError:
        pass
    return total


def count_unreadable(cipher: Path, view: Path) -> tuple[int, int]:
    """(names in the locked copy, names that unlocked). Raises Mismatch when nothing unlocked."""
    locked_names = _cipher_entries(cipher, True)
    opened = _plain_entries(view)
    if locked_names and opened == 0:
        raise Mismatch("none of the names could be unlocked with it")
    return locked_names, opened


def _walk(view: Path) -> Iterator[tuple[Path, os.DirEntry]]:
    stack = [view]
    while stack:
        directory = stack.pop()
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            yield directory, None  # type: ignore[misc]
            continue
        subdirs = []
        for entry in entries:
            yield directory, entry
            if entry.is_dir(follow_symlinks=False):
                subdirs.append(Path(entry.path))
        stack.extend(reversed(subdirs))


def _copy_meta(src: os.stat_result, dest: Path, *, link: bool) -> None:
    try:
        os.lchown(dest, src.st_uid, src.st_gid)
    except OSError:
        pass
    if not link:
        try:
            os.chmod(dest, src.st_mode & 0o7777)
        except OSError:
            pass
    try:
        os.utime(dest, ns=(src.st_atime_ns, src.st_mtime_ns), follow_symlinks=False)
    except (OSError, NotImplementedError):
        pass


def _disk_full(exc: OSError) -> bool:
    return exc.errno in (errno.ENOSPC, errno.EDQUOT)


def _full_message(totals: Totals) -> RestoreError:
    return RestoreError(
        f"The restored folder ran out of space after {totals.files} files "
        f"({human(totals.size)}). Free up space or use a bigger disk, then start again with an "
        "empty restored folder."
    )


def copy_all(view: Path, restored: Path) -> tuple[Totals, dict[str, tuple]]:
    """Copy everything from the opened view. Returns the totals and, for the check, what was
    copied: relative path -> ("file", size, hash) | ("link", target) | ("dir",)."""
    totals = Totals()
    record: dict[str, tuple] = {}
    dirs: list[tuple[Path, os.stat_result]] = []
    last = time.monotonic()
    for directory, entry in _walk(view):
        if entry is None:
            totals.unreadable += 1
            totals.notes.append(f"A folder could not be read: {directory.relative_to(view)}")
            continue
        rel = Path(entry.path).relative_to(view)
        dest = restored / rel
        try:
            info = entry.stat(follow_symlinks=False)
            if entry.is_symlink():
                target = os.readlink(entry.path)
                os.symlink(target, dest)
                _copy_meta(info, dest, link=True)
                record[str(rel)] = ("link", target)
            elif entry.is_dir(follow_symlinks=False):
                dest.mkdir()
                dirs.append((dest, info))
                record[str(rel)] = ("dir",)
            elif entry.is_file(follow_symlinks=False):
                digest = hashlib.sha256()
                with open(entry.path, "rb") as src, open(dest, "wb") as out:
                    while chunk := src.read(_CHUNK):
                        digest.update(chunk)
                        out.write(chunk)
                _copy_meta(info, dest, link=False)
                record[str(rel)] = ("file", info.st_size, digest.hexdigest())
                totals.files += 1
                totals.size += info.st_size
            else:
                totals.unreadable += 1
                totals.notes.append(f"Skipped a special file: {rel}")
        except OSError as exc:
            if _disk_full(exc):
                raise _full_message(totals) from exc
            totals.unreadable += 1
            totals.notes.append(f"Could not copy: {rel}")
            record.pop(str(rel), None)
        now = time.monotonic()
        if now - last >= _PROGRESS_SECONDS:
            last = now
            say(f"Copied {totals.files} files so far ({human(totals.size)}).")
    for dest, info in reversed(dirs):  # inner folders first, so their dates stay
        _copy_meta(info, dest, link=False)
    return totals, record


def verify(restored: Path, record: dict[str, tuple]) -> list[str]:
    """Check the copy against what was read from the opened view. Returns the problems."""
    problems: list[str] = []
    for rel, what in record.items():
        path = restored / rel
        try:
            if what[0] == "link":
                if os.readlink(path) != what[1]:
                    problems.append(rel)
            elif what[0] == "dir":
                if not path.is_dir() or path.is_symlink():
                    problems.append(rel)
            else:
                if os.stat(path).st_size != what[1]:
                    problems.append(rel)
                    continue
                digest = hashlib.sha256()
                with open(path, "rb") as handle:
                    while chunk := handle.read(_CHUNK):
                        digest.update(chunk)
                if digest.hexdigest() != what[2]:
                    problems.append(rel)
        except OSError:
            problems.append(rel)
    return problems


# --- the whole thing --------------------------------------------------------------------------


def _interrupt(signum, frame):  # noqa: ARG001
    raise KeyboardInterrupt


def restore(
    locked: Path = LOCKED,
    kit_dir: Path = KIT,
    restored: Path = RESTORED,
    *,
    runner: Callable = subprocess.run,
    fuse_device: Path = Path("/dev/fuse"),
    status_file: Path = Path("/proc/self/status"),
    name: str | None = None,
) -> int:
    """Run the restore. Returns the exit code (0 only when everything came back and was checked).

    With `name` the files go into a folder of that name inside `restored` (one folder's backup
    is one job's dated folder, and the name says which folder it was)."""
    try:
        return _restore(locked, kit_dir, restored, runner, fuse_device, status_file, name)
    except RestoreError as exc:
        complain(str(exc))
        return 1
    except KeyboardInterrupt:
        complain(
            "Stopped. The locked folder is closed again. Start again with an empty restored folder."
        )
        return 130


def target_folder(restored: Path, name: str | None) -> Path:
    """`restored` itself, or the new folder `name` inside it. The name is one plain folder name."""
    if name is None:
        return restored
    if not _FOLDER_NAME.match(name) or name in (".", ".."):
        raise RestoreError(
            "The name for the restored folder must be one plain folder name, without slashes."
        )
    target = restored / name
    if target.exists():
        raise RestoreError(f"There is already a folder called {name} in the restored folder.")
    return target


def _restore(locked, kit_dir, restored, runner, fuse_device, status_file, name=None) -> int:
    kit = read_kit(kit_dir)
    check_fuse(fuse_device, status_file)
    check_restored(restored)
    target = target_folder(restored, name)
    if target != restored:
        target.mkdir()
    restored = target
    cipher = find_cipher(locked)

    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _interrupt)
    work = Path(tempfile.mkdtemp(prefix="rbs-restore-"))
    work.chmod(0o700)
    view = work / "view"
    view.mkdir()
    try:
        opened = False
        tried: list[str] = []
        order = []
        if kit.password_route is not None:
            order.append("password")
        if kit.master_key is not None:
            order.append("master key")
        for how in order:
            say(f"Opening the locked folder with the {how} from your kit.")
            try:
                mount(cipher, view, how, kit, runner, work)
                try:
                    names = count_unreadable(cipher, view)
                except Mismatch:
                    unmount(view, runner)
                    raise
                opened = True
                if tried:
                    say(f"The {how} worked.")
                break
            except Mismatch as exc:
                tried.append(how)
                say(f"The {how} did not work: {exc}.")
        if not opened:
            raise RestoreError(
                "Your recovery kit does not match this backup copy, so nothing was restored"
                + (" (there is no master key in the kit to try either)" if len(tried) == 1 else "")
                + ". Check that you are using the kit for the same Sender, and that the locked "
                "folder is one dated backup folder from the Keeper."
            )
        locked_names, opened_names = names
        missing = max(locked_names - opened_names, 0)
        say("The locked folder is open (read only). Copying your files out.")
        try:
            totals, record = copy_all(view, restored)
            say("Copy done. Checking the copy against the backup.")
            problems = verify(restored, record)
        finally:
            unmount(view, runner)
        for note in totals.notes[:20]:
            complain(note)
        if problems:
            complain(
                f"The check found {len(problems)} item(s) that do not match the backup, for "
                f"example: {problems[0]}. Start again with an empty restored folder."
            )
            return 1
        if missing or totals.unreadable:
            count = missing + totals.unreadable
            complain(
                f"Restore finished, but {count} name(s) could not be unlocked or read, so those "
                f"files are missing. {OLDER_ADVICE}"
            )
            say(f"Restored so far: {totals.files} files, {human(totals.size)}, checked.")
            return 1
        say(f"Restore finished: {totals.files} files, {human(totals.size)}, checked.")
        return 0
    finally:
        if is_mounted(view):
            unmount(view, runner)
        shutil.rmtree(work, ignore_errors=True)
