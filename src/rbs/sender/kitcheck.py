"""Check a recovery kit against this Sender's current encryption settings (the web page's
"Check my recovery kit"). It only reads: the Sender's own files are never changed, the kit is
used in memory (its settings file goes to a root-only temp file that is removed at once) and
no secret is returned or logged. The result holds only plain words.

Three parts of a kit can be checked, each only if the kit has it:
- the settings file: the right kind, and with the kit's password it gives the current master key;
- the password: it opens the Sender's current settings file;
- the master key: it equals the current one.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from rbs import state as st
from rbs.sender import rebuild, restore, web_kit

SETTINGS, PASSWORD, KEY = "settings file", "password", "master key"
_ORDER = (SETTINGS, PASSWORD, KEY)

MISMATCH = (
    "This kit does not match this Sender. It may be from a different Sender or from before its "
    "keys were changed. Save a new kit from 'Recovery kit'."
)
GOOD = "Your recovery kit matches this Sender. Keep it safe, away from this NAS."
UNREADABLE = "The Sender could not read its own encryption settings to check the kit."


@dataclass
class Result:
    ok: list[str] = field(default_factory=list)  # parts that match
    failed: list[str] = field(default_factory=list)  # parts that do not match
    absent: list[str] = field(default_factory=list)  # parts the kit does not have
    unchecked: list[str] = field(default_factory=list)  # present but not checkable

    @property
    def matched(self) -> bool:
        return not self.failed

    def message(self) -> str:
        """The plain words for the page: one result, no secret."""
        if self.failed:
            names = _join(self.failed)
            return f"{MISMATCH} Not matching: the {names}."
        if not self.absent and not self.unchecked:
            return GOOD
        text = f"The {_join(self.ok)} {'matches' if len(self.ok) == 1 else 'match'}."
        if self.absent:
            text += f" This kit has no {_join(self.absent, 'or')}, so only the "
            text += f"{_join(self.ok)} {'was' if len(self.ok) == 1 else 'were'} checked."
        if self.unchecked:
            text += f" The {_join(self.unchecked)} cannot be checked without the password."
        return text


def _join(names: list[str], word: str = "and") -> str:
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} {word} {names[-1]}"


def check(
    text: str,
    directory: Path,
    check_conf: Callable[[Path], None],
    runner: Callable = subprocess.run,
) -> Result:
    """Compare the kit's text with the Sender's current settings. Raises StateError (plain
    message, never with a secret) when the kit is too big, damaged or has nothing to check."""
    if len(text) > rebuild.MAX_KIT:
        raise st.StateError(rebuild.TOO_BIG)
    parts = restore.parse_kit_text(text)
    if not (parts.config_text or parts.password or parts.master_key):
        parts.master_key = restore.clean_key(text.strip())  # paper: just the master key line
    if not (parts.config_text or parts.password or parts.master_key):
        raise st.StateError(rebuild.DAMAGED)

    conf = directory / web_kit.CONF_NAME
    try:
        current_password = (directory / web_kit.PASS_NAME).read_text(encoding="utf-8").strip()
        current_key = rebuild.open_conf(conf, current_password, runner)
    except (OSError, st.StateError) as exc:
        raise st.StateError(UNREADABLE) from exc
    if current_key is None:
        raise st.StateError(UNREADABLE)

    outcome: dict[str, bool] = {}
    if parts.password:
        outcome[PASSWORD] = rebuild.open_conf(conf, parts.password, runner) is not None
    if parts.config_text and parts.password:
        try:
            key = rebuild.kit_key(parts.config_text, parts.password, directory, check_conf, runner)
            outcome[SETTINGS] = key == current_key
        except st.StateError as exc:
            # The wrong kind or damaged is no match. A password that opens neither file leaves
            # the settings file unjudged: the password part already says what is wrong.
            if str(exc) != rebuild.WRONG_PASSWORD or outcome[PASSWORD]:
                outcome[SETTINGS] = False
    if parts.master_key:
        outcome[KEY] = parts.master_key == current_key

    if not outcome:
        raise st.StateError(
            "Nothing in that kit can be checked: a settings file can only be checked together "
            "with its password."
        )
    result = Result()
    has = {SETTINGS: parts.config_text, PASSWORD: parts.password, KEY: parts.master_key}
    for name in _ORDER:
        if name in outcome:
            (result.ok if outcome[name] else result.failed).append(name)
        elif not has[name]:
            result.absent.append(name)
        elif not parts.password:
            result.unchecked.append(name)
    return result
