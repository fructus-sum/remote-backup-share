"""The Keeper's start-up. Runs under tini and ends by becoming `backupctl container run`.

Order (see the design): checks, WireGuard, firewall, SMB mount, size limit, sshd, then BC.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from rbs import state as st
from rbs.keeper import render

NOT_PAIRED = (
    "This Keeper is not paired yet. Add the pairing code from your friend's Sender "
    "to the container settings and start it again."
)
PAIRING_NOT_BUILT = "Pairing is not built yet."
ENDPOINT_REFRESH_SECONDS = 300
BC_CONFIG = Path("/etc/backup-controller/config.yaml")
NAMES_KEY = Path("/etc/backup-controller/names-endpoint.key")


def log(message: str) -> None:
    print(f"keeper: {message}", flush=True)


def run(cmd: list[str], *, input_text: str | None = None, check: bool = True) -> int:
    proc = subprocess.run(cmd, input=input_text, text=True, check=False)
    if check and proc.returncode != 0:
        raise st.StateError(f"A start-up step failed ({cmd[0]}, exit {proc.returncode}).")
    return proc.returncode


def prepare_folders() -> None:
    def install(mode: str, owner: str, path: str) -> None:
        run(
            [
                "install",
                "-d",
                "-m",
                mode,
                "-o",
                owner.split(":")[0],
                "-g",
                owner.split(":")[1],
                path,
            ]
        )

    install("0710", "root:backup-controller", "/etc/backup-controller")
    install("0710", "backup-controller:backup-readers", "/var/lib/backup-controller")
    install("0710", "backup-controller:backup-readers", "/var/log/backup-controller")
    install("0750", "backup-controller:backup-controller", "/backups")
    for sub in ("state", "freezes", "incidents", "approvals", "cleanup-plans"):
        install("0700", "backup-controller:backup-controller", f"/var/lib/backup-controller/{sub}")
    install("0750", "root:backup-controller", "/mnt/sources")
    install("0755", "root:root", render.SOURCE_DIR)
    Path("/run/sshd").mkdir(mode=0o755, exist_ok=True)


def wireguard_up(
    state: st.KeeperState, directory: Path, userspace: bool, runner: Callable = run
) -> str:
    """Bring up wg0. Returns "kernel" or "userspace"."""
    mode = "userspace"
    if (
        not userspace
        and runner(["ip", "link", "add", "wg0", "type", "wireguard"], check=False) == 0
    ):
        mode = "kernel"
    if mode == "userspace":
        log("Using the built-in WireGuard (the host has no WireGuard module, or it was asked for).")
        runner(["wireguard-go", "wg0"])
        for _ in range(50):
            if Path("/var/run/wireguard/wg0.sock").exists():
                break
            time.sleep(0.1)
    conf = render.render_wg_conf(
        state, st.load_private_key(directory), st.load_preshared_key(directory)
    )
    path = Path("/run/rbs/wg0.conf")
    st.write_atomic(path, conf)
    try:
        runner(["wg", "setconf", "wg0", str(path)])
    finally:
        path.unlink(missing_ok=True)
    runner(["ip", "addr", "add", f"{state.keeper_addr}/32", "dev", "wg0"])
    runner(["ip", "link", "set", "wg0", "up"])
    runner(["ip", "route", "add", f"{state.sender_addr}/32", "dev", "wg0"])
    set_endpoint(state, runner)
    return mode


def wait_for_handshake(seconds: int = 20) -> bool:
    """True once the Sender has answered. Not fatal if it has not: the tunnel keeps trying."""
    for _ in range(seconds):
        out = subprocess.run(
            ["wg", "show", "wg0", "latest-handshakes"], capture_output=True, text=True, check=False
        ).stdout.split()
        if len(out) == 2 and out[1] != "0":
            return True
        time.sleep(1)
    return False


def set_endpoint(state: st.KeeperState, runner: Callable = run) -> int:
    return runner(
        ["wg", "set", "wg0", "peer", state.sender_pub, "endpoint", state.endpoint], check=False
    )


def keep_endpoint_fresh(directory: Path) -> None:
    """Runs on its own: sets the Sender's endpoint again every 5 minutes, so a home
    address that changes is followed."""
    while True:
        time.sleep(ENDPOINT_REFRESH_SECONDS)
        try:
            set_endpoint(st.load(directory))
        except st.StateError:
            pass


def apply_firewall(state: st.KeeperState, runner: Callable = run) -> None:
    runner(["nft", "-f", "-"], input_text=render.render_nft(state))


def mount_share(state: st.KeeperState) -> bool:
    Path("/etc/fstab").write_text(render.render_fstab(state), encoding="utf-8")
    for attempt in range(3):
        if run(["mount", render.SOURCE_DIR], check=False) == 0:
            log("The Sender's share is mounted (read-only).")
            return True
        if attempt < 2:
            time.sleep(5)
    log(
        "Could not open the Sender's share yet. The backup will report it and try again "
        "at its next run; nothing is deleted."
    )
    return False


def write_first_config(state: st.KeeperState) -> None:
    if BC_CONFIG.exists():
        return
    text = render.render_bc_config(state, os.environ.get("TZ") or "UTC")
    st.write_atomic(BC_CONFIG, text, 0o640)
    run(["chown", "root:backup-controller", str(BC_CONFIG)])
    log("Wrote the first backup settings.")


def start_sshd(state: st.KeeperState) -> None:
    ssh_dir = Path(render.SSH_DIR)
    ssh_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not Path(render.SSH_HOST_KEY).exists():
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", render.SSH_HOST_KEY])
    st.write_atomic(Path(render.SSHD_CONFIG), render.render_sshd_config(state), 0o644)
    st.write_atomic(Path(render.AUTHORIZED_KEYS), render.render_authorized_keys(state), 0o644)
    st.write_atomic(Path(render.SUDOERS_FILE), render.render_sudoers(), 0o440)
    run(["visudo", "-cf", render.SUDOERS_FILE])
    run(["/usr/sbin/sshd", "-e", "-f", render.SSHD_CONFIG])


def start(directory: Path) -> int:
    code = os.environ.get("RBS_PAIRING_CODE", "").strip()
    if code:
        print(PAIRING_NOT_BUILT)
        return 2
    if not st.has_state(directory):
        print(NOT_PAIRED)
        return 2
    limit = render.parse_limit(os.environ.get("KEEPER_LIMIT_GB"))
    state = st.load(directory)
    prepare_folders()
    mode = wireguard_up(state, directory, os.environ.get("RBS_WG_USERSPACE") == "1")
    log(f"The private tunnel is up ({mode}).")
    apply_firewall(state)
    if not wait_for_handshake():
        log("The Sender has not answered yet. Check that its address and port can be reached.")
    mount_share(state)
    write_first_config(state)
    if not NAMES_KEY.exists():
        run(["backupctl", "names-endpoint", "new-key"])
    run(["backupctl", "storage", "set-limit", limit])
    start_sshd(state)
    subprocess.Popen(
        [sys.executable, "-m", "rbs.keeper", "keep-endpoint"],
        start_new_session=True,
    )
    log("Starting the backup program.")
    os.execvp("backupctl", ["backupctl", "container", "run"])
    return 1  # not reached


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    directory = Path(os.environ.get("RBS_STATE_DIR", str(st.DEFAULT_DIR)))
    try:
        if args == ["keep-endpoint"]:
            keep_endpoint_fresh(directory)
            return 0
        return start(directory)
    except st.StateError as exc:
        print(str(exc), file=sys.stderr)
        return 2
