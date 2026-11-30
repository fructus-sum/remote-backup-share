"""The key fingerprint: tells whether the Sender still uses the encryption keys a Keeper's
backups were made with.

It is the first 16 hex characters of SHA-256 of a fixed label and the master key, so it
reveals nothing about the key. The Sender works it out at every start (the master key is read
the way the recovery kit reads it and is never logged or saved) and keeps it in `/run/rbs`,
where the commands run by hand can read it too.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from rbs import state as st
from rbs.sender import web_kit

LABEL = "rbs-key-id-v1"
FILE = Path("/run/rbs/key-id")
_ID = re.compile(r"^[0-9a-f]{16}$")

DIFFERENT_KEYS = (
    "Your encryption keys are not the ones {name}'s backups were made with. "
    "Restore your settings folder or rebuild from your recovery kit."
)


def fingerprint(master_key: str) -> str:
    return hashlib.sha256((LABEL + master_key).encode("utf-8")).hexdigest()[:16]


def valid(value: object) -> bool:
    return isinstance(value, str) and bool(_ID.match(value))


def compute(directory: Path, runner: Callable = subprocess.run) -> str:
    """The fingerprint of the keys saved in `directory`. Raises StateError when unreadable."""
    try:
        password = (directory / web_kit.PASS_NAME).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise st.StateError("The Sender could not read its encryption keys.") from exc
    key = web_kit.dump_master_key(directory / web_kit.CONF_NAME, password, runner)
    return fingerprint(key)


def save(value: str, path: Path | None = None) -> None:
    st.write_atomic(path or FILE, value + "\n", 0o644)


def load(path: Path | None = None) -> str:
    """The fingerprint of this start, or "" when it is not known (nothing is then withheld)."""
    try:
        value = (path or FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return value if valid(value) else ""


def differs(recorded: str, current: str) -> bool:
    """True when both are known and not the same."""
    return bool(recorded) and bool(current) and recorded != current
