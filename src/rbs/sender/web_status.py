"""What each Keeper is doing, in plain words, for the web page.

`describe` is a pure function of the tunnel's last handshake and the Keeper's `/v1/status`
answer (Backup Controller 0.5.0, format 1). `Monitor` asks every Keeper in the background (every
60 seconds and when told to), so a page never waits for a slow or dead Keeper.
"""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from rbs.sender import pairing, store

HANDSHAKE_MAX_AGE = 180  # seconds; older than this the private connection counts as down
POLL_SECONDS = 60
ASK_SECONDS = 5.0

SENDER_JOB = "sender"


@dataclass
class Row:
    text: str  # the status in plain words
    detail: str = ""  # small print under it
    level: str = "ok"  # "ok", "busy", "warn", "bad", "wait"


# --- words ------------------------------------------------------------------------------------


def parse_time(value: object) -> float | None:
    """Seconds since 1970 from BC's UTC time text (e.g. 2026-11-29T10:00:00Z), else None."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def clock(when: float) -> str:
    """e.g. "28 Nov, 14:05", in the container's time zone."""
    t = time.localtime(when)
    return f"{t.tm_mday} {time.strftime('%b, %H:%M', t)}"


def ago(then: float, now: float) -> str:
    seconds = max(0, int(now - then))
    if seconds < 90:
        return "just now"
    if seconds < 3600:
        return f"{round(seconds / 60)} minutes ago"
    if seconds < 86400:
        hours = round(seconds / 3600)
        return "1 hour ago" if hours == 1 else f"{hours} hours ago"
    days = round(seconds / 86400)
    return "1 day ago" if days == 1 else f"{days} days ago"


def size(count: object) -> str:
    if not isinstance(count, int | float) or isinstance(count, bool) or count < 0:
        return "?"
    value = float(count)
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if value < 1000 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1000
    return "?"


def _space_detail(status: dict) -> list[str]:
    space = status.get("space")
    parts = []
    if isinstance(space, dict):
        if space.get("skipping_jobs_for_space"):
            parts.append("The Keeper is short of space, so copies are being skipped.")
        used, limit = space.get("used_bytes"), space.get("limit_bytes")
        if used is not None:
            parts.append(f"Using {size(used)}" + (f" of {size(limit)}." if limit else "."))
    return parts


def unreachable(since: float | None, handshake_up: bool) -> Row:
    when = f" since {clock(since)}" if since else ""
    if since is None:
        text = "Can't reach this Keeper yet."
    else:
        text = f"Can't reach this Keeper{when}."
    if handshake_up:
        detail = "The private connection is up, but the Keeper did not answer."
    else:
        detail = "The private connection is down. Is the Keeper switched on and running?"
    return Row(text, detail, "bad")


def describe(
    now: float,
    handshake: float,
    status: dict | None,
    last_ok: float | None = None,
) -> Row:
    """The Keeper's status in plain words.

    `handshake` is the tunnel's last handshake (0 = never); `status` is the Keeper's parsed
    `/v1/status` answer, or None when it did not answer; `last_ok` is when it last answered."""
    up = handshake > 0 and now - handshake <= HANDSHAKE_MAX_AGE
    if not up or status is None:
        return unreachable(last_ok or (handshake or None), up)
    email = status.get("email")
    if isinstance(email, dict) and email.get("confirmed") is False:
        return Row(
            "Waiting for you to set up email.",
            "Backups start once the Keeper's email address is confirmed.",
            "wait",
        )
    jobs = [j for j in status.get("jobs") or [] if isinstance(j, dict)]
    stops = sum(
        n for n in (j.get("open_safety_stops", 0) for j in jobs) if isinstance(n, int) and n > 0
    )
    extra = _space_detail(status)
    if stops > 0:
        many = stops != 1
        waiting = f"{stops} change{'s' if many else ''} to your files {'are' if many else 'is'}"
        return Row(
            "Paused: a safety stop needs you.",
            " ".join([f"{waiting} waiting for you to approve.", *extra]),
            "warn",
        )
    job = next((j for j in jobs if j.get("id") == SENDER_JOB), jobs[0] if jobs else None)
    running = status.get("running")
    if running:
        return Row("Copying now.", " ".join(extra), "busy")
    if job is None:
        return Row("No backup is set up yet.", " ".join(extra), "warn")
    last = parse_time(job.get("last_success"))
    later = parse_time(job.get("next_run"))
    facts = []
    if last:
        facts.append(f"Last copy {clock(last)}.")
    if later and job.get("status") in ("ok", "warning"):
        facts.append(f"Next copy {clock(later)}.")
    detail = " ".join(facts + extra)
    if status.get("globally_paused"):
        return Row("Paused.", detail, "warn")
    kind = job.get("status")
    if kind == "running":
        return Row("Copying now.", detail, "busy")
    if kind == "ok":
        text = (
            f"Backing up normally. Last copy {ago(last, now)}." if last else "Backing up normally."
        )
        return Row(text, detail, "ok")
    if kind == "warning":
        return Row("Copy is overdue.", detail, "warn")
    if kind == "failed":
        return Row("Last copy failed.", detail, "bad")
    if kind == "blocked":
        return Row("The last copy was held back to protect your files.", detail, "warn")
    if kind == "attention":
        return Row("This Keeper needs your attention.", detail, "warn")
    if kind == "paused":
        return Row("Paused.", detail, "warn")
    if kind == "never_run":
        return Row("No copy yet.", detail, "wait")
    if kind == "switched_off":
        return Row("This backup is switched off.", detail, "warn")
    return Row("This Keeper reports something this page does not know yet.", detail, "warn")


# --- asking the Keepers -----------------------------------------------------------------------


def handshakes(runner: Callable = subprocess.run) -> dict[str, float]:
    """Public key -> time of the last handshake, from `wg show` (0 = never)."""
    out = runner(
        ["wg", "show", "wg0", "latest-handshakes"], capture_output=True, text=True, check=False
    ).stdout
    result: dict[str, float] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].isdigit():
            result[parts[0]] = float(parts[1])
    return result


def ask(keeper: store.Keeper) -> dict | None:
    try:
        return pairing.names_get(keeper, "/v1/status", ASK_SECONDS)
    except (OSError, ValueError):
        return None


class Monitor:
    """Keeps the latest answer for every Keeper. `rows` and `checked` can be read at any time."""

    def __init__(
        self,
        directory: Path,
        now: Callable[[], float] = time.time,
        get_handshakes: Callable[[], dict[str, float]] = handshakes,
        get_status: Callable[[store.Keeper], dict | None] = ask,
    ):
        self.directory = directory
        self.now = now
        self.get_handshakes = get_handshakes
        self.get_status = get_status
        self.rows: dict[str, Row] = {}
        self.checked = 0.0
        self._last_ok: dict[str, float] = {}
        self._lock = threading.Lock()
        self._wake = threading.Event()

    def snapshot(self) -> tuple[dict[str, Row], float]:
        with self._lock:
            return dict(self.rows), self.checked

    def trigger(self) -> None:
        """Check again as soon as possible (after an Add or a Remove)."""
        self._wake.set()

    def refresh(self) -> None:
        keepers = store.load(self.directory)
        shakes = self.get_handshakes()
        now = self.now()

        def one(k: store.Keeper) -> tuple[str, dict | None]:
            hs = shakes.get(k.public_key, 0.0)
            if not (hs > 0 and now - hs <= HANDSHAKE_MAX_AGE):
                return k.id, None  # no private connection: no point in asking
            return k.id, self.get_status(k)

        with ThreadPoolExecutor(max_workers=8) as pool:
            answers = dict(pool.map(one, keepers))
        rows = {}
        for k in keepers:
            status = answers.get(k.id)
            if status is not None:
                self._last_ok[k.id] = now
            rows[k.id] = describe(
                now, shakes.get(k.public_key, 0.0), status, self._last_ok.get(k.id)
            )
        with self._lock:
            self.rows, self.checked = rows, now

    def run(self, stop: threading.Event, log: Callable[[str], None] = print) -> None:
        while not stop.is_set():
            self._wake.clear()
            try:
                self.refresh()
            except Exception as exc:  # the page must never depend on this
                log(f"Could not check the Keepers: {exc}")
            self._wake.wait(POLL_SECONDS)
