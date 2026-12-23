"""What each Keeper is doing, in plain words, for the web page.

`describe` is a pure function of the tunnel's last handshake and the Keeper's `/v1/status`
answer (Backup Controller 0.5.13, format 1). `Monitor` asks every Keeper in the background (every
60 seconds and when told to), so a page never waits for a slow or dead Keeper.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from rbs import folderlist as fl
from rbs import state as st
from rbs.sender import keyid, notify, pairing, store
from rbs.sender.web_kit import clock

HANDSHAKE_MAX_AGE = 180  # seconds; older than this the private connection counts as down
POLL_SECONDS = 60
RUNNING_MAX_AGE = 180  # seconds: an older answer does not count as "a backup is running"
ASK_SECONDS = 5.0

SENDER_JOB = "sender"

SILENT_SECONDS = 2 * 86400  # a Keeper that has not answered for longer than this is "silent"
LOG_SILENT_SECONDS = 86400  # the log says it once a day
SEEN_FILE = "seen.json"
SEEN_SAVE_SECONDS = 600
RESTART_GAP_SECONDS = 900  # a longer Sender stop is not counted as the Keeper's silence


@dataclass
class Row:
    text: str  # the status in plain words
    detail: str = ""  # small print under it
    level: str = "ok"  # see LEVEL_RANK
    stops: int = 0  # open safety stops
    email_step: bool = False  # the owner still has to do the email step (and clear the pause)
    folders: list[tuple[str, str, str]] = field(default_factory=list)  # (folder, text, level)
    folder_copies: dict[str, float] = field(default_factory=dict)
    last_copy: float | None = None
    unreachable: bool = False
    email_current: int = 0  # current setup step, when known and still needed
    job_ids: frozenset[str] | None = None  # None when the inventory is unavailable
    space_warning: int | None = None  # free-space levels in percent, when the Keeper reports them
    space_critical: int | None = None
    space_limited: bool = False  # the levels count against a size limit, not the whole disk


# --- words ------------------------------------------------------------------------------------


def parse_time(value: object) -> float | None:
    """Seconds since 1970 from BC's UTC time text (e.g. 2026-11-29T10:00:00Z), else None."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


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


def _space_levels(status: dict) -> tuple[int | None, int | None, bool]:
    space = status.get("space")
    if not isinstance(space, dict):
        return None, None, False
    warning, critical = space.get("warning_free_percent"), space.get("critical_free_percent")
    limited = bool(space.get("limit_bytes"))
    if type(warning) is int and type(critical) is int and 1 <= critical <= warning < 100:
        return warning, critical, limited
    return None, None, limited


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
    return Row(text, detail, "bad", unreachable=True)


def silent_text(name: str, seconds: float) -> str:
    """The home page notice for a Keeper that has not been in touch."""
    days = int(seconds // 86400)
    if days >= 1:
        span = "1 day" if days == 1 else f"{days} days"
    elif seconds >= 3600:
        hours = int(seconds // 3600)
        span = "1 hour" if hours == 1 else f"{hours} hours"
    else:
        minutes = max(1, int(seconds // 60))
        span = "1 minute" if minutes == 1 else f"{minutes} minutes"
    return (
        f"{name} has not been in touch for {span}. Ask its owner to check that the NAS and "
        "the Keeper container are on."
    )


def describe(
    now: float,
    handshake: float,
    status: dict | None,
    last_ok: float | None = None,
    email_done: bool = True,
) -> Row:
    """The Keeper's status in plain words.

    `handshake` is the tunnel's last handshake (0 = never); `status` is the Keeper's parsed
    `/v1/status` answer, or None when it did not answer; `last_ok` is when it last answered;
    `email_done` is False until the Keeper has been seen with its email confirmed and not paused
    (so a pause that is still there after the address is confirmed is the email step's pause)."""
    up = handshake > 0 and now - handshake <= HANDSHAKE_MAX_AGE
    if not up or status is None:
        return unreachable(last_ok or (handshake or None), up)
    raw_jobs = status.get("jobs")
    jobs = [j for j in raw_jobs if isinstance(j, dict)] if isinstance(raw_jobs, list) else []
    stops = sum(
        n for n in (j.get("open_safety_stops", 0) for j in jobs) if isinstance(n, int) and n > 0
    )
    extra = _space_detail(status)
    folder_jobs = [j for j in jobs if str(j.get("id", "")).startswith(fl.JOB_PREFIX)]
    shown = folder_jobs or jobs
    running = status.get("running")
    running_id = running.get("job") if isinstance(running, dict) else None
    paused = bool(status.get("globally_paused"))
    rows = [(_job_name(j), _one(j, status, now, extra, paused, running_id)) for j in shown]

    top = _summary(status, email_done, stops, extra, running, paused, shown, rows)
    if (
        isinstance(raw_jobs, list)
        and (raw_jobs or status.get("overall") != "not_started")
        and all(isinstance(j, dict) and isinstance(j.get("id"), str) and j["id"] for j in raw_jobs)
    ):
        top.job_ids = frozenset(j["id"] for j in jobs)
    if folder_jobs:
        top.folders = [
            (name, top.text, top.level) if top.level == "owner" else (name, row.text, row.level)
            for name, row in rows
        ]
    top.space_warning, top.space_critical, top.space_limited = _space_levels(status)
    top.last_copy = max(
        (row.last_copy for _, row in rows if row.last_copy is not None), default=None
    )
    top.folder_copies = {
        name: row.last_copy for name, row in rows if folder_jobs and row.last_copy is not None
    }
    return top


def _summary(status, email_done, stops, extra, running, paused, shown, rows) -> Row:
    email = status.get("email")
    if isinstance(email, dict) and email.get("confirmed") is False:
        return Row(
            "Waiting for you to set up email.",
            " ".join(["Backups start once the Keeper's email address is confirmed.", *extra]),
            "wait",
            stops=stops,
            email_step=True,
            email_current=2 if email.get("configured") is True else 1,
        )
    if not email_done and paused and isinstance(email, dict):
        return Row(
            "Waiting for you to finish the email step.",
            " ".join(
                [
                    "The address is confirmed. Open Set up email to check the Keeper’s progress.",
                    *extra,
                ]
            ),
            "wait",
            stops=stops,
            email_step=True,
            email_current=3,
        )
    if stops > 0:
        many = stops != 1
        waiting = f"{stops} change{'s' if many else ''} to your files {'are' if many else 'is'}"
        return Row(
            "Paused: a safety stop needs you.",
            " ".join([f"{waiting} waiting for you to approve.", *extra]),
            "warn",
            stops=stops,
        )
    if running:
        return Row("Copying now.", " ".join(extra), "busy")
    if not rows:
        return Row("No backup is set up yet.", " ".join(extra), "warn")
    if _only_place_holder(shown):
        return Row(
            "Nothing to back up yet.",
            "Put your files in a folder inside /data. " + " ".join(extra),
            "wait",
        )
    top = max((r for _, r in rows), key=lambda r: LEVEL_RANK.get(r.level, 0))
    text = "Backing up normally." if len(rows) > 1 and top.level == "ok" else top.text
    if top.level in ("retry", "missed"):
        count = sum(row.level == top.level for _, row in rows)
        if count > 1:
            text = text.replace(" didn't happen.", f" didn't happen for {count} folders.", 1)
    if top.level == "ok" and status.get("overall") == "attention_required":
        return Row("This Keeper needs its owner's attention.", top.detail, "owner")
    return Row(text, top.detail, top.level)


PROBLEMS = {
    "lost_during_copy": "Your NAS went out of reach during the copy.",
    "source_unavailable": "The Keeper could not reach your files.",
    "skipped_space": "The Keeper ran out of space.",
    "safety_stop": "It was stopped to protect your files.",
    "error": "Something went wrong on the Keeper. Its owner can see more in the Keeper's log.",
}

LEVEL_RANK = {
    "ok": 0,
    "wait": 1,
    "busy": 2,
    "retry": 3,
    "missed": 4,
    "owner": 5,
    "warn": 6,
    "bad": 7,
}


def _only_place_holder(jobs: list[dict]) -> bool:
    return len(jobs) == 1 and jobs[0].get("id") == SENDER_JOB and jobs[0].get("enabled") is False


def _job_name(job: dict) -> str:
    name = job.get("name")
    if isinstance(name, str) and fl.name_ok(name):
        return name
    return "A folder"


def missed_state(job: dict, status: dict) -> str | None:
    if job.get("retrying") is True:
        return "retry"
    if (
        status.get("overall") != "attention_required"
        or status.get("running")
        or job.get("status") != "ok"
        or job.get("enabled") is False
    ):
        return None
    last = parse_time(job.get("last_success"))
    later = parse_time(job.get("next_run"))
    if last is not None and later is not None and last < later - 86400:
        return "missed"
    return None


def _planned_copy(later: float | None, now: float) -> str:
    if later is None:
        return "The latest copy"
    planned = later - 86400
    hour = time.localtime(planned).tm_hour
    if 0 <= now - planned <= 86400 and (hour >= 18 or hour < 8):
        return "Last night's copy"
    return f"The copy planned for {clock(planned)}"


def _one(
    job: dict, status: dict, now: float, extra: list[str], paused: bool, running_id: object
) -> Row:
    """One job's status in plain words."""
    last = parse_time(job.get("last_success"))
    later = parse_time(job.get("next_run"))
    facts = []
    if last:
        facts.append(f"Last copy {clock(last)}.")
    running_job = running_id is not None and job.get("id") == running_id
    missed = None if running_job or paused else missed_state(job, status)
    if not missed and later and job.get("status") in ("ok", "warning"):
        facts.append(f"Next copy {clock(later)}.")
    detail = " ".join(facts + extra)
    if running_job:
        return Row("Copying now.", detail, "busy", last_copy=last)
    if paused:
        return Row("Paused.", detail, "warn", last_copy=last)
    if missed:
        text = f"{_planned_copy(later, now)} didn't happen."
        if missed == "retry":
            text += " Trying again every 15 minutes."
        elif later is not None:
            text += f" Next try {clock(later)}."
        return Row(text, detail, missed, last_copy=last)
    kind = job.get("status")
    if kind == "running":
        return Row("Copying now.", detail, "busy", last_copy=last)
    if kind == "ok":
        text = (
            f"Backing up normally. Last copy {ago(last, now)}." if last else "Backing up normally."
        )
        return Row(text, detail, "ok", last_copy=last)
    if kind == "warning":
        return Row("Copy is overdue.", detail, "warn", last_copy=last)
    if kind == "failed":
        problem = job.get("last_problem")
        if isinstance(problem, str) and problem in PROBLEMS:
            detail = " ".join([PROBLEMS[problem], *facts, *extra])
        return Row("Last copy failed.", detail, "bad", last_copy=last)
    if kind == "blocked":
        return Row(
            "The last copy was held back to protect your files.", detail, "warn", last_copy=last
        )
    if kind == "attention":
        return Row("This Keeper needs your attention.", detail, "warn", last_copy=last)
    if kind == "paused":
        return Row("Paused.", detail, "warn", last_copy=last)
    if kind == "never_run":
        return Row("No copy yet.", detail, "wait", last_copy=last)
    if kind == "switched_off":
        return Row("This backup is switched off.", detail, "warn", last_copy=last)
    return Row(
        "This Keeper reports something this page does not know yet.", detail, "warn", last_copy=last
    )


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
    """Keeps the latest answer for every Keeper. `rows` and `checked` can be read at any time.

    It also keeps, in `/appdata/web/seen.json`, when each Keeper last answered and which Keepers
    have finished the email step, so a restart forgets neither. A Keeper that has not answered
    for more than `silent_seconds` is "silent" (the home page says so, the log says it once a
    day). Time while the Sender itself was stopped is not counted against a Keeper."""

    def __init__(
        self,
        directory: Path,
        now: Callable[[], float] = time.time,
        get_handshakes: Callable[[], dict[str, float]] = handshakes,
        get_status: Callable[[store.Keeper], dict | None] = ask,
        silent_seconds: float = SILENT_SECONDS,
        log: Callable[[str], None] = pairing.log,
        key_id: Callable[[], str] = keyid.load,
        notifier: notify.Notifier | None = None,
    ):
        self.directory = directory
        self.now = now
        self.get_handshakes = get_handshakes
        self.get_status = get_status
        self.silent_seconds = silent_seconds
        self.log = log
        self.key_id = key_id
        self.notifier = notifier
        self.rows: dict[str, Row] = {}
        self.checked = 0.0
        self.silent: dict[str, float] = {}  # Keeper id -> seconds without an answer
        self._last_contact: dict[str, float] = {}
        self._quiet_since: dict[str, float] = {}
        self._last_ok: dict[str, float] = {}
        self._first_seen: dict[str, float] = {}
        self._email_done: set[str] = set()
        self._answered: dict[str, tuple[float, bool]] = {}  # Keeper id -> (time, backup running)
        self._logged: dict[str, float] = {}
        self._said: dict[str, tuple[str, str]] = {}  # Keeper id -> (level, text) last logged
        self._in_contact: dict[str, bool] = {}  # Keeper id -> private connection was up
        self._saved_at = 0.0
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._load_seen()

    # --- what is remembered ---

    def _load_seen(self) -> None:
        try:
            data = json.loads((self.directory / "web" / SEEN_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        now = self.now()
        alive = data.get("alive")
        gap = (
            now - alive
            if isinstance(alive, int | float) and now - alive > RESTART_GAP_SECONDS
            else 0
        )
        contact = data.get("contact")
        if isinstance(contact, dict):
            self._last_contact = {
                key: value for key, value in contact.items() if isinstance(value, int | float)
            }
        for key, value in (data.get("ok") or {}).items():
            if isinstance(key, str) and isinstance(value, int | float):
                self._last_ok[key] = min(now, float(value) + gap)
                self._last_contact.setdefault(key, value)
        self._email_done = {k for k in data.get("email_done") or [] if isinstance(k, str)}

    def _save_seen(self, now: float, ids: set[str], *, force: bool) -> None:
        if not force and now - self._saved_at < SEEN_SAVE_SECONDS:
            return
        data = {
            "alive": now,
            "contact": {k: v for k, v in self._last_contact.items() if k in ids},
            "ok": {k: v for k, v in self._last_ok.items() if k in ids},
            "email_done": sorted(self._email_done & ids),
        }
        try:
            st.write_atomic(self.directory / "web" / SEEN_FILE, json.dumps(data) + "\n")
            self._saved_at = now
        except (OSError, st.StateError):
            pass  # the page must never depend on this

    def snapshot(self) -> tuple[dict[str, Row], float]:
        with self._lock:
            return dict(self.rows), self.checked

    def silent_keepers(self) -> dict[str, float]:
        with self._lock:
            return dict(self.silent)

    def quiet_notices(self) -> dict[str, tuple[float, float]]:
        with self._lock:
            return {key: (since, self.silent[key]) for key, since in self._quiet_since.items()}

    def running_keepers(self) -> list[str]:
        """The names of Keepers whose latest answer (no older than 3 minutes) says a backup is
        running. A Keeper that has not answered lately does not count."""
        now = self.now()
        with self._lock:
            ids = {
                k
                for k, (at, running) in self._answered.items()
                if running and now - at < RUNNING_MAX_AGE
            }
        return [k.name for k in store.load(self.directory) if k.id in ids]

    def backups_running(self) -> bool:
        return bool(self.running_keepers())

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
        silent = {}
        quiet_since = {}
        current_key = self.key_id()
        newly_done = False
        found = []
        for k in keepers:
            status = answers.get(k.id)
            if status is not None:
                self._last_ok[k.id] = now
                self._last_contact[k.id] = now
                self._answered[k.id] = (now, isinstance(status.get("running"), dict))
                email = status.get("email")
                if (
                    isinstance(email, dict)
                    and email.get("confirmed") is True
                    and not status.get("globally_paused")
                    and k.id not in self._email_done
                ):
                    self._email_done.add(k.id)
                    newly_done = True
            rows[k.id] = describe(
                now,
                shakes.get(k.public_key, 0.0),
                status,
                self._last_ok.get(k.id),
                k.id in self._email_done,
            )
            if keyid.differs(k.key_id, current_key):
                rows[k.id] = Row(keyid.DIFFERENT_KEYS.format(name=k.name), "", "bad")
            self._log_changes(k, now, shakes.get(k.public_key, 0.0), rows[k.id], status is not None)
            created = parse_time(k.created) or 0.0
            since = max(self._last_ok.get(k.id, 0.0), created)
            if since <= 0:
                since = self._first_seen.setdefault(k.id, now)
            if now - since > self.silent_seconds:
                silent[k.id] = now - since
                # The time used for the notice stays fixed when downtime shifts _last_ok.
                quiet_since[k.id] = max(self._last_contact.setdefault(k.id, since), created)
                if now - self._logged.get(k.id, 0.0) >= LOG_SILENT_SECONDS:
                    self._logged[k.id] = now
                    self.log(silent_text(k.name, now - since))
            else:
                self._logged.pop(k.id, None)
            contact = max(self._last_contact.get(k.id, since), created)
            found.append(notify.Seen(k, status, since, contact))
        gone = set(self._said) - {k.id for k in keepers}
        for old in gone:
            self._said.pop(old, None)
            self._in_contact.pop(old, None)
        with self._lock:
            self.rows, self.checked, self.silent = rows, now, silent
            self._quiet_since = quiet_since
        self._save_seen(now, {k.id for k in keepers}, force=newly_done)
        if self.notifier:
            try:
                self.notifier.check(found, current_key, parse_time)
            except Exception:  # monitoring must never depend on this
                self.log("Notifications could not be checked.")

    def _log_changes(
        self, k: store.Keeper, now: float, handshake: float, row: Row, answered: bool
    ) -> None:
        """Say in the log when a Keeper's private connection or its summary changes, and
        nothing while it stays the same (this runs on every check)."""
        up = handshake > 0 and now - handshake <= HANDSHAKE_MAX_AGE
        before = self._in_contact.get(k.id)
        self._in_contact[k.id] = up
        if up and before is None:
            self.log(f"Keeper {k.name}: connected through the private tunnel.")
        elif up and before is False:
            self.log(f"Keeper {k.name}: back in contact.")
        # A connection that goes down needs no line of its own: the summary below already
        # says "Can't reach this Keeper since ..." for the same outage.
        if not answered and k.id not in self._said:
            return  # no real answer from this Keeper yet: nothing worth saying
        # "Last copy 3 hours ago" changes on its own, so it is not part of the comparison
        summary = (row.level, row.text.split(" Last copy ")[0])
        if self._said.get(k.id) != summary:
            self._said[k.id] = summary
            self.log(f"Keeper {k.name}: {summary[1]}")

    def run(self, stop: threading.Event, log: Callable[[str], None] = print) -> None:
        while not stop.is_set():
            self._wake.clear()
            try:
                self.refresh()
            except Exception as exc:  # the page must never depend on this
                log(f"Could not check the Keepers: {exc}")
            self._wake.wait(POLL_SECONDS)
