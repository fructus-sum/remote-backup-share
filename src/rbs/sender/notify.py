"""Notifications for the Sender's owner: what is saved, when to tell, and the sending queue.

`/appdata/web/notify.json` (root only) holds the settings and the three secrets and nothing else;
`/appdata/web/notify-state.json` holds what was already told, the reminder dates and the next
backup times each Keeper last reported.

The web page's `Monitor` calls `check` after each round: it only decides, and puts messages on a
queue. One worker thread (`run`) sends them, so a slow server never delays monitoring. A problem
is recorded as told when its message is queued for at least one method, so restarts do not repeat
it; it is forgotten, without a message, once it is over.
"""

from __future__ import annotations

import calendar
import ipaddress
import json
import queue
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from rbs import folderlist as fl
from rbs import state as st
from rbs.sender import keyid, notify_send, pairing, store, web_kit
from rbs.sender.web_kit import clock

SETTINGS_FILE = "notify.json"
STATE_FILE = "notify-state.json"

METHODS = ("email", "ntfy", "telegram")
NAMES = {"email": "Email", "ntfy": "ntfy", "telegram": "Telegram"}
EVENTS = ("keys", "offline", "missed", "save", "test")
TIMING = {"offline_hours": 0, "missed_hours": 3, "save_hours": 24, "test_months": 3}
TIMING_MINIMUM = {"offline_hours": 0, "missed_hours": 0, "save_hours": 1, "test_months": 1}
TIMING_MAXIMUM = 100_000  # only keeps the date arithmetic from overflowing

SECURITY = (
    ("starttls", "Encrypted, started after connecting (STARTTLS)"),
    ("ssl", "Encrypted from the start (SSL)"),
    ("none", "Not encrypted (only for a mail server on your home network)"),
)
NTFY_SERVER = "https://ntfy.sh"

MAX_MESSAGE = 1000
QUEUE_SIZE = 100
RETRY_AFTER = (60, 300, 900)
SETTLE_SECONDS = 300  # a Keeper must stay silent this long in this run before it counts
TEST_GAP_SECONDS = 30
TESTS_PER_HOUR = 10
FIND_GAP_SECONDS = 5
FINDS_PER_HOUR = 30

TEST_TITLE = "Test message from Remote Backup Share"
TEST_BODY = "Notifications work. Messages from your NAS will arrive like this."
ALREADY_SENDING = "A test is already being sent."
WAIT = "Please wait a moment before sending another test."

_ADDRESS = re.compile(r'[^@\s,;<>"\\]+@[^@\s,;<>"\\]+')
_HOST = re.compile(r"[A-Za-z0-9._-]{1,253}")
_TOPIC = re.compile(r"[A-Za-z0-9_-]{1,64}")
_BOT_KEY = re.compile(r"[0-9]{5,15}:[A-Za-z0-9_-]{30,64}")
_CHAT = re.compile(r"-?[0-9]{1,20}|@[A-Za-z0-9_]{5,32}")
_NTFY_KEY = re.compile(r"[!-~]{1,200}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


# --- checking what was typed ------------------------------------------------------------------

BOX = "Fill in this box."
RETYPE_ADDRESS = "Type this again, because the server address changed."
RETYPE_SETTINGS = "Type this again, because the server settings changed."
HOME_ONLY = "Without encryption, only a server on your home network can be used."


def _address(value: str) -> bool:
    return len(value) <= 254 and bool(_ADDRESS.fullmatch(value)) and not _CONTROL.search(value)


def _server(value: str) -> bool:
    if _HOST.fullmatch(value):
        return True
    try:
        ipaddress.IPv6Address(value)
    except ValueError:
        return False
    return True


def _port(value: str) -> int | None:
    if re.fullmatch(r"[0-9]{1,5}", value) and 1 <= int(value) <= 65535:
        return int(value)
    return None


def ntfy_server(value: str) -> str | None:
    """The address as `scheme://host[:port]`, or None when it is not a plain server address."""
    if not value or _CONTROL.search(value) or " " in value or len(value) > 300:
        return None
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return None
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or not _server(url.hostname)
        or "@" in url.netloc
        or url.path not in ("", "/")
        or "?" in value
        or "#" in value
    ):
        return None
    host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
    return f"{url.scheme}://{host}" + (f":{port}" if port else "")


def _destination(errors: dict, box: str, check: Callable, host: str, plain: bool) -> None:
    try:
        check(host, plain)
    except notify_send.PlainNotAllowed:
        errors[box] = HOME_ONLY
    except notify_send.Failure as failure:
        # a name that cannot be looked up now is checked again before every message
        if failure.category != notify_send.NO_SERVER:
            errors[box] = failure.category


def check_email(form: dict, saved: dict | None, check: Callable) -> tuple[dict | None, dict]:
    server, user, to, sender = (form.get(k, "").strip() for k in ("server", "user", "to", "from"))
    port, security = form.get("port", "").strip(), form.get("security", "")
    password = form.get("password", "")
    errors: dict[str, str] = {}
    if not server:
        errors["server"] = BOX
    elif not _server(server):
        errors["server"] = "Enter a server name, such as smtp.example.com."
    number = _port(port)
    if number is None:
        errors["port"] = "Enter a number from 1 to 65535."
    if security not in dict(SECURITY):
        errors["security"] = "Choose how to connect."
    if len(user) > 254 or _CONTROL.search(user):
        errors["user"] = "That user name is too long or has unusual characters."
    elif user and security == "none":
        errors["user"] = "Leave this empty if the connection is not encrypted."
    if not to:
        errors["to"] = BOX
    elif not _address(to):
        errors["to"] = "Enter an email address."
    sender = sender or (user if _address(user) else "")
    if not _address(sender):
        errors["from"] = "Enter an email address."
    if not user:
        password = ""
    elif len(password) > 1000 or _CONTROL.search(password):
        errors["password"] = "That password is too long or has unusual characters."
    elif not password:
        old = saved or {}
        if not old.get("password"):
            errors["password"] = "Enter the password."
        elif server != old["server"]:
            errors["password"] = RETYPE_ADDRESS
        elif (number, security, user) != (old["port"], old["security"], old["user"]):
            errors["password"] = RETYPE_SETTINGS
        else:
            password = old["password"]
    if "server" not in errors and security in dict(SECURITY):
        _destination(errors, "server", check, server, security == "none")
    if errors:
        return None, errors
    return {
        "server": server,
        "port": number,
        "security": security,
        "user": user,
        "password": password,
        "to": to,
        "from": sender,
    }, {}


def check_ntfy(form: dict, saved: dict | None, check: Callable) -> tuple[dict | None, dict]:
    typed, topic = form.get("server", "").strip(), form.get("topic", "").strip()
    token = form.get("access", "").strip()
    errors: dict[str, str] = {}
    server = ntfy_server(typed)
    if not typed:
        errors["server"] = BOX
    elif server is None:
        errors["server"] = "Enter an address that starts with https:// or http://."
    else:
        url = urlsplit(server)
        if url.scheme == "http" and url.hostname == "ntfy.sh":
            errors["server"] = HOME_ONLY
        else:
            _destination(errors, "server", check, url.hostname, url.scheme == "http")
    if not topic:
        errors["topic"] = BOX
    elif not _TOPIC.fullmatch(topic):
        errors["topic"] = "Use 1 to 64 letters, numbers, - or _."
    if token:
        if not _NTFY_KEY.fullmatch(token):
            errors["access"] = "Paste the whole access key."
    elif saved and saved["token"] and form.get("forget") != "yes":
        if server is not None and server != saved["server"]:
            errors["access"] = RETYPE_ADDRESS
        else:
            token = saved["token"]
    if errors:
        return None, errors
    return {"server": server, "topic": topic, "token": token}, {}


def check_telegram(form: dict, saved: dict | None, pending: str) -> tuple[dict | None, dict]:
    """`pending` is a bot key typed for "Find my chat number" and not saved yet."""
    typed = form.get("key", "").strip()
    token = typed or pending or (saved or {}).get("token", "")
    chat = form.get("chat", "").strip() or form.get("pick", "").strip()
    errors: dict[str, str] = {}
    if not token:
        errors["key"] = BOX
    elif not _BOT_KEY.fullmatch(token):
        errors["key"] = "Paste the whole key from BotFather."
    if not chat:
        errors["chat"] = BOX
    elif not _CHAT.fullmatch(chat):
        errors["chat"] = (
            "Enter a number, such as 123456789. A group's number starts with a minus sign."
        )
    if errors:
        return None, errors
    return {"token": token, "chat": chat}, {}


def check_timing(form: dict) -> tuple[dict, dict]:
    values, errors = {}, {}
    for name, minimum in TIMING_MINIMUM.items():
        text = form.get(name, "").strip()
        if re.fullmatch(r"[0-9]{1,6}", text) and minimum <= int(text) <= TIMING_MAXIMUM:
            values[name] = int(text)
        else:
            errors[name] = f"Enter a whole number, {minimum} or more."
    return values, errors


def bot_key_ok(value: str) -> bool:
    return bool(_BOT_KEY.fullmatch(value))


# --- what is saved ----------------------------------------------------------------------------

_SHAPES = {
    "email": {
        "server": str,
        "port": int,
        "security": str,
        "user": str,
        "password": str,
        "to": str,
        "from": str,
    },
    "ntfy": {"server": str, "topic": str, "token": str},
    "telegram": {"token": str, "chat": str},
}


@dataclass
class Settings:
    methods: dict[str, dict | None]
    events: dict[str, dict[str, bool]]
    timing: dict[str, int]

    def ways(self, event: str) -> tuple[str, ...]:
        """The methods that are set up and ticked for this event."""
        return tuple(m for m in METHODS if self.methods[m] and self.events[event][m])


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _method(name: str, value: object) -> dict | None:
    shape = _SHAPES[name]
    if not isinstance(value, dict) or any(type(value.get(k)) is not t for k, t in shape.items()):
        return None
    out = {k: value[k] for k in shape}
    if name == "email" and not (
        out["security"] in dict(SECURITY)
        and 1 <= out["port"] <= 65535
        and _server(out["server"])
        and _address(out["to"])
        and _address(out["from"])
    ):
        return None
    if name == "ntfy" and not (
        ntfy_server(out["server"]) == out["server"] and _TOPIC.fullmatch(out["topic"])
    ):
        return None
    if name == "telegram" and not (
        _BOT_KEY.fullmatch(out["token"]) and _CHAT.fullmatch(out["chat"])
    ):
        return None
    return out


def load_settings(directory: Path) -> Settings:
    data = _read(directory / "web" / SETTINGS_FILE)
    events = data.get("events") if isinstance(data.get("events"), dict) else {}
    ticks = {}
    for event in EVENTS:
        row = events.get(event) if isinstance(events.get(event), dict) else {}
        ticks[event] = {m: row.get(m) is not False for m in METHODS}
    timing = {
        name: data[name]
        if type(data.get(name)) is int and TIMING_MINIMUM[name] <= data[name] <= TIMING_MAXIMUM
        else default
        for name, default in TIMING.items()
    }
    return Settings({m: _method(m, data.get(m)) for m in METHODS}, ticks, timing)


def save_settings(directory: Path, settings: Settings) -> None:
    data = {**settings.methods, "events": settings.events, **settings.timing}
    st.write_atomic(directory / "web" / SETTINGS_FILE, json.dumps(data) + "\n")


# --- the messages -----------------------------------------------------------------------------


def clean(value: str) -> str:
    return _CONTROL.sub(" ", value)


def keys_message(name: str) -> tuple[str, str]:
    return (
        f"Backups to {name}: your keys don't match",
        f"Your encryption keys are not the ones {name}'s backups were made with. Open Remote "
        "Backup Share, then restore your settings folder or rebuild from your recovery kit.",
    )


def offline_message(name: str, since: float) -> tuple[str, str]:
    return (
        f"{name} is out of reach",
        f"Your NAS has not reached {name} since {clock(since)}. Ask its owner to check that "
        "their NAS is on, the Keeper is running and their internet works. If your own internet "
        "address changed, check that too.",
    )


def missed_message(name: str, folders: list[tuple[str, float]]) -> tuple[str, str]:
    many = len(folders) > 1
    title = f"{'Backups' if many else 'A backup'} to {name} could not be confirmed"
    head = (
        f"{name} is out of reach, so your NAS can't tell whether "
        f"{'these backups' if many else 'this backup'} happened:"
    )
    tail = "Ask its owner to check that their NAS and the Keeper are on and online."
    lines = [f"- {clean(folder)}, due {clock(due)}" for folder, due in folders]
    shown = len(lines)
    while True:
        more = [f"and {len(lines) - shown} more"] if shown < len(lines) else []
        body = "\n".join([head, *lines[:shown], *more, tail])
        if len(body) <= MAX_MESSAGE or shown == 0:
            return title, body
        shown -= 1


SAVE_MESSAGE = (
    "Save your recovery kit",
    "Your recovery kit has not been marked as saved. Without it your backups can't be opened if "
    "this NAS is lost. Open Remote Backup Share, choose Recovery, and keep a copy away from this "
    "NAS. Then press “I've saved it somewhere safe”.",
)


def test_message(tested: bool, when: float) -> tuple[str, str]:
    return (
        "Time to test your recovery kit",
        "Check that your saved recovery kit still works. It was last "
        f"{'tested' if tested else 'saved'} on {web_kit.today(when)}. Open Remote Backup Share, "
        "choose Recovery, then Test my kit. You will be reminded again until a test works.",
    )


def add_months(when: float, months: int) -> float:
    start = datetime.fromtimestamp(when)
    year, month = divmod(start.month - 1 + months, 12)
    year, month = start.year + year, month + 1
    if year > 9000:
        return float("inf")
    day = min(start.day, calendar.monthrange(year, month)[1])
    return start.replace(year=year, month=month, day=day).timestamp()


# --- deciding and sending ---------------------------------------------------------------------


@dataclass(frozen=True)
class Seen:
    """One Keeper as the monitor found it: `status` is None when it did not answer, `since` is
    when its silence counts from (Sender downtime left out), `contact` the time to show."""

    keeper: store.Keeper
    status: dict | None
    since: float
    contact: float


@dataclass(frozen=True)
class Item:
    event: str
    keeper: str
    title: str
    body: str
    methods: tuple[str, ...]


def _schedule(status: dict, now: float, parse: Callable) -> list[list]:
    """The folders' next backup times, leaving out what is paused or switched off."""
    raw = status.get("jobs")
    jobs = [j for j in raw if isinstance(j, dict)] if isinstance(raw, list) else []
    folder_jobs = [j for j in jobs if str(j.get("id", "")).startswith(fl.JOB_PREFIX)]
    if status.get("globally_paused"):
        return []
    out = []
    for job in folder_jobs or jobs:
        due = parse(job.get("next_run"))
        if job.get("enabled") is False or job.get("status") in ("paused", "switched_off"):
            continue
        if due is None or due <= now:
            continue
        name = job.get("name")
        out.append([name if fl.name_ok(name) else "A folder", due])
    return out


class Notifier:
    """One per Sender, shared by the monitor, the web page and the sending thread."""

    def __init__(
        self,
        directory: Path,
        now: Callable[[], float] = time.time,
        log: Callable[[str], None] = pairing.log,
        subnet: ipaddress.IPv4Network | None = None,
        ready: Callable[[], bool] = lambda: True,
        transport: notify_send.Transport | None = None,
    ):
        self.directory = directory
        self.now = now
        self.log = log
        self.subnet = subnet or ipaddress.IPv4Network(store.DEFAULT_SUBNET)
        self.ready = ready
        self.transport = transport or notify_send.Transport(self.check_destination)
        self.items: queue.Queue[Item] = queue.Queue(maxsize=QUEUE_SIZE)
        self._retries: list[tuple[float, Item, str, int, object]] = []
        self._down: dict[str, float] = {}  # Keeper id -> first silent round of this run
        self._behind = False
        self._lock = threading.RLock()
        self._test_lock = threading.Lock()
        self._tries: dict[str, list[tuple[str, float]]] = {"test": [], "find": []}
        self.state = _read(directory / "web" / STATE_FILE)
        self._written = json.dumps(self.state)

    def check_destination(self, host: str, plain: bool) -> None:
        addresses = [k.addr for k in store.load(self.directory)]
        addresses += [w.addr for w in store.load_waiting(self.directory)]
        notify_send.check_address(host, plain=plain, subnet=self.subnet, keepers=addresses)

    def settings(self) -> Settings:
        return load_settings(self.directory)

    def save(self, settings: Settings) -> None:
        with self._lock:
            save_settings(self.directory, settings)
        self.log("Notification settings changed.")

    def remove(self, method: str) -> None:
        with self._lock:
            settings = self.settings()
            settings.methods[method] = None
            self.save(settings)
            self._record(method, True)

    # --- state ---

    def _save_state(self) -> None:
        text = json.dumps(self.state)
        if text == self._written:
            return
        try:
            st.write_atomic(self.directory / "web" / STATE_FILE, text + "\n")
            self._written = text
        except OSError:
            pass  # monitoring must never depend on this

    def _get(self, key: str, kind: type):
        value = self.state.get(key)
        if not isinstance(value, kind):
            value = self.state[key] = kind()
        return value

    def _time(self, key: str) -> float:
        value = self.state.get(key)
        return float(value) if type(value) in (int, float) else 0.0

    def failed_at(self, method: str) -> float | None:
        """When the last message by this method failed, unless one has got through since."""
        with self._lock:
            value = self._get("failed", dict).get(method)
        return value if type(value) in (int, float) else None

    def _record(self, method: str, ok: bool) -> None:
        with self._lock:
            failed = self._get("failed", dict)
            if ok:
                failed.pop(method, None)
            else:
                failed[method] = self.now()
            self._save_state()

    # --- deciding (called by the monitor; no network) ---

    def _queue(self, settings: Settings, event: str, keeper: str, message: tuple) -> bool:
        methods = settings.ways(event)
        if not methods:
            return False  # not told: it is sent once a way to tell it is set up
        title, body = (clean(message[0])[:200], message[1][:MAX_MESSAGE])
        try:
            self.items.put_nowait(Item(event, clean(keeper), title, body, methods))
        except queue.Full:
            if not self._behind:
                self._behind = True
                self.log("Notifications are behind; some were not sent.")
            return False
        self._behind = False
        return True

    def check(self, keepers: list[Seen], current_key: str, parse: Callable) -> None:
        if not self.ready():
            return
        settings = self.settings()
        with self._lock:
            now = self.now()
            if not self._time("first_start"):
                self.state["first_start"] = now
            self._check_keepers(settings, keepers, current_key, parse, now)
            self._check_kit(settings, now)
            self._save_state()

    def _check_keepers(self, settings, keepers, current_key, parse, now) -> None:
        told = {event: set(self._get(event, list)) for event in ("keys", "offline", "missed")}
        schedule = self._get("schedule", dict)
        ids = {s.keeper.id for s in keepers}
        for name in ("keys", "offline"):
            told[name] &= ids
        # "missed" holds one entry per folder told about: "<keeper id>/<folder>"
        told["missed"] = {m for m in told["missed"] if str(m).partition("/")[0] in ids}
        for old in set(schedule) - ids:
            del schedule[old]
        for seen in keepers:
            k = seen.keeper
            name = clean(k.name)
            if current_key and not keyid.differs(k.key_id, current_key):
                told["keys"].discard(k.id)
            elif (
                keyid.differs(k.key_id, current_key)
                and k.id not in told["keys"]
                and self._queue(settings, "keys", name, keys_message(name))
            ):
                told["keys"].add(k.id)
            if seen.status is not None:
                self._down.pop(k.id, None)
                told["offline"].discard(k.id)
                told["missed"] = {m for m in told["missed"] if not m.startswith(f"{k.id}/")}
                schedule[k.id] = _schedule(seen.status, now, parse)
                continue
            if now - self._down.setdefault(k.id, now) < SETTLE_SECONDS:
                continue
            hours = settings.timing["offline_hours"]
            if (
                hours
                and k.id not in told["offline"]
                and now - seen.since >= hours * 3600
                and self._queue(settings, "offline", name, offline_message(name, seen.contact))
            ):
                told["offline"].add(k.id)
            grace = settings.timing["missed_hours"] * 3600
            jobs = schedule.get(k.id)
            # Folders that fall due later in the same outage get their own message.
            overdue = [
                (folder, due)
                for folder, due in (jobs if isinstance(jobs, list) else [])
                if now >= due + grace and f"{k.id}/{folder}" not in told["missed"]
            ]
            if overdue and self._queue(settings, "missed", name, missed_message(name, overdue)):
                told["missed"] |= {f"{k.id}/{folder}" for folder, _ in overdue}
        for event, found in told.items():
            self.state[event] = sorted(found)

    def _check_kit(self, settings: Settings, now: float) -> None:
        kit = web_kit.record(self.directory)
        first = self._time("first_start")
        if not kit.get("saved"):
            anchor = max(first, self._time("save_last"))
            if now - anchor >= settings.timing["save_hours"] * 3600 and self._queue(
                settings, "save", "", SAVE_MESSAGE
            ):
                self.state["save_last"] = now
            return
        self.state.pop("save_last", None)
        saved = web_kit.saved_time(kit) or first
        tested = web_kit.tested_time(kit)
        base = max(saved, tested)
        due = add_months(max(base, self._time("test_last")), settings.timing["test_months"])
        if now >= due and self._queue(settings, "test", "", test_message(tested >= saved, base)):
            self.state["test_last"] = now

    # --- sending (the worker thread) ---

    def _send(self, item: Item, method: str, attempt: int, late=None) -> None:
        """`late`: an earlier attempt that ran out of time but carried on (`StillSending`)."""
        settings = self.settings().methods[method]
        if not settings:
            return
        about = f"Notification ({item.event}{', ' + item.keeper if item.keeper else ''})"
        if late is not None:
            outcome = late.outcome()
            if outcome is True:  # the slow attempt got through after all: don't send it twice
                self._record(method, True)
                self.log(f"{about} sent by {NAMES[method]}.")
                return
            if outcome is None:  # still going: look again at the next retry
                if attempt < len(RETRY_AFTER) and len(self._retries) < QUEUE_SIZE:
                    self._retries.append(
                        (self.now() + RETRY_AFTER[attempt], item, method, attempt + 1, late)
                    )
                else:
                    self.log(f"{about} could not be sent by {NAMES[method]}. Giving up.")
                return
        try:
            self.transport.send(
                method, settings, f"Remote Backup Share: {item.title}", item.title, item.body
            )
        except notify_send.Failure as failure:
            self._record(method, False)
            code = f" [{failure.code}]" if failure.code else ""
            last = attempt >= len(RETRY_AFTER) or len(self._retries) >= QUEUE_SIZE
            after = " Giving up." if last else ""
            self.log(
                f"{about} could not be sent by {NAMES[method]}: {failure.category}{code}{after}"
            )
            if not last:
                slow = failure if isinstance(failure, notify_send.StillSending) else None
                self._retries.append(
                    (self.now() + RETRY_AFTER[attempt], item, method, attempt + 1, slow)
                )
        else:
            self._record(method, True)
            self.log(f"{about} sent by {NAMES[method]}.")

    def deliver(self, wait: float = 0) -> None:
        """Send what is queued and the retries that are due, one at a time."""
        now = self.now()
        due = [r for r in self._retries if r[0] <= now]
        self._retries = [r for r in self._retries if r[0] > now]
        work = [(item, method, attempt, late) for _, item, method, attempt, late in due]
        try:
            item = self.items.get(timeout=wait) if wait else self.items.get_nowait()
            while True:
                work += [(item, method, 0, None) for method in item.methods]
                item = self.items.get_nowait()
        except queue.Empty:
            pass
        for item, method, attempt, late in work:
            try:
                self._send(item, method, attempt, late)
            except Exception:  # its text could hold a secret, so it is not logged
                self.log("A notification could not be sent.")

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.deliver(wait=1.0)
            except Exception:
                self.log("A notification could not be sent.")
                stop.wait(1.0)

    # --- the buttons on the web page ---

    def _allowed(self, kind: str, method: str, gap: float, per_hour: int) -> bool:
        now = self.now()
        tries = [(m, t) for m, t in self._tries[kind] if now - t < 3600]
        self._tries[kind] = tries
        if len(tries) >= per_hour or any(m == method and now - t < gap for m, t in tries):
            return False
        tries.append((method, now))
        return True

    def test(self, method: str) -> str:
        """Send the test message with the saved settings. "" when it went, else why not."""
        if not self._test_lock.acquire(blocking=False):
            return ALREADY_SENDING
        try:
            settings = self.settings().methods[method]
            if not settings:
                return notify_send.OTHER
            if not self._allowed("test", method, TEST_GAP_SECONDS, TESTS_PER_HOUR):
                return WAIT
            try:
                self.transport.send(method, settings, TEST_TITLE, TEST_TITLE, TEST_BODY)
            except notify_send.Failure as failure:
                self._record(method, False)
                code = f" [{failure.code}]" if failure.code else ""
                self.log(f"Test by {NAMES[method]} could not be sent: {failure.category}{code}")
                return failure.category
            self._record(method, True)
            self.log(f"Test by {NAMES[method]} sent.")
            return ""
        finally:
            self._test_lock.release()

    def find_chats(self, token: str) -> tuple[list[tuple[str, str]], str]:
        """(chats, "") or ([], why they could not be asked for)."""
        if not self._test_lock.acquire(blocking=False):
            return [], ALREADY_SENDING
        try:
            if not self._allowed("find", "telegram", FIND_GAP_SECONDS, FINDS_PER_HOUR):
                return [], "Please wait a moment before trying again."
            try:
                return self.transport.find_chats(token), ""
            except notify_send.Failure as failure:
                return [], failure.category
        finally:
            self._test_lock.release()


def random_topic() -> str:
    letters = "abcdefghijkmnpqrstuvwxyz23456789"
    return "rbs-" + "".join(secrets.choice(letters) for _ in range(16))
