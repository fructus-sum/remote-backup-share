"""The Keeper's tunnel watcher: notices a tunnel that has gone quiet and tries to bring it back.

Two processes, both started by the Keeper's start-up and left running next to the backup
program (which takes over the start-up process):

- the supervisor (`watch-tunnel`) does one thing: it runs the worker and starts it again, after
  a short wait, whenever it ends. It never touches WireGuard itself, so there is little in it
  that can fail;
- the worker (`watch-tunnel-worker`) checks the tunnel every 30 seconds and recovers it.

Neither can stop the container or the backup program: they are separate processes and any
failure in them is only logged.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from rbs import logs
from rbs import state as st
from rbs.keeper import endpoint, render

CANDIDATE_SECONDS = 15


def log(message: str) -> None:
    logs.log("keeper", message)


@dataclass(frozen=True)
class Timing:
    """All in seconds. The RBS_TEST_TUNNEL_* settings shorten them for the integration tests."""

    check: float = 30  # how often the tunnel is looked at
    healthy: float = 180  # a handshake younger than this is healthy (keepalive is 25 s)
    refresh: float = 300  # look the Sender's name up again this often while healthy
    reapply: float = 180  # after this long without contact, set the whole peer up again
    backoff_first: float = 30  # wait between recovery rounds, doubling up to backoff_max
    backoff_max: float = 300
    log_gap: float = 300  # one recovery line per step at most this often
    dns_timeout: float = 5  # a name lookup that takes longer counts as failed
    folders: float = 600  # how often the Sender's folder list is looked at (keeper/folders.py)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Timing:
        env = os.environ if env is None else env
        names = {
            "check": "RBS_TEST_TUNNEL_CHECK_SECONDS",
            "healthy": "RBS_TEST_TUNNEL_HEALTHY_SECONDS",
            "refresh": "RBS_TEST_TUNNEL_REFRESH_SECONDS",
            "reapply": "RBS_TEST_TUNNEL_REAPPLY_SECONDS",
            "backoff_first": "RBS_TEST_TUNNEL_BACKOFF_SECONDS",
            "backoff_max": "RBS_TEST_TUNNEL_BACKOFF_MAX_SECONDS",
            "log_gap": "RBS_TEST_TUNNEL_LOG_GAP_SECONDS",
            "folders": "RBS_TEST_FOLDERS_SECONDS",
        }
        values: dict[str, float] = {}
        for field, name in names.items():
            try:
                value = float(env.get(name) or "")
            except ValueError:
                continue
            if value > 0:
                values[field] = value
        return cls(**values)


def resolve(host: str, timeout: float = 5) -> str | None:
    """The address `host` has now, or None when the lookup fails or takes longer than `timeout`."""
    found: list[str] = []

    def lookup() -> None:
        try:
            found.append(str(socket.getaddrinfo(host, None, type=socket.SOCK_DGRAM)[0][4][0]))
        except Exception:  # any failure counts as "not found"; never let the thread die noisily
            pass

    thread = threading.Thread(target=lookup, daemon=True)
    thread.start()
    thread.join(timeout)
    return found[0] if found else None


def with_port(address: str, port: str) -> str:
    """`address:port` the way `wg` wants it (an IPv6 address goes in brackets)."""
    return f"[{address}]:{port}" if ":" in address else f"{address}:{port}"


def handshake_time() -> int | None:
    """When the Sender last answered (seconds since 1970, 0 for never), or None when WireGuard
    does not answer at all."""
    proc = subprocess.run(
        ["wg", "show", "wg0", "latest-handshakes"], capture_output=True, text=True, check=False
    )
    if proc.returncode != 0:
        return None
    parts = proc.stdout.split()
    if len(parts) == 2 and parts[1].isdigit():
        return int(parts[1])
    return 0


def peer_endpoint() -> str | None:
    proc = subprocess.run(
        ["wg", "show", "wg0", "endpoints"], capture_output=True, text=True, check=False
    )
    parts = proc.stdout.split()
    return parts[1] if proc.returncode == 0 and len(parts) == 2 else None


class Watcher:
    """The decisions. Every outside action is passed in, so the tests can fake them.

    Call `step(now)` every `timing.check` seconds."""

    def __init__(
        self,
        host: str,
        port: str,
        *,
        userspace: bool,
        timing: Timing,
        now: float,
        handshake: Callable[[], int | None] = handshake_time,
        lookup: Callable[[str], str | None] = resolve,
        set_endpoint: Callable[[str], bool],
        reapply: Callable[[], None],
        restart: Callable[[], None],
        say: Callable[[str], None] = log,
        addresses: Callable[[], endpoint.Addresses] = endpoint.Addresses,
        promote: Callable[[str], bool] = lambda target: True,
        allowed_address: Callable[[str], bool] = lambda address: True,
        clock: Callable[[], float] | None = None,
        peer_address: Callable[[], str | None] | None = None,
    ) -> None:
        self.host, self.port, self.userspace, self.t = host, port, userspace, timing
        self.handshake, self.lookup = handshake, lookup
        self.set_endpoint, self.reapply, self.restart = set_endpoint, reapply, restart
        self.say = say
        self.addresses, self.promote = addresses, promote
        self.allowed_address, self.clock = allowed_address, clock
        self.peer_address = peer_address
        self.saved = f"{host}:{port}"
        self.checked = False
        self.try_fallback = False
        self.switched_at: float | None = None
        self.started = now
        self.last_address: str | None = None  # the last address that worked as a lookup result
        self.last_refresh = float("-inf")
        self.dns_failed = False
        self.lost_since: float | None = None  # when contact was lost (the last good moment)
        self.detected: float = 0
        self.next_round: float = 0
        self.backoff: float = timing.backoff_first
        self.last_reapply: float = float("-inf")
        self.said: dict[str, float] = {}

    # --- logging -------------------------------------------------------------------------

    def _limited(self, key: str, message: str, now: float) -> None:
        """A recovery line, at most once per `log_gap` for each step."""
        if now - self.said.get(key, float("-inf")) >= self.t.log_gap:
            self.said[key] = now
            self.say(message)

    # --- the name ------------------------------------------------------------------------

    def refresh(self, now: float, *, force: bool) -> bool:
        """Look the Sender's name up and point the peer at the answer. On a failed lookup the
        last good address stays in use. `force` sets it even when it has not changed."""
        self.last_refresh = now
        address = self.lookup(self.host)
        if address is not None and self.checked and not self.allowed_address(address):
            self._limited(
                "address", "The Sender's name points to an address that cannot be used.", now
            )
            address = None
        if address is None:
            if not self.dns_failed:
                self.dns_failed = True
                self.say("The Sender's name could not be looked up; using its last address.")
            if self.last_address is None:
                return False
            address = self.last_address
        else:
            self.dns_failed = False
            if address != self.last_address:
                if self.last_address is not None:
                    self.say("The Sender's address changed. Pointing the tunnel at the new one.")
                force = True
        if force:
            if not self.set_endpoint(with_port(address, self.port)):
                return False
            self.last_address = address
        return True

    # --- one look at the tunnel ----------------------------------------------------------

    def step(self, now: float) -> None:
        shake = self.handshake()
        dead = shake is None
        record = self.addresses()
        if record.checked and not record.override and record.checked != self.saved:
            if self.promote(record.checked):
                self.saved = record.checked
        current = record.effective(self.saved)
        fallback = record.fallback(self.saved)
        last_contact = (shake or self.started) if fallback else max(shake or 0, self.started)
        healthy_for = (
            min(self.t.healthy, CANDIDATE_SECONDS) if fallback and not shake else self.t.healthy
        )
        target = f"{self.host}:{self.port}"
        if self.switched_at is not None and target not in (current, fallback):
            self._try_address(current, current, record, now, shake)
            return
        fresh = now - last_contact < healthy_for
        new_handshake = self.switched_at is None or (shake or 0) > self.switched_at
        promoting = self.switched_at is not None and (
            target != current or record.override == target
        )
        if new_handshake and promoting:
            new_handshake = self.peer_address is None or (
                self.last_address is not None
                and self.peer_address() == with_port(self.last_address, self.port)
            )
        if not dead and fresh and new_handshake:
            if promoting:
                if not self.promote(target):
                    return
                self.saved = target
            elif self.switched_at is None:
                self._select(current, bool(record.override or record.checked == current))
            self.switched_at = None
            self.try_fallback = False
            self._healthy(now)
            return
        if self.lost_since is None:
            self.lost_since = last_contact
            self.detected = now
            self.next_round = now
            self.backoff = self.t.backoff_first
            self.say(
                f"Lost contact with the Sender at {time.strftime('%H:%M', time.localtime(now))}. "
                "Trying again."
            )
        if now < self.next_round:
            return
        if (fallback or self.switched_at is not None) and not (dead and self.userspace):
            target = fallback if fallback and self.try_fallback else current
            self.try_fallback = not self.try_fallback
            self._try_address(target, current, record, now, shake)
            return
        if dead and self.userspace:
            self.switched_at = None
            self.try_fallback = False
        self._select(current, bool(record.override or record.checked == current))
        self._recover(now, dead)
        self.next_round = now + self.backoff
        self.backoff = min(self.backoff * 2, self.t.backoff_max)

    def _select(self, target: str, checked: bool) -> None:
        host, _, port = target.rpartition(":")
        if (host, port) != (self.host, self.port):
            self.last_address = None
            self.last_refresh = float("-inf")
            self.dns_failed = False
        self.host, self.port, self.checked = host, port, checked

    def _try_address(
        self, target: str, current: str, record: endpoint.Addresses, now: float, shake: int | None
    ) -> None:
        before = (self.host, self.port, self.checked, self.last_address)
        self._select(target, target != self.saved or record.checked == target or target != current)
        if (
            target == current
            and now - self.detected >= self.t.reapply
            and (now - self.last_reapply >= self.t.reapply)
        ):
            self._limited("reapply", "Still no contact. Setting the tunnel up again.", now)
            self.reapply()
            self.last_reapply = now
            self.switched_at = now
            before = (self.host, self.port, self.checked, self.last_address)
        if self.refresh(now, force=True):
            switched = self.clock() if self.clock else now
            self.switched_at = max(switched, shake or 0)
        else:
            self.host, self.port, self.checked, self.last_address = before
        self.next_round = (self.clock() if self.clock else now) + CANDIDATE_SECONDS

    def _healthy(self, now: float) -> None:
        if self.lost_since is not None:
            minutes = max(1, round((now - self.lost_since) / 60))
            unit = "minute" if minutes == 1 else "minutes"
            self.say(f"Back in contact with the Sender after {minutes} {unit}.")
            self.lost_since = None
            self.said.clear()
        if now - self.last_refresh >= self.t.refresh:
            self.refresh(now, force=False)

    def _recover(self, now: float, dead: bool) -> None:
        if dead and self.userspace:
            self._limited("restart", "The built-in WireGuard had stopped. Starting it again.", now)
            self.restart()
            self.last_reapply = now
            return
        self.refresh(now, force=True)  # (a) look the name up again and set the address
        self._limited("lookup", "Looking up the Sender's address again.", now)
        if now - self.detected >= self.t.reapply and now - self.last_reapply >= self.t.reapply:
            self._limited("reapply", "Still no contact. Setting the tunnel up again.", now)
            self.reapply()  # (b)
            self.last_reapply = now
            self.refresh(now, force=True)  # setconf cleared the address


# --- the processes --------------------------------------------------------------------------


def lift_email_hold() -> None:
    from backup_controller.core.events import emit
    from backup_controller.core.freeze import clear_freeze, global_freeze

    from rbs.keeper import start

    freeze = global_freeze()
    if freeze is None or freeze.reason != start.EMAIL_FREEZE_REASON:
        return
    if start.email_confirmed() and clear_freeze("global"):
        try:
            emit("freeze_cleared", scope="global")
        finally:
            child = subprocess.Popen([render.BACKUPCTL, "run"], stdin=subprocess.DEVNULL)
            threading.Thread(target=child.wait, daemon=True).start()
            log("Email confirmed. The backup hold was lifted and a backup cycle started.")


def run_worker(
    directory: Path,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
    once: bool = False,
) -> None:
    """The worker: check the tunnel for ever. A failure in one check is logged and the next
    check carries on."""
    from rbs.keeper import folders, start

    state = st.load(directory)
    userspace = os.environ.get("RBS_WG_USERSPACE") == "1"
    speed = render.parse_speed(os.environ.get("MAX_TRANSFER_SPEED_MBPS"))
    timing = Timing.from_env()

    def restart() -> None:
        record = endpoint.load(directory)
        current = record.effective(watcher.saved)
        start.restart_tunnel(
            replace(state, endpoint=current),
            directory,
            speed,
            address_record=record if record.override or record.checked == current else None,
        )

    watcher = Watcher(
        state.host,
        state.endpoint.rpartition(":")[2],
        userspace=userspace,
        timing=timing,
        now=clock(),
        lookup=lambda host: resolve(host, timing.dns_timeout),
        set_endpoint=lambda target: start.set_endpoint_to(state, target) == 0,
        reapply=lambda: start.wireguard_configure(
            state,
            st.load_private_key(directory),
            st.load_preshared_key(directory),
            point_at_sender=False,
        ),
        restart=restart,
        addresses=lambda: endpoint.load(directory),
        promote=lambda target: endpoint.promote(directory, target),
        allowed_address=lambda address: endpoint.resolved_allowed(
            address, state, endpoint.load(directory)
        ),
        clock=clock,
        peer_address=peer_endpoint,
    )
    failed_at = float("-inf")
    maintenance_failed_at = float("-inf")
    while True:
        try:
            watcher.step(clock())
        except Exception as exc:  # the watcher must keep going, whatever happens
            now = clock()
            if now - failed_at >= timing.log_gap:
                failed_at = now
                log(f"The tunnel check hit a problem and will try again ({type(exc).__name__}).")
        try:
            lift_email_hold()
            folders.sync_sender(directory, state)
        except Exception as exc:
            now = clock()
            if now - maintenance_failed_at >= timing.log_gap:
                maintenance_failed_at = now
                log(f"The Keeper check hit a problem and will try again ({type(exc).__name__}).")
        if once:
            return
        wait = watcher.next_round - clock() if watcher.lost_since is not None else timing.check
        sleep(min(timing.check, wait) if wait > 0 else timing.check)


def supervise_worker(
    *,
    start: Callable[[], subprocess.Popen] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    rounds: int | None = None,
    worker: str = "watch-tunnel-worker",
    what: str = "tunnel",
) -> None:
    """The supervisor: run the worker, and start it again (after 5 seconds, and up to a
    minute when it keeps failing quickly) whenever it ends. Also used for the folder-list
    watcher (`worker="watch-folders-worker"`)."""

    def launch() -> subprocess.Popen:
        return subprocess.Popen([sys.executable, "-m", "rbs.keeper", worker])

    start = start or launch
    wait = 5.0
    count = 0
    while rounds is None or count < rounds:
        count += 1
        began = clock()
        try:
            code = start().wait()
            log(f"The {what} watcher stopped (exit {code}). Starting it again.")
        except OSError:
            log(f"The {what} watcher could not be started. Trying again.")
        wait = 5.0 if clock() - began > 60 else min(wait * 2, 60.0)
        sleep(wait)
