"""The recovery kit: what the owner needs to open the backups if this NAS is lost.

The kit is the encrypted view's settings file, its password and its master key. It never changes
(the view stays the same over time), so one save is enough. The web page shows it only after the
web password is typed again, never logs it, and keeps only the dates it was saved and last
tested in `/appdata/web/kit.json`.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from rbs import state as st

CONF_NAME = "gocryptfs.conf"
PASS_NAME = "gocryptfs.pass"
KIT_FILE = "kit.json"
FILE_NAME = "recovery-kit.txt"
_HEX = re.compile(r"^[0-9a-f]{64}$")

INSTRUCTIONS_HEADING = "RESTORE INSTRUCTIONS"


@dataclass
class Kit:
    config: str
    password: str
    master_key: str  # grouped with dashes, as the restore guide shows it
    made: str  # the date, e.g. "29 Nov 2026"


def today(now: float) -> str:
    t = time.localtime(now)
    return f"{t.tm_mday} {time.strftime('%b %Y', t)}"


def clock(when: float) -> str:
    """e.g. "28 Nov, 14:05", in the container's time zone."""
    t = time.localtime(when)
    return f"{t.tm_mday} {time.strftime('%b, %H:%M', t)}"


def record(directory: Path) -> dict:
    """What `kit.json` holds: `saved` and `tested` (dates) and `saved_at` and `tested_at`."""
    try:
        data = json.loads((directory / "web" / KIT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def saved_date(directory: Path) -> str:
    """The date the owner said the kit was saved, or "" when it has not been."""
    value = record(directory).get("saved", "")
    return value if isinstance(value, str) else ""


def tested_date(directory: Path) -> str:
    """The date the kit last passed "Test my kit", or "" when it never has."""
    value = record(directory).get("tested", "")
    return value if isinstance(value, str) else ""


def saved_time(data: dict) -> float:
    """When the kit was saved (older versions kept only the date), or 0 when not known."""
    if type(data.get("saved_at")) in (int, float):
        return data["saved_at"]
    try:
        return time.mktime(time.strptime(str(data.get("saved")), "%d %b %Y"))
    except (ValueError, OverflowError):
        return 0.0


def tested_time(data: dict) -> float:
    value = data.get("tested_at")
    return value if type(value) in (int, float) else 0.0


def _write(directory: Path, data: dict) -> None:
    st.write_atomic(directory / "web" / KIT_FILE, json.dumps(data) + "\n")


def mark_saved(directory: Path, now: float) -> str:
    when = today(now)
    _write(directory, {**record(directory), "saved": when, "saved_at": now})
    return when


def mark_tested(directory: Path, now: float) -> None:
    _write(directory, {**record(directory), "tested": today(now), "tested_at": now})


def group(key: str) -> str:
    return "-".join(key[i : i + 8] for i in range(0, len(key), 8))


def dump_master_key(conf: Path, password: str, runner: Callable = subprocess.run) -> str:
    """The master key as 64 hex characters. Raises StateError (with a plain message) when it
    cannot be read. The key is never logged."""
    try:
        result = runner(
            ["gocryptfs-xray", "-dumpmasterkey", str(conf)],
            input=password + "\n",
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise st.StateError("The Sender could not read its recovery kit.") from exc
    key = (result.stdout or "").strip()
    if result.returncode != 0 or not _HEX.match(key):
        raise st.StateError("The Sender could not read its recovery kit.")
    return key


def build(directory: Path, now: float, runner: Callable = subprocess.run) -> Kit:
    """Read the kit from the saved settings. Raises StateError (with a plain message) when
    something is missing or the master key cannot be read."""
    conf = directory / CONF_NAME
    passfile = directory / PASS_NAME
    try:
        config = conf.read_text(encoding="utf-8")
        password = passfile.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise st.StateError("The Sender could not read its recovery kit.") from exc
    key = dump_master_key(conf, password, runner)
    return Kit(config=config, password=password, master_key=group(key), made=today(now))


def kit_text(kit: Kit, guide: str | None = None) -> str:
    """The kit as one text file (for Download and Print). `guide` is the restore guide's text;
    it is added after the kit, under its own heading, so the settings file still ends where
    the heading starts."""
    text = (
        "Remote Backup Share recovery kit\n"
        f"Made on {kit.made}\n\n"
        "Keep this safe and private. Anyone who has it can open your backups. It never changes,\n"
        "so one safe copy is enough. Keep it away from this NAS.\n\n"
        "WHAT TO DO IF THIS NAS IS LOST\n"
        "1. Ask your friend for the dated backup folder you need (see the restore guide).\n"
        "2. Install gocryptfs 2.7.0 or later on a Linux computer.\n"
        "3. Save the settings below as a file called gocryptfs.conf, then open the folder with:\n"
        "     gocryptfs -ro -config gocryptfs.conf <backup folder> <empty folder>\n"
        "   and type the password below when it asks.\n"
        "4. If the settings file or password is lost, the master key alone is enough:\n"
        "     gocryptfs -ro -aessiv -masterkey=<master key> <backup folder> <empty folder>\n\n"
        "PASSWORD\n"
        f"{kit.password}\n\n"
        "MASTER KEY\n"
        f"{kit.master_key}\n\n"
        "SETTINGS FILE (gocryptfs.conf)\n"
        f"{kit.config.rstrip()}\n"
    )
    if guide:
        text += f"\n{INSTRUCTIONS_HEADING}\n{guide.strip()}\n"
    return text
