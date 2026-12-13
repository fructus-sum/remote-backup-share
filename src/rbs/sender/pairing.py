"""Pairing on the Sender: making a code, the pairing service, the Sender's own tests, rollback.

A code (`rbs-sender keeper invite <name>`) saves a waiting entry in `/appdata/pairing/` and a
one-time WireGuard peer for it. The Keeper dials in with the one-time key and talks to the
pairing service on the Sender's tunnel address (port 7480, plain HTTP inside WireGuard):

    POST /pair/start    {token, wg_public, ssh_host_key, names_key}
        -> {preshared_key, remote_screen_key, smb_user, smb_password, share, key_id}
        (`key_id` is the fingerprint of the Sender's encryption keys; the Keeper checks it
        against the one its older backups were made with)
        The Keeper's permanent entry is made and the one-time peer is swapped for it.
    POST /pair/result   {token, ok, step, posix, results}
        With ok, the Sender runs its own tests (remote screen over SSH with the pinned host
        key, then the names service with the Keeper's key). If everything passes the code is
        used up. Any failure removes everything made for this Keeper and the same code works
        again until it runs out.

Every request needs the token, must come from the address reserved for the code, and is
refused when the body is too large or a field is not valid. Replies are sent before the
peers are swapped or rolled back, because that cuts the Keeper's current tunnel session. After
/pair/start the swap also waits `SWAP_DELAY_SECONDS`: a reply that has been written can still
be on its way, and the swap would drop it (the Keeper then times out and pairing stalls until
the started entry is rolled back).
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from rbs import logs, proc
from rbs import pairing_code as pc
from rbs import state as st
from rbs.sender import render, store

MAX_BODY = 4096
STARTED_WINDOW_SECONDS = 15 * 60
CHECK_EVERY_SECONDS = 600
# After the reply to /pair/start, wait this long before the swap cuts the one-time tunnel, so
# the reply (and any resend of it) reaches the Keeper first. Without it the swap could win.
SWAP_DELAY_SECONDS = 2.0
_NAMES_KEY = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_STEP = re.compile(r"^[^\x00-\x1f\x7f]{0,500}$")
_RESULT_NAME = re.compile(r"^[a-z_]{1,30}$")

NOT_VALID = "This pairing code is not valid."
RAN_OUT = "This pairing code has run out. Make a new one on the Sender."


def log(message: str) -> None:
    logs.log("sender", message)


# --- waiting entries --------------------------------------------------------------------------


def _closed(w: store.Waiting, now: float) -> bool:
    """A finished pairing only keeps its Keeper's address open for a short time after the
    finish (`started_until`), long enough for a repeated final call."""
    return w.state == "done" and now >= w.started_until


def live_entries(directory: Path, now: float) -> tuple[list[store.Waiting], list[str]]:
    """The entries whose one-time peer must be live (state "waiting"), and the addresses that
    may reach the pairing port (state "waiting" or "started"). Out-of-date entries are left
    out here and removed by `expire`. A "done" entry keeps its Keeper's address open, so a Keeper
    that missed the reply to its final call can repeat it, for a quarter of an hour."""
    entries = [w for w in store.load_waiting(directory) if now < w.expires and not _closed(w, now)]
    return [w for w in entries if w.state == "waiting"], [w.addr for w in entries]


def invite(
    name: str,
    directory: Path,
    net: store.Network,
    endpoint: str,
    *,
    now: Callable[[], float] = time.time,
    genkey: Callable[[], str] = proc.wg_genkey,
    pubkey: Callable[[str], str] = proc.wg_pubkey,
    genpsk: Callable[[], str] = proc.wg_genpsk,
    token: Callable[[], str] = lambda: secrets.token_urlsafe(24),
) -> tuple[str, store.Waiting]:
    """Make a code and save its waiting entry. The caller must hold `store.locked()` and
    then apply the change to the running Sender. Nothing is saved on an error."""
    if not store._NAME.match(name):
        raise st.StateError("The Keeper's name must be 1 to 64 characters on one line.")
    keepers = store.load(directory)
    waiting = store.load_waiting(directory)
    if any(k.name == name for k in keepers) or any(w.name == name for w in waiting):
        raise st.StateError(f"A Keeper called {name!r} already exists or has a code waiting.")
    sender_pub = store.sender_public_key(directory)
    addr = store.next_address(net, [k.addr for k in keepers] + [w.addr for w in waiting])
    private = genkey()
    secret = token()
    psk = genpsk()
    entry_id = secrets.token_hex(4)
    while entry_id in {w.id for w in waiting}:
        entry_id = secrets.token_hex(4)
    expires = int(now()) + pc.LIFETIME_SECONDS
    code = pc.Code(
        endpoint=endpoint,
        sender_pub=sender_pub,
        bootstrap_key=private,
        bootstrap_psk=psk,
        keeper_addr=addr,
        sender_addr=net.sender_addr,
        token=secret,
        expires=expires,
    )
    entry = store.Waiting(
        id=entry_id,
        name=name,
        token_hash=pc.token_hash(secret),
        bootstrap_pub=pubkey(private),
        bootstrap_psk=psk,
        addr=addr,
        expires=float(expires),
    )
    text = pc.encode(code)
    store.save_waiting(entry, directory)
    return text, entry


def rollback_keeper(directory: Path, keeper_id: str) -> None:
    """Remove everything made for a Keeper in the middle of pairing (its entry, its remote-screen
    key). The caller applies the change to the running Sender afterwards."""
    if not keeper_id:
        return
    try:
        store.remove_keeper(keeper_id, directory)
    except st.StateError:
        pass  # already gone


def expire(directory: Path, now: float) -> bool:
    """Remove codes that ran out (with anything made for them), and take back a Keeper whose
    tests did not finish in time (its code waits again). True when something changed. The
    caller must hold `store.locked()` and apply the change to the running Sender."""
    changed = False
    for w in store.load_waiting(directory):
        if now >= w.expires or _closed(w, now):
            if w.state != "done":  # a finished pairing keeps its Keeper
                rollback_keeper(directory, w.keeper_id)
            store.delete_waiting(w.id, directory)
            if w.state != "done":
                log(f"Pairing '{w.name}': the pairing code ran out and was removed.")
            changed = True
        elif w.state == "started" and now >= w.started_until:
            log(
                f"Pairing '{w.name}': the Keeper's tests did not finish in time; it was taken back."
            )
            rollback_keeper(directory, w.keeper_id)
            w.state, w.keeper_id, w.started_until = "waiting", "", 0.0
            store.save_waiting(w, directory)
            changed = True
    return changed


# --- changes the owner makes (command line and web page) --------------------------------------


def invite_and_apply(
    directory: Path,
    net: store.Network,
    endpoint: str,
    name: str,
    reload: Callable[[], bool],
) -> tuple[str, store.Waiting, bool]:
    """Make a code and apply it to the running Sender (`reload` returns False when the Sender
    is not running). Nothing is kept when applying fails. Returns the code, its entry, and
    whether it was applied."""
    with store.locked(directory):
        text, entry = invite(name, directory, net, endpoint)
        try:
            running = reload()
        except BaseException:
            store.delete_waiting(entry.id, directory)
            raise
    return text, entry, running


def remove_and_apply(
    directory: Path, ref: str, reload: Callable[[], bool]
) -> tuple[store.Keeper, bool]:
    """Remove a Keeper (all its keys and accounts) and apply that to the running Sender."""
    with store.locked(directory):
        gone = store.remove_keeper(ref, directory)
        running = reload()
    return gone, running


def cancel_and_apply(directory: Path, entry_id: str, reload: Callable[[], bool]) -> store.Waiting:
    """Cancel a waiting code: its entry and its one-time peer go (and the Keeper made for it,
    if its pairing had started)."""
    with store.locked(directory):
        found = next((w for w in store.load_waiting(directory) if w.id == entry_id), None)
        if found is None or found.state == "done":
            raise st.StateError("That code is not waiting any more.")
        rollback_keeper(directory, found.keeper_id)
        store.delete_waiting(found.id, directory)
        reload()
    return found


# --- the Sender's own tests -------------------------------------------------------------------


def remote_screen_command(keeper: store.Keeper, key: Path, known_hosts: Path) -> list[str]:
    """The `ssh` command that opens a Keeper's remote screen: its own key, its pinned host key
    (the file `known_hosts` holds only that one line) and no passwords. The Keeper's forced
    command decides what runs, whatever is asked here."""
    known_hosts.write_text(f"{keeper.addr} {keeper.ssh_host_key}\n", encoding="utf-8")
    return [
        "ssh", "-tt", "-F", "/dev/null", "-i", str(key), "-o", "BatchMode=yes",
        "-o", "IdentitiesOnly=yes", "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", "GlobalKnownHostsFile=/dev/null", "-o", "StrictHostKeyChecking=yes",
        "-o", "ConnectTimeout=8", "-o", "LogLevel=ERROR", f"rbs-remote@{keeper.addr}",
    ]  # fmt: skip


def check_remote_screen(directory: Path, keeper: store.Keeper, seconds: float = 8.0) -> str | None:
    """Open the remote screen the way the web UI will: the Keeper's own key, its pinned host
    key, no passwords. It counts as open when the session stays up (the screen waits for
    keys); a refused login or a host key that does not match ends it at once with 255."""
    key = store.screen_key_path(keeper.id, directory)
    if not key.is_file() or not keeper.ssh_host_key:
        return "The Sender has no remote-screen key for this Keeper."
    with tempfile.TemporaryDirectory() as tmp:
        known = Path(tmp) / "known_hosts"
        cmd = remote_screen_command(keeper, key, known)
        try:
            child = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
        except OSError:
            return "The Sender could not start its SSH program."
        try:
            child.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            return None
        if child.returncode == 255:
            return "The Sender could not open the remote screen on the Keeper."
        return None


def names_get(keeper: store.Keeper, path: str, seconds: float = 8.0) -> dict:
    """Read one JSON page of the Keeper's names service with its key. Raises OSError (this
    includes timeouts and URLError) or ValueError when it does not answer properly."""
    request = urllib.request.Request(
        f"http://{keeper.addr}:{render.NAMES_PORT}{path}",
        headers={"Authorization": f"Bearer {keeper.names_key}"},
    )
    with urllib.request.urlopen(request, timeout=seconds) as reply:  # noqa: S310
        data = json.loads(reply.read(1_000_000))
        if reply.status != 200 or not isinstance(data, dict):
            raise OSError(reply.status)
        return data


def check_names(keeper: store.Keeper, seconds: float = 8.0) -> str | None:
    for path in ("/v1/status", "/v1/stops"):
        try:
            names_get(keeper, path, seconds)
        except (OSError, ValueError):
            return "The Sender could not read the Keeper's status with its key."
    return None


def sender_tests(directory: Path, keeper: store.Keeper) -> str | None:
    """None when the Sender's tests pass, else a plain message about the first that failed."""
    return check_remote_screen(directory, keeper) or check_names(keeper)


# --- the service ------------------------------------------------------------------------------


@dataclass
class Context:
    directory: Path
    net: store.Network
    endpoint: str
    reload: Callable[[], None]
    tests: Callable[[store.Keeper], str | None]
    now: Callable[[], float] = time.time
    genpsk: Callable[[], str] = proc.wg_genpsk
    screen_key: Callable[[Path], str] | None = None
    key_id: Callable[[], str] = lambda: ""  # this start's key fingerprint ("" = unknown)
    folders: Callable[[], list[dict]] | None = None  # the folders to back up, for the first config
    sleep: Callable[[float], None] = time.sleep


@dataclass
class Reply:
    status: int
    body: dict
    after: Callable[[], None] | None = None


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def make_screen_key(path: Path) -> str:
    """Make an SSH key pair at `path` (private) and `path.pub`. Returns the public key line."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for old in (path, path.with_name(path.name + ".pub")):
        old.unlink(missing_ok=True)
    proc.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(path)])
    return " ".join(path.with_name(path.name + ".pub").read_text().split()[:2])


def drop_key(path: Path) -> None:
    path.unlink(missing_ok=True)
    path.with_name(path.name + ".pub").unlink(missing_ok=True)


def _entry_for(
    ctx: Context, body: dict, client: str, wanted_state: str, *also: str
) -> store.Waiting:
    token = body.get("token")
    if not isinstance(token, str) or not 20 <= len(token) <= 100:
        raise Refused(403, NOT_VALID)
    digest = pc.token_hash(token)
    found = None
    for w in store.load_waiting(ctx.directory):
        if hmac.compare_digest(w.token_hash, digest):
            found = w
    if found is None or client != found.addr:
        raise Refused(403, NOT_VALID)
    if ctx.now() >= found.expires:
        raise Refused(410, RAN_OUT)
    if _closed(found, ctx.now()):
        raise Refused(403, NOT_VALID)
    if found.state not in (wanted_state, *also):
        raise Refused(409, "This pairing code is already being used.")
    return found


def _text(body: dict, name: str, pattern: re.Pattern[str], limit: int) -> str:
    value = body.get(name)
    if not isinstance(value, str) or len(value) > limit or not pattern.match(value):
        raise Refused(400, f"The field {name!r} is not valid.")
    return value


def handle_start(ctx: Context, body: dict, client: str) -> Reply:
    entry = _entry_for(ctx, body, client, "waiting")
    wg_public = body.get("wg_public")
    if not pc.key_ok(wg_public):
        raise Refused(400, "The field 'wg_public' is not valid.")
    host_key = _text(body, "ssh_host_key", st._SSH_KEY, 600)
    names_key = _text(body, "names_key", _NAMES_KEY, 128)
    in_use = {k.public_key for k in store.load(ctx.directory)} | {entry.bootstrap_pub}
    if wg_public in in_use:
        raise Refused(400, "The field 'wg_public' is not valid.")
    key_path = store.screen_key_path("new-" + entry.id, ctx.directory)
    try:
        screen_pub = (ctx.screen_key or make_screen_key)(key_path)
        keeper, _, smb_password = store.add_keeper(
            entry.name,
            ctx.directory,
            ctx.net,
            ctx.endpoint,
            screen_pub,
            genpsk=ctx.genpsk,
            public_key=wg_public,
            addr=entry.addr,
            ssh_host_key=host_key,
            names_key=names_key,
            key_id=ctx.key_id(),
            now=lambda: datetime.fromtimestamp(ctx.now(), UTC),
        )
    except st.StateError as exc:
        drop_key(key_path)
        raise Refused(409, str(exc)) from exc
    except BaseException:
        drop_key(key_path)
        raise
    final = store.screen_key_path(keeper.id, ctx.directory)
    try:
        key_path.replace(final)
        drop_key(key_path)
        entry.state, entry.keeper_id = "started", keeper.id
        entry.started_until = ctx.now() + STARTED_WINDOW_SECONDS
        store.save_waiting(entry, ctx.directory)
    except BaseException:
        rollback_keeper(ctx.directory, keeper.id)
        drop_key(key_path)
        raise

    log(f"Pairing '{keeper.name}': a Keeper used the pairing code and reached the pairing service.")

    def after() -> None:
        ctx.sleep(SWAP_DELAY_SECONDS)  # let the reply reach the Keeper before the swap
        try:
            ctx.reload()  # swaps the one-time peer for the permanent one, opens the share
        except Exception as exc:  # the Keeper will time out; take everything back
            log(f"Pairing '{entry.name}': could not set up the new Keeper ({exc}); taking it back.")
            take_back(ctx, entry)
        else:
            log(f"Pairing '{keeper.name}': the Keeper is set up here; waiting for its tests.")

    return Reply(
        200,
        {
            "preshared_key": keeper.preshared_key,
            "remote_screen_key": keeper.remote_screen_key,
            "smb_user": keeper.smb_user,
            "smb_password": smb_password,
            "share": keeper.share,
            "key_id": keeper.key_id,
            "folders": {"format": 1, "folders": ctx.folders() if ctx.folders else []},
        },
        after,
    )


def take_back(ctx: Context, entry: store.Waiting) -> None:
    """Undo a pairing that did not pass: remove what was made, let the same code work again
    (unless it ran out), and apply the change."""
    rollback_keeper(ctx.directory, entry.keeper_id)
    if ctx.now() >= entry.expires:
        store.delete_waiting(entry.id, ctx.directory)
        log(f"Pairing '{entry.name}': taken back. The pairing code has run out.")
    else:
        log(f"Pairing '{entry.name}': taken back. The same pairing code can be used again.")
        entry.state, entry.keeper_id, entry.started_until = "waiting", "", 0.0
        store.save_waiting(entry, ctx.directory)
    try:
        ctx.reload()
    except Exception as exc:
        log(f"Pairing '{entry.name}': could not apply the take-back ({exc}).")


def handle_result(ctx: Context, body: dict, client: str) -> Reply:
    entry = _entry_for(ctx, body, client, "started", "done")
    if entry.state == "done":  # the Keeper did not get our answer and is asking again
        return Reply(200, {"ok": True})
    ok = body.get("ok")
    if not isinstance(ok, bool):
        raise Refused(400, "The field 'ok' is not valid.")
    step = body.get("step", "")
    if not isinstance(step, str) or not _STEP.match(step):
        raise Refused(400, "The field 'step' is not valid.")
    posix = body.get("posix", False)
    if not isinstance(posix, bool):
        raise Refused(400, "The field 'posix' is not valid.")
    results = body.get("results", {})
    if not isinstance(results, dict) or len(results) > 20:
        raise Refused(400, "The field 'results' is not valid.")
    for key, value in results.items():
        if not _RESULT_NAME.match(str(key)) or not isinstance(value, bool):
            raise Refused(400, "The field 'results' is not valid.")
    keepers = store.load(ctx.directory)
    keeper = next((k for k in keepers if k.id == entry.keeper_id), None)
    if keeper is None:
        raise Refused(409, "Pairing has not started for this code.")
    shown = "; ".join(
        f"{pc.check_words(k)}: {'passed' if v else 'FAILED'}" for k, v in sorted(results.items())
    )
    log(f"Pairing {keeper.name!r}: the Keeper's own tests: {shown or 'none sent'}")
    problem = None if ok else (step or "The Keeper's tests did not pass.")
    if ok:
        problem = ctx.tests(keeper)
        log(f"Pairing {keeper.name!r}: the Sender's own tests: {problem or 'all passed'}")
    if problem:
        log(f"Pairing {keeper.name!r} failed: {problem}")
        return Reply(200, {"ok": False, "step": problem}, lambda: take_back(ctx, entry))
    keeper.posix = posix
    store.save(keepers, ctx.directory)
    entry.state, entry.started_until = "done", ctx.now() + STARTED_WINDOW_SECONDS
    # the code is used up; kept until it runs out so a repeat gets "ok"
    store.save_waiting(entry, ctx.directory)
    log(f"Pairing {keeper.name!r}: finished. The Keeper is paired.")
    return Reply(200, {"ok": True}, ctx.reload)


ROUTES = {"/pair/start": handle_start, "/pair/result": handle_result}


def make_server(ctx: Context, address: str, port: int = render.PAIRING_PORT) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "rbs"
        sys_version = ""
        timeout = 30
        # Send each reply as one write, straight away: unbuffered, the headers and the body go
        # out as two writes, and Nagle can hold the body back until the Keeper's ACK comes in,
        # by which time the swap after /pair/start may have cut the one-time tunnel.
        wbufsize = -1
        disable_nagle_algorithm = True

        def _send(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            route = ROUTES.get(self.path)
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                length = -1
            if route is None:
                return self._send(404, {"error": "Not found."})
            if not 0 < length <= MAX_BODY:
                return self._send(413, {"error": "The request is too large or empty."})
            try:
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._send(400, {"error": "The request is not valid."})
            try:
                with store.locked(ctx.directory):
                    try:
                        reply = route(ctx, body, self.client_address[0])
                    except Refused as exc:
                        log(
                            f"Pairing: a request from {self.client_address[0]} was refused: "
                            f"{exc.message}"
                        )
                        return self._send(exc.status, {"error": exc.message})
                    self._send(reply.status, reply.body)
                    if reply.after:
                        reply.after()
            except Exception as exc:
                log(f"Pairing: a request could not be handled ({exc}).")
                try:
                    self._send(500, {"error": "The Sender could not do that."})
                except OSError:
                    pass

        def do_GET(self) -> None:  # noqa: N802
            self._send(405, {"error": "Not allowed."})

        def log_message(self, fmt: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer((address, port), Handler)
    server.daemon_threads = True
    return server
