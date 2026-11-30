"""Web page sign-in: the saved password, the lock-out after wrong tries, and the sessions.

Everything is kept in `/appdata/web/` (root only, every write atomic), so a restart changes
nothing:

    password.json   {"format": 1, "n", "r", "p", "salt", "hash"}   scrypt hash, never the password
    lockout.json    {"fails": 0, "locked_until": 0}                 wrong tries in a row, lock end
    sessions.json   {"<sha256 of the cookie token>": {"created", "last", "csrf"}}

The cookie token itself is never saved, only its SHA-256.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from rbs import state as st

MIN_LENGTH = 10
MAX_FAILS = 5
LOCKOUT_SECONDS = 15 * 60
IDLE_SECONDS = 2 * 3600
TOTAL_SECONDS = 12 * 3600
MAX_SESSIONS = 50
TOUCH_EVERY_SECONDS = 30
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


@dataclass
class Session:
    sha: str
    csrf: str


@dataclass
class Attempt:
    kind: str  # "ok", "wrong", "locked", "no_password"
    token: str = ""
    until: float = 0.0  # when the lock ends (kind "locked")


def _hash(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8", "surrogateescape"), salt=salt, n=n, r=r, p=p, maxmem=64 * 2**20
    )


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "surrogateescape")).hexdigest()


class Auth:
    def __init__(
        self,
        directory: Path,
        now: Callable[[], float] = time.time,
        lockout_seconds: int = LOCKOUT_SECONDS,
    ):
        self.dir = directory / "web"
        self.now = now
        self.lockout_seconds = lockout_seconds
        self._mutex = threading.Lock()

    # --- saved files --------------------------------------------------------------------------

    def _read(self, name: str) -> dict:
        try:
            data = json.loads((self.dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, name: str, data: dict) -> None:
        st.write_atomic(self.dir / name, json.dumps(data) + "\n")

    # --- password -----------------------------------------------------------------------------

    def has_password(self) -> bool:
        return bool(self._read("password.json").get("hash"))

    def _matches(self, password: str, name: str = "password.json") -> bool:
        saved = self._read(name)
        try:
            salt = bytes.fromhex(saved["salt"])
            want = bytes.fromhex(saved["hash"])
            got = _hash(password, salt, int(saved["n"]), int(saved["r"]), int(saved["p"]))
        except (KeyError, ValueError, TypeError):
            return False
        return hmac.compare_digest(want, got)

    def _store_hash(self, name: str, password: str) -> None:
        salt = secrets.token_bytes(16)
        self._write(
            name,
            {
                "format": 1,
                **_SCRYPT,
                "salt": salt.hex(),
                "hash": _hash(password, salt, **_SCRYPT).hex(),
            },
        )

    def _replace(self, password: str) -> None:
        """Save a new password; end every session and clear the lock-out."""
        self._store_hash("password.json", password)
        self._write("sessions.json", {})
        self._write("lockout.json", {"fails": 0, "locked_until": 0})

    def apply_env_password(self, password: str | None) -> str:
        """Use the password from the container settings at start, only when its value is new
        (a hash of the last applied value is kept in `applied.json`, so a password changed on
        the page is not undone by a setting that is still there). Returns "none" (not set),
        "too_short" (not saved), "unchanged" (nothing to do) or "saved" (new hash saved, every
        session ended and the lock-out cleared)."""
        if not password:
            return "none"
        if len(password) < MIN_LENGTH:
            return "too_short"
        with self._mutex:
            if self.has_password():
                if self._matches(password, "applied.json"):
                    return "unchanged"
                if self._matches(password):  # an install from before this record existed
                    self._store_hash("applied.json", password)
                    return "unchanged"
            self._replace(password)
            self._store_hash("applied.json", password)
        return "saved"

    def change_password(self, current: str, new: str) -> Attempt:
        """Change the password from the web page. The current one is checked first (a wrong one
        counts towards the lock-out). On success the new hash is saved and every session ends,
        this one too (kind "ok"); the setting's record is left alone."""
        result = self.attempt(current, new_session=False)
        if result.kind == "ok":
            with self._mutex:
                self._replace(new)
        return result

    # --- sign in and the lock-out -------------------------------------------------------------

    def locked_until(self) -> float:
        """When the lock-out ends, or 0 when the login is open."""
        until = float(self._read("lockout.json").get("locked_until", 0) or 0)
        return until if until > self.now() else 0.0

    def attempt(self, password: str, *, new_session: bool = True) -> Attempt:
        """Check a password. Wrong ones count towards the lock-out. With `new_session` False
        (the recovery kit page) a right one only returns kind "ok", with no new session."""
        with self._mutex:
            if not self.has_password():
                return Attempt("no_password")
            now = self.now()
            lock = self._read("lockout.json")
            until = float(lock.get("locked_until", 0) or 0)
            if until > now:
                return Attempt("locked", until=until)  # even the right password is refused
            if self._matches(password):
                self._write("lockout.json", {"fails": 0, "locked_until": 0})
                return Attempt("ok", token=self._new_session(now) if new_session else "")
            fails = (int(lock.get("fails", 0) or 0) if until == 0 else 0) + 1
            if fails >= MAX_FAILS:
                until = now + self.lockout_seconds
                self._write("lockout.json", {"fails": 0, "locked_until": until})
                return Attempt("locked", until=until)
            self._write("lockout.json", {"fails": fails, "locked_until": 0})
            return Attempt("wrong")

    # --- sessions -----------------------------------------------------------------------------

    def _live(self, sessions: dict, now: float) -> dict:
        return {
            sha: s
            for sha, s in sessions.items()
            if isinstance(s, dict)
            and now - float(s.get("last", 0)) < IDLE_SECONDS
            and now - float(s.get("created", 0)) < TOTAL_SECONDS
        }

    def _new_session(self, now: float) -> str:
        token = secrets.token_urlsafe(32)
        sessions = self._live(self._read("sessions.json"), now)
        while len(sessions) >= MAX_SESSIONS:
            del sessions[min(sessions, key=lambda k: sessions[k]["last"])]
        sessions[_sha(token)] = {
            "created": now,
            "last": now,
            "csrf": secrets.token_urlsafe(24),
        }
        self._write("sessions.json", sessions)
        return token

    def session(self, token: str, *, touch: bool = True) -> Session | None:
        """The live session for a cookie token (and note that it was used, unless `touch` is
        False: the remote screen asks that way whether the session still lives), or None."""
        if not token or len(token) > 200:
            return None
        sha = _sha(token)
        with self._mutex:
            now = self.now()
            all_sessions = self._read("sessions.json")
            live = self._live(all_sessions, now)
            found = live.get(sha)
            if found is None:
                if len(live) != len(all_sessions):
                    self._write("sessions.json", live)
                return None
            stale = touch and now - float(found["last"]) >= TOUCH_EVERY_SECONDS
            if stale:
                found["last"] = now
            if stale or len(live) != len(all_sessions):
                self._write("sessions.json", live)
            return Session(sha, str(found.get("csrf", "")))

    def end(self, token: str) -> None:
        with self._mutex:
            sessions = self._read("sessions.json")
            if sessions.pop(_sha(token), None) is not None:
                self._write("sessions.json", sessions)


def form_token_ok(session: Session, sent: str) -> bool:
    return bool(session.csrf) and hmac.compare_digest(
        session.csrf.encode("utf-8"), sent.encode("utf-8", "surrogateescape")
    )
