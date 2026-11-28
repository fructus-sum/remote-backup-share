"""The Sender's first-start set-up, start-up, reload and Keeper commands.

Start-up order: set-up (first time only), encrypted view, WireGuard, then the Samba, user and
firewall settings from `keepers.json`, then Samba in the foreground under tini.

Why no supervisor: tini is the container's first process, and Samba becomes the main
process. The encrypted view is a separate child; if it ever stops, shares fail with an error
(nothing is served unencrypted) and the container's health check below reports it.
"""

from __future__ import annotations

import base64
import json
import os
import pwd
import secrets
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from rbs import proc
from rbs import state as st
from rbs.proc import run
from rbs.sender import render, store

CONF_NAME = "gocryptfs.conf"
PASS_NAME = "gocryptfs.pass"
SAMBA_CONF = Path("/etc/samba/smb.conf")
WG_CONF = Path("/run/rbs/wg0.conf")


def log(message: str) -> None:
    print(f"sender: {message}", flush=True)


def settings() -> tuple[store.Network, Path]:
    net = store.Network.parse(os.environ.get("SENDER_SUBNET"), os.environ.get("SENDER_WG_PORT"))
    return net, Path(os.environ.get("RBS_APPDATA", str(store.DEFAULT_DIR)))


# --- first-start set-up -----------------------------------------------------------------------


def check_conf(path: Path) -> None:
    """The view must use AES-SIV (the only mode reverse mounts can use) and encrypted names."""
    try:
        flags = json.loads(path.read_text(encoding="utf-8"))["FeatureFlags"]
    except (OSError, ValueError, KeyError) as exc:
        raise st.StateError("The encrypted view's settings file is damaged.") from exc
    if "AESSIV" not in flags or "PlaintextNames" in flags:
        raise st.StateError("The encrypted view's settings are not the expected kind.")


def init_view(directory: Path, runner: Callable = subprocess.run) -> bool:
    """Make the password and the encrypted view's settings, once. Returns True when it did.

    With a settings file present it never initialises again; a missing password file is an
    error, because a new password could not open the old files."""
    conf = directory / CONF_NAME
    passfile = directory / PASS_NAME
    if conf.exists():
        if not passfile.exists():
            raise st.StateError(
                "The encrypted view's password file is missing from the Sender's saved "
                "settings. Restore it from your recovery kit; it will not be remade."
            )
        check_conf(conf)
        return False
    if not passfile.exists():
        secret = base64.b64encode(secrets.token_bytes(32)).decode()
        st.write_atomic(passfile, secret + "\n", 0o600)
    tmp = directory / f".{CONF_NAME}.new"
    tmp.unlink(missing_ok=True)
    # The output holds the master key, so it is captured and not shown.
    result = runner(
        [
            "gocryptfs", "-init", "-reverse", "-q", "-config", str(tmp), "-passfile",
            str(passfile), render.DATA_DIR,
        ],
        capture_output=True,
        text=True,
        check=False,
    )  # fmt: skip
    if result.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise st.StateError("Could not set up the encrypted view. Is /data mounted?")
    check_conf(tmp)
    os.chmod(tmp, 0o600)
    os.replace(tmp, conf)
    return True


def init_wireguard_key(directory: Path) -> bool:
    private = directory / "wg" / "private.key"
    if private.exists():
        store.sender_private_key(directory)
        if not (directory / "wg" / "public.key").exists():
            st.write_atomic(
                directory / "wg" / "public.key", proc.wg_pubkey(private.read_text().strip()) + "\n"
            )
        return False
    key = proc.wg_genkey()
    st.write_atomic(private, key + "\n")
    st.write_atomic(directory / "wg" / "public.key", proc.wg_pubkey(key) + "\n")
    os.chmod(directory / "wg", 0o700)
    return True


# --- encrypted view ---------------------------------------------------------------------------


def ensure_reader() -> tuple[int, int]:
    try:
        entry = pwd.getpwnam(render.READER)
    except KeyError:
        run(
            [
                "useradd",
                "--system",
                "--no-create-home",
                "--shell",
                "/usr/sbin/nologin",
                render.READER,
            ]
        )
        entry = pwd.getpwnam(render.READER)
    return entry.pw_uid, entry.pw_gid


def mount_view(directory: Path) -> subprocess.Popen:
    uid, gid = ensure_reader()
    Path(render.ENC_DIR).mkdir(exist_ok=True)
    child = subprocess.Popen(
        [
            "gocryptfs", "-reverse", "-ro", "-fg", "-nosyslog", "-allow_other",
            "-force_owner", f"{uid}:{gid}", "-config", str(directory / CONF_NAME),
            "-passfile", str(directory / PASS_NAME), render.DATA_DIR, render.ENC_DIR,
        ],
        start_new_session=True,
    )  # fmt: skip
    for _ in range(150):
        if os.path.ismount(render.ENC_DIR):
            return child
        if child.poll() is not None:
            break
        time.sleep(0.2)
    child.terminate()
    raise st.StateError("Could not open the encrypted view of /data.")


def view_is_healthy() -> bool:
    return os.path.ismount(render.ENC_DIR) and os.access(render.ENC_DIR, os.R_OK)


# --- applying the saved Keepers ---------------------------------------------------------------


def wireguard_up(directory: Path, net: store.Network, userspace: bool) -> str:
    mode = proc.wg_interface_create(userspace, log)
    keepers = store.load(directory)
    write_wg_conf(directory, net, keepers)
    run(["wg", "setconf", "wg0", str(WG_CONF)])
    WG_CONF.unlink(missing_ok=True)
    run(["ip", "addr", "add", net.sender_cidr, "dev", "wg0"])
    run(["ip", "link", "set", "wg0", "up"])
    return mode


def write_wg_conf(directory: Path, net: store.Network, keepers: list[store.Keeper]) -> None:
    conf = render.render_wg_conf(store.sender_private_key(directory), net, keepers)
    st.write_atomic(WG_CONF, conf)


def tunnel_exists() -> bool:
    return run(["ip", "link", "show", "wg0"], check=False) == 0


def samba_users() -> list[str]:
    out = subprocess.run(["pdbedit", "-L"], capture_output=True, text=True, check=False).stdout
    return [line.split(":")[0] for line in out.splitlines() if line.startswith("k-")]


def sync_samba_users(keepers: list[store.Keeper], runner: Callable = run) -> None:
    wanted = {k.smb_user: k.smb_password for k in keepers}
    for user in samba_users():
        if user not in wanted:
            runner(["smbpasswd", "-x", user], check=False)
            runner(["userdel", user], check=False)
    for user, password in wanted.items():
        if runner(["id", user], check=False) != 0:
            runner(["useradd", "--no-create-home", "--shell", "/usr/sbin/nologin", user])
        runner(["smbpasswd", "-a", "-s", user], input_text=f"{password}\n{password}\n")


def apply_keepers(directory: Path, net: store.Network, *, reload_samba: bool) -> None:
    """Make WireGuard, Samba, its users and the firewall match `keepers.json`."""
    keepers = store.load(directory)
    if reload_samba:
        write_wg_conf(directory, net, keepers)
        try:
            run(["wg", "syncconf", "wg0", str(WG_CONF)])
        finally:
            WG_CONF.unlink(missing_ok=True)
    st.write_atomic(SAMBA_CONF, render.render_smb_conf(net, keepers), 0o644)
    sync_samba_users(keepers)
    if reload_samba:
        run(["smbcontrol", "smbd", "reload-config"], check=False)
        known = {k.share for k in keepers}
        for share in store_removed_shares(known):
            run(["smbcontrol", "smbd", "close-share", share], check=False)
    run(["nft", "-f", "-"], input_text=render.render_nft(net, keepers))


_APPLIED = Path("/run/rbs/shares")


def store_removed_shares(current: set[str]) -> set[str]:
    """Shares that were applied before and are gone now (their open sessions are closed)."""
    try:
        before = set(_APPLIED.read_text(encoding="utf-8").split())
    except OSError:
        before = set()
    st.write_atomic(_APPLIED, "\n".join(sorted(current)) + "\n")
    return before - current


def reload(directory: Path, net: store.Network) -> bool:
    """Apply the saved Keepers to a running Sender. False when the Sender is not running."""
    if not tunnel_exists():
        return False
    apply_keepers(directory, net, reload_samba=True)
    return True


# --- start ------------------------------------------------------------------------------------


def start() -> int:
    net, directory = settings()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    Path("/run/rbs").mkdir(mode=0o700, parents=True, exist_ok=True)
    if init_view(directory):
        log("Made the encrypted view's password and settings (first start).")
    if init_wireguard_key(directory):
        log("Made the Sender's WireGuard key (first start).")
    mount_view(directory)
    log("The encrypted view of /data is open (read-only).")
    mode = wireguard_up(directory, net, os.environ.get("RBS_WG_USERSPACE") == "1")
    log(f"The private tunnel is up ({mode}).")
    apply_keepers(directory, net, reload_samba=False)
    store_removed_shares({k.share for k in store.load(directory)})
    log("Starting the file share.")
    os.execvp("smbd", ["smbd", "--foreground", "--no-process-group", "--debug-stdout"])
    return 1  # not reached


# --- Keeper commands --------------------------------------------------------------------------


_APPLY = {True: "Applied.", False: "It will apply at the next start."}


def keeper_add(name: str, out: Path, remote_screen_key: str) -> int:
    net, directory = settings()
    endpoint = store.parse_endpoint(os.environ.get("SENDER_ENDPOINT"))
    with store.locked(directory):
        keeper, private, smb_password = store.add_keeper(
            name, directory, net, endpoint, remote_screen_key
        )
        try:
            store.write_bundle(
                out,
                keeper,
                private,
                smb_password,
                store.sender_public_key(directory),
                net,
                endpoint,
            )
            running = reload(directory, net)
        except BaseException:
            store.remove_keeper(keeper.id, directory)
            raise
    print(f"Added {keeper.name!r}: id {keeper.id}, tunnel address {keeper.addr}.")
    print(f"Its settings are in {out}. {_APPLY[running]}")
    return 0


def keeper_remove(ref: str) -> int:
    net, directory = settings()
    with store.locked(directory):
        gone = store.remove_keeper(ref, directory)
        running = reload(directory, net)
    print(f"Removed {gone.name!r} ({gone.id}). {_APPLY[running]}")
    return 0


def keeper_list() -> int:
    _, directory = settings()
    for k in store.load(directory):
        print(f"{k.id}\t{k.name}\t{k.addr}\t{k.share}\t{k.state}")
    return 0


def health() -> int:
    return 0 if view_is_healthy() else 1


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="rbs-sender")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("start")
    sub.add_parser("reload")
    sub.add_parser("health")
    keeper = sub.add_parser("keeper").add_subparsers(dest="action", required=True)
    add = keeper.add_parser("add")
    add.add_argument("name")
    add.add_argument("--out", type=Path, required=True)
    add.add_argument("--remote-screen-key", required=True)
    rm = keeper.add_parser("remove")
    rm.add_argument("id")
    keeper.add_parser("list")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if args.cmd in (None, "start"):
            return start()
        if args.cmd == "reload":
            net, directory = settings()
            with store.locked(directory):
                return 0 if reload(directory, net) else 1
        if args.cmd == "health":
            return health()
        if args.action == "add":
            return keeper_add(args.name, args.out, args.remote_screen_key)
        if args.action == "remove":
            return keeper_remove(args.id)
        return keeper_list()
    except st.StateError as exc:
        print(str(exc), file=sys.stderr)
        return 2
