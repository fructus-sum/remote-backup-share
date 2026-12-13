"""Small helpers shared by the Keeper and the Sender: run a program, make the WireGuard
interface (kernel module or the built-in fallback), make WireGuard keys."""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from rbs.state import StateError

WG_SOCKET = Path("/var/run/wireguard/wg0.sock")
LAST_SAID = ""  # the first line the last `run_captured` program printed (for one plain log line)


def run(cmd: list[str], *, input_text: str | None = None, check: bool = True) -> int:
    proc = subprocess.run(cmd, input=input_text, text=True, check=False)
    if check:
        check_exit(cmd, proc.returncode)
    return proc.returncode


def check_exit(cmd: list[str], returncode: int, detail: str = "") -> None:
    if returncode != 0:
        said = f" It said: {detail}" if detail else ""
        raise StateError(f"A start-up step failed ({cmd[0]}, exit {returncode}).{said}")


def first_line(text: str) -> str:
    """The first non-empty line of a program's output (for one plain line in the log)."""
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def run_captured(cmd: list[str], *, input_text: str | None = None, check: bool = True) -> int:
    """Like `run`, but the program's own output is kept out of the log. When it fails, the
    error carries the program's first line."""
    proc = subprocess.run(cmd, input=input_text, text=True, capture_output=True, check=False)
    global LAST_SAID
    LAST_SAID = first_line(proc.stderr or proc.stdout)
    if check:
        check_exit(cmd, proc.returncode, LAST_SAID)
    return proc.returncode


def run_quiet(cmd: list[str]) -> tuple[int, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return proc.returncode, proc.stderr.strip() or proc.stdout.strip()


def wg_interface_create(userspace: bool, log: Callable[[str], None], runner: Callable = run) -> str:
    """Create `wg0` with the kernel module when the host has it, otherwise with `wireguard-go`
    (needs /dev/net/tun). Returns "kernel" or "userspace"."""
    if (
        not userspace
        and runner(["ip", "link", "add", "wg0", "type", "wireguard"], check=False) == 0
    ):
        return "kernel"
    log("Using the built-in WireGuard (the host has no WireGuard module, or it was asked for).")
    runner(["wireguard-go", "wg0"])
    for _ in range(50):
        if WG_SOCKET.exists():
            break
        time.sleep(0.1)
    return "userspace"


def _wg_text(args: list[str], input_text: str | None = None) -> str:
    proc = subprocess.run(
        ["wg", *args], input=input_text, text=True, capture_output=True, check=False
    )
    if proc.returncode != 0:
        raise StateError("Could not make a WireGuard key.")
    return proc.stdout.strip()


def wg_genkey() -> str:
    return _wg_text(["genkey"])


def wg_genpsk() -> str:
    return _wg_text(["genpsk"])


def wg_pubkey(private_key: str) -> str:
    return _wg_text(["pubkey"], private_key + "\n")
