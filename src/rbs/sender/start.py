"""The Sender's first-start set-up, start-up, reload and Keeper commands.

Start-up order: set-up (first time only), encrypted view, WireGuard, then the Samba, user and
firewall settings from `keepers.json`, then Samba, the pairing service and the web page (the
page is optional: if it cannot start, backups carry on).

A fresh Sender (no encryption settings and no view password) makes no keys by itself. It starts
everything else and waits until the owner chooses on the web page: "Start fresh" or rebuild
from the recovery kit. Then it opens the view and the file share without a restart.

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

from rbs import logs, proc, speed
from rbs import state as st
from rbs.proc import run
from rbs.sender import (
    folders,
    keyid,
    kitcheck,
    notify,
    pairing,
    rebuild,
    render,
    skip,
    store,
    web,
    web_auth,
    web_kit,
    web_status,
    web_stops,
)
from rbs.version import banner

CONF_NAME = "gocryptfs.conf"
PASS_NAME = "gocryptfs.pass"
SAMBA_CONF = Path("/etc/samba/smb.conf")
WG_CONF = Path("/run/rbs/wg0.conf")


def log(message: str) -> None:
    logs.log("sender", message)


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


CHOOSE_FIRST = "Choose how to set up this Sender first: open its web page."


def keys_missing(directory: Path) -> bool:
    """True for a Sender that has no encryption settings and no view password: it waits for the
    owner's choice instead of making keys."""
    return not (directory / CONF_NAME).exists() and not (directory / PASS_NAME).exists()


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
        proc.run_captured(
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


def _startup_patterns(directory: Path) -> list[str]:
    try:
        return skip.effective(directory)
    except st.StateError as exc:
        log(str(exc))
        applied = skip.last_applied(directory)
        if applied is None:
            raise
        return applied


def mount_view(directory: Path, patterns: list[str] | None = None) -> subprocess.Popen:
    """Open the encrypted view using the prepared exclude lines."""
    uid, gid = ensure_reader()
    patterns = _startup_patterns(directory) if patterns is None else patterns
    options = skip.write_exclude(patterns)
    Path(render.ENC_DIR).mkdir(exist_ok=True)
    web_stops.SOCKET.unlink(missing_ok=True)  # one left by an earlier run of the container
    child = subprocess.Popen(
        [
            "gocryptfs", "-reverse", "-ro", "-fg", "-nosyslog", "-allow_other",
            "-force_owner", f"{uid}:{gid}", "-config", str(directory / CONF_NAME),
            "-passfile", str(directory / PASS_NAME), "-ctlsock", str(web_stops.SOCKET),
            *options, render.DATA_DIR, render.ENC_DIR,
        ],
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )  # fmt: skip
    logs.watch_output(child, "sender", "encrypted view")
    for _ in range(150):
        if os.path.ismount(render.ENC_DIR):
            try:
                skip.record_applied(directory, patterns)
            except OSError:
                child.terminate()
                raise
            return child
        if child.poll() is not None:
            break
        time.sleep(0.2)
    child.terminate()
    raise st.StateError("Could not open the encrypted view of /data.")


def start_smbd() -> subprocess.Popen:
    # Its own session: when Samba is stopped it signals its whole process group, which must
    # not include this program (a new skip list would otherwise stop the whole Sender).
    child = subprocess.Popen(
        ["smbd", "--foreground", "--no-process-group", "--debug-stdout"],
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    return logs.watch_output(child, "sender", "file share")


def view_is_healthy() -> bool:
    return os.path.ismount(render.ENC_DIR) and os.access(render.ENC_DIR, os.R_OK)


# --- links ------------------------------------------------------------------------------------

LINKS_FILE = Path("/run/rbs/links.json")
LINKS_EVERY_SECONDS = 3600


def scan_links(
    root: str, data_dir: str, decrypt: Callable[[str], str | None]
) -> tuple[int, list[str]]:
    """Find links in exported folders of the encrypted view without following them."""
    root_path = Path(root)
    exported = folders.scan(root, data_dir, decrypt).folders
    total = 0
    paths = []
    pending = [root_path / folder.enc for folder in exported]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        total += 1
                        cipher = Path(entry.path).relative_to(root_path).as_posix()
                        plain = decrypt(cipher)
                        if plain is not None and "/" in plain:
                            paths.append(plain)
                    elif entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
        except OSError:
            # A folder can disappear between scans of this live view or be unreadable.
            continue
    return total, sorted(paths)


def check_links(
    directory: Path, root: str = render.ENC_DIR, data_dir: str = render.DATA_DIR
) -> int:
    """Save the count and names of links a Keeper cannot back up."""
    missed, paths = 0, []
    if any(not keeper.posix for keeper in store.load(directory)):
        if not view_is_healthy():
            return link_report()[0]
        device = os.stat(root).st_dev
        with web_stops.Decryptor() as dec:
            missed, paths = scan_links(root, data_dir, dec.decrypt)
        if not view_is_healthy() or os.stat(root).st_dev != device:
            return link_report()[0]  # the view was remounted during the scan
    previous, _ = link_report()
    had_report = LINKS_FILE.exists()
    report = {"links_not_backed_up": missed, "paths": paths}
    st.write_atomic(LINKS_FILE, json.dumps(report) + "\n")
    if not missed and previous:
        log("All links are backed up now.")
    elif missed and (missed != previous or not had_report):
        log(f"{missed} links are not backed up")
    return missed


def watch_links(directory: Path, stop: threading.Event, wake: threading.Event) -> None:
    """Check links at startup, after remounts and once an hour."""
    while not stop.is_set():
        wake.clear()
        try:
            check_links(directory)
        except (OSError, st.StateError) as exc:
            log(f"Could not count the links: {exc}")
        wake.wait(LINKS_EVERY_SECONDS)


def stop_child(child: subprocess.Popen, wait: float) -> None:
    """SIGTERM, then SIGKILL if it has not ended after `wait` seconds."""
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(wait)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def group_members(group: int) -> list[int]:
    """The live processes (not the finished ones waiting to be collected) in a process group."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if fields[0] != "Z" and int(fields[2]) == group:
            found.append(int(entry.name))
    return found


def stop_samba(child: subprocess.Popen, wait: float) -> None:
    """Stop Samba and every process it started. Each connection has its own Samba process, and
    one that outlives the main one keeps serving the old encrypted view: the unmount then finds
    it busy, and a Keeper stays connected to a view that no longer shows the new folders."""
    stop_child(child, wait)
    group = getattr(child, "pid", None)  # Samba runs in its own session, so this is its group
    if not isinstance(group, int):
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not group_members(group):
            return
        try:
            os.killpg(group, sig)
        except OSError:
            return
        deadline = time.monotonic() + (wait / 2 if sig == signal.SIGTERM else 5)
        while group_members(group) and time.monotonic() < deadline:
            time.sleep(0.1)
    if group_members(group):
        log("Some file share processes did not end; the encrypted view may stay busy.")


def supervise(
    view: subprocess.Popen,
    smbd: subprocess.Popen,
    *,
    stop: threading.Event | None = None,
    unmount: Callable = run,
    current: Callable[[], tuple[subprocess.Popen, subprocess.Popen]] | None = None,
    guard: threading.Lock | None = None,
) -> int:
    """Wait until the encrypted view or Samba ends, or a stop is asked for, then stop both.

    Samba stops first, so nothing is reading the view; then the view is unmounted. Returns 0
    after a requested stop and 1 when a child ended on its own (so Docker restarts it).

    The skip list can open the view and Samba again (`Starter.remount`). It does that while
    holding `guard`, and `current` then gives the two new children."""
    stop = stop or threading.Event()
    guard = guard or threading.Lock()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.wait(0.5):
        with guard:
            if current:
                view, smbd = current()
            if view.poll() is not None:
                log(
                    "The encrypted view stopped. Stopping the file share; Docker will start it "
                    "again."
                )
                break
            if smbd.poll() is not None:
                log(
                    "The file share stopped. Closing the encrypted view; Docker will start it "
                    "again."
                )
                break
    with guard:  # a change of the skip list in progress finishes first
        if current:
            view, smbd = current()
    requested = stop.is_set()
    if requested:
        log("Stopping.")
    stop_samba(smbd, 10)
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


WIREGUARD_EVERY_SECONDS = 30


def wireguard_alive(runner: Callable = subprocess.run) -> bool:
    return runner(["wg", "show", "wg0"], capture_output=True, check=False).returncode == 0


def apply_upload_limit(mbps: int | None, runner: Callable = run) -> None:
    """Clear any old cap on wg0, then cap everything sent to the Keepers at `mbps` in total
    (None: no cap). If the host cannot do it, say so and carry on."""
    speed.apply_limit(
        mbps,
        *render.upload_limit_commands(mbps),
        runner,
        log,
        limited="Uploads to Keepers are limited to {mbps} Mbit/s in total.",
        unlimited="Uploads to Keepers are not speed-limited.",
        failed="The upload limit could not be set on this system, so backups upload at full speed.",
    )


def restart_wireguard(directory: Path, net: store.Network, runner: Callable = run) -> None:
    """The built-in WireGuard has died: clear what it left, start it again and put the tunnel,
    its address and all Keepers back (their last addresses are in the settings)."""
    runner(["ip", "link", "del", "wg0"], check=False)
    proc.WG_SOCKET.unlink(missing_ok=True)
    wireguard_up(directory, net, True)
    apply_upload_limit(speed.parse_speed(os.environ.get(speed.SETTING)), runner)
    apply_keepers(directory, net, reload_samba=False)


def watch_wireguard(directory: Path, net: store.Network, stop: threading.Event) -> None:
    """Runs on its own thread, only with the built-in WireGuard: if it has died, starts it again.
    (A thread, not `supervise`: that one ends the container, and a new tunnel needs no restart.)"""
    interval = float(os.environ.get("RBS_TEST_TUNNEL_CHECK_SECONDS") or WIREGUARD_EVERY_SECONDS)
    while not stop.wait(interval):
        try:
            if not wireguard_alive():
                log("The built-in WireGuard had stopped. Starting it again.")
                restart_wireguard(directory, net)
                log("The private tunnel is back.")
        except Exception as exc:  # keep watching whatever happens
            log(f"Could not start the built-in WireGuard again; will retry ({type(exc).__name__}).")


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


def sync_samba_users(keepers: list[store.Keeper], runner: Callable = proc.run_captured) -> None:
    wanted = {k.smb_user: k.smb_password for k in keepers}
    names = {k.smb_user: k.name for k in keepers}
    for user in samba_users():
        if user not in wanted:
            runner(["smbpasswd", "-x", user], check=False)
            runner(["userdel", user], check=False)
            log("Removed a share account that no Keeper uses any more.")
    for user, password in wanted.items():
        if runner(["id", user], check=False) != 0:
            runner(["useradd", "--no-create-home", "--shell", "/usr/sbin/nologin", user])
            log(f"Made the share account for Keeper {names[user]}.")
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


def pairing_context(
    directory: Path, net: store.Network, folder_list: folders.Folders | None = None
) -> pairing.Context:
    def apply() -> None:
        reload(directory, net)

    return pairing.Context(
        directory=directory,
        net=net,
        endpoint=store.parse_endpoint(os.environ.get("SENDER_ENDPOINT"), net.subnet),
        reload=apply,
        tests=lambda keeper: pairing.sender_tests(directory, keeper),
        key_id=keyid.load,
        folders=(lambda: (folder_list.payload() or {}).get("folders", [])) if folder_list else None,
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


def start_folders(directory: Path, net: store.Network, stop: threading.Event) -> folders.Folders:
    """Look at the folders in /data every minute and tell paired Keepers (on the tunnel address
    only) which ones there are."""
    endpoint = ""
    if os.environ.get("SENDER_ENDPOINT", "").strip():
        try:
            endpoint = store.parse_endpoint(os.environ["SENDER_ENDPOINT"], net.subnet)
        except st.StateError:
            log("The Sender address is not usable, so it will not be shared with Keepers.")
    folder_list = folders.Folders(directory, log, endpoint=endpoint, tunnel_subnet=str(net.subnet))
    threading.Thread(target=folder_list.run, args=(stop, view_is_healthy), daemon=True).start()
    try:
        server = folders.make_server(
            folder_list,
            folders.keeper_allowed(directory, withheld_keepers),
            net.sender_addr,
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
    except OSError as exc:
        log(f"The folder list service is not started: {exc}")
    return folder_list


def start_pairing(
    directory: Path,
    net: store.Network,
    stop: threading.Event,
    folder_list: folders.Folders | None = None,
) -> None:
    """The pairing service listens on the tunnel address only. Without SENDER_ENDPOINT no
    code can be made, so it is not started."""
    try:
        ctx = pairing_context(directory, net, folder_list)
        server = pairing.make_server(ctx, net.sender_addr)
    except (st.StateError, OSError) as exc:
        log(f"The pairing service is not started: {exc}")
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=watch_pairing, args=(directory, net, stop), daemon=True).start()
    log(f"The pairing service is ready on port {render.PAIRING_PORT}.")


# --- web page ---------------------------------------------------------------------------------


def start_web(
    directory: Path,
    net: store.Network,
    stop: threading.Event,
    starter: Starter,
    folder_list: folders.Folders | None = None,
) -> None:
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
        notifier = notify.Notifier(
            directory, log=log, subnet=net.subnet, ready=starter.ready.is_set
        )
        monitor = web_status.Monitor(directory, silent_seconds=silent, log=log, notifier=notifier)
        starter.backups_running = monitor.backups_running

        def endpoint() -> str:
            return store.parse_endpoint(os.environ.get("SENDER_ENDPOINT"), net.subnet)

        ctx = web.Context(
            directory=directory,
            net=net,
            auth=auth,
            monitor=monitor,
            notifier=notifier,
            endpoint=endpoint,
            reload=lambda: reload(directory, net),
            links=link_report,
            folders=folder_list.snapshot if folder_list else None,
            env_password=outcome,
            waiting=starter.waiting,
            start_fresh=starter.start_fresh,
            rebuild=starter.rebuild,
            check_kit=lambda text: kitcheck.check(text, directory, check_conf),
            skip_pending=starter.skip_pending,
            skip_waiting=monitor.running_keepers,
            skip_changed=starter.skip_wake.set,
            sender_address=folder_list.sender_address if folder_list else None,
        )
        server = web.make_server(ctx)
    except (st.StateError, OSError, ValueError) as exc:
        log(f"The web page is not started: {exc}")
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=monitor.run, args=(stop, log), daemon=True).start()
    threading.Thread(target=notifier.run, args=(stop,), daemon=True).start()
    log(f"The web page is ready on port {web.PORT}.")


# --- the skip list ----------------------------------------------------------------------------

SKIP_CHECK_SECONDS = 30
SKIP_MAX_WAIT_SECONDS = 3 * 3600  # then the view is opened again even if files are open
SKIP_MAX_RUNNING_SECONDS = 24 * 3600  # the longest a running backup is waited for


def watch_skip(
    starter: Starter,
    stop: threading.Event,
    *,
    busy: Callable[[], bool] = skip.files_open,
    clock: Callable[[], float] = time.monotonic,
    backups_running: Callable[[], bool] | None = None,
) -> None:
    """Runs on its own thread: a changed skip list is applied (the view opened again) as soon as
    no Keeper has files open and no Keeper says a backup is running. A running backup is waited
    for up to 24 hours; files left open when no backup is running (a stuck connection) hold it
    back for at most 3 hours."""
    running_now = backups_running or starter.backups_running
    since: float | None = None
    pause = float(os.environ.get("RBS_TEST_SKIP_SECONDS") or SKIP_CHECK_SECONDS)
    while not stop.is_set():
        try:
            if starter.skip_pending():
                since = clock() if since is None else since
                waited = clock() - since
                running = running_now()
                files_open = busy()
                if running:
                    timed_out = waited >= SKIP_MAX_RUNNING_SECONDS
                else:
                    timed_out = waited >= SKIP_MAX_WAIT_SECONDS
                if timed_out or not (running or files_open):
                    if running or files_open:
                        reason = (
                            "A Keeper was still running a backup after 24 hours"
                            if running
                            else "A Keeper had files open for 3 hours with no backup running"
                        )
                        log(
                            f"{reason}, so the new list of files to skip is applied now; a copy "
                            "using those files at this moment may need to run again."
                        )
                    starter.remount()
                    since = None
            else:
                since = None
        except (OSError, st.StateError, subprocess.SubprocessError) as exc:
            log(f"Could not apply the list of files to skip: {exc}")
        starter.skip_wake.wait(pause)
        starter.skip_wake.clear()


# --- start ------------------------------------------------------------------------------------


class Starter:
    """Opens the encrypted view and the file share, once there are keys. At a normal start that
    is right away; a fresh Sender calls `start_fresh` or `rebuild` from the web page, which then
    open them without a restart. `lock` makes sure only one choice is ever made."""

    def __init__(self, directory: Path, net: store.Network) -> None:
        self.directory = directory
        self.net = net
        self.lock = threading.Lock()
        self.ready = threading.Event()  # the view and the share are open
        self.failed = threading.Event()  # opening them failed after the keys were saved
        self.closed = False  # a stop was asked for: no new choice is taken
        self.view: subprocess.Popen | None = None
        self.smbd: subprocess.Popen | None = None
        self.applied: list[str] = []  # the skip list the open view uses
        self.guard = threading.Lock()  # held while the view and Samba are opened again
        self.skip_wake = threading.Event()
        # True while a Keeper says a backup is running (the web page's monitor fills this in)
        self.backups_running: Callable[[], bool] = lambda: False
        self.after_remount: Callable[[], None] = lambda: None  # e.g. look at the folders again

    def children(self) -> tuple[subprocess.Popen, subprocess.Popen]:
        return self.view, self.smbd

    def skip_pending(self) -> bool:
        """The saved skip list is not the one the open view uses yet."""
        if not self.ready.is_set():
            return False
        try:
            return skip.effective(self.directory) != self.applied
        except st.StateError:
            return False

    def remount(self) -> None:
        """Open the encrypted view again with the saved skip list, and Samba with it (so it
        serves the new view). The Keepers' shares go stale for a moment; they mount them again
        by themselves at their next folder check."""
        with self.guard:
            patterns = skip.effective(self.directory)
            log("Applying the new list of files to skip: closing the encrypted view.")
            stop_samba(self.smbd, 10)
            run(["fusermount3", "-u", render.ENC_DIR], check=False)
            stop_child(self.view, 10)
            if os.path.ismount(render.ENC_DIR):
                run(["fusermount3", "-u", "-z", render.ENC_DIR], check=False)
            self.view = mount_view(self.directory, patterns)
            self.applied = patterns
            self.smbd = start_smbd()
            log("The encrypted view and the file share are open again with the new list.")
        self.after_remount()

    def waiting(self) -> bool:
        return not self.ready.is_set() and keys_missing(self.directory)

    def prepare(self) -> None:
        """The fingerprint of the keys, then the encrypted view."""
        current = keyid.compute(self.directory)
        keyid.save(current)
        for name in record_key_ids(self.directory, current):
            log(f"Recorded the encryption keys now in use for {name!r}.")
        patterns = _startup_patterns(self.directory)
        self.view = mount_view(self.directory, patterns)
        self.applied = patterns
        log("The encrypted view of /data is open (read-only).")

    def share(self) -> None:
        kept = store.load(self.directory)
        store_removed_shares({k.share for k in kept if k.id not in withheld_keepers(kept)})
        log("Starting the file share.")
        self.smbd = start_smbd()
        self.ready.set()

    def _open_late(self) -> None:
        """After the choice: the same steps a normal start takes, on the running tunnel."""
        try:
            self.prepare()
            apply_keepers(self.directory, self.net, reload_samba=False)
            self.share()
            self.after_remount()
        except BaseException:
            if self.view is not None:
                stop_child(self.view, 10)
                run(["fusermount3", "-u", "-z", render.ENC_DIR], check=False)
            self.failed.set()
            raise

    def _choose(self, save: Callable[[], None]) -> None:
        with self.lock:
            if self.closed:
                raise st.StateError("The Sender is stopping.")
            if not keys_missing(self.directory) or self.ready.is_set():
                raise st.StateError(rebuild.ALREADY)
            save()
            self._open_late()

    def start_fresh(self) -> None:
        def save() -> None:
            init_view(self.directory)
            log("Made the encrypted view's password and settings (the owner chose to start fresh).")

        self._choose(save)

    def rebuild(self, text: str) -> None:
        def save() -> None:
            config, password = rebuild.check(text, self.directory, check_conf)
            rebuild.save(self.directory, config, password)
            web_kit.mark_saved(self.directory, time.time())  # the owner has the kit: they gave it
            log("Saved the encryption settings from the owner's recovery kit.")

        self._choose(save)

    def wait(self, stop: threading.Event) -> str:
        """Until the owner has chosen and the share is open. Returns "ready", "failed" or "stop"."""
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        while not (stop.is_set() or self.failed.is_set()):
            if self.ready.wait(0.5):
                return "ready"
        with self.lock:  # a choice in the middle of opening finishes first
            self.closed = True
            if self.ready.is_set():
                return "ready"
        return "failed" if self.failed.is_set() else "stop"


def start() -> int:
    log(f"Starting {banner()}.")
    upload = speed.parse_speed(os.environ.get(speed.SETTING))
    net, directory = settings()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    Path("/run/rbs").mkdir(mode=0o700, parents=True, exist_ok=True)
    waiting = keys_missing(directory)
    if not waiting and init_view(directory):
        log("Made the encrypted view's password and settings (first start).")
    if init_wireguard_key(directory):
        log("Made the Sender's WireGuard key (first start).")
    with store.locked(directory):
        pairing.expire(directory, time.time())
    starter = Starter(directory, net)
    if waiting:
        keyid.FILE.unlink(missing_ok=True)  # nothing from an earlier run is known now
    else:
        starter.prepare()
    mode = wireguard_up(directory, net, os.environ.get("RBS_WG_USERSPACE") == "1")
    log(f"The private tunnel is up ({mode}).")
    apply_upload_limit(upload)
    apply_keepers(directory, net, reload_samba=False)
    if not waiting:
        starter.share()
    stop = threading.Event()
    links_wake = threading.Event()
    threading.Thread(target=watch_links, args=(directory, stop, links_wake), daemon=True).start()
    threading.Thread(target=watch_endpoints, args=(directory, stop), daemon=True).start()
    if mode == "userspace":
        threading.Thread(target=watch_wireguard, args=(directory, net, stop), daemon=True).start()
    folder_list = start_folders(directory, net, stop)

    def view_changed() -> None:
        folder_list.wake.set()
        links_wake.set()

    starter.after_remount = view_changed
    start_pairing(directory, net, stop, folder_list)
    start_web(directory, net, stop, starter, folder_list)
    threading.Thread(target=watch_skip, args=(starter, stop), daemon=True).start()
    if waiting:
        log("No encryption keys yet. Waiting for the owner to choose on the web page.")
        outcome = starter.wait(stop)
        if outcome != "ready":
            log("Stopping.")
            return 0 if outcome == "stop" else 1
    return supervise(
        starter.view, starter.smbd, stop=stop, current=starter.children, guard=starter.guard
    )


# --- Keeper commands --------------------------------------------------------------------------


_APPLY = {True: "Applied.", False: "It will apply at the next start."}


def refuse_while_waiting(directory: Path) -> None:
    """A new Sender must be set up on its web page before any Keeper is added."""
    if keys_missing(directory):
        raise st.StateError(CHOOSE_FIRST)


def keeper_add(name: str, out: Path, remote_screen_key: str) -> int:
    net, directory = settings()
    refuse_while_waiting(directory)
    endpoint = store.parse_endpoint(os.environ.get("SENDER_ENDPOINT"), net.subnet)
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
    refuse_while_waiting(directory)
    endpoint = store.parse_endpoint(os.environ.get("SENDER_ENDPOINT"), net.subnet)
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
        if w.state == "done":
            continue
        state = "waiting" if w.state == "waiting" else "pairing"
        print(f"{w.id}\t{w.name}\t{w.addr}\t-\t{state}")
    return 0


def link_report() -> tuple[int, list[str]]:
    try:
        report = json.loads(LINKS_FILE.read_text(encoding="utf-8"))
        count = int(report["links_not_backed_up"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0, []
    paths = report.get("paths")
    if not isinstance(paths, list):
        return count, []
    return count, [path for path in paths if web_stops.plain_ok(path)]


def health() -> int:
    """Exit 0 when the view is open. Prints one JSON line (the web UI will read it)."""
    ok = view_is_healthy()
    waiting = not ok and keys_missing(
        Path(os.environ.get("RBS_APPDATA", str(store.DEFAULT_DIR)))
    )  # waiting for the owner's choice: not a failure
    state = "ok" if ok else "waiting" if waiting else "down"
    print(json.dumps({"view": state, "links_not_backed_up": link_report()[0]}))
    return 0 if ok or waiting else 1


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="rbs-sender")
    parser.add_argument("--version", action="version", version=banner())
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("start")
    sub.add_parser("reload")
    sub.add_parser("health")
    restore_cmd = sub.add_parser("restore")
    restore_cmd.add_argument(
        "--name",
        help="put the files in a folder of this name inside /restored (for example the "
        "folder's own name)",
    )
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

        return restore.restore(name=args.name)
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
