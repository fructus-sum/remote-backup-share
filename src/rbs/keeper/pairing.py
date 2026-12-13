"""The Keeper's pairing step, run when `RBS_PAIRING_CODE` is set (replaces a normal start).

Order: read the code, bring up the tunnel with its one-time keys, make the new keys here
(WireGuard, the names-service key, the SSH host key), call the Sender's `/pair/start`, save the
new state and switch to the new keys, run the Keeper's tests, send them to the Sender's
`/pair/result` (the Sender then runs its own), and finish.

- Passed: the code's hash is recorded in `/var/lib/rbs/pairing-used`, and the Keeper stops with
  the message `PAIRED` (exit 0).
- Failed: everything made here is deleted (an older pairing, if there was one, is put back),
  the failed step is shown in plain words, and the Keeper stops (exit 2). The code still works
  until it runs out.
- The same code again after it was used: refused (exit 2).
- A different new code: a new pairing. The older state is first copied to `/var/lib/rbs/previous`.

Encryption keys: the Sender's reply carries a fingerprint of its encryption keys; it is saved
in `/var/lib/rbs/key-id`. When this Keeper already holds backups and the saved fingerprint is
another one, the pairing is refused (as a failed test, so both sides roll back) unless
`RBS_START_NEW_HISTORY=1` is set: then the jobs made for the old keys' folders are taken out
of the settings (their backups stay untouched in /backups) and the new keys' folders get new
jobs. A Keeper with no saved fingerprint is let
through (it cannot be told) and records the new one.

The tests are on the permanent keys. The Keeper's firewall lets every connection out to the
Sender during pairing, so the Sender's own firewall is what the "only the share answers" test
probes. Port 7480 (the pairing port) is left out of that test: it is open to this Keeper until
the result is sent, and closed straight after.

The marker file the share is read for is `gocryptfs.diriv`: the encrypted view always shows it
in its top folder (16 bytes), even when the Sender's folder is empty, so it needs nothing placed
by the Sender.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from rbs import folderlist as fl
from rbs import logs, proc
from rbs import pairing_code as pc
from rbs import state as st
from rbs.keeper import commands, endpoint, folders, render, start

USED_FILE = "pairing-used"
PREVIOUS = "previous"
PAIRING_PORT = 7480
MARKER = "gocryptfs.diriv"
TEST_MOUNT = Path("/mnt/rbs-pairing-test")
PROBE_PORTS = (22, 23, 80, 139, 443, 3389, 8080, 8091, 9999)

PAIRED = "Paired. Remove the pairing settings and start the container again."
PAIRED_NEW_HISTORY_SETTING = (
    " Remove RBS_START_NEW_HISTORY as well, so a later pairing does not start another new history."
)
PAIRED_NEW_HISTORY = (
    "New backups start fresh in their own folders. The older backups are kept in '/backups' "
    "until you remove them."
)
DIFFERENT_KEYS = (
    "This Sender's encryption keys are different from the ones the backups here were made with. "
    "If your friend has their recovery kit, they should rebuild their Sender with it. "
    "To start a new backup history instead (the old one is kept), add RBS_START_NEW_HISTORY=1 "
    "and pair again."
)
NEW_FOLDER_FAILED = "The Keeper could not set up a new backup folder."
KEY_ID_FILE = "key-id"
BACKUPS_ROOT = Path("/backups")
_KEY_ID = re.compile(r"^[0-9a-f]{16}$")
ALREADY_USED = (
    "This pairing code has already been used. Remove it from the container settings "
    "and start again."
)
FAILED = (
    "Pairing did not finish. Nothing was kept on this Keeper. You can start the container "
    "again with the same code until it runs out."
)


class Failed(Exception):
    """A pairing step failed. The message is plain language."""


def log(message: str) -> None:
    logs.log("keeper", message)


# --- the saved record of used codes -----------------------------------------------------------


def code_hash(text: str) -> str:
    return hashlib.sha256("".join(text.split()).encode("utf-8")).hexdigest()


def is_used(directory: Path, text: str) -> bool:
    try:
        used = (directory / USED_FILE).read_text(encoding="utf-8").split()
    except OSError:
        return False
    return code_hash(text) in used


def record_used(directory: Path, text: str) -> None:
    path = directory / USED_FILE
    try:
        before = path.read_text(encoding="utf-8")
    except OSError:
        before = ""
    st.write_atomic(path, before + code_hash(text) + "\n")


# --- the older state --------------------------------------------------------------------------

_STATE_FILES = (
    "keeper.json",
    "smb.credentials",
    "mount-mode",
    KEY_ID_FILE,
    folders.SEED,
    endpoint.FILE,
    commands.FILE,
)


def backup_previous(directory: Path, names_key: Path) -> None:
    """Copy the saved pairing (and the names-service key) to `previous/`, replacing any
    older copy."""
    dest = directory / PREVIOUS
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(mode=0o700, parents=True)
    for name in _STATE_FILES:
        if (directory / name).is_file():
            shutil.copy2(directory / name, dest / name)
    if (directory / "wg").is_dir():
        shutil.copytree(directory / "wg", dest / "wg")
    if names_key.is_file():
        shutil.copy2(names_key, dest / "names-endpoint.key")


def clear_state(directory: Path) -> None:
    for name in _STATE_FILES:
        (directory / name).unlink(missing_ok=True)
    shutil.rmtree(directory / "wg", ignore_errors=True)


def restore_previous(directory: Path, names_key: Path) -> None:
    src = directory / PREVIOUS
    clear_state(directory)
    for name in _STATE_FILES:
        if (src / name).is_file():
            shutil.copy2(src / name, directory / name)
    if (src / "wg").is_dir():
        shutil.copytree(src / "wg", directory / "wg")
    if (src / "names-endpoint.key").is_file():
        shutil.copy2(src / "names-endpoint.key", names_key)
        try:
            shutil.chown(names_key, "root", "backup-controller")
        except (LookupError, OSError):
            pass


_LISTEN = re.compile(r"(^names_endpoint:\n(?:[ \t]+[^\n]*\n)*?[ \t]+listen:[ \t]*)[^\n]+", re.M)


def set_names_listen(text: str, addr: str) -> str:
    """Point the names service at this Keeper's tunnel address in Backup Controller's settings."""
    new, count = _LISTEN.subn(lambda m: m.group(1) + json.dumps(addr), text, count=1)
    if count != 1:
        raise st.StateError("The backup settings have no file-names section to update.")
    return new


def load_config(text: str) -> dict:
    config = yaml.safe_load(text)
    if not isinstance(config, dict):
        raise st.StateError("The backup settings could not be read.")
    return config


def backup_folders(config_text: str) -> list[str]:
    """The backup folders (under /backups) the settings give the jobs."""
    jobs = load_config(config_text).get("jobs")
    if not isinstance(jobs, dict):
        return []
    return [
        j["destination"]
        for j in jobs.values()
        if isinstance(j, dict) and isinstance(j.get("destination"), str) and j["destination"]
    ]


def holds_backups(config_text: str, root: Path | None = None) -> bool:
    """True when any backup job's folder holds a backup (a snapshot, a partly copied first
    one, or a mirror copy; an empty `snapshots` folder is not one). Each job is looked at on its
    own. This fails safe: only a folder that does not exist counts as no backups; a folder or
    settings that cannot be read count as holding backups, so new keys are never taken by
    mistake."""
    try:
        names = backup_folders(config_text)
    except (st.StateError, yaml.YAMLError):
        return True
    base = root or BACKUPS_ROOT
    for name in names:
        try:
            entries = list((base / name).iterdir())
        except FileNotFoundError:
            continue  # no such folder yet: nothing to protect for this job
        except OSError:
            return True
        for entry in entries:
            if entry.name != "snapshots":
                return True  # a mirror copy
            try:
                if any(entry.iterdir()):
                    return True
            except FileNotFoundError:
                continue
            except OSError:
                return True
    return False


def start_new_history(config_text: str) -> str:
    """The settings for a new backup history: the jobs made for the old keys' folders are taken
    out (their backups stay in /backups, untouched) and the place holder job is put back. The
    new keys give the folders new encrypted names, so the Keeper makes new jobs and new folders
    for them at its next start."""
    config = load_config(config_text)
    jobs = config.get("jobs")
    kept = {
        k: v
        for k, v in (jobs.items() if isinstance(jobs, dict) else [])
        if not k.startswith(fl.JOB_PREFIX) and k != folders.OLD_JOB
    }
    config["jobs"] = {folders.OLD_JOB: folders.placeholder(), **kept}
    return folders.dump(config)


def keys_verdict(old: str, new: str, has_backups: bool, new_history: bool) -> str:
    """ "ok", "new" (go ahead, with a new backup folder) or "refuse"."""
    if not old or not new or old == new or not has_backups:
        return "ok"
    return "new" if new_history else "refuse"


def read_key_id(directory: Path) -> str:
    try:
        value = (directory / KEY_ID_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return value if _KEY_ID.match(value) else ""


# --- talking to the Sender --------------------------------------------------------------------


def post(url: str, payload: dict, timeout: float) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:  # noqa: S310
            return json.loads(reply.read(100_000))
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read(10_000)).get("error")
        except (ValueError, AttributeError):
            message = None
        raise Failed(
            message if isinstance(message, str) else "The Sender refused the request."
        ) from None
    except (OSError, ValueError) as exc:
        raise Failed(NO_ANSWER) from exc


NO_ANSWER = "The Sender's pairing service did not answer."
RESULT_TRIES = 3


def post_result(
    url: str, payload: dict, post_fn: Callable[[str, dict, float], dict] | None = None
) -> dict:
    """Send the final result. When the Sender does not answer (its answer may have been lost,
    and it accepts a repeat), try again, up to three tries in all. Any other refusal is final."""
    send = post_fn or post
    for attempt in range(RESULT_TRIES):
        try:
            return send(url, payload, 90)
        except Failed as exc:
            if str(exc) != NO_ANSWER or attempt == RESULT_TRIES - 1:
                raise
            log("The Sender did not answer; trying again.")
    raise AssertionError("unreachable")  # pragma: no cover


# --- the Keeper's tests -----------------------------------------------------------------------


def share_is_read_only(mounts: str = "") -> bool:
    mounts = mounts or Path("/proc/mounts").read_text(encoding="utf-8")
    for line in mounts.splitlines():
        parts = line.split()
        if len(parts) > 3 and parts[1] == render.SOURCE_DIR and parts[2] == "cifs":
            return "ro" in parts[3].split(",")
    return False


def open_ports(addr: str, ports: tuple[int, ...] = PROBE_PORTS, seconds: float = 2.0) -> list[int]:
    """The ports on `addr` that accept a connection."""

    def probe(port: int) -> int | None:
        try:
            with socket.create_connection((addr, port), timeout=seconds):
                return port
        except OSError:
            return None

    with ThreadPoolExecutor(max_workers=len(ports)) as pool:
        return [p for p in pool.map(probe, ports) if p is not None]


def write_is_refused(state: st.KeeperState, directory: Path, runner: Callable = proc.run) -> bool:
    """Mount the share a second time, asking for write access, and try to write: the Sender
    itself must refuse (the first mount is read-only on this side whatever the Sender says)."""
    TEST_MOUNT.mkdir(parents=True, exist_ok=True)
    mounted = (
        runner(
            [
                "mount", "-t", "cifs", f"//{state.sender_addr}/{state.share}", str(TEST_MOUNT),
                "-o", f"rw,soft,vers=3.1.1,credentials={directory / 'smb.credentials'}",
            ],
            check=False,
        )
        == 0
    )  # fmt: skip
    if not mounted:
        return False
    try:
        target = TEST_MOUNT / ".rbs-write-test"
        try:
            with open(target, "x", encoding="utf-8") as fh:
                fh.write("test")
        except OSError:
            return True
        target.unlink(missing_ok=True)
        return False
    finally:
        runner(["umount", "-l", str(TEST_MOUNT)], check=False)


# --- the pairing ------------------------------------------------------------------------------


class Pairing:
    def __init__(self, directory: Path, code: pc.Code, userspace: bool):
        self.directory = directory
        self.edit = folders.backup_controller_edit  # a test can replace it
        self.code = code
        self.userspace = userspace
        self.had_previous = st.has_state(directory)
        self.created_config = False
        self.had_names_key = start.NAMES_KEY.exists()
        self.helpers: list[subprocess.Popen] = []
        self.sshd_started = False
        self.base = f"http://{code.sender_addr}:{PAIRING_PORT}"
        self.new_history_wanted = os.environ.get("RBS_START_NEW_HISTORY") == "1"
        self.old_key_id = read_key_id(directory)
        self.sender_key_id = ""
        self.config_before: str | None = None  # the settings before the folder was changed
        self.new_history_done = False

    def _provisional(self) -> st.KeeperState:
        # Only the tunnel fields matter until the Sender has answered.
        return st.KeeperState(
            endpoint=self.code.endpoint,
            sender_pub=self.code.sender_pub,
            sender_addr=self.code.sender_addr,
            keeper_addr=self.code.keeper_addr,
            share="pairing",
            smb_user="pairing",
            remote_screen_key="ssh-ed25519 AAAA",
        )

    def go(self) -> None:
        d, code = self.directory, self.code
        if self.had_previous:
            backup_previous(d, start.NAMES_KEY)
            log(f"The older pairing was copied to {d / PREVIOUS}.")
        start.prepare_folders()
        log("Pairing: starting the private tunnel with the one-time code.")
        provisional = self._provisional()
        start.wireguard_up(
            provisional, d, self.userspace, keys=(code.bootstrap_key, code.bootstrap_psk)
        )
        start.apply_firewall(provisional, pairing=True)
        log(f"Pairing: waiting for the Sender at {code.endpoint} to answer.")
        if not start.wait_for_handshake(25):
            raise Failed(
                "The Sender did not answer. The code may have been used already or run out, "
                "or the Sender's address and port cannot be reached from here."
            )
        log("Pairing: the Sender answered. Asking it to set this Keeper up.")
        private = proc.wg_genkey()
        names_key = self._make_names_key(provisional)
        reply = post(
            f"{self.base}/pair/start",
            {
                "token": code.token,
                "wg_public": proc.wg_pubkey(private),
                "ssh_host_key": start.ensure_host_key(),
                "names_key": names_key,
            },
            20,
        )
        try:
            state = st.KeeperState(
                endpoint=code.endpoint,
                sender_pub=code.sender_pub,
                sender_addr=code.sender_addr,
                keeper_addr=code.keeper_addr,
                share=reply["share"],
                smb_user=reply["smb_user"],
                remote_screen_key=reply["remote_screen_key"],
            )
            key_id = reply.get("key_id", "")
            if key_id and not (isinstance(key_id, str) and _KEY_ID.match(key_id)):
                raise st.StateError("The Sender's answer was not usable.")
            st.save(state, private, reply["preshared_key"], reply["smb_password"], d)
            (d / endpoint.FILE).unlink(missing_ok=True)
            (d / commands.FILE).unlink(missing_ok=True)
            self.sender_key_id = key_id
            seed = reply.get("folders")
            if isinstance(seed, dict):
                st.write_atomic(d / folders.SEED, json.dumps(seed))
            if key_id:
                st.write_atomic(d / KEY_ID_FILE, key_id + "\n")
            else:
                (d / KEY_ID_FILE).unlink(missing_ok=True)
        except (KeyError, TypeError, st.StateError) as exc:
            raise Failed("The Sender's answer was not usable.") from exc
        log("Pairing: the Sender set this Keeper up.")
        start.wireguard_configure(state, private, reply["preshared_key"])
        log("Pairing: new keys saved. Testing everything on them.")
        start.start_sshd(state)
        self.sshd_started = True
        self.helpers.append(subprocess.Popen(["backupctl", "names-endpoint", "serve"]))
        results, failed = self.tests(state)
        log("Pairing: all the Keeper's tests passed." if not failed else f"Pairing: {failed}")
        log("Pairing: sending the test results to the Sender.")
        mode = (d / start.MOUNT_MODE).read_text().strip() if (d / start.MOUNT_MODE).exists() else ""
        answer = post_result(
            f"{self.base}/pair/result",
            {
                "token": code.token,
                "ok": failed is None,
                "step": failed or "",
                "posix": mode == "posix",
                "results": results,
            },
        )
        if failed:
            raise Failed(failed)
        if answer.get("ok") is not True:
            step = answer.get("step")
            raise Failed(step if isinstance(step, str) and step else "The Sender's tests failed.")
        log("Pairing: the Sender's tests passed too.")

    def _make_names_key(self, provisional: st.KeeperState) -> str:
        if start.BC_CONFIG.exists():
            text = start.BC_CONFIG.read_text(encoding="utf-8")
            new = set_names_listen(text, provisional.keeper_addr)
            if new != text:
                st.write_atomic(start.BC_CONFIG, new, 0o640)
                proc.run(["chown", "root:backup-controller", str(start.BC_CONFIG)])
        else:
            start.write_first_config(provisional)
            self.created_config = True
        start.NAMES_KEY.unlink(missing_ok=True)
        proc.run(["backupctl", "names-endpoint", "new-key"])
        return start.NAMES_KEY.read_text(encoding="utf-8").strip()

    def tests(self, state: st.KeeperState) -> tuple[dict[str, bool], str | None]:
        """Run the Keeper's tests in order. Returns each result and the first failure's
        message (None when all passed)."""
        results: dict[str, bool] = {}

        def step(name: str, ok: bool, message: str) -> str | None:
            results[name] = ok
            log(f"Pairing test, {pc.check_words(name)}: {'passed' if ok else 'FAILED. ' + message}")
            return None if ok else message

        d = self.directory
        failed = step(
            "handshake",
            start.wait_for_handshake(30),
            "The private tunnel did not start with the new keys.",
        )
        if not failed:
            failed = step("same_keys", *self._check_keys())
        if not failed:
            mounted = start.mount_share(state, d, attempts=3, delay=4)
            failed = step(
                "share_mounts",
                mounted,
                "The Sender's share could not be opened with the new login.",
            )
        if not failed:
            failed = step("share_read_only", share_is_read_only(), "The share is not read-only.")
        if not failed:
            try:
                data = (Path(render.SOURCE_DIR) / MARKER).read_bytes()
                ok = len(data) == 16
            except OSError:
                ok = False
            failed = step(
                "marker_file", ok, "The Keeper could not read the test file on the share."
            )
        if not failed:
            failed = step(
                "write_refused",
                write_is_refused(state, d),
                "The share allowed a file to be written. It must be read-only.",
            )
        if not failed:
            extra = open_ports(state.sender_addr)
            failed = step(
                "only_share_answers",
                not extra,
                "The Sender answers on a port other than the file share.",
            )
        return results, failed

    def _check_keys(self) -> tuple[bool, str]:
        """The test of the encryption keys (and the new backup folder, when asked for)."""
        old, new = self.old_key_id, self.sender_key_id
        if not old or not new or old == new:
            return True, ""
        try:
            raw = start.BC_CONFIG.read_bytes()
            text = raw.decode("utf-8")
            verdict = keys_verdict(old, new, holds_backups(text), self.new_history_wanted)
            if verdict == "new":
                self.config_before = text
                fresh = yaml.safe_load(start_new_history(text))

                def change(target: dict) -> None:
                    target.clear()
                    target.update(fresh)

                # the same careful way of saving as the folder check: under Backup Controller's
                # lock, and refused if the settings changed since they were read
                self.edit(start.BC_CONFIG, change, proc.run, hashlib.sha256(raw).hexdigest())
                self.new_history_done = True
        except (OSError, UnicodeDecodeError, st.StateError, yaml.YAMLError, folders.EditRefused):
            return False, NEW_FOLDER_FAILED
        if verdict == "refuse":
            return False, DIFFERENT_KEYS
        return True, ""

    def stop_helpers(self) -> None:
        subprocess.run(["umount", "-l", render.SOURCE_DIR], check=False, capture_output=True)
        for child in self.helpers:
            child.terminate()
        for child in self.helpers:
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill()
        if self.sshd_started:
            subprocess.run(["pkill", "-F", "/run/rbs-sshd.pid"], check=False, capture_output=True)

    def undo(self) -> None:
        """Delete what this attempt made; put the older pairing back if there was one."""
        d = self.directory
        clear_state(d)
        if self.created_config:
            start.BC_CONFIG.unlink(missing_ok=True)
        elif self.config_before is not None:
            st.write_atomic(start.BC_CONFIG, self.config_before, 0o640)
            proc.run(["chown", "root:backup-controller", str(start.BC_CONFIG)])
        if self.had_previous:
            restore_previous(d, start.NAMES_KEY)
        elif not self.had_names_key:
            start.NAMES_KEY.unlink(missing_ok=True)


def run(directory: Path, text: str, now: Callable[[], float] = time.time) -> int:
    if is_used(directory, text):
        print(ALREADY_USED)
        return 2
    try:
        code = pc.decode(text, now())
    except pc.CodeError as exc:
        print(str(exc))
        return 2
    attempt = Pairing(directory, code, os.environ.get("RBS_WG_USERSPACE") == "1")
    try:
        attempt.go()
    except (Failed, st.StateError) as exc:
        attempt.stop_helpers()
        attempt.undo()
        log(f"Pairing failed: {exc}")
        print(FAILED)
        return 2
    except BaseException:
        attempt.stop_helpers()
        attempt.undo()
        raise
    attempt.stop_helpers()
    record_used(directory, text)
    if attempt.new_history_done:
        print(PAIRED_NEW_HISTORY)
    print(PAIRED + (PAIRED_NEW_HISTORY_SETTING if attempt.new_history_wanted else ""))
    return 0
