"""The Keeper's own log, kept on disk so the Sender's owner can download it.

Every line the Keeper prints is also saved here (`keeper.log` in the `logs` folder of its state
folder): 5 MB a file, the current file and 5 older ones, the oldest removed first. Several
programs write at once (the Keeper, its two watchers, a log download), so each line takes a
short lock, rotates when needed and is written with one `write`. Saving never breaks the Keeper:
every error is swallowed and the line is only lost from the saved copy.
"""

from __future__ import annotations

import fcntl
import os
import stat
import time
from pathlib import Path

from rbs import logs

NAME = "keeper.log"
LOCK_NAME = "keeper.log.lock"
MAX_FILE = 5 * 1024 * 1024
KEEP = 5  # older files kept besides the current one
MAX_LINE = 8 * 1024
LOCK_SECONDS = 1.0
FOLDER = "logs"

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS = os.O_NOFOLLOW | os.O_CLOEXEC
_target: Path | None = None


def enable(folder: Path) -> None:
    """Start saving the lines `logs.log` prints into `folder`."""
    global _target
    _target = folder
    if save_line not in logs.SAVERS:
        logs.SAVERS.append(save_line)


def disable() -> None:
    global _target
    _target = None
    if save_line in logs.SAVERS:
        logs.SAVERS.remove(save_line)


def clean(text: str) -> str:
    """One record on one line: control characters (a folder name from the Sender could hold a
    new line and forge a record) become spaces."""
    return "".join(
        " " if ch < " " or "\x7f" <= ch <= "\x9f" or ch in "\u2028\u2029" else ch for ch in text
    )


def record(line: str) -> bytes:
    """The bytes written for `line`: cleaned, at most MAX_LINE bytes, ending in a new line. A
    pairing code is never kept."""
    code = os.environ.get("RBS_PAIRING_CODE", "").strip()
    if code:
        line = line.replace(code, "[removed]")
    data = clean(line).encode("utf-8", "replace")
    if len(data) > MAX_LINE:
        data = data[:MAX_LINE].decode("utf-8", "ignore").encode("utf-8")
    return data + b"\n"


def _open_folder(folder: Path, *, create: bool) -> int:
    """The folder as a descriptor, never through a link. The folder is made (0700) when asked."""
    if create:
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            pass
    return os.open(folder, _DIR_FLAGS)


def _lock(dfd: int) -> int | None:
    """The lock file, held. None when it could not be taken within a second."""
    fd = os.open(LOCK_NAME, os.O_RDWR | os.O_CREAT | _FILE_FLAGS | os.O_NONBLOCK, 0o600, dir_fd=dfd)
    deadline = time.monotonic() + LOCK_SECONDS
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return None
            time.sleep(0.01)


def _rotate(dfd: int) -> None:
    for number in range(KEEP, 0, -1):
        older = NAME if number == 1 else f"{NAME}.{number - 1}"
        try:
            os.rename(older, f"{NAME}.{number}", src_dir_fd=dfd, dst_dir_fd=dfd)
        except FileNotFoundError:
            continue


def _size(dfd: int) -> int:
    try:
        info = os.stat(NAME, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        return 0
    return info.st_size if stat.S_ISREG(info.st_mode) else MAX_FILE  # odd: move it away


def write(folder: Path, line: str) -> None:
    """Save one line. Raises on any trouble (`save_line` swallows it)."""
    data = record(line)
    dfd = _open_folder(folder, create=True)
    try:
        lock = _lock(dfd)
        if lock is None:
            return
        try:
            if _size(dfd) + len(data) > MAX_FILE:
                _rotate(dfd)
            fd = os.open(
                NAME,
                os.O_WRONLY | os.O_APPEND | os.O_CREAT | _FILE_FLAGS | os.O_NONBLOCK,
                0o600,
                dir_fd=dfd,
            )
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return
                os.fchmod(fd, 0o600)
                os.write(fd, data)
            finally:
                os.close(fd)
        finally:
            os.close(lock)
    finally:
        os.close(dfd)


def save_line(line: str) -> None:
    if _target is None:
        return
    try:
        write(_target, line)
    except Exception:
        pass


def save_message(message: str) -> None:
    """Keep `message` as a Keeper line without printing it (used where a message was printed
    another way). Does nothing unless saving is on."""
    save_line(f"{logs.stamp()} keeper: {message}")


def read_all(folder: Path, limit: int = MAX_FILE + MAX_LINE) -> str:
    """The saved text, oldest first: the older files, then the current one. A file that is
    missing or not a plain single-link file is skipped. Raises when the folder is a link."""
    dfd = _open_folder(folder, create=False)
    parts: list[bytes] = []
    try:
        for name in [f"{NAME}.{n}" for n in range(KEEP, 0, -1)] + [NAME]:
            try:
                fd = os.open(name, os.O_RDONLY | _FILE_FLAGS | os.O_NONBLOCK, dir_fd=dfd)
            except OSError:
                continue
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    continue
                chunks: list[bytes] = []
                left = limit
                while left > 0:
                    chunk = os.read(fd, min(1 << 20, left))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    left -= len(chunk)
                data = b"".join(chunks)
                parts.append(data if data.endswith(b"\n") or not data else data + b"\n")
            finally:
                os.close(fd)
    finally:
        os.close(dfd)
    return b"".join(parts).decode("utf-8", "replace")
