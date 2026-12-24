"""The Sender's dedicated SSH key and bounded command channel for each Keeper."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import select
import selectors
import subprocess
import tempfile
import threading
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from rbs import state as st
from rbs.sender import pairing, store

LIMIT = 4096
TIMEOUT = 20
RESULTS = frozenset(
    {
        "code_sent",
        "approved",
        "wrong_code",
        "expired",
        "stop_changed",
        "not_open",
        "not_confirmed",
        "no_email",
        "too_many",
        "refused",
        "saved",
        "sent",
        "confirmed",
        "started",
        "nothing_to_do",
        "busy",
        "paused",
    }
)
ACTIONS = frozenset(
    {
        "stop-approve",
        "email-save",
        "email-save-confirm",
        "email-test",
        "email-confirm-send",
        "email-confirm",
        "run-missed",
        "space-levels-set",
        "space-levels-confirm",
    }
)
_ASKED = {
    "stop-approve": "asked to approve a safety stop",
    "email-save": "sent its email settings",
    "email-save-confirm": "sent its email settings and asked for a confirmation code",
    "email-test": "asked for a test email",
    "email-confirm-send": "asked for an email confirmation code",
    "email-confirm": "sent the email confirmation code",
    "run-missed": "asked to run the missed backups",
    "space-levels-set": "asked to change its free-space levels",
    "space-levels-confirm": "sent the code to change its free-space levels",
}
LOG_RANGES = ("24h", "7d", "all")
LOG_SECONDS = 180.0
LOG_HEAD_LIMIT = 4096
LOG_MAX_PACKED = 20 * 1024 * 1024
LOG_MAX_TEXT = 10 * 1024 * 1024
LOG_REFUSALS = frozenset({"logs_off", "remote_off", "busy", "refused"})
OLD_KEEPER = "That is not something this command does. Nothing was done."
LOG_SAID = {
    "ok": "the logs arrived",
    "unreachable": "it could not be reached",
    "old": "it is too old to give its logs",
    "logs_off": "its owner has turned off log downloads",
    "remote_off": "its owner has turned off remote access",
    "slow": "it took too long",
    "busy": "a download was already running",
    "refused": "it did not accept the request",
    "unreadable": "its answer could not be read",
}
_STOP_ID = re.compile(r"[a-z0-9][a-z0-9_-]*-[0-9]{8}T[0-9]{6}Z")
_MASKED = re.compile(r"(?:[!-?A-~])?\*{3}@[A-Za-z0-9.-]+")
_KEY = re.compile(r"ssh-ed25519 ([A-Za-z0-9+/=]+)")


def stop_id_ok(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 64 and _STOP_ID.fullmatch(value) is not None


def _public_key(directory: Path, keeper: store.Keeper) -> str:
    private = store.commands_key_path(keeper.id, directory)
    if not private.is_file():
        return ""
    text = private.with_suffix(".key.pub").read_text(encoding="ascii").strip()
    match = _KEY.fullmatch(text)
    if match is None or text == keeper.remote_screen_key.strip():
        return ""
    blob = base64.b64decode(match[1], validate=True)
    if (
        len(blob) != 51
        or not blob.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0 ")
        or base64.b64encode(blob).decode("ascii") != match[1]
    ):
        return ""
    return text


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def offer(directory: Path, keeper_id: str, address: str, reported: str) -> str:
    """Offer the key to a paired Keeper and record the hash it reports under the store lock."""
    try:
        with store.locked(directory):
            keeper = next(
                (k for k in store.load(directory) if k.id == keeper_id and k.addr == address),
                None,
            )
            if keeper is None or not keeper.ssh_host_key:
                return ""
            private = store.commands_key_path(keeper.id, directory)
            record = store.commands_hash_path(keeper.id, directory)
            if not private.is_file() or not private.with_suffix(".key.pub").is_file():
                record.unlink(missing_ok=True)
                pairing.make_screen_key(private)
            key = _public_key(directory, keeper)
            if key and reported == _digest(key):
                if not record.is_file() or record.read_text(encoding="ascii") != reported:
                    st.write_atomic(record, reported)
            else:
                record.unlink(missing_ok=True)
            return key
    except (OSError, ValueError, st.StateError, subprocess.SubprocessError):
        return ""


def ready(directory: Path, keeper: store.Keeper) -> bool:
    if not keeper.ssh_host_key:
        return False
    try:
        with store.locked(directory):
            key = _public_key(directory, keeper)
            return bool(
                key
                and store.commands_hash_path(keeper.id, directory).read_text(encoding="ascii")
                == _digest(key)
            )
    except (OSError, ValueError):
        return False


@dataclass(frozen=True)
class Answer:
    result: str = "unreadable"
    tries_left: int | None = None
    to: str = ""
    jobs: int | None = None


def parse_answer(data: bytes) -> Answer:
    if len(data) > LIMIT or not data.endswith(b"\n") or data.count(b"\n") != 1:
        return Answer()
    try:
        reply = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return Answer()
    if not isinstance(reply, dict) or type(reply.get("format")) is not int or reply["format"] != 1:
        return Answer()
    result = reply.get("result")
    if not isinstance(result, str) or result not in RESULTS:
        return Answer()
    tries = reply.get("tries_left")
    to = reply.get("to")
    jobs = reply.get("jobs")
    return Answer(
        result,
        tries if type(tries) is int and 0 <= tries <= 10 else None,
        to if isinstance(to, str) and len(to) < 100 and _MASKED.fullmatch(to) else "",
        jobs if type(jobs) is int and jobs >= 0 else None,
    )


def _exchange(argv: list[str], payload: bytes) -> Answer:
    deadline = time.monotonic() + TIMEOUT
    with (
        subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as child,
        selectors.DefaultSelector() as selector,
    ):
        try:
            assert child.stdin is not None and child.stdout is not None
            os.set_blocking(child.stdin.fileno(), False)
            selector.register(child.stdin, selectors.EVENT_WRITE)
            selector.register(child.stdout, selectors.EVENT_READ)
            data = bytearray()
            stdout_state = select.poll()
            stdout_state.register(child.stdout, select.POLLIN)
            remaining = memoryview(payload)
            while selector.get_map():
                left = deadline - time.monotonic()
                if left <= 0:
                    return Answer()
                for event, _ in selector.select(left):
                    if event.fileobj is child.stdin:
                        try:
                            remaining = remaining[os.write(event.fd, remaining) :]
                        except BrokenPipeError:
                            remaining = remaining[len(remaining) :]
                        if not remaining:
                            selector.unregister(child.stdin)
                            child.stdin.close()
                    elif len(data) == LIMIT:
                        # At the limit, distinguish EOF from additional output without reading more.
                        if any(flags & select.POLLIN for _, flags in stdout_state.poll(0)):
                            return Answer()
                        selector.unregister(child.stdout)
                    else:
                        chunk = os.read(event.fd, LIMIT - len(data))
                        if not chunk:
                            selector.unregister(child.stdout)
                        data.extend(chunk)
                        if b"\n" in data[:-1] or (len(data) == LIMIT and not data.endswith(b"\n")):
                            return Answer()
            child.wait(timeout=max(0, deadline - time.monotonic()))
            # Backup Controller exits 1 for a valid refusal.
            return parse_answer(bytes(data)) if child.returncode in (0, 1) else Answer()
        finally:
            if child.poll() is None:
                child.kill()


def _log_answer(keeper: store.Keeper, action: str, answer: Answer) -> None:
    from rbs.sender import web_commands  # the page's own texts (it imports this module)

    asked = _ASKED.get(action, action)
    if action == "run-missed":
        _, said = web_commands.RUN_MISSED_FEEDBACK.get(
            answer.result, web_commands.RUN_MISSED_FEEDBACK["unreadable"]
        )
        if answer.result == "started":
            said = f"started {answer.jobs}." if answer.jobs is not None else "started."
        pairing.log(f"Keeper {keeper.name}: {asked}: {said}")
    elif action.startswith("space-levels"):
        said = web_commands.SPACE_ANSWER_TEXT.get(answer.result, "It gave no usable answer.")
        pairing.log(f"Keeper {keeper.name}: {asked}. {said}")
    else:
        said = web_commands.ANSWER_TEXT.get(answer.result, "It gave no usable answer.")
        pairing.log(f"Keeper {keeper.name}: {asked}. {said}")


@dataclass(frozen=True)
class LogsResult:
    """`word` is "ok" or one of `LOG_SAID`; `data` is what the caller built from the texts."""

    word: str
    data: bytes = b""


class _Slow(Exception):
    pass


def read_logs(
    argv: list[str], payload: bytes, seconds: float = LOG_SECONDS
) -> tuple[str, bytes, bytes]:
    """Ask a Keeper for its logs over `argv` and read the answer as if the Keeper were hostile.

    Returns `(word, keeper text, program text)`; the texts are only set when `word` is "ok". The
    answer is one JSON line (4 KB at most), then exactly `size` bytes of one gzip stream that
    unpacks to exactly `keeper` + `program` bytes, then the end, with exit code 0. Anything else
    is "unreadable"; nothing at all is "unreachable"; running out of time is "slow"."""
    deadline = time.monotonic() + seconds
    try:
        child = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
    except OSError:
        return "unreachable", b"", b""
    try:
        assert child.stdin is not None and child.stdout is not None
        try:
            child.stdin.write(payload)
            child.stdin.close()
        except OSError:
            pass
        fd = child.stdout.fileno()

        def take(room: int) -> bytes:
            """Up to `room` bytes; b"" at the end of the output."""
            left = deadline - time.monotonic()
            if left <= 0:
                raise _Slow
            ready, _, _ = select.select([fd], [], [], left)
            if not ready:
                raise _Slow
            return os.read(fd, min(room, 65536))

        def finished(code: int) -> bool:
            try:
                return child.wait(timeout=max(0.01, deadline - time.monotonic())) == code
            except subprocess.TimeoutExpired:
                raise _Slow from None

        head = bytearray()
        while b"\n" not in head:
            if len(head) >= LOG_HEAD_LIMIT:
                return "unreadable", b"", b""
            chunk = take(LOG_HEAD_LIMIT - len(head))
            if not chunk:
                return ("unreachable" if not head else "unreadable"), b"", b""
            head += chunk
        line, _, rest = bytes(head).partition(b"\n")
        try:
            reply = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            return "unreadable", b"", b""
        if (
            not isinstance(reply, dict)
            or type(reply.get("format")) is not int
            or reply["format"] != 1
            or not isinstance(reply.get("result"), str)
        ):
            return "unreadable", b"", b""
        result = reply["result"]
        if result in LOG_REFUSALS:
            if rest or take(1) or not finished(1):
                return "unreadable", b"", b""
            if result == "refused" and reply.get("message") == OLD_KEEPER:
                return "old", b"", b""
            return result, b"", b""
        sizes = [reply.get(name) for name in ("size", "keeper", "program")]
        if result != "logs" or any(type(n) is not int or n < 0 for n in sizes):
            return "unreadable", b"", b""
        size, keeper_size, program_size = sizes
        if size > LOG_MAX_PACKED or max(keeper_size, program_size) > LOG_MAX_TEXT:
            return "unreadable", b"", b""
        packed = bytearray(rest)
        while len(packed) < size:
            chunk = take(size - len(packed))
            if not chunk:
                return "unreadable", b"", b""
            packed += chunk
        if len(packed) != size or take(1) or not finished(0):
            return "unreadable", b"", b""
        total = keeper_size + program_size
        unpacker = zlib.decompressobj(31)
        try:
            text = unpacker.decompress(bytes(packed), total + 1)
        except zlib.error:
            return "unreadable", b"", b""
        if (
            len(text) != total
            or not unpacker.eof
            or unpacker.unused_data
            or unpacker.unconsumed_tail
        ):
            return "unreadable", b"", b""
        return "ok", text[:keeper_size], text[keeper_size:]
    except _Slow:
        return "slow", b"", b""
    except OSError:
        return "unreadable", b"", b""
    finally:
        if child.poll() is None:
            child.kill()
        child.wait()
        child.stdout.close()


class Runner:
    def __init__(self, directory: Path):
        self.directory = directory
        self.lock = threading.Lock()
        self.logs_active = False  # its own state: a download never makes other actions "busy"
        self.active: set[str] = set()
        self.cooldown: dict[str, float] = {}

    def run(self, keeper: store.Keeper, action: str, fields: dict[str, str | int]) -> Answer:
        if action not in ACTIONS or (
            action == "stop-approve" and not stop_id_ok(fields.get("stop"))
        ):
            return Answer("refused")
        send_code = action in {"email-confirm-send", "space-levels-set"} or (
            action == "stop-approve" and "code" not in fields
        )
        with self.lock:
            now = time.monotonic()
            self.cooldown = {key: until for key, until in self.cooldown.items() if until > now}
            if keeper.id in self.active or (send_code and keeper.id in self.cooldown):
                if action == "run-missed":  # "busy" would read as "a backup is running"
                    answer = Answer("cooldown")
                    _log_answer(keeper, action, answer)
                    return answer
                return Answer("cooldown" if send_code else "busy")
            self.active.add(keeper.id)
        answer = Answer()
        try:
            if not ready(self.directory, keeper):
                if action == "run-missed":
                    _log_answer(keeper, action, answer)
                    return answer
                return Answer("refused")
            payload = json.dumps({**fields, "action": action}).encode("utf-8") + b"\n"
            if len(payload) > 16384:
                return Answer("refused")
            with tempfile.TemporaryDirectory() as tmp:
                key = store.commands_key_path(keeper.id, self.directory)
                argv = pairing.remote_screen_command(keeper, key, Path(tmp) / "known_hosts")
                argv[1] = "-T"
                answer = _exchange(argv, payload)
                if any(
                    fields.get(name) and str(fields[name]) in answer.to
                    for name in ("code", "password")
                ):
                    answer = Answer(answer.result, answer.tries_left, jobs=answer.jobs)
        except (OSError, ValueError, subprocess.SubprocessError):
            answer = Answer()
        finally:
            with self.lock:
                if send_code and answer.result == "code_sent":
                    self.cooldown[keeper.id] = time.monotonic() + 60
                self.active.remove(keeper.id)
        _log_answer(keeper, action, answer)
        return answer

    def download_logs(
        self,
        keeper: store.Keeper,
        range_word: str,
        finish: Callable[[bytes, bytes], bytes] | None = None,
    ) -> LogsResult:
        """Fetch a Keeper's logs. One download at a time for the whole Sender. `finish` turns the
        two texts into the file to hand over and runs while the place is still taken."""
        word, data = "refused", b""
        with self.lock:
            taken = not self.logs_active
            if taken:
                self.logs_active = True
        if not taken:
            word = "busy"
        else:
            try:
                if range_word in LOG_RANGES and ready(self.directory, keeper):
                    payload = json.dumps({"action": "logs", "range": range_word}).encode() + b"\n"
                    with tempfile.TemporaryDirectory() as tmp:
                        key = store.commands_key_path(keeper.id, self.directory)
                        argv = pairing.remote_screen_command(keeper, key, Path(tmp) / "known_hosts")
                        argv[1] = "-T"
                        word, first, second = read_logs(argv, payload)
                    if word == "ok" and finish is not None:
                        try:
                            data = finish(first, second)
                        except Exception:
                            word = "unreadable"
            except (OSError, ValueError, subprocess.SubprocessError):
                word, data = "unreachable", b""
            except Exception:
                word, data = "unreadable", b""
            finally:
                with self.lock:
                    self.logs_active = False
        shown = range_word if range_word in LOG_RANGES else "?"
        pairing.log(f"Keeper {keeper.name}: asked for its logs ({shown}): {LOG_SAID.get(word)}.")
        return LogsResult(word, data)
