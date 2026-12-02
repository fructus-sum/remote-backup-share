"""The remote screen in the browser: a terminal page, a one-time ticket, a WebSocket bridge.

The page runs xterm.js (a copy kept in the image, checked against `SHA256SUMS` at start). The
browser opens one WebSocket to `/screen/<id>/ws?t=<ticket>`; this module bridges it to an `ssh`
process on a pseudo terminal. That process is exactly what `pairing.check_remote_screen` runs:
the Keeper's own remote-screen key, its pinned host key, `rbs-remote` as the user. The Keeper's
forced command decides what runs there, so nothing but BC's remote screen is possible.

Messages: terminal bytes are BINARY frames both ways. The browser sends window sizes as TEXT
(`{"cols": 80, "rows": 24}`); the server sends `{"closed": "<reason>"}` as TEXT just before it
closes. Nothing typed or shown is ever logged.
"""

from __future__ import annotations

import fcntl
import hashlib
import html
import json
import os
import secrets
import select
import socket
import struct
import subprocess
import tempfile
import termios
import threading
import time
from collections.abc import Callable
from pathlib import Path

from rbs.sender import pairing, store, web_ws

TICKET_SECONDS = 120
MAX_TICKETS = 100
IDLE_SECONDS = 30 * 60
XTERM_DIR = Path("/usr/share/rbs/xterm")
ASSETS = {  # URL name -> (file, content type)
    "xterm.js": ("xterm.js", "text/javascript; charset=utf-8"),
    "addon-fit.js": ("addon-fit.js", "text/javascript; charset=utf-8"),
    "xterm.css": ("xterm.css", "text/css; charset=utf-8"),
}

REASONS = {
    "ended": "The remote screen has closed.",
    "idle": "The remote screen has closed, because nothing was typed for 30 minutes.",
    "logout": "The remote screen has closed, because you were logged out.",
    "unreachable": (
        "The Sender could not reach this Keeper, so the remote screen has closed. Is the "
        "Keeper switched on and running?"
    ),
    "in_use": (
        "The remote screen for this Keeper is already open somewhere else, so this one has closed."
    ),
}


# --- the copy of xterm.js -----------------------------------------------------------------------


def load_assets(directory: Path = XTERM_DIR) -> dict[str, tuple[bytes, str]]:
    """The files of the terminal page, read once and checked against `SHA256SUMS`. Returns {}
    (and the remote screen is switched off) when one is missing or does not match."""
    try:
        sums = {}
        for line in (directory / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
            digest, _, name = line.partition("  ")
            sums[name.strip()] = digest.strip()
        found = {}
        for url, (name, kind) in ASSETS.items():
            data = (directory / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != sums.get(name):
                return {}
            found[url] = (data, kind)
    except OSError:
        return {}
    return found


# --- tickets and the one-screen-per-Keeper rule -------------------------------------------------


class Tickets:
    """One-time tickets for opening a screen: tied to a session and a Keeper, short-lived."""

    def __init__(self, now: Callable[[], float] = time.time, seconds: float = TICKET_SECONDS):
        self.now = now
        self.seconds = seconds
        self._items: dict[str, tuple[str, str, float]] = {}
        self._lock = threading.Lock()

    def issue(self, session_sha: str, keeper_id: str) -> str:
        with self._lock:
            now = self.now()
            self._items = {t: v for t, v in self._items.items() if v[2] > now}
            while len(self._items) >= MAX_TICKETS:
                del self._items[min(self._items, key=lambda t: self._items[t][2])]
            ticket = secrets.token_urlsafe(24)
            self._items[ticket] = (session_sha, keeper_id, now + self.seconds)
            return ticket

    def use(self, ticket: str, session_sha: str, keeper_id: str) -> bool:
        """True once, for the session and Keeper the ticket was made for, before it runs out."""
        with self._lock:
            found = self._items.pop(ticket, None)
        if found is None:
            return False
        sha, kid, until = found
        return secrets.compare_digest(sha, session_sha) and kid == keeper_id and until > self.now()


class Screens:
    """Which Keepers have a screen open (one each)."""

    def __init__(self) -> None:
        self._open: set[str] = set()
        self._lock = threading.Lock()

    def take(self, keeper_id: str) -> bool:
        with self._lock:
            if keeper_id in self._open:
                return False
            self._open.add(keeper_id)
            return True

    def release(self, keeper_id: str) -> None:
        with self._lock:
            self._open.discard(keeper_id)


# --- the handshake ------------------------------------------------------------------------------


def upgrade_error(headers: dict[str, str], method: str) -> str:
    """ "" when the request is a proper WebSocket opening, else why not (for tests and logs)."""
    lower = {k.lower(): v for k, v in headers.items()}
    if method != "GET":
        return "not a GET"
    if lower.get("upgrade", "").strip().lower() != "websocket":
        return "no upgrade"
    if "upgrade" not in [p.strip().lower() for p in lower.get("connection", "").split(",")]:
        return "no connection upgrade"
    if lower.get("sec-websocket-version", "").strip() != "13":
        return "wrong version"
    if not web_ws.key_ok(lower.get("sec-websocket-key", "").strip()):
        return "bad key"
    return ""


def handshake_reply(key: str) -> bytes:
    return (
        "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {web_ws.accept_key(key.strip())}\r\n"
        "Cache-Control: no-store\r\n\r\n"
    ).encode("ascii")


# --- the bridge ---------------------------------------------------------------------------------


def set_size(fd: int, cols: int, rows: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def parse_size(payload: bytes) -> tuple[int, int] | None:
    try:
        data = json.loads(payload)
        cols, rows = data["cols"], data["rows"]
    except (ValueError, KeyError, TypeError):
        return None
    if not all(isinstance(n, int) and not isinstance(n, bool) for n in (cols, rows)):
        return None
    return max(20, min(500, cols)), max(5, min(200, rows))


def _closing(sock: socket.socket, reason: str, code: int = web_ws.OK) -> None:
    try:
        sock.settimeout(3)
        sock.sendall(web_ws.encode(web_ws.TEXT, json.dumps({"closed": reason}).encode()))
        sock.sendall(web_ws.close_frame(code))
    except OSError:
        pass


def bridge(
    sock: socket.socket,
    command: list[str],
    *,
    alive: Callable[[], bool],
    touch: Callable[[], None],
    now: Callable[[], float] = time.time,
    idle_seconds: float = IDLE_SECONDS,
    env: dict[str, str] | None = None,
) -> str:
    """Run `command` on a pseudo terminal and carry its bytes to and from the WebSocket `sock`
    (already upgraded) until either side ends. Returns why it ended: "ended", "idle", "logout"
    or "unreachable". `alive()` says the web session still lives; `touch()` is called when the
    person types (so the session does not idle out while they work)."""
    master, slave = os.openpty()
    parser = web_ws.Parser()
    reason = "ended"
    shown = False
    try:
        set_size(master, 80, 24)
        child = subprocess.Popen(  # noqa: S603 - fixed program, fixed options
            ["setsid", "-c", *command],
            stdin=slave, stdout=slave, stderr=subprocess.DEVNULL, close_fds=True,
            env=env or {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TERM": "xterm-256color",
                        "LANG": "C.UTF-8"},
        )  # fmt: skip
    except OSError:
        os.close(master)
        os.close(slave)
        _closing(sock, "unreachable")
        return "unreachable"
    os.close(slave)
    last_input = now()
    try:
        while True:
            if not alive():
                reason = "logout"
                break
            if now() - last_input > idle_seconds:
                reason = "idle"
                break
            ready, _, _ = select.select([sock, master], [], [], 1.0)
            if master in ready:
                try:
                    data = os.read(master, 65536)
                except OSError:
                    data = b""
                if not data:
                    break
                shown = True
                sock.settimeout(10)
                sock.sendall(web_ws.encode(web_ws.BINARY, data))
            if sock in ready:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                for opcode, payload in parser.feed(chunk):
                    if opcode == web_ws.BINARY:
                        last_input = now()
                        touch()
                        os.write(master, payload)
                    elif opcode == web_ws.TEXT:
                        size = parse_size(payload)
                        if size:
                            set_size(master, *size)
                    elif opcode == web_ws.PING:
                        sock.settimeout(10)
                        sock.sendall(web_ws.encode(web_ws.PONG, payload))
                    elif opcode == web_ws.CLOSE:
                        raise web_ws.ProtocolError(web_ws.OK)
    except web_ws.ProtocolError as exc:
        reason = "ended"
        _closing_quietly(sock, exc.code)
        return _finish(child, master, reason, shown, sock=None)
    except OSError:
        return _finish(child, master, "ended", shown, sock=None)
    return _finish(child, master, reason, shown, sock=sock)


def _closing_quietly(sock: socket.socket, code: int) -> None:
    try:
        sock.settimeout(3)
        sock.sendall(web_ws.close_frame(code))
    except OSError:
        pass


def _finish(
    child: subprocess.Popen, master: int, reason: str, shown: bool, sock: socket.socket | None
) -> str:
    """Stop the process, close the pseudo terminal, say why to the browser if it is still there."""
    try:
        os.close(master)
    except OSError:
        pass
    try:
        code = child.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
        child.terminate()
        try:
            code = child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            child.kill()
            code = child.wait()
    if reason == "ended" and not shown and code == 255:
        reason = "unreachable"
    if sock is not None:
        _closing(sock, reason)
    return reason


def run(
    sock: socket.socket,
    directory: Path,
    keeper: store.Keeper,
    *,
    alive: Callable[[], bool],
    touch: Callable[[], None],
    idle_seconds: float = IDLE_SECONDS,
    runner: Callable = bridge,
) -> str:
    """Open the screen for one Keeper on an upgraded socket. Uses a known-hosts file of its own
    (the Keeper's pinned host key only), removed afterwards."""
    key = store.screen_key_path(keeper.id, directory)
    if not key.is_file() or not keeper.ssh_host_key:
        _closing(sock, "unreachable")
        return "unreachable"
    with tempfile.TemporaryDirectory() as tmp:
        command = pairing.remote_screen_command(keeper, key, Path(tmp) / "known_hosts")
        return runner(sock, command, alive=alive, touch=touch, idle_seconds=idle_seconds)


# --- the page -----------------------------------------------------------------------------------

# What each key-bar button sends: the same bytes xterm.js sends for that key.
KEYS = {
    "up": "\x1b[A",
    "down": "\x1b[B",
    "right": "\x1b[C",
    "left": "\x1b[D",
    "enter": "\r",
    "esc": "\x1b",
    "tab": "\t",
    "backspace": "\x7f",
    "pageup": "\x1b[5~",
    "pagedown": "\x1b[6~",
    "help": "?",
    "redraw": "\x0c",
}
# (button name, label, accessible name); "keyboard" opens the phone's own keyboard.
KEY_BUTTONS = [
    ("up", "\u2191", "Up"),
    ("down", "\u2193", "Down"),
    ("left", "\u2190", "Left"),
    ("right", "\u2192", "Right"),
    ("enter", "Enter", "Enter"),
    ("esc", "Esc", "Escape, go back"),
    ("tab", "Tab", "Tab"),
    ("backspace", "\u232b", "Backspace"),
    ("pageup", "Page Up", "Page up"),
    ("pagedown", "Page Down", "Page down"),
    ("help", "?", "Help"),
    ("redraw", "Redraw", "Redraw the screen"),
    ("keyboard", "Keyboard", "Open the keyboard to type"),
]

SCRIPT = """(function(){
var box=document.getElementById('term'),msg=document.getElementById('screen-msg');
var reasons=JSON.parse(box.getAttribute('data-reasons'));
var term=new Terminal({cursorBlink:true,fontSize:15,scrollback:2000});
var fit=new FitAddon.FitAddon();term.loadAddon(fit);term.open(box);
var hint=document.getElementById('screen-hint');
function layout(){var f=15;term.options.fontSize=f;fit.fit();
while(term.cols<60&&f>9){f--;term.options.fontSize=f;fit.fit();}
if(term.cols<60){term.resize(60,Math.max(term.rows,18));}
var fits=term.cols>=60;if(hint){hint.hidden=fits;}}
layout();
var proto=location.protocol==='https:'?'wss://':'ws://';
var ws=new WebSocket(proto+location.host+box.getAttribute('data-path')+'?t='+
encodeURIComponent(box.getAttribute('data-ticket')));
ws.binaryType='arraybuffer';
var enc=new TextEncoder(),opened=false,told=false;
function size(){layout();if(ws.readyState===1){
ws.send(JSON.stringify({cols:term.cols,rows:term.rows}));}}
ws.onopen=function(){opened=true;msg.textContent='';size();term.focus();};
ws.onmessage=function(e){if(typeof e.data==='string'){var m;
try{m=JSON.parse(e.data);}catch(x){return;}
if(m&&m.closed){told=true;msg.textContent=reasons[m.closed]||reasons.ended;}}
else{term.write(new Uint8Array(e.data));}};
ws.onclose=function(){term.options.disableStdin=true;if(!told){msg.textContent=opened?
reasons.ended:reasons.refused;}};
function send(d){if(ws.readyState!==1){return;}var b=enc.encode(d);
for(var i=0;i<b.length;i+=4096){ws.send(b.slice(i,i+4096));}}
term.onData(send);
var keys=%s;
var bar=document.getElementById('keybar');
if(bar){bar.addEventListener('mousedown',function(e){e.preventDefault();});
bar.addEventListener('click',function(e){var t=e.target;
while(t&&t!==bar&&!t.getAttribute('data-key')){t=t.parentNode;}
if(!t||t===bar){return;}var k=t.getAttribute('data-key');
if(k==='keyboard'){term.focus();}else if(keys[k]){send(keys[k]);}});}
window.addEventListener('resize',size);
})();
"""
SCRIPT = SCRIPT.replace("%s", json.dumps(KEYS), 1)
REFUSED = "The remote screen could not be opened. Go back and open it again."


KEY_BAR_STYLE = (
    "<style>#keybar{display:flex;flex-wrap:wrap;gap:.4rem;margin:.5rem 0}"
    "#keybar button{min-width:44px;min-height:44px;padding:.3rem .6rem;font-size:1rem}"
    "#term{overflow-x:auto}#screen-msg:empty{display:none}</style>"
)


def key_bar() -> str:
    """The row of buttons under the terminal, for a phone with no physical keyboard."""
    buttons = "".join(
        f'<button type="button" data-key="{name}" aria-label="{html.escape(aria)}">'
        f"{html.escape(label)}</button>"
        for name, label, aria in KEY_BUTTONS
    )
    return (
        KEY_BAR_STYLE
        + f'<div id="keybar" role="group" aria-label="Keys for the remote screen">{buttons}</div>'
        '<p id="screen-hint" class="small" hidden>Turn your phone sideways for a bigger screen.</p>'
    )


def screen_block(keeper_id: str, ticket: str) -> str:
    """The terminal and the messages under it (the caller escapes nothing: the values here are
    an id of hex digits, a ticket of URL-safe letters and the fixed texts)."""
    reasons = json.dumps({**REASONS, "refused": REFUSED})
    return (
        '<link rel="stylesheet" href="/static/xterm.css">'
        '<div id="term" style="height:30rem;background:#000;padding:.3rem" '
        f'data-path="/screen/{html.escape(keeper_id)}/ws" data-ticket="{html.escape(ticket)}" '
        f'data-reasons="{html.escape(reasons, quote=True)}"></div>'
        '<p id="screen-msg" class="notice" role="status">Opening the remote screen...</p>'
        + key_bar()
        + '<script src="/static/xterm.js"></script><script src="/static/addon-fit.js"></script>'
        '<script src="/static/screen.js"></script>'
    )
