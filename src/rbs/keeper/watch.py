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
from dataclasses import dataclass
from pathlib import Path

from rbs import state as st
from rbs.keeper import render


def log(message: str) -> None:
    print(f"keeper: {message}", flush=True)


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
    ) -> None:
        self.host, self.port, self.userspace, self.t = host, port, userspace, timing
        self.handshake, self.lookup = handshake, lookup
        self.set_endpoint, self.reapply, self.restart = set_endpoint, reapply, restart
        self.say = say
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

    def refresh(self, now: float, *, force: bool) -> None:
        """Look the Sender's name up and point the peer at the answer. On a failed lookup the
        last good address stays in use. `force` sets it even when it has not changed."""
        self.last_refresh = now
        address = self.lookup(self.host)
        if address is None:
            if not self.dns_failed:
                self.dns_failed = True
                self.say("The Sender's name could not be looked up; using its last address.")
            if self.last_address is None:
                return
            address = self.last_address
        else:
            self.dns_failed = False
            if address != self.last_address:
                force = True
        if force and self.set_endpoint(with_port(address, self.port)):
            self.last_address = address

    # --- one look at the tunnel ----------------------------------------------------------

    def step(self, now: float) -> None:
        shake = self.handshake()
        dead = shake is None
        last_contact = max(shake or 0, self.started)
        if not dead and now - last_contact < self.t.healthy:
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
        self._recover(now, dead)
        self.next_round = now + self.backoff
        self.backoff = min(self.backoff * 2, self.t.backoff_max)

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


def run_worker(
    directory: Path,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
    once: bool = False,
) -> None:
    """The worker: check the tunnel for ever. A failure in one check is logged and the next
    check carries on."""
    from rbs.keeper import start

    state = st.load(directory)
    userspace = os.environ.get("RBS_WG_USERSPACE") == "1"
    speed = render.parse_speed(os.environ.get("MAX_TRANSFER_SPEED_MBPS"))
    timing = Timing.from_env()
    watcher = Watcher(
        state.host,
        state.endpoint.rpartition(":")[2],
        userspace=userspace,
        timing=timing,
        now=clock(),
        lookup=lambda host: resolve(host, timing.dns_timeout),
        set_endpoint=lambda target: start.set_endpoint_to(state, target) == 0,
        reapply=lambda: start.wireguard_configure(
            state, st.load_private_key(directory), st.load_preshared_key(directory)
        ),
        restart=lambda: start.restart_tunnel(state, directory, speed),
    )
    failed_at = float("-inf")
    while True:
        try:
            watcher.step(clock())
        except Exception as exc:  # the watcher must keep going, whatever happens
            now = clock()
            if now - failed_at >= timing.log_gap:
                failed_at = now
                log(f"The tunnel check hit a problem and will try again ({type(exc).__name__}).")
        if once:
            return
        sleep(timing.check)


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
