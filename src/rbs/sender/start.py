"""The Sender's first-start set-up, start-up, reload and Keeper commands.

Start-up order: set-up (first time only), encrypted view, WireGuard, then the Samba, user and
firewall settings from `keepers.json`, then Samba, the pairing service and the web page (the
page is optional: if it cannot start, backups carry on).

Both the encrypted view (gocryptfs) and Samba are children of the start process, which runs
under tini. If either one stops, the other is stopped cleanly and the container exits with an
error, so the Docker restart policy brings the whole Sender back. A stop request (SIGTERM from
`docker stop`) stops both cleanly.
"""

from __future__ import annotations

import base64
import json
import os
import pwd
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from rbs import proc
from rbs import state as st
from rbs.proc import run
from rbs.sender import keyid, pairing, render, store, web, web_auth, web_status, web_stops
from rbs.version import banner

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
    web_stops.SOCKET.unlink(missing_ok=True)  # one left by an earlier run of the container
    child = subprocess.Popen(
        [
            "gocryptfs", "-reverse", "-ro", "-fg", "-nosyslog", "-allow_other",
            "-force_owner", f"{uid}:{gid}", "-config", str(directory / CONF_NAME),
            "-passfile", str(directory / PASS_NAME), "-ctlsock", str(web_stops.SOCKET),
            render.DATA_DIR, render.ENC_DIR,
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


# --- links ------------------------------------------------------------------------------------

LINKS_FILE = Path("/run/rbs/links.json")
LINKS_EVERY_SECONDS = 3600


def count_links(root: str = render.DATA_DIR) -> int:
    """How many symbolic links are under `root` (links are counted, never followed)."""
    total = 0
    pending = [root]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        total += 1
                    elif entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
        except OSError:
            continue
    return total


def links_not_backed_up(total: int, keepers: list[store.Keeper]) -> int:
    """The links count only when some Keeper cannot receive links as links."""
    return total if any(not k.posix for k in keepers) else 0


def check_links(directory: Path, root: str = render.DATA_DIR) -> int:
    """Count the links, say so in the log when some are not backed up, and save the answer
    for the health command. Returns the number not backed up."""
    missed = links_not_backed_up(count_links(root), store.load(directory))
    st.write_atomic(LINKS_FILE, json.dumps({"links_not_backed_up": missed}) + "\n", 0o644)
    if missed:
        log(f"{missed} links are not backed up")
    return missed


def watch_links(directory: Path, stop: threading.Event) -> None:
    """Runs on its own thread: counts the links now and then every hour."""
    while True:
        try:
            check_links(directory)
        except (OSError, st.StateError) as exc:
            log(f"Could not count the links: {exc}")
        if stop.wait(LINKS_EVERY_SECONDS):
            return


def stop_child(child: subprocess.Popen, wait: float) -> None:
    """SIGTERM, then SIGKILL if it has not ended after `wait` seconds."""
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(wait)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def supervise(
    view: subprocess.Popen,
    smbd: subprocess.Popen,
    *,
    stop: threading.Event | None = None,
    unmount: Callable = run,
) -> int:
    """Wait until the encrypted view or Samba ends, or a stop is asked for, then stop both.

    Samba stops first, so nothing is reading the view; then the view is unmounted. Returns 0
    after a requested stop and 1 when a child ended on its own (so Docker restarts it)."""
    stop = stop or threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.wait(0.5):
        if view.poll() is not None:
            log("The encrypted view stopped. Stopping the file share; Docker will start it again.")
            break
        if smbd.poll() is not None:
            log("The file share stopped. Closing the encrypted view; Docker will start it again.")
            break
    requested = stop.is_set()
    if requested:
        log("Stopping.")
    stop_child(smbd, 10)
    unmount(["fusermount3", "-u", render.ENC_DIR], check=False)
    stop_child(view, 10)
    if os.path.ismount(render.ENC_DIR):
        unmount(["fusermount3", "-u", "-z", render.ENC_DIR], check=False)
    return 0 if requested else 1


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


ENDPOINTS_NAME = "endpoints.json"
ENDPOINTS_EVERY_SECONDS = 30
_ENDPOINT = re.compile(r"^[0-9a-fA-F:.\[\]]+:\d{1,5}$")


def load_endpoints(directory: Path) -> dict[str, str]:
    try:
        raw = json.loads((directory / ENDPOINTS_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(v, str) and _ENDPOINT.match(v)}


def remember_endpoints(directory: Path, runner: Callable = subprocess.run) -> bool:
    """Save where each Keeper was last seen (from `wg show`). True when the file changed."""
    out = runner(
        ["wg", "show", "wg0", "endpoints"], capture_output=True, text=True, check=False
    ).stdout
    known = load_endpoints(directory)
    seen = dict(known)
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and _ENDPOINT.match(parts[1]):
            seen[parts[0]] = parts[1]
    if seen == known:
        return False
    st.write_atomic(directory / ENDPOINTS_NAME, json.dumps(seen) + "\n")
    return True


def watch_endpoints(directory: Path, stop: threading.Event) -> None:
    """Runs on its own thread: keeps the Keepers' last addresses saved."""
    while not stop.wait(ENDPOINTS_EVERY_SECONDS):
        try:
            remember_endpoints(directory)
        except (OSError, st.StateError) as exc:
            log(f"Could not save the Keepers' addresses: {exc}")


def write_wg_conf(directory: Path, net: store.Network, keepers: list[store.Keeper]) -> None:
    waiting, _ = pairing.live_entries(directory, time.time())
    conf = render.render_wg_conf(
        store.sender_private_key(directory), net, keepers, load_endpoints(directory), waiting
    )
    st.write_atomic(WG_CONF, conf)


def tunnel_exists() -> bool:
    result = subprocess.run(["ip", "link", "show", "wg0"], capture_output=True, check=False)
    return result.returncode == 0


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


def record_key_ids(directory: Path, current: str) -> list[str]:
    """Record this start's key fingerprint for every Keeper that has none (paired before the
    fingerprint existed: their keys are the ones in use today). Returns their names."""
    with store.locked(directory):
        keepers = store.load(directory)
        blank = [k for k in keepers if not k.key_id]
        for k in blank:
            k.key_id = current
        if blank:
            store.save(keepers, directory)
    return [k.name for k in blank]


def withheld_keepers(keepers: list[store.Keeper]) -> frozenset[str]:
    """Ids of the Keepers whose backups were made with other encryption keys than this
    start's: their share is not offered."""
    current = keyid.load()
    return frozenset(k.id for k in keepers if keyid.differs(k.key_id, current))


def apply_keepers(directory: Path, net: store.Network, *, reload_samba: bool) -> None:
    """Make WireGuard, Samba, its users and the firewall match `keepers.json`."""
    keepers = store.load(directory)
    withheld = withheld_keepers(keepers)
    if not reload_samba:  # a start: say it once
        for k in keepers:
            if k.id in withheld:
                log(
                    f"The encryption keys are not the ones {k.name!r}'s backups were made "
                    "with, so its share is not offered."
                )
    if reload_samba:
        write_wg_conf(directory, net, keepers)
        try:
            run(["wg", "syncconf", "wg0", str(WG_CONF)])
        finally:
            WG_CONF.unlink(missing_ok=True)
    st.write_atomic(SAMBA_CONF, render.render_smb_conf(net, keepers, withheld), 0o644)
    sync_samba_users(keepers)
    if reload_samba:
        run(["smbcontrol", "smbd", "reload-config"], check=False)
        known = {k.share for k in keepers if k.id not in withheld}
        for share in store_removed_shares(known):
            run(["smbcontrol", "smbd", "close-share", share], check=False)
    _, pairing_addrs = pairing.live_entries(directory, time.time())
    run(["nft", "-f", "-"], input_text=render.render_nft(net, keepers, pairing_addrs, withheld))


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


# --- pairing ----------------------------------------------------------------------------------


def pairing_context(directory: Path, net: store.Network) -> pairing.Context:
    def apply() -> None:
        reload(directory, net)

    return pairing.Context(
        directory=directory,
        net=net,
        endpoint=store.parse_endpoint(os.environ.get("SENDER_ENDPOINT")),
        reload=apply,
        tests=lambda keeper: pairing.sender_tests(directory, keeper),
        key_id=keyid.load,
    )


def watch_pairing(directory: Path, net: store.Network, stop: threading.Event) -> None:
    """Runs on its own thread: every 10 minutes removes codes that ran out and takes back
    Keepers whose pairing never finished."""
    while not stop.wait(pairing.CHECK_EVERY_SECONDS):
        try:
            with store.locked(directory):
                if pairing.expire(directory, time.time()):
                    reload(directory, net)
        except (OSError, st.StateError, subprocess.SubprocessError) as exc:
            log(f"Could not clean up the pairing codes: {exc}")


def start_pairing(directory: Path, net: store.Network, stop: threading.Event) -> None:
    """The pairing service listens on the tunnel address only. Without SENDER_ENDPOINT no
    code can be made, so it is not started."""
    try:
        ctx = pairing_context(directory, net)
        server = pairing.make_server(ctx, net.sender_addr)
    except (st.StateError, OSError) as exc:
        log(f"The pairing service is not started: {exc}")
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=watch_pairing, args=(directory, net, stop), daemon=True).start()
    log(f"The pairing service is ready on port {render.PAIRING_PORT}.")


# --- web page ---------------------------------------------------------------------------------


def start_web(directory: Path, net: store.Network, stop: threading.Event) -> None:
    """The web page. If it cannot start the Sender keeps running: backups never depend on it."""
    password = os.environ.pop("SENDER_PASSWORD", None)  # no program we start needs it
    try:
        seconds = int(os.environ.get("RBS_TEST_LOCKOUT_SECONDS") or web_auth.LOCKOUT_SECONDS)
        auth = web_auth.Auth(directory, lockout_seconds=seconds)
        outcome = auth.apply_env_password(password)
        if outcome == "too_short":
            log(
                "The password in SENDER_PASSWORD is too short (at least "
                f"{web_auth.MIN_LENGTH} characters), so it was not saved."
            )
        elif outcome == "saved":
            log("The web page password was saved.")
        silent = float(os.environ.get("RBS_TEST_SILENT_SECONDS") or web_status.SILENT_SECONDS)
        monitor = web_status.Monitor(directory, silent_seconds=silent, log=log)

        def endpoint() -> str:
            return store.parse_endpoint(os.environ.get("SENDER_ENDPOINT"))

        ctx = web.Context(
            directory=directory,
            net=net,
            auth=auth,
            monitor=monitor,
            endpoint=endpoint,
            reload=lambda: reload(directory, net),
            links=links_missed,
            env_password=outcome,
        )
        server = web.make_server(ctx)
    except (st.StateError, OSError, ValueError) as exc:
        log(f"The web page is not started: {exc}")
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=monitor.run, args=(stop, log), daemon=True).start()
    log(f"The web page is ready on port {web.PORT}.")


# --- start ------------------------------------------------------------------------------------


def start() -> int:
    print(banner(), flush=True)
    net, directory = settings()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    Path("/run/rbs").mkdir(mode=0o700, parents=True, exist_ok=True)
    if init_view(directory):
        log("Made the encrypted view's password and settings (first start).")
    if init_wireguard_key(directory):
        log("Made the Sender's WireGuard key (first start).")
    with store.locked(directory):
        pairing.expire(directory, time.time())
    current = keyid.compute(directory)
    keyid.save(current)
    for name in record_key_ids(directory, current):
        log(f"Recorded the encryption keys now in use for {name!r}.")
    view = mount_view(directory)
    log("The encrypted view of /data is open (read-only).")
    mode = wireguard_up(directory, net, os.environ.get("RBS_WG_USERSPACE") == "1")
    log(f"The private tunnel is up ({mode}).")
    apply_keepers(directory, net, reload_samba=False)
    kept = store.load(directory)
    store_removed_shares({k.share for k in kept if k.id not in withheld_keepers(kept)})
    log("Starting the file share.")
    smbd = subprocess.Popen(["smbd", "--foreground", "--no-process-group", "--debug-stdout"])
    stop = threading.Event()
    threading.Thread(target=watch_links, args=(directory, stop), daemon=True).start()
    threading.Thread(target=watch_endpoints, args=(directory, stop), daemon=True).start()
    start_pairing(directory, net, stop)
    start_web(directory, net, stop)
    return supervise(view, smbd, stop=stop)


# --- Keeper commands --------------------------------------------------------------------------


_APPLY = {True: "Applied.", False: "It will apply at the next start."}


def keeper_add(name: str, out: Path, remote_screen_key: str) -> int:
    net, directory = settings()
    endpoint = store.parse_endpoint(os.environ.get("SENDER_ENDPOINT"))
    with store.locked(directory):
        keeper, private, smb_password = store.add_keeper(
            name, directory, net, endpoint, remote_screen_key, key_id=keyid.load()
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


def keeper_invite(name: str) -> int:
    net, directory = settings()
    endpoint = store.parse_endpoint(os.environ.get("SENDER_ENDPOINT"))
    sys.stdout.flush()
    saved = os.dup(1)
    os.dup2(2, 1)  # only the code itself may reach standard output
    try:
        text, entry, running = pairing.invite_and_apply(
            directory, net, endpoint, name, lambda: reload(directory, net)
        )
    finally:
        os.dup2(saved, 1)
        os.close(saved)
    print(text)
    print(
        f"Code for {name!r} (tunnel address {entry.addr}). It works once and runs out in "
        f"24 hours. {_APPLY[running]}",
        file=sys.stderr,
    )
    return 0


def keeper_remove(ref: str) -> int:
    net, directory = settings()
    gone, running = pairing.remove_and_apply(directory, ref, lambda: reload(directory, net))
    print(f"Removed {gone.name!r} ({gone.id}). {_APPLY[running]}")
    return 0


def keeper_list() -> int:
    _, directory = settings()
    for k in store.load(directory):
        print(f"{k.id}\t{k.name}\t{k.addr}\t{k.share}\t{k.state}")
    for w in store.load_waiting(directory):
        state = "waiting" if w.state == "waiting" else "pairing"
        print(f"{w.id}\t{w.name}\t{w.addr}\t-\t{state}")
    return 0


def links_missed() -> int:
    try:
        return int(json.loads(LINKS_FILE.read_text(encoding="utf-8"))["links_not_backed_up"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def health() -> int:
    """Exit 0 when the view is open. Prints one JSON line (the web UI will read it)."""
    ok = view_is_healthy()
    print(json.dumps({"view": "ok" if ok else "down", "links_not_backed_up": links_missed()}))
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="rbs-sender")
    parser.add_argument("--version", action="version", version=banner())
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("start")
    sub.add_parser("reload")
    sub.add_parser("health")
    sub.add_parser("restore")
    keeper = sub.add_parser("keeper").add_subparsers(dest="action", required=True)
    add = keeper.add_parser("add")
    add.add_argument("name")
    add.add_argument("--out", type=Path, required=True)
    add.add_argument("--remote-screen-key", required=True)
    inv = keeper.add_parser("invite")
    inv.add_argument("name")
    rm = keeper.add_parser("remove")
    rm.add_argument("id")
    keeper.add_parser("list")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.cmd == "restore":
        # Needs no Sender state, network or services: it only opens one copied backup folder.
        from rbs.sender import restore

        return restore.restore()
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
        if args.action == "invite":
            return keeper_invite(args.name)
        if args.action == "remove":
            return keeper_remove(args.id)
        return keeper_list()
    except st.StateError as exc:
        print(str(exc), file=sys.stderr)
        return 2
