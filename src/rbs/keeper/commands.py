"""The Sender's public key for the Keeper's restricted command channel."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path

from rbs import state as st
from rbs.keeper import render

FILE = "commands.json"
_KEY = re.compile(r"ssh-ed25519 ([A-Za-z0-9+/=]+)")
_ED25519_HEADER = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"


def valid(key: object, state: st.KeeperState) -> bool:
    if not isinstance(key, str) or not (match := _KEY.fullmatch(key)):
        return False
    try:
        blob = base64.b64decode(match[1], validate=True)
        screen_blob = base64.b64decode(state.remote_screen_key.split()[1], validate=True)
    except (IndexError, ValueError):
        return False
    return (
        blob.startswith(_ED25519_HEADER)
        and len(blob) == len(_ED25519_HEADER) + 32
        and blob != screen_blob
    )


def load(directory: Path, state: st.KeeperState) -> str:
    try:
        record = json.loads((directory / FILE).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return ""
    if isinstance(record, dict) and record.get("format") == 1:
        key = record.get("key")
        if valid(key, state):
            return key
    return ""


def install(state: st.KeeperState, key: str) -> None:
    st.write_atomic(Path(render.AUTHORIZED_KEYS), render.render_authorized_keys(state, key), 0o644)


def installed_hash(directory: Path, state: st.KeeperState) -> str:
    key = load(directory, state)
    if not key:
        return ""
    path = Path(render.AUTHORIZED_KEYS)
    try:
        current = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        current = ""
    if current != render.render_authorized_keys(state, key):
        install(state, key)
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def receive(directory: Path, state: st.KeeperState, key: object) -> None:
    if not valid(key, state) or key == load(directory, state):
        return
    # Save first so a failed authorized_keys write can be retried before acknowledging the key.
    st.write_atomic(directory / FILE, json.dumps({"format": 1, "key": key}) + "\n")
    install(state, key)
