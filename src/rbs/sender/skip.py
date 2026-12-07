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

from rbs import folderlist as fl
from rbs import state as st
from rbs.sender import folders, render, store

FILE = "skip.txt"
FOLDERS_FILE = "skip-folders.json"
APPLIED_FILE = "skip-applied.txt"
MAX_TOTAL = 1000
REFUSE_WHOLE_FOLDER = True
FOLDER_PROBLEM = "Could not read the saved lists of files to skip in folders."
UNSUPPORTED_NAME = (
    "A list for only this folder can't be used because of the characters in its name. "
    "Rename the folder, or use the shared list."
)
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
_FOLDER_SPECIAL = re.compile(r"[\\*\[\](){}+|^$]")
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
    with store.locked(directory):
        _check_total(patterns, load_folders(directory))
        st.write_atomic(directory / FILE, "".join(p + "\n" for p in patterns), 0o600)
    return patterns


def reset(directory: Path) -> None:
    """Back to the defaults."""
    with store.locked(directory):
        _check_total(DEFAULTS, load_folders(directory))
        (directory / FILE).unlink(missing_ok=True)


def check_whole_folder_pattern(pattern: str) -> None:
    if REFUSE_WHOLE_FOLDER and (pattern == "/" or pattern.strip("/") in {"*", "**", "**/*"}):
        raise st.StateError(
            "This would skip the whole folder. To stop backing up a folder, "
            "move it out of the shared folders."
        )


def parse_folder(text: str) -> list[str]:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise st.StateError(
            "A line in the folder's list has a character that cannot be used."
        ) from exc
    patterns = parse(text)
    for pattern in patterns:
        if pattern.startswith("!"):
            raise st.StateError("A line in a folder's list cannot start with !.")
        check_whole_folder_pattern(pattern)
    return patterns


def _check_name(name: str) -> None:
    if not fl.name_ok(name) or "/" in name or name in {".", ".."}:
        raise st.StateError("This folder name cannot be used.")
    try:
        name.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise st.StateError("This folder name cannot be used.") from exc


def folder_name_supported(name: str) -> bool:
    """Whether a folder name can be used as a literal prefix in an exclude pattern."""
    try:
        _check_name(name)
    except st.StateError:
        return False
    # go-gitignore rewrites the escaped question mark instead of matching it literally.
    return "?" not in name


def _check_total(master: list[str] | tuple[str, ...], lists: dict[str, list[str]]) -> None:
    if len(master) + sum(map(len, lists.values())) > MAX_TOTAL:
        raise st.StateError(
            "There are too many lines in all the lists of files to skip (at most 1,000)."
        )


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def load_folders(directory: Path) -> dict[str, list[str]]:
    """Read the saved folder lists. A damaged file raises an error."""
    try:
        try:
            text = (directory / FOLDERS_FILE).read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        data = json.loads(text, object_pairs_hook=_unique_keys)
        if (
            not isinstance(data, dict)
            or type(data.get("format")) is not int
            or data["format"] != 1
            or not isinstance(data.get("folders"), dict)
        ):
            raise ValueError
        lists = data["folders"]
        for name, lines in lists.items():
            _check_name(name)
            if (
                not isinstance(lines, list)
                or len(lines) > MAX_PATTERNS
                or any(not isinstance(line, str) or "\n" in line or "\r" in line for line in lines)
            ):
                raise ValueError
            if parse_folder("\n".join(lines)) != lines:
                raise ValueError
        return lists
    except (OSError, ValueError, RecursionError, st.StateError) as exc:
        raise st.StateError(FOLDER_PROBLEM) from exc


def _save_folders(directory: Path, lists: dict[str, list[str]]) -> None:
    _check_total(load(directory), lists)
    data = {"format": 1, "folders": lists}
    st.write_atomic(directory / FOLDERS_FILE, json.dumps(data, indent=2) + "\n", 0o600)


def save_folder(directory: Path, name: str, text: str) -> list[str]:
    if not folder_name_supported(name):
        raise st.StateError(UNSUPPORTED_NAME)
    lines = parse_folder(text)
    with store.locked(directory):
        lists = load_folders(directory)
        if lines:
            lists[name] = lines
        else:
            lists.pop(name, None)
        _save_folders(directory, lists)
    return lines


def _orphans(lists: dict[str, list[str]], record: folders.Record) -> dict[str, str]:
    current = {item.name: fl.job_id(item.enc) for item in record.folders}
    gone = {item.name: fl.job_id(item.enc) for item in record.gone}
    return {
        current.get(name, gone.get(name, fl.job_id(name))): name
        for name in sorted(lists)
        if not folder_name_supported(name)
        or (name not in current and not (Path(render.DATA_DIR) / name).is_dir())
    }


def orphan_lists(directory: Path) -> dict[str, str]:
    """The ids and names of saved lists for missing or unsupported folders."""
    return _orphans(load_folders(directory), folders.load_record(directory))


def move_folder(directory: Path, orphan_id: str, target_id: str) -> None:
    """Move a missing folder's list to a current folder, keeping each line only once."""
    with store.locked(directory):
        lists = load_folders(directory)
        record = folders.load_record(directory)
        source = _orphans(lists, record).get(orphan_id)
        target = next((f.name for f in record.folders if fl.job_id(f.enc) == target_id), None)
        if source is None or target is None:
            raise st.StateError(
                "Could not find the missing folder's list or the folder to move it to."
            )
        if not folder_name_supported(target):
            raise st.StateError(UNSUPPORTED_NAME)
        lists[target] = parse_folder("\n".join(lists.get(target, []) + lists.pop(source)))
        _save_folders(directory, lists)


def delete_orphan(directory: Path, orphan_id: str) -> None:
    with store.locked(directory):
        lists = load_folders(directory)
        name = _orphans(lists, folders.load_record(directory)).get(orphan_id)
        if name is None:
            raise st.StateError("Could not find the list for that missing folder.")
        del lists[name]
        _save_folders(directory, lists)


def _anchor(name: str, pattern: str) -> str:
    prefix = _FOLDER_SPECIAL.sub(lambda match: "\\" + match[0], name)
    relative = pattern.removeprefix("/")
    if not pattern.startswith("/") and "/" not in pattern.rstrip("/"):
        relative = "**/" + relative
    relative = _DOLLAR.sub(r"\\$", relative)
    return f"/{prefix}/{relative}"


def _saved_lists(directory: Path) -> tuple[list[str], dict[str, list[str]]]:
    # Reading needs no lock: both files are only ever replaced whole (write_atomic).
    master = load(directory)
    lists = load_folders(directory)
    # A file edited by hand can bypass the checks made when saving.
    _check_total(master, lists)
    return master, lists


def effective(directory: Path) -> list[str]:
    """The exact lines gocryptfs reads, including supported lists for folders that are gone."""
    master, lists = _saved_lists(directory)
    return exclude_text(master).split("\n")[:-1] + [
        _anchor(name, line)
        for name, lines in sorted(lists.items())
        if folder_name_supported(name)
        for line in lines
    ]


def folder_problem(directory: Path) -> str | None:
    """A message for Home when folder lists cannot be applied."""
    try:
        _saved_lists(directory)
    except st.StateError as exc:
        return str(exc)
    except OSError:
        return FOLDER_PROBLEM
    return None


def last_applied(directory: Path) -> list[str] | None:
    """The lines used by the last view that opened, if one has been recorded."""
    try:
        text = (directory / APPLIED_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    return text.split("\n")[:-1]


def record_applied(directory: Path, lines: list[str]) -> None:
    st.write_atomic(directory / APPLIED_FILE, "".join(line + "\n" for line in lines), 0o600)


def exclude_text(patterns: list[str]) -> str:
    """The file gocryptfs reads. A `$` is escaped because gocryptfs would otherwise take it as
    the end of a name."""
    return "".join(_DOLLAR.sub(r"\\$", p) + "\n" for p in patterns)


def mount_options(patterns: list[str], path: Path | None = None) -> list[str]:
    """The gocryptfs options for these patterns (none when nothing is skipped). Writes the file."""
    return write_exclude(exclude_text(patterns).split("\n")[:-1], path)


def write_exclude(lines: list[str], path: Path | None = None) -> list[str]:
    """Write lines that are already escaped for gocryptfs."""
    path = path or EXCLUDE_FILE
    if not lines:
        path.unlink(missing_ok=True)
        return []
    st.write_atomic(path, "".join(line + "\n" for line in lines), 0o600)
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
