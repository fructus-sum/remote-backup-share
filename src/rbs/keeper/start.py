"""The Keeper's start-up. Runs under tini and ends by becoming `backupctl container run`.

Order (see the design): checks, WireGuard, firewall, SMB mount, size limit, sshd, then BC.
The email hold guarantees no backup runs until an address is confirmed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from rbs import logs, proc, speed
from rbs import state as st
from rbs.keeper import backuplog, commands, endpoint, folders, logexport, render, savedlog, watch
from rbs.proc import run, wg_interface_create
from rbs.version import banner

NOT_PAIRED = (
    "This Keeper is not paired yet. Add the pairing code from your friend's Sender "
    "to the container settings and start it again."
)
EMAIL_FREEZE_REASON = "Waiting for the owner to confirm the email address"
BC_CONFIG = Path("/etc/backup-controller/config.yaml")
NAMES_KEY = Path("/etc/backup-controller/names-endpoint.key")


def log(message: str) -> None:
    logs.log("keeper", message)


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
    # The remote screen's dtach socket: emptied at every start, so a socket left by an earlier run
    # cannot block a new screen.
    shutil.rmtree(render.SCREEN_DIR, ignore_errors=True)
    install("0700", f"{render.REMOTE_USER}:{render.REMOTE_USER}", render.SCREEN_DIR)


def wireguard_configure(
    state: st.KeeperState,
    private_key: str,
    preshared_key: str,
    runner: Callable = run,
    *,
    address_record: endpoint.Addresses | None = None,
    point_at_sender: bool = True,
) -> None:
    """Load the keys into wg0 (replacing all peers) and point the peer at the Sender."""
    conf = render.render_wg_conf(state, private_key, preshared_key)
    path = Path("/run/rbs/wg0.conf")
    st.write_atomic(path, conf)
    try:
        runner(["wg", "setconf", "wg0", str(path)])
    finally:
        path.unlink(missing_ok=True)
    if point_at_sender:
        set_endpoint(state, runner, address_record=address_record)


def wireguard_up(
    state: st.KeeperState,
    directory: Path,
    userspace: bool,
    runner: Callable = run,
    keys: tuple[str, str] | None = None,
    *,
    address_record: endpoint.Addresses | None = None,
) -> str:
    """Bring up wg0. Returns "kernel" or "userspace". `keys` (private, preshared) are used
    when given (pairing's one-time keys), otherwise the saved ones."""
    mode = wg_interface_create(userspace, log, runner)
    private, preshared = keys or (
        st.load_private_key(directory),
        st.load_preshared_key(directory),
    )
    wireguard_configure(state, private, preshared, runner, address_record=address_record)
    runner(["ip", "addr", "add", f"{state.keeper_addr}/32", "dev", "wg0"])
    runner(["ip", "link", "set", "wg0", "up"])
    runner(["ip", "route", "add", f"{state.sender_addr}/32", "dev", "wg0"])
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


def set_endpoint_to(state: st.KeeperState, target: str, runner: Callable = run) -> int:
    """Point the peer at `target` (`address:port`, never a name, so `wg` cannot wait on DNS)."""
    return runner(["wg", "set", "wg0", "peer", state.sender_pub, "endpoint", target], check=False)


def set_endpoint(
    state: st.KeeperState,
    runner: Callable = run,
    *,
    address_record: endpoint.Addresses | None = None,
) -> int:
    """Look the Sender's name up (with a time limit) and point the peer at the answer. When the
    name cannot be looked up the peer keeps its last address; the watcher tries again later."""
    address = watch.resolve(state.host, watch.Timing.from_env().dns_timeout)
    if address is None:
        log("The Sender's name could not be looked up yet; the tunnel will try again.")
        return 1
    if address_record and not endpoint.resolved_allowed(address, state, address_record):
        log("The Sender's name points to an address that cannot be used for the tunnel.")
        return 1
    return set_endpoint_to(
        state, watch.with_port(address, state.endpoint.rpartition(":")[2]), runner
    )


def restart_tunnel(
    state: st.KeeperState,
    directory: Path,
    speed: int | None,
    *,
    address_record: endpoint.Addresses | None = None,
) -> None:
    """The built-in WireGuard has died: clear what it left, start it again and put the
    tunnel, its address, route and speed limit back."""
    run(["ip", "link", "del", "wg0"], check=False)
    proc.WG_SOCKET.unlink(missing_ok=True)
    wireguard_up(state, directory, True, address_record=address_record)
    apply_speed_limit(speed)


def apply_firewall(state: st.KeeperState, runner: Callable = run, pairing: bool = False) -> None:
    runner(["nft", "-f", "-"], input_text=render.render_nft(state, pairing))


def apply_speed_limit(mbps: int | None, runner: Callable = run) -> None:
    """Clear any old cap on wg0, then cap incoming traffic at `mbps` (None: no cap). If the
    host cannot do it, say so and carry on: backups never stop because of this."""
    speed.apply_limit(
        mbps,
        *render.speed_limit_commands(mbps),
        runner,
        log,
        limited="Incoming backups are limited to {mbps} Mbit/s.",
        unlimited="Incoming backups are not speed-limited.",
        failed="The speed limit could not be set on this system, so backups run at full speed.",
    )


MOUNT_MODE = "mount-mode"
FSTAB = Path("/etc/fstab")
# SMB3 POSIX links are off unless RBS_LINKS_POSIX=1. Linux 6.12's cifs client with the POSIX
# extensions shows file modes that flip between the real mode and 0755 once a file has been
# read. Backup Controller's snapshots then cannot hard-link unchanged files, so every run
# after the first fails its check. Turn the default on only after a newer kernel is tested.
POSIX_ENV = "RBS_LINKS_POSIX"


def mount_share(
    state: st.KeeperState,
    directory: Path,
    runner: Callable = proc.run_captured,
    *,
    posix: bool | None = None,
    attempts: int = 3,
    delay: float = 5,
) -> bool:
    """Mount the Sender's share. With `posix` (see POSIX_ENV) try the SMB3 POSIX extensions
    first, so links stay links.

    Without them, links are not in the backup. The line in /etc/fstab always matches what is
    mounted (Backup Controller's own re-mount reads it), and `mount-mode` in the saved state
    says `posix` or `no-posix`, so the Sender can tell which Keepers lack links."""
    if posix is None:
        posix = os.environ.get(POSIX_ENV) == "1"
    modes = [True, False] if posix else [False]
    said = ""
    for attempt in range(attempts):
        for with_posix in modes:
            proc.LAST_SAID = ""
            FSTAB.write_text(render.render_fstab(state, posix=with_posix), encoding="utf-8")
            if runner(["mount", render.SOURCE_DIR], check=False) == 0:
                st.write_atomic(
                    directory / MOUNT_MODE, ("posix" if with_posix else "no-posix") + "\n"
                )
                if with_posix:
                    log("The Sender's share is mounted (read-only), links included.")
                else:
                    log("The Sender's share is mounted (read-only). Links are not backed up.")
                return True
            said = proc.LAST_SAID or said
        FSTAB.write_text(render.render_fstab(state, posix=posix), encoding="utf-8")
        if attempt < attempts - 1:
            time.sleep(delay)
    log(
        "Could not open the Sender's share yet. The backup will report it and try again "
        "at its next run; nothing is deleted."
        + (f" The mount program says: {said}" if said else "")
    )
    return False


def write_first_config(state: st.KeeperState) -> None:
    if BC_CONFIG.exists():
        return
    text = render.render_bc_config(state, os.environ.get("TZ") or "Europe/London")
    st.write_atomic(BC_CONFIG, text, 0o640)
    run(["chown", "root:backup-controller", str(BC_CONFIG)])
    log("Wrote the first backup settings.")


# The remote screen: on, and only able to look after backups. Written at every start so it never
# depends on Backup Controller's default; the settings screens cannot change it.
REMOTE = {"enabled": True, "policy": "backup"}


def ensure_allowed_sources(
    path: Path | None = None, runner: Callable[[list[str], Path], int] | None = None
) -> bool:
    """Make sure Backup Controller's settings only let a job back up the Sender's share folder
    (`host.allowed_sources`), and that the remote screen is on with the backup policy only
    (`remote`). Checked at every start, since the settings screens cannot change
    it. Returns True when the file was changed. A file that cannot be read is a plain error:
    nothing is guessed or overwritten."""
    import yaml

    path = path or BC_CONFIG
    wanted = [render.SOURCES_ROOT]
    broken = st.StateError(
        "The backup settings file could not be read, so the folders it may back up were not "
        "checked. Restore the file from a copy, or remove it to start with fresh settings."
    )
    try:
        info = path.stat()
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise broken from exc
    if not isinstance(data, dict) or not isinstance(data.get("host"), dict):
        raise broken
    remote = data.get("remote") if isinstance(data.get("remote"), dict) else {}
    if data["host"].get("allowed_sources") == wanted and REMOTE.items() <= remote.items():
        return False
    data["host"]["allowed_sources"] = wanted
    data["remote"] = {**remote, **REMOTE}  # other remote settings (e.g. deletion_wait) are kept
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    check = path.with_name(f".{path.name}.check")
    try:
        st.write_atomic(check, text, 0o600)
        code = (runner or _validate_config)(["config", "validate"], check)
    finally:
        check.unlink(missing_ok=True)
    if code != 0:
        raise st.StateError(
            "The backup settings with these limits added did not pass the check, so they "
            "were left as they are."
        )
    st.write_atomic(path, text, info.st_mode & 0o7777)
    if os.geteuid() == 0:
        os.chown(path, info.st_uid, info.st_gid)
    log(
        "Set the backup settings so only the Sender's share folder is backed up and the "
        "remote screen can only look after backups."
    )
    return True


def _validate_config(args: list[str], file: Path) -> int:
    return subprocess.run(
        ["backupctl", "--file", str(file), *args],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    ).returncode


def configured_limit(path: Path | None = None) -> str | None:
    """The size limit now in Backup Controller's settings (`storage.limit`), or None for no
    limit. None as well when the file cannot be read, so the limit is then set again."""
    import yaml

    try:
        data = yaml.safe_load((path or BC_CONFIG).read_text(encoding="utf-8"))
        limit = data["storage"].get("limit")
    except (OSError, UnicodeDecodeError, yaml.YAMLError, KeyError, TypeError, AttributeError):
        return None
    return str(limit).strip() if limit else None


def ensure_limit(
    limit: str,
    runner: Callable[[list[str]], tuple[int, str]] = proc.run_quiet,
    path: Path | None = None,
) -> bool:
    """Set Backup Controller's size limit (`<N>GB`, or `none`) when it differs from the one it
    has, and say so. Returns True when it was changed. A failure stops the start."""
    current = configured_limit(path)
    if current == (None if limit == "none" else limit):
        return False
    cmd = ["backupctl", "storage", "set-limit", limit]
    returncode, said = runner(cmd)
    proc.check_exit(cmd, returncode, proc.first_line(said))
    if limit == "none":
        log("Backups may use all free space (no limit set).")
    else:
        log(f"Backups may use up to {limit[:-2]} GB.")
    return True


def ensure_space_levels(
    directory: Path,
    runner: Callable[[list[str]], tuple[int, str]] = proc.run_quiet,
    path: Path | None = None,
) -> bool:
    """Update the old free-space defaults once, leaving the owner's later changes alone."""
    import yaml

    marker = directory / "space-levels-10-5"
    if marker.exists():
        return False
    try:
        data = yaml.safe_load((path or BC_CONFIG).read_text(encoding="utf-8"))
        storage = data["storage"]
        warning = storage.get("warning_free_percent")
        critical = storage.get("critical_free_percent")
    except (OSError, UnicodeDecodeError, yaml.YAMLError, KeyError, TypeError, AttributeError):
        return False

    changed = warning == 20 and critical == 10
    if changed:
        cmd = ["backupctl", "storage", "set-levels", "--warning", "10", "--critical", "5"]
        rc, said = runner(cmd)
        proc.check_exit(cmd, rc, proc.first_line(said))
        log("Free-space warning now at 10% left, and 5% is kept free.")
    marker.touch()
    return changed


def ensure_host_key() -> str:
    """Make the SSH host key once. Returns its public half as one line (`ssh-ed25519 AAAA...`)."""
    ssh_dir = Path(render.SSH_DIR)
    ssh_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not Path(render.SSH_HOST_KEY).exists():
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", render.SSH_HOST_KEY])
    pub = Path(render.SSH_HOST_KEY + ".pub").read_text(encoding="utf-8")
    return " ".join(pub.split()[:2])


def start_sshd(state: st.KeeperState, commands_key: str = "") -> None:
    ensure_host_key()
    st.write_atomic(Path(render.SSHD_CONFIG), render.render_sshd_config(state), 0o644)
    sudoers = Path(render.SUDOERS_FILE)
    with tempfile.TemporaryDirectory(dir=sudoers.parent, prefix=".") as temp:
        candidate = Path(temp) / sudoers.name
        st.write_atomic(candidate, render.render_sudoers(), 0o440)
        cmd = ["visudo", "-cf", str(candidate)]
        returncode, _ = proc.run_quiet(cmd)
        proc.check_exit(cmd, returncode)
        os.replace(candidate, sudoers)
    commands.install(state, commands_key)
    logexport.write_switch(log)  # before sshd: the Sender's command reads it
    run(["/usr/sbin/sshd", "-e", "-f", render.SSHD_CONFIG])


def email_confirmed() -> bool:
    """True when Backup Controller's email address is set up and confirmed. Any doubt counts
    as not confirmed."""
    try:
        from backup_controller.cli import settings_change
        from backup_controller.config.loader import load_config

        return bool(settings_change.address_confirmed(load_config(None)))
    except Exception:
        return False


def has_global_freeze() -> bool:
    try:
        from backup_controller.core.freeze import global_freeze

        return global_freeze() is not None
    except Exception:
        return False


def hold_until_email_confirmed(
    confirmed: Callable[[], bool] = email_confirmed,
    frozen: Callable[[], bool] = has_global_freeze,
    runner: Callable[[list[str]], tuple[int, str]] = proc.run_quiet,
) -> bool:
    """Until the owner has confirmed the email address, no backup may run: a Keeper without a
    confirmed address could have its first address set by a hacked Sender. The freeze is
    lifted by the Keeper's watcher once Backup Controller reports that an address is confirmed.
    Returns True when it placed a freeze."""
    if confirmed() or frozen():
        return False
    cmd = ["backupctl", "freeze", "--reason", EMAIL_FREEZE_REASON]
    returncode, error = runner(cmd)
    if returncode:
        first_line = error.splitlines()[0] if error else f"exit {returncode}"
        log(f"Backups could not be put on hold: {first_line}")
        proc.check_exit(cmd, returncode)
    log(f"Backups are on hold: {EMAIL_FREEZE_REASON}.")
    return True


def start(directory: Path) -> int:
    log(f"Starting {banner()}.")
    code = os.environ.get("RBS_PAIRING_CODE", "").strip()
    if code:
        from rbs.keeper import pairing

        return pairing.run(directory, code)
    if not st.has_state(directory):
        print(NOT_PAIRED)
        savedlog.save_message(NOT_PAIRED)
        return 2
    limit = render.parse_limit(os.environ.get("KEEPER_LIMIT_GB"))
    speed = render.parse_speed(os.environ.get("MAX_TRANSFER_SPEED_MBPS"))
    state = st.load(directory)
    record = endpoint.apply_override(
        directory,
        state,
        os.environ.get("SENDER_ADDRESS", "").strip(),
        lambda host: watch.resolve(host, watch.Timing.from_env().dns_timeout),
        log,
    )
    effective = record.effective(state.endpoint)
    prepare_folders()
    mode = wireguard_up(
        replace(state, endpoint=effective),
        directory,
        os.environ.get("RBS_WG_USERSPACE") == "1",
        address_record=record if record.override or record.checked == effective else None,
    )
    log(f"The private tunnel is up ({mode}).")
    apply_firewall(state)
    apply_speed_limit(speed)
    if not wait_for_handshake():
        log("The Sender has not answered yet. Check that its address and port can be reached.")
    mount_share(state, directory)
    write_first_config(state)
    ensure_allowed_sources()
    for attempt in range(4):  # the Sender may still be looking at its folders
        if folders.sync(directory, state, BC_CONFIG) or attempt == 3:
            break
        time.sleep(5)
    if not NAMES_KEY.exists():
        proc.run_captured(["backupctl", "names-endpoint", "new-key"])
        log("Made the key for the file-names service.")
    ensure_limit(limit)
    ensure_space_levels(directory)
    hold_until_email_confirmed()
    start_sshd(state, commands.load(directory, state))
    subprocess.Popen(
        [sys.executable, "-m", "rbs.keeper", "watch-tunnel"],
        start_new_session=True,
    )
    subprocess.Popen(
        [sys.executable, "-m", "rbs.keeper", "watch-folders"],
        start_new_session=True,
    )
    log("Starting the backup program.")
    return backuplog.run(["backupctl", "container", "run"])


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["--version"]:
        print(banner())
        return 0
    if args[:1] == ["remote-command"]:  # first, and never on to start(): no second Keeper
        return logexport.entry(args)
    directory = Path(os.environ.get("RBS_STATE_DIR", str(st.DEFAULT_DIR)))
    savedlog.enable(directory / savedlog.FOLDER)  # the Keeper's own log is also kept on disk
    try:
        if args == ["watch-tunnel"]:
            watch.supervise_worker()
            return 0
        if args == ["watch-folders"]:
            watch.supervise_worker(worker="watch-folders-worker", what="folder list")
            return 0
        if args == ["watch-folders-worker"]:
            folders.run_worker(directory, BC_CONFIG)
            return 0
        if args == ["watch-tunnel-worker"]:
            watch.run_worker(directory)
            return 0
        return start(directory)
    except st.StateError as exc:
        print(str(exc), file=sys.stderr)
        savedlog.save_message(str(exc))
        return 2
    finally:
        savedlog.disable()
