"""The Sender's master skip list: names of files that are left out of every backup.

One list for all folders and all Keepers, kept in `/appdata/skip.txt` (one pattern per line).
Without that file the defaults apply, so a Sender that was installed earlier gets them too.
The list is applied by the encrypted view of /data (gocryptfs, `-exclude-from`), so a skipped
file is simply not in the backup and the Keepers only ever see encrypted names.

A line is a pattern in gocryptfs' wildcard syntax (the same as a `.gitignore` line): `*` stands
for any letters, a name without a slash matches in every folder. Blank lines and lines starting
with `#` are ignored; a pattern for a name that really starts with `#` is written `\\#name`.
The patterns go to gocryptfs inside a file, never on its command line, so a pattern can never
turn into another option.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from rbs import state as st

FILE = "skip.txt"
EXCLUDE_FILE = Path("/run/rbs/skip-exclude.txt")  # what gocryptfs reads; made at each mount
MAX_PATTERNS = 200
MAX_LENGTH = 200
DEFAULTS = (
    ".DS_Store",
    "._*",
    "Thumbs.db",
    "desktop.ini",
    ".Trash-*",
    ".Trashes",
    "$RECYCLE.BIN",
    "\\#recycle",
    "@eaDir",
    "*.tmp",
    "~$*",
    "*.part",
    "*.crdownload",
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")
_DOLLAR = re.compile(r"(?<!\\)\$")
WARNING = (
    "Files you start skipping look deleted to the Keepers, so a safety stop may ask you to approve."
)


def parse(text: str) -> list[str]:
    """The patterns in `text`, or a StateError in plain words. Blank lines and `#` lines are
    dropped; each line loses the spaces around it."""
    patterns: list[str] = []
    for number, raw in enumerate(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"), 1):
        line = raw.strip(" ")
        if _CONTROL.search(line):
            raise st.StateError(f"Line {number} has a character that cannot be used.")
        if not line or line.startswith("#"):
            continue
        pattern = line[1:] if line.startswith("\\#") else line
        for char in pattern:
            if char in "()[]{}+|^\\":
                raise st.StateError(
                    f"Line {number} has a character that cannot be used here: {char}"
                )
        if len(line) > MAX_LENGTH:
            raise st.StateError(f"Line {number} is too long (at most {MAX_LENGTH} characters).")
        if line not in patterns:
            patterns.append(line)
    if len(patterns) > MAX_PATTERNS:
        raise st.StateError(f"There are too many lines (at most {MAX_PATTERNS}).")
    return patterns


def load(directory: Path) -> list[str]:
    """The saved list, or the defaults when none was saved (or the file cannot be read)."""
    try:
        return parse((directory / FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, st.StateError):
        return list(DEFAULTS)


def save(directory: Path, text: str) -> list[str]:
    """Check and save the owner's list. An empty list is allowed (nothing is skipped)."""
    patterns = parse(text)
    st.write_atomic(directory / FILE, "".join(p + "\n" for p in patterns), 0o600)
    return patterns


def reset(directory: Path) -> None:
    """Back to the defaults."""
    (directory / FILE).unlink(missing_ok=True)


def exclude_text(patterns: list[str]) -> str:
    """The file gocryptfs reads. A `$` is escaped because gocryptfs would otherwise take it as
    the end of a name."""
    return "".join(_DOLLAR.sub(r"\\$", p) + "\n" for p in patterns)


def mount_options(patterns: list[str], path: Path | None = None) -> list[str]:
    """The gocryptfs options for these patterns (none when nothing is skipped). Writes the file."""
    path = path or EXCLUDE_FILE
    if not patterns:
        path.unlink(missing_ok=True)
        return []
    st.write_atomic(path, exclude_text(patterns), 0o600)
    return ["-exclude-from", str(path)]


def files_open(runner=subprocess.run) -> bool:
    """True when a Keeper has files open on the share (or when that cannot be told)."""
    try:
        result = runner(
            ["smbstatus", "--locks", "--numeric", "--json"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if result.returncode != 0:
            return True
        start = result.stdout.find("{")
        data = json.loads(result.stdout[start:]) if start >= 0 else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return True
    return bool(isinstance(data, dict) and data.get("open_files"))
