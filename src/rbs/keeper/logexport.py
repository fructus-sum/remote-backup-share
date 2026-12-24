"""`rbs-keeper remote-command`: the Sender's one way in over SSH.

The Sender's key is limited to this command (see render.py). It reads one JSON request:

* `{"action":"logs","range":"24h"|"7d"|"all"}` is answered here: the Keeper's own log and the
  backup program's log, with passwords and keys taken out, as one JSON line and then a gzip
  stream (see `answer`).
* Anything else, byte for byte, goes to the backup program's own `remote-command`.

Nothing the Sender sends reaches a command line, a log or an answer. The command never prints
through `logs.log` (that would end up in the answer) and never shows a traceback: any trouble is
a plain refusal.
"""

from __future__ import annotations

import fcntl
import gzip
import json
import os
import re
import select
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from rbs import logs
from rbs import state as st
from rbs.keeper import logtext, render, savedlog

FORMAT = 1
REQUEST_LIMIT = 16 * 1024
READ_SECONDS = 10.0
JOB_SECONDS = 150.0
MAX_TEXT = 10 * 1024 * 1024  # each of the two texts
EXPORT_BYTES = 16 * 1024 * 1024  # what the backup program may hand us (more than MAX_TEXT)
RANGES = {"24h": 24 * 3600, "7d": 7 * 24 * 3600, "all": None}
SAID = {"24h": "last 24 hours", "7d": "last 7 days", "all": "everything"}
SWITCH_FILE = Path("/run/rbs/log-download.json")
LOCK_FILE = Path("/run/rbs/log-download.lock")
ENV_NAME = "ALLOW_LOG_DOWNLOAD"
YES_WORDS = frozenset({"1", "true", "yes", "y", "on"})
NO_WORDS = frozenset({"0", "false", "no", "n", "off"})
_ZONE = re.compile(r"[A-Za-z0-9_+:./-]{1,64}")

MESSAGES = {
    "logs_off": "The Keeper's owner has turned off log downloads. Nothing was done.",
    "remote_off": "Remote access is switched off on this Keeper. Nothing was done.",
    "busy": "A log download is already running on this Keeper. Nothing was done.",
    "refused": "That could not be done. Nothing was done.",
}


class Refusal(Exception):
    def __init__(self, word: str) -> None:
        super().__init__(word)
        self.word = word


# --- the off switch --------------------------------------------------------------------------


def parse_switch(value: str | None) -> tuple[bool, str]:
    """`(allowed, note)` for the setting. Empty or missing: allowed. A clear yes: allowed.
    Anything else: not allowed, with a plain sentence for the log when it was not a clear no."""
    word = (value or "").strip().lower()
    if not word or word in YES_WORDS:
        return True, ""
    if word in NO_WORDS:
        return False, f"Log downloads are switched off ({ENV_NAME})."
    return False, (
        f"{ENV_NAME} has a value that was not understood, so log downloads are switched off. "
        "Use yes or no."
    )


def write_switch(say: Callable[[str], None]) -> bool:
    """Save the setting where the command (run by sudo, without our settings) can read it, with
    the time zone the log's times are in. Written at every start. Returns True when allowed."""
    allowed, note = parse_switch(os.environ.get(ENV_NAME))
    if note:
        say(note)
    zone = os.environ.get("TZ", "").strip()
    record = {"format": FORMAT, "allow": allowed, "tz": zone if _ZONE.fullmatch(zone) else ""}
    try:
        SWITCH_FILE.unlink(missing_ok=True)  # an older "yes" must not outlive a failed write
        st.write_atomic(SWITCH_FILE, json.dumps(record) + "\n", 0o600)
    except OSError:
        say("The setting for log downloads could not be saved, so they stay switched off.")
        return False
    return allowed


def read_switch() -> str:
    """The saved time zone when downloads are allowed. Raises Refusal("logs_off") when the file
    is missing, unreadable or not what we wrote."""
    try:
        fd = os.open(SWITCH_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o077
                or info.st_size > 4096
            ):
                raise Refusal("logs_off")
            data = os.read(fd, 4097)
        finally:
            os.close(fd)
        record = json.loads(data.decode("utf-8"))
        if (
            not isinstance(record, dict)
            or record.get("format") != FORMAT
            or record.get("allow") is not True
            or not isinstance(record.get("tz"), str)
        ):
            raise Refusal("logs_off")
        zone = record["tz"]
        if zone and not _ZONE.fullmatch(zone):
            raise Refusal("logs_off")
        return zone
    except (OSError, ValueError, RecursionError):
        raise Refusal("logs_off") from None


# --- reading the request ---------------------------------------------------------------------

_NOT_JSON = object()


def _parse(data: bytes) -> object:
    try:
        return json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return _NOT_JSON


def read_request(
    fd: int,
    *,
    seconds: float = READ_SECONDS,
    limit: int = REQUEST_LIMIT,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[bytes, object]:
    """What arrived on `fd` and what it parsed to (`_NOT_JSON` when it is not one JSON value).
    Like the backup program: at most `limit` + 1 bytes, `seconds` long, stops at the end of the
    input or at the first whole JSON value. Never raises for bad input."""
    deadline = clock() + seconds
    data = b""
    value: object = _NOT_JSON
    while True:
        left = deadline - clock()
        if left <= 0:
            break
        try:
            ready, _, _ = select.select([fd], [], [], left)
        except (OSError, ValueError):
            break
        if not ready:
            break
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        data += chunk
        if len(data) > limit:
            break
        value = _parse(data)
        if value is not _NOT_JSON:
            break
    if value is _NOT_JSON:
        value = _parse(data)
    return data, value


def forward(data: bytes) -> None:
    """Become the backup program's own `remote-command` with `data` on its standard input. Its
    answer and exit code are then its own."""
    read_end, write_end = os.pipe()
    os.write(write_end, data)  # at most 16 KB + 1: fits in the pipe
    os.close(write_end)
    os.dup2(read_end, 0)
    os.close(read_end)
    os.execv(render.BACKUPCTL, [render.BACKUPCTL, "remote-command"])


def logs_range(value: object) -> str | None:
    """The range of a well-formed `logs` request, else None."""
    if not isinstance(value, dict) or set(value) != {"action", "range"}:
        return None
    wanted = value["range"]
    return wanted if isinstance(wanted, str) and wanted in RANGES else None


# --- the answer ------------------------------------------------------------------------------

_emit_lock = threading.Lock()
_answered = False


def emit(data: bytes, out_fd: int = 1) -> None:
    view = memoryview(data)
    while view:
        written = os.write(out_fd, view)
        view = view[written:]


def refusal_line(word: str) -> bytes:
    body = {"format": FORMAT, "result": word, "message": MESSAGES[word]}
    return (json.dumps(body, separators=(",", ":")) + "\n").encode("utf-8")


def answer(keeper: str, program: str) -> bytes:
    """The success answer: one JSON line, then one gzip stream holding the Keeper's text and
    directly after it the backup program's text."""
    first, second = keeper.encode("utf-8"), program.encode("utf-8")
    packed = gzip.compress(first + second, 6, mtime=0)
    head = {
        "format": FORMAT,
        "result": "logs",
        "size": len(packed),
        "keeper": len(first),
        "program": len(second),
    }
    return (json.dumps(head, separators=(",", ":")) + "\n").encode("utf-8") + packed


# --- the secrets we know ---------------------------------------------------------------------


def _read(path: Path) -> str | None:
    """A file's text; None when it is not there. Raises OSError when it is there but unreadable."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def known_secrets(
    directory: Path, names_key: Path, smtp_file: str | None
) -> tuple[list[str], list[str]]:
    """Exact values to take out, current and in `previous/`, and the email login names, which are
    only taken out as whole words. Raises OSError when one of our own
    files cannot be read; the email login file is only skipped."""
    values: list[str] = []
    words: list[str] = []
    for root in (directory, directory / "previous"):
        for name in ("wg/private.key", "wg/preshared.key"):
            text = _read(root / name)
            if text is not None:
                values += [line.strip() for line in text.splitlines()]
        text = _read(root / "smb.credentials")
        if text is not None:
            values += [
                line.partition("=")[2].strip()
                for line in text.splitlines()
                if line.startswith("password=")
            ]
    for key in (names_key, directory / "previous" / "names-endpoint.key"):
        text = _read(key)
        if text is not None:
            values += [line.strip() for line in text.splitlines()]
    if smtp_file:
        try:
            from backup_controller.core import smtp_secret

            fields = smtp_secret.read_fields(smtp_file)
            values.append(str(fields.get("password", "")))
            words.append(str(fields.get("username", "")))
        except Exception:
            pass  # the login file is the backup program's: its own removal is the other layer
    return [v for v in values if v], [w for w in words if w]


def read_config() -> tuple[bool, str | None]:
    """`(remote access is on, the email login file)` from the backup program's settings."""
    from backup_controller import paths
    from backup_controller.config import load_config
    from backup_controller.core import remote_access

    config = load_config(paths.config_file())
    enabled, _ = remote_access.effective_remote(config)
    try:
        smtp = str(config.notifications.email.smtp_credentials_file)
    except AttributeError:
        smtp = None
    return bool(enabled), smtp


# --- the job ---------------------------------------------------------------------------------

_children: set[int] = set()
_children_lock = threading.Lock()


def _kill_children() -> None:
    with _children_lock:
        for pid in list(_children):
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass


def run_child(argv: list[str], seconds: float, max_stdout: int) -> bytes:
    """A program's output, run as a group of its own that is killed when the time is up. Its
    error output is read and thrown away. Raises Refusal("refused") on any failure."""
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "PYTHONIOENCODING": "utf-8"}
    if os.environ.get("TZ"):
        env["TZ"] = os.environ["TZ"]
    child = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        env=env,
        close_fds=True,
    )
    with _children_lock:
        _children.add(child.pid)
    try:
        try:
            out, _ = child.communicate(timeout=max(seconds, 0.01))
        except subprocess.TimeoutExpired:
            raise Refusal("refused") from None
        if child.returncode != 0 or len(out) > max_stdout:
            raise Refusal("refused")
        return out
    finally:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except OSError:
            pass
        if child.poll() is None:
            child.kill()
        child.wait()
        with _children_lock:
            _children.discard(child.pid)


def take_lock(path: Path | None = None) -> int:
    """One download at a time. Raises Refusal("busy"). The caller closes the descriptor."""
    fd = os.open(path or LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise Refusal("busy") from None
    return fd


def tunnel_addresses(directory: Path) -> list[str]:
    try:
        state = st.load(directory)
    except Exception:
        return []
    return [state.sender_addr, state.keeper_addr]


def build(range_word: str, deadline: float, now: float, directory: Path) -> bytes:
    """The success answer for `range_word`. Raises Refusal or any error (the caller refuses)."""
    since_seconds = RANGES[range_word]
    since = None if since_seconds is None else now - since_seconds
    from rbs.keeper import start

    enabled, smtp_file = read_config()
    if not enabled:
        raise Refusal("remote_off")
    lock = take_lock()
    try:
        secrets, words = known_secrets(directory, start.NAMES_KEY, smtp_file)
        addresses = tunnel_addresses(directory)
        own = logtext.remove_secrets(
            savedlog.read_all(directory / savedlog.FOLDER), secrets, addresses, words
        )
        argv = [render.BACKUPCTL, "logs", "export", "--max-bytes", str(EXPORT_BYTES)]
        if since is not None:
            argv += ["--since", str(int(since))]
        raw = run_child(argv, deadline - time.monotonic(), EXPORT_BYTES + 64 * 1024)
        program = logtext.remove_secrets(raw.decode("utf-8", "replace"), secrets, addresses, words)
        return answer(logtext.select(own, since, MAX_TEXT), logtext.select(program, None, MAX_TEXT))
    finally:
        os.close(lock)


def note_download(range_word: str, directory: Path) -> None:
    """One line in the Keeper's own saved log and, if possible, the container's log. A failure
    here never spoils the download."""
    line = f"{logs.stamp()} keeper: Your friend downloaded the logs ({SAID[range_word]})."
    try:
        savedlog.write(directory / savedlog.FOLDER, line)
    except Exception:
        pass
    try:
        fd = os.open("/proc/1/fd/1", os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            os.write(fd, (line + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except Exception:
        pass


def logs_job(
    range_word: str,
    *,
    directory: Path | None = None,
    seconds: float = JOB_SECONDS,
    out_fd: int = 1,
    exit_now: Callable[[int], None] = os._exit,
    clock: Callable[[], float] = time.time,
) -> int:
    """Answer one `logs` request. Returns the exit code. Everything, the backup program's child
    included, is stopped after `seconds`."""
    global _answered
    directory = directory or st.DEFAULT_DIR
    _answered = False

    def finish(data: bytes, code: int) -> int:
        global _answered
        with _emit_lock:
            if _answered:
                return code
            _answered = True
            try:
                emit(data, out_fd)
            except OSError:
                pass
        return code

    def too_long() -> None:
        _kill_children()
        # Held for longer than a moment: the answer is on its way to a Sender that stopped reading.
        if _emit_lock.acquire(timeout=1):
            _emit_lock.release()
            finish(refusal_line("refused"), 1)
        exit_now(1)

    watchdog = threading.Timer(seconds, too_long)
    watchdog.daemon = True
    watchdog.start()
    deadline = time.monotonic() + seconds
    try:
        try:
            zone = read_switch()
            if zone:
                os.environ["TZ"] = zone
                time.tzset()
            data = build(range_word, deadline, clock(), directory)
        except Refusal as refusal:
            return finish(refusal_line(refusal.word), 1)
        except BaseException:
            return finish(refusal_line("refused"), 1)
        note_download(range_word, directory)
        return finish(data, 0)
    finally:
        watchdog.cancel()
        _kill_children()


def _settle() -> None:
    """Private files, no folder held and low priority. Only for `logs`: anything passed on must
    run as it always did (it may start a backup or save settings)."""
    try:
        os.umask(0o077)
        os.chdir("/")
        os.nice(10)
    except OSError:
        pass


def run(stdin_fd: int = 0, **options: object) -> int:
    """Read one request and answer it. `logs` is answered here; anything else is passed on."""
    try:
        data, value = read_request(stdin_fd)
    except Exception:
        data, value = b"", _NOT_JSON
    if isinstance(value, dict) and value.get("action") == "logs":
        wanted = logs_range(value)
        if wanted is None:
            emit(refusal_line("refused"))
            return 1
        _settle()
        return logs_job(wanted, **options)  # type: ignore[arg-type]
    forward(data)
    return 1  # not reached: execv replaced this program


def entry(args: list[str]) -> int:
    """The program's start for `remote-command`."""
    if args != ["remote-command"]:
        emit(refusal_line("refused"))
        return 1
    try:
        return run()
    except Exception:
        emit(refusal_line("refused"))
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(entry(sys.argv[1:]))
