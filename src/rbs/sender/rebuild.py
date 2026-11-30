"""Rebuild a Sender's encryption settings from its recovery kit.

The kit text is the downloaded `recovery-kit.txt` (the same file `rbs-sender restore` reads).
It is checked completely before anything is saved: the settings file must be the expected kind,
the password must open it and, when the kit shows a master key, it must be the one the settings
file holds. Only then are the password and the settings file saved (root-only, the settings
file last, so a settings file on disk is always a finished one). Nothing here logs a secret.

A kit with only a master key is not supported: gocryptfs cannot make a settings file for an
existing master key together with a password file.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

from rbs import state as st
from rbs.sender import restore, web_kit

MAX_KIT = 100_000  # characters; a real kit with its instructions is far smaller
_WRONG_PASSWORD = {8, 12}  # exit codes of gocryptfs-xray and of gocryptfs

TOO_BIG = "That is too big to be a recovery kit."
DAMAGED = (
    "That recovery kit is damaged or incomplete. Use the whole recovery-kit.txt file that you "
    "saved from this page."
)
MASTER_ONLY = (
    "That kit has only the master key. To rebuild a Sender, use the whole recovery-kit.txt "
    "file: it also holds the settings file and the password."
)
WRONG_PASSWORD = "The password in that recovery kit does not open its settings file."
MISMATCH = (
    "The master key in that recovery kit does not match its settings file and password. "
    "The kit may be damaged."
)
ALREADY = "This Sender has already been set up."


def check(
    text: str,
    directory: Path,
    check_conf: Callable[[Path], None],
    runner: Callable = subprocess.run,
) -> tuple[str, str]:
    """Check a kit's text. Returns (settings file text, password); raises StateError with a
    plain message when the kit cannot be used. Saves nothing."""
    if len(text) > MAX_KIT:
        raise st.StateError(TOO_BIG)
    parts = restore.parse_kit_text(text)
    if parts.config_text is None or not parts.password:
        only_key = parts.master_key and parts.config_text is None and not parts.password
        raise st.StateError(MASTER_ONLY if only_key else DAMAGED)
    tmp = directory / f".{web_kit.CONF_NAME}.check"
    try:
        st.write_atomic(tmp, parts.config_text, 0o600)
        try:
            check_conf(tmp)
        except st.StateError as exc:
            raise st.StateError(DAMAGED) from exc
        try:
            result = runner(
                ["gocryptfs-xray", "-dumpmasterkey", str(tmp)],
                input=parts.password + "\n",
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise st.StateError("The Sender could not check that recovery kit.") from exc
        key = (result.stdout or "").strip()
        if result.returncode in _WRONG_PASSWORD:
            raise st.StateError(WRONG_PASSWORD)
        if result.returncode != 0 or restore.clean_key(key) != key:
            raise st.StateError(DAMAGED)
    finally:
        tmp.unlink(missing_ok=True)
    if parts.master_key and parts.master_key != key:
        raise st.StateError(MISMATCH)
    return parts.config_text, parts.password


def save(directory: Path, config: str, password: str) -> None:
    """Save a checked kit: the password first, the settings file last (both atomic, 0600)."""
    st.write_atomic(directory / web_kit.PASS_NAME, password + "\n", 0o600)
    st.write_atomic(directory / web_kit.CONF_NAME, config, 0o600)
