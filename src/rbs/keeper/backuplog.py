"""Run Backup Controller as a child of the Keeper and put its output in the Keeper's log.

Backup Controller prints its own lines (job ids, GiB sizes, routine steps). They are read here,
the routine ones are hidden and the others are said in plain words with the folder's name, with
the same time and `keeper:` start as every other line. A line that is not recognised is shown
unchanged, so nothing is ever lost.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from rbs import logs

CONFIG = Path("/etc/backup-controller/config.yaml")
RELOAD_SECONDS = 60  # an unknown folder id is looked up again in the settings at most this often
DRAIN_SECONDS = 5  # how long to wait for the last lines after the program has ended
FORWARDED = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)

UNIT_BYTES = {
    "B": 1,
    "KiB": 1024,
    "MiB": 1024**2,
    "GiB": 1024**3,
    "TiB": 1024**4,
    "PiB": 1024**5,
}
_SIZE = r"([\d.]+) (B|KiB|MiB|GiB|TiB|PiB)"

HIDDEN = tuple(
    re.compile(pattern)
    for pattern in (
        r"^container: started; finishing any run that was cut short$",
        r"^container: resume finished$",
        r"^names-endpoint listening on ",
        r"^heal-sources: \S+: ok$",
        r"^no interrupted run to resume\.$",
        r"^backup run:$",
        r"^\s*Switches off after this run: no \(this copy runs in a container and never "
        r"powers off\)$",
    )
)
SPACE_LIMIT = re.compile(
    rf"^\s*backup space, your limit: {_SIZE} left of your {_SIZE} limit \([\d.]+%\)"
    rf"\s+{_SIZE} always kept free$"
)
SPACE_PLAIN = re.compile(
    rf"^\s*free space: {_SIZE} of {_SIZE} \([\d.]+%\)\s+{_SIZE} always kept free$"
)
HEAL = re.compile(r"^heal-sources: (\S+): (.+)$")
RESULT = re.compile(r"^  (\S+) +(\S.*)$")
STARTING = re.compile(r"^container: starting the (.+)$")
FINISHED = re.compile(r"^container: (.+) finished$")
PROBLEMS = re.compile(r"^container: (.+) ended with problems \(exit (\d+)\); (.+)$")
BUSY = re.compile(r"^container: (.+): another backup was already running; nothing to do$")
MISSED = "container: a scheduled backup was missed while stopped; running it now"
ASKED = "container: backing up what was missed or failed, as asked"
CONTAINER = re.compile(r"^container: (.+)$")


def gigabytes(amount: str, unit: str) -> str:
    """`363.4 GiB` -> `390.2` (decimal gigabytes, one decimal, no `.0`)."""
    text = f"{float(amount) * UNIT_BYTES[unit] / 1e9:.1f}"
    return text[:-2] if text.endswith(".0") else text


def sentence(text: str) -> str:
    """The text with a capital first letter and one full stop at the end."""
    text = text.strip()
    return text[:1].upper() + text[1:].rstrip(".") + "."


class FolderNames:
    """Folder names for job ids, from the display names in Backup Controller's settings. The
    file is read at the first use and again, at most once a minute, when an id is not known."""

    def __init__(
        self,
        path: Path = CONFIG,
        clock: Callable[[], float] = time.monotonic,
        wait: float = RELOAD_SECONDS,
    ) -> None:
        self.path = path
        self.clock = clock
        self.wait = wait
        self.names: dict[str, str] = {}
        self.read_at: float | None = None

    def load(self) -> None:
        self.read_at = self.clock()
        try:
            import yaml

            data = yaml.safe_load(self.path.read_text(encoding="utf-8"))
            jobs = data.get("jobs") if isinstance(data, dict) else None
        except Exception:  # any trouble: keep the names we have
            return
        if not isinstance(jobs, dict):
            return
        self.names = {
            str(job_id): str(job["display_name"]).strip()
            for job_id, job in jobs.items()
            if isinstance(job, dict) and str(job.get("display_name") or "").strip()
        }

    def name(self, job_id: str) -> str:
        """The folder's name in quotes, or the id itself when it has none."""
        if job_id not in self.names and (
            self.read_at is None or self.clock() - self.read_at >= self.wait
        ):
            self.load()
        shown = self.names.get(job_id)
        return f"'{shown}'" if shown else job_id


class Rewriter:
    """Turns each line Backup Controller prints into the words for the Keeper's log."""

    def __init__(self, names: FolderNames | None = None) -> None:
        self.names = names or FolderNames()
        self.in_results = False  # between `backup run:` and the blank line after the results

    def rewrite(self, raw: str) -> str | None:
        """The message to log (without time or `keeper:`), or None for a routine line."""
        line = raw.rstrip("\r\n")
        if not line.strip():
            self.in_results = False
            return None
        if line == "backup run:":
            self.in_results = True
            return None
        if any(pattern.search(line) for pattern in HIDDEN) or logs.is_routine(line):
            return None
        return self.said(line) or f"Backup program says: {line}"

    def said(self, line: str) -> str | None:
        if match := HEAL.match(line):
            words = re.sub(r"^STILL UNHEALTHY", "still unhealthy", match[2])
            return f"Folder {self.names.name(match[1])}: the share check says {words.rstrip('.')}."
        if match := SPACE_LIMIT.match(line):
            free, limit, kept = (gigabytes(*match.group(i, i + 1)) for i in (1, 3, 5))
            return (
                f"Backup space: {free} GB left of the {limit} GB limit. "
                f"{kept} GB is always kept free."
            )
        if match := SPACE_PLAIN.match(line):
            free, total, kept = (gigabytes(*match.group(i, i + 1)) for i in (1, 3, 5))
            return (
                f"Backup disk space: {free} GB free of {total} GB. {kept} GB is always kept free."
            )
        if self.in_results and (match := RESULT.match(line)):
            return f"Folder {self.names.name(match[1])}: {match[2].strip().rstrip('.')}."
        return self.container_said(line)

    def container_said(self, line: str) -> str | None:
        if not line.startswith("container: "):
            return None
        if match := STARTING.match(line):
            return sentence(f"starting the {match[1]}")
        if match := PROBLEMS.match(line):
            return sentence(f"the {match[1]} ended with problems (exit {match[2]}); {match[3]}")
        if match := BUSY.match(line):
            return sentence(f"the {match[1]} did not run: another backup was already running")
        if match := FINISHED.match(line):
            return sentence(f"the {match[1]} finished")
        if line == MISSED:
            return "A scheduled backup was missed while stopped; running it now."
        if line == ASKED:
            return "Backing up what was missed or failed, as asked."
        match = CONTAINER.match(line)
        return f"Backup program: {sentence(match[1])}" if match else None


def relay(lines: Iterable[str], rewriter: Rewriter, say: Callable[[str], None]) -> None:
    """Log every line. A problem with one line (or with our own output) never stops the
    reading: Backup Controller must never wait on a full pipe."""
    for raw in lines:
        try:
            message = rewriter.rewrite(raw)
            if message is not None:
                say(message)
        except Exception:
            try:
                say(f"Backup program says: {raw.rstrip()}")
            except Exception:
                continue


def run(
    argv: Sequence[str],
    *,
    say: Callable[[str], None] | None = None,
    rewriter: Rewriter | None = None,
    drain: float = DRAIN_SECONDS,
) -> int:
    """Run the program with its output in the Keeper's log. Stop signals are passed on to it
    and we do not end before it has. Returns its exit code (128 + the signal when a signal
    ended it, as a shell does)."""
    say = say or (lambda message: logs.log("keeper", message))
    rewriter = rewriter or Rewriter()
    child: subprocess.Popen | None = None
    early: list[int] = []

    def forward(signum: int, _frame: object) -> None:
        if child is None:
            early.append(signum)
        else:
            try:
                child.send_signal(signum)
            except OSError:  # it has already ended
                pass

    previous = {sig: signal.signal(sig, forward) for sig in FORWARDED}
    try:
        child = subprocess.Popen(
            list(argv),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        for signum in early:
            forward(signum, None)
        reader = threading.Thread(target=relay, args=(child.stdout, rewriter, say), daemon=True)
        reader.start()
        code = child.wait()
        reader.join(drain)  # the last lines; not for ever if a helper still holds the pipe
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return 128 - code if code < 0 else code
