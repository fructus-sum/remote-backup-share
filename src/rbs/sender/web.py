"""The Sender's web page (standard library only): sign in, the Keeper list, add and remove.

Plain HTTP on the home network (the guides say never to forward the port). Every page is drawn
from Python strings with every value escaped; the only script is the Copy button on the
pairing-code page and the recovery kit page (allowed by a per-reply nonce), and the terminal on
the remote-screen pages (xterm.js, served by the Sender itself). Every POST needs the session, the
session's form token and, when the browser sends one, an `Origin` / `Referer` that matches `Host`.

Open without a login: the guide to getting files back (`/restore-help`), which holds no secrets.
Other pages: the remote screen (`/screen/<id>`, with its WebSocket at `/screen/<id>/ws`), the
safety-stop file names (`/stops/<id>`), the recovery kit (`/kit`) and the email step
(`/email/<id>`) and the print view of the kit with the instructions (`POST /kit/print`).
"""

from __future__ import annotations

import html
import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from rbs import state as st
from rbs.folderlist import job_id
from rbs.sender import (
    commands,
    folders,
    kitcheck,
    notify,
    pairing,
    render,
    skip,
    store,
    web_auth,
    web_commands,
    web_guide,
    web_kit,
    web_logs,
    web_notices,
    web_notify,
    web_p3,
    web_p4,
    web_p5,
    web_p6,
    web_screen,
    web_status,
    web_stops,
    web_ui,
)

MAX_BODY = 4096
MAX_COMMAND_BODY = 32 * 1024
COMMAND_ROUTE = re.compile(r"/(stops|email|run-missed|space|logs)/([0-9a-f]{6})")
MAX_FOLDER_SKIP_BODY = 512 * 1024
NOTIFY_ROUTE = re.compile(r"/notifications(?:/(email|ntfy|telegram)(?:/(remove|test|find))?)?")
FOLDER_ID = r"f-[0-9a-f]{10}"
FOLDER_SKIP_ROUTE = re.compile(rf"/files/skip/({FOLDER_ID})(?:/(move|delete))?")
MAX_KIT_BODY = 256 * 1024  # the recovery kit pasted on the set-up page
PORT = render.WEB_PORT
COOKIE = "rbs_session"
CHECKS_PER_WINDOW = 10  # recovery kit checks per login ...
CHECKS_WINDOW = 600  # ... in this many seconds
PRINT_SECONDS = 600  # how long the print button on the kit page stays good

NO_PASSWORD = (
    "No password has been set yet. Add SENDER_PASSWORD (at least 10 characters) to this "
    "container's settings and restart the container."
)
TOO_SHORT = (
    "The password in SENDER_PASSWORD is too short, so it was not saved. Use at least "
    "10 characters and restart the container."
)
LOGGED_OUT = "You are logged out."
PASSWORD_CHANGED = "Your password has been changed. Log in with the new one."
ENV_NOTICE = (
    "Your password is saved. Now delete SENDER_PASSWORD from the container settings "
    "and restart once."
)
DONE = {
    "removed": "The Keeper was removed.",
    "cancelled": "The code was cancelled.",
    "kit": "Thank you. Your recovery kit is marked as saved.",
    "rebuilt": (
        "Your Sender is rebuilt from your recovery kit. Add each Keeper again with a new code. "
        "Their backups continue where they left off."
    ),
}


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


GUIDE_LINK = '<a href="/restore-help">Lost your NAS? How to get your files back</a>'


# --- pages ------------------------------------------------------------------------------------


def layout(
    title: str,
    body: str,
    *,
    csrf: str | None = None,
    notices: list[str] | None = None,
    head: str = "",
    nav: str | None = None,
    messages: str = "",
) -> str:
    banner = "".join(f'<div class="notice">{esc(n)}</div>' for n in notices or [])
    return web_ui.page(
        title,
        web_ui.HTML(body),
        csrf=csrf,
        nav=nav,
        head=web_ui.HTML(head),
        messages=web_ui.HTML(banner + messages),
    )


def login_page(
    message: str = "", problems: list[str] | None = None, *, can_try: bool = True, done: str = ""
) -> str:
    messages = "".join(
        f'<div class="notice error" role="alert">{esc(m)}</div>' for m in problems or [] if m
    )
    if message:
        messages += f'<div id="login-error" class="notice error" role="alert">{esc(message)}</div>'
    if done == "logout":
        messages += f'<div class="notice good" role="status">{esc(LOGGED_OUT)}</div>'
    body = ""
    if can_try:
        invalid = ' aria-describedby="login-error" aria-invalid="true"' if message else ""
        body += (
            '<form method="post" action="/login"><label for="p">Password</label>'
            '<input id="p" type="password" name="password" autocomplete="current-password" '
            f'maxlength="500" autofocus{invalid}>'
            '<p><button class="primary">Log in</button></p></form>'
        )
    body += f'<p class="small">{GUIDE_LINK}</p>'
    return layout("Remote Backup Share", body, messages=messages)


def error_page(message: str, csrf: str | None = None) -> str:
    return layout(
        "Something went wrong",
        '<p><a class="btn" href="/">Back</a></p>',
        csrf=csrf,
        messages=f'<div class="notice error" role="alert">{esc(message)}</div>',
    )


def folders_section(
    ready: bool,
    scan: object,
    record: object,
    *,
    rows: tuple[tuple[str, web_status.Row], ...] = (),
    messages: list[str] | None = None,
    notices=None,
    keeper_ids=None,
) -> str:
    """Which folders in /data are backed up, and what is not, in plain words."""
    if not ready:
        return ""
    body = ""
    if record.folders:
        body = "".join(web_p6.folder_rows((folder.name for folder in record.folders), rows))
        body += (
            '<p class="small">Your Keepers can see these folder names, but nothing inside them. '
            "To change how many copies are kept, or snapshot or mirror, for a folder on one "
            "Keeper: open its remote screen, then More, Settings, and the folder's name "
            "(its safety stop limits are there too).</p>"
        )
    else:
        body += (
            "<p>Nothing to back up yet. Put your files in a folder inside /data, "
            "one folder for each thing you want kept on its own.</p>"
        )
    notices = notices or web_notices.Page("", "/")
    warnings = web_p6.scan_notices(scan, notices)
    warnings.extend(
        web_p6.gone_notice(gone, rows, notices=notices, keeper_ids=keeper_ids)
        for gone in record.gone
    )
    if messages is None:
        body += "".join(warnings)
    else:
        messages.extend(warnings)
    return web_ui.section("Your folders", web_ui.HTML(body))


def pending(directory) -> list[store.Waiting]:
    """The pairing codes still to show (a finished pairing is not one of them)."""
    return [w for w in store.load_waiting(directory) if w.state != "done"]


def home_page(
    keepers: list[store.Keeper],
    waiting: list[store.Waiting],
    rows: dict[str, web_status.Row],
    checked: float,
    csrf: str,
    done: str = "",
    links: int = 0,
    *,
    kit_saved: bool = True,
    password_saved: bool = False,
    silent: list[str] | None = None,
    folder_snapshot: tuple | None = None,
    address_status: dict[str, bool] | None = None,
    folder_problem: str | None = None,
    url: str = "/",
    notices=None,
    link_paths=(),
    quiet_keepers=None,
    address_endpoint="",
) -> str:
    notices = notices or web_notices.Page(csrf, "/")
    pairing_ids = {w.keeper_id for w in waiting if w.keeper_id}
    checking = web_status.Row("Checking this Keeper...", level="wait")
    shown = [(k, rows.get(k.id, checking)) for k in keepers if k.id not in pairing_ids]
    todos = []
    if not kit_saved:
        todos.append(
            web_ui.todo(
                "Save your recovery kit",
                "Without it your backups can't be opened if this NAS is lost.",
                web_ui.button("Save the recovery kit", "/kit"),
            )
        )
    for k, row in shown:
        for index in range(row.stops):
            title = f"{k.name}: safety stop"
            if row.stops > 1:
                title += f" {index + 1} of {row.stops}"
            todos.append(
                web_ui.todo(
                    title,
                    "Changes to your files are waiting for you to approve."
                    if row.email_step
                    else " ".join(filter(None, (row.text, row.detail))),
                    web_ui.button(
                        "Review the stop",
                        f"/stops/{k.id}",
                        aria_label=f"Review the stop for {k.name}",
                    ),
                    kind="stop",
                )
            )
    for k, row in shown:
        if row.email_step:
            detail = (
                row.detail
                if kit_saved
                else "Save your recovery kit first. Then you can set up email."
            )
            todos.append(
                web_ui.todo(
                    row.text,
                    detail,
                    web_ui.button(f"Set up email for {k.name}", f"/email/{k.id}"),
                )
            )
    if password_saved:
        todos.append(
            web_ui.todo(
                "Finish setting up your password",
                ENV_NOTICE,
                web_ui.button("Check again", url),
            )
        )

    active_rows = tuple(row for _, row in shown)
    unreachable = sum(row.unreachable for row in active_rows)
    needs_you = len(todos) + sum(
        row.level in ("warn", "bad") and not (row.stops or row.email_step) for row in active_rows
    )
    missed = sum(
        sum(level in ("retry", "missed") for _, _, level in row.folders)
        if row.folders
        else row.level in ("retry", "missed")
        for row in active_rows
    )
    owners = sum(row.level == "owner" for row in active_rows)
    if unreachable and unreachable == len(active_rows):
        who = "Keeper" if unreachable == 1 else "Keepers"
        status = web_ui.status_line(
            f"Backups are not running: {unreachable} {who} cannot be reached.", "unreachable"
        )
    elif needs_you:
        word = "thing needs" if needs_you == 1 else "things need"
        status = web_ui.status_line(f"{needs_you} {word} you.", "attention")
    elif missed:
        folders = "1 folder missed its" if missed == 1 else f"{missed} folders missed their"
        status = web_ui.status_line(
            f"Not everything is backed up: {folders} latest copy.", "attention"
        )
    elif owners:
        text = (
            "A Keeper needs its owner's attention."
            if owners == 1
            else f"{owners} Keepers need their owners' attention."
        )
        status = web_ui.status_line(text, "attention")
    elif active_rows and all(row.level == "ok" for row in active_rows):
        last = max(
            (row.last_copy for row in active_rows if row.last_copy is not None), default=None
        )
        text = "Everything is backed up."
        if last is not None:
            text += f" Last copy {web_status.clock(last)}."
        status = web_ui.status_line(text, "ok")
    elif any(row.level == "busy" for row in active_rows):
        status = web_ui.status_line("Copying now.", "busy")
    elif active_rows:
        status = web_ui.status_line("Waiting for backups.", "wait")
    else:
        status = web_ui.status_line("No backups yet.", "wait")
    when = f"Last checked {web_status.clock(checked)}." if checked else "Checking now..."

    messages = []
    if done in DONE:
        messages.append(web_ui.message("success", DONE[done]))
    if links > 0:
        messages.append(
            notices.message(
                "attention",
                f"{links} link{'s' if links != 1 else ''} in your files "
                f"{'are' if links != 1 else 'is'} not being backed up, because a Keeper cannot "
                "copy links the way they are.",
                "links",
                [links, sorted(link_paths)],
                "Links left out of backups",
                action=("Show links", "/files#unbacked-links"),
            )
        )
    messages.extend(
        notices.message("problem", text, "silent", text, "Keeper gone quiet")
        for text in silent or []
    )
    for keeper in keepers:
        if quiet_keepers and keeper.id in quiet_keepers:
            since, seconds = quiet_keepers[keeper.id]
            messages.append(
                notices.message(
                    "problem",
                    web_status.silent_text(keeper.name, seconds),
                    "silent",
                    [keeper.id, since],
                    "Keeper gone quiet",
                )
            )
    folder_messages: list[str] = []
    folder_html = (
        folders_section(
            *folder_snapshot,
            rows=tuple((k.name, row) for k, row in shown),
            messages=folder_messages,
            notices=notices,
            keeper_ids=[k.id for k, _ in shown],
        )
        if folder_snapshot
        else ""
    )
    messages.extend(map(web_ui.HTML, folder_messages))
    if folder_problem:
        messages.append(
            notices.message(
                "problem", folder_problem, "folder-problem", folder_problem, "Folder lists"
            )
        )
    if address_status:
        missing = [k.name for k in keepers if not address_status[k.id]]
        details = [
            address_endpoint,
            sorted(k for k, confirmed in address_status.items() if not confirmed),
        ]
        if missing:
            names = (
                " and ".join(missing)
                if len(missing) < 3
                else (f"{', '.join(missing[:-1])}, and {missing[-1]}")
            )
            verb, pronoun = ("doesn't", "it does") if len(missing) == 1 else ("don't", "they do")
            messages.append(
                notices.message(
                    "attention",
                    f"{names} {verb} have your new address yet. "
                    f"Keep the old one working until {pronoun}.",
                    "address",
                    details,
                    "New address",
                    action=("See Keepers", "/keepers"),
                )
            )
        else:
            messages.append(
                notices.message(
                    "success",
                    "Every Keeper has your new address. You can now change your router or port.",
                    "address",
                    details,
                    "New address received",
                    finished=True,
                )
            )
    messages.append(notices.summary())
    keeper_rows = [web_p3.keeper_card(k, row, home=True) for k, row in shown]
    keeper_rows.extend(web_p3.waiting_card(w, csrf) for w in waiting)
    if not keeper_rows:
        keeper_rows.append(web_ui.empty("You have no Keepers yet. Add one to start backing up."))
    add = web_ui.button("Add a Keeper", "/keepers/add", kind="default" if todos else "primary")
    body = (
        status,
        web_ui.HTML(f'<p class="small">{esc(when)}</p>'),
        messages,
        web_ui.section("Needs you", todos) if todos else "",
        web_ui.section(
            "Keepers",
            (
                web_ui.HTML(
                    "<p>A Keeper is a friend's computer that keeps a locked copy of your "
                    "files. They can't read them.</p>"
                ),
                keeper_rows,
                add,
            ),
            id="keepers",
        ),
        web_ui.HTML(folder_html),
        web_ui.button_row(
            web_ui.button("Recovery kit", "/recovery", kind="quiet"),
            web_ui.button("Files to skip for all folders", "/skip", kind="quiet"),
            web_ui.button("Getting files back", "/restore-help", kind="quiet"),
        ),
    )
    return web_ui.page("Home", body, csrf=csrf, nav="Home", refresh=60, url=url)


# --- the server -------------------------------------------------------------------------------


@dataclass
class Context:
    directory: Path
    net: store.Network
    auth: web_auth.Auth
    monitor: web_status.Monitor
    endpoint: Callable[[], str]  # the Sender's public name and port; raises StateError if unset
    reload: Callable[[], bool]
    links: Callable[[], tuple[int, list[str]]] = lambda: (0, [])
    folders: Callable[[], tuple] | None = None  # (ready, last scan, record) from sender/folders.py
    env_password: str = "none"  # what start-up did with SENDER_PASSWORD (see apply_env_password)
    now: Callable[[], float] = time.time
    # The terminal files (checked at start; {} switches the remote screen off).
    assets: dict[str, tuple[bytes, str]] | None = None
    tickets: web_screen.Tickets | None = None
    screens: web_screen.Screens = field(default_factory=web_screen.Screens)
    screen_idle: float = web_screen.IDLE_SECONDS
    screen_runner: Callable = web_screen.bridge
    stops: Callable[[store.Keeper], list[web_stops.Stop]] = web_stops.fetch
    kit: Callable[[Path, float], web_kit.Kit] = web_kit.build
    guide: Callable[[], str | None] = web_guide.load
    print_tickets: web_screen.Tickets | None = None
    # A Sender with no encryption keys waits for the owner's choice (see start.Starter).
    waiting: Callable[[], bool] = lambda: False
    start_fresh: Callable[[], None] = lambda: None
    rebuild: Callable[[str], None] = lambda text: None
    check_kit: Callable[[str], kitcheck.Result] | None = None
    skip_waiting: Callable[[], list[str]] = lambda: []  # Keepers whose running backup it awaits
    skip_pending: Callable[[], bool] = lambda: False  # the saved skip list is not applied yet
    skip_changed: Callable[[], None] = lambda: None  # tells the Sender to look at it now
    sender_address: folders.SenderAddress | None = None
    notifier: notify.Notifier | None = None
    # A bot key typed for "Find my chat number", per session, until it is saved. Memory only.
    bot_keys: dict[str, str] = field(default_factory=dict)
    checks: dict[str, list[float]] = field(default_factory=dict)  # kit checks per session
    checks_lock: threading.Lock = field(default_factory=threading.Lock)
    command_runner: commands.Runner = field(init=False)
    hidden_notices: web_notices.Store = field(init=False)

    def check_allowed(self, session: str) -> bool:
        """At most CHECKS_PER_WINDOW kit checks per session in CHECKS_WINDOW seconds."""
        now = self.now()
        with self.checks_lock:
            self.checks = {
                k: [t for t in v if now - t < CHECKS_WINDOW] for k, v in self.checks.items()
            }
            self.checks = {k: v for k, v in self.checks.items() if v}
            used = self.checks.setdefault(session, [])
            if len(used) >= CHECKS_PER_WINDOW:
                return False
            used.append(now)
            return True

    def __post_init__(self) -> None:
        self.command_runner = commands.Runner(self.directory)
        self.hidden_notices = web_notices.Store(self.directory)
        if self.notifier is None:
            self.notifier = notify.Notifier(self.directory, now=self.now, subnet=self.net.subnet)
        if self.assets is None:
            self.assets = web_screen.load_assets(
                Path(os.environ.get("RBS_XTERM_DIR", str(web_screen.XTERM_DIR)))
            )
        if self.tickets is None:
            self.tickets = web_screen.Tickets(now=self.now)
        if self.print_tickets is None:
            self.print_tickets = web_screen.Tickets(now=self.now, seconds=PRINT_SECONDS)

    def silent(self) -> list[str]:
        gone = self.monitor.silent_keepers()
        return [
            web_status.silent_text(k.name, gone[k.id])
            for k in store.load(self.directory)
            if k.id in gone
        ]

    def problems(self) -> list[str]:
        return [TOO_SHORT] if self.env_password == "too_short" else []


def lock_message(until: float) -> str:
    return (
        "Too many wrong passwords. You can try again at "
        f"{time.strftime('%H:%M', time.localtime(until))}."
    )


def make_server(ctx: Context, address: str = "0.0.0.0", port: int = PORT) -> ThreadingHTTPServer:  # noqa: S104
    class Handler(BaseHTTPRequestHandler):
        server_version = "rbs"
        sys_version = ""
        timeout = 30

        # --- replies ---

        def _send(
            self,
            status: int,
            page: str | bytes,
            cookie: str = "",
            location: str = "",
            *,
            terminal: bool = False,
            attachment: str = "",
            content_type: str = "text/plain; charset=utf-8",
        ) -> None:
            data = page if isinstance(page, bytes) else page.encode("utf-8")
            self.send_response(status)
            if attachment:
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
            else:
                self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            if terminal:  # the pages with the terminal: our own files and our own WebSocket
                policy = (
                    "default-src 'none'; img-src 'self'; style-src 'self' 'unsafe-inline'; "
                    f"script-src 'self' 'nonce-{self.nonce}'; connect-src 'self'; "
                )
            else:
                policy = (
                    "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
                    f"script-src 'nonce-{self.nonce}'; "
                )
            self.send_header(
                "Content-Security-Policy",
                policy + "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
            )
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            if location:
                self.send_header("Location", location)
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            self.wfile.write(data)

        def _cookie(self, token: str, *, end: bool = False) -> str:
            parts = [f"{COOKIE}={'' if end else token}", "HttpOnly", "SameSite=Strict", "Path=/"]
            if end:
                parts.append("Max-Age=0")
            if self.headers.get("X-Forwarded-Proto", "").lower() == "https":
                parts.append("Secure")
            return "; ".join(parts)

        # --- reading the request ---

        def _token(self) -> str:
            try:
                jar = SimpleCookie(self.headers.get("Cookie", ""))
            except CookieError:
                return ""
            morsel = jar.get(COOKIE)
            return morsel.value if morsel else ""

        def _origin_ok(self) -> bool:
            host = self.headers.get("Host", "")
            for name in ("Origin", "Referer"):
                value = self.headers.get(name)
                if value is not None and (not host or urlsplit(value).netloc != host):
                    return False
            return True

        def _form(self, limit: int = MAX_BODY, fields_limit: int = 20) -> dict[str, str] | None:
            kind = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return None
            if kind != "application/x-www-form-urlencoded" or not 0 <= length <= limit:
                return None
            try:
                raw = self.rfile.read(length).decode("utf-8")
                fields = parse_qs(raw, keep_blank_values=True, max_num_fields=fields_limit)
            except ValueError:
                return None
            return {k: v[0] for k, v in fields.items()}

        # --- routing ---

        def _handle(self, method: str) -> None:
            self.nonce = secrets.token_urlsafe(16)
            try:
                self._route(method)
            except st.StateError as exc:
                safe = method == "POST" and COMMAND_ROUTE.fullmatch(self.path.partition("?")[0])
                self._send(400, error_page("The Sender could not do that." if safe else str(exc)))
            except OSError:
                pass  # the browser went away
            except Exception as exc:
                if method == "POST" and COMMAND_ROUTE.fullmatch(self.path.partition("?")[0]):
                    pairing.log("Keeper command page failed.")
                else:
                    pairing.log(f"web page error: {exc}")
                try:
                    self._send(500, error_page("The Sender could not do that."))
                except OSError:
                    pass

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            self._handle("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._handle("POST")

        def log_message(self, fmt: str, *args: object) -> None:
            pass

        def _route(self, method: str) -> None:
            split = urlsplit(self.path)
            path = split.path
            if method == "POST":
                if not self._origin_ok():
                    return self._send(403, error_page("That request did not come from this page."))
                folder_skip = path.startswith("/files/skip/")
                big = folder_skip or path in ("/setup/rebuild", "/kit/check", "/skip")
                limit = MAX_FOLDER_SKIP_BODY if folder_skip else MAX_KIT_BODY if big else MAX_BODY
                if COMMAND_ROUTE.fullmatch(path):
                    limit = MAX_COMMAND_BODY
                form = self._form(limit, 30 if path == "/notifications" else 20)
                if form is None:
                    return self._send(400, error_page("That request was not understood."))
                if path == "/login":
                    return self._login(form)
            else:
                form = {}
            token = self._token()
            if method == "GET" and path == "/logo.png":
                return self._logo()
            if method == "GET" and path == "/restore-help":
                return self._restore_help(token, split.query)
            if method == "GET" and re.fullmatch(r"/screen/[0-9a-f]{6}/ws", path):
                return self._screen_socket(path, split.query, token)
            session = ctx.auth.session(token)
            self.session = session
            if session is None:
                if method == "POST":
                    return self._send(403, error_page("Please log in again."))
                if path != "/":
                    return self._send(303, "", location="/")
                done = parse_qs(split.query).get("done", [""])[0]
                return self._login_page(done=done)
            csrf = session.csrf
            if method == "POST" and not web_auth.form_token_ok(session, form.get("token", "")):
                return self._send(
                    403, error_page("That request was not allowed. Please try again.")
                )
            if method == "GET":
                return self._get(path, split.query, csrf)
            return self._post(path, form, token, csrf)

        def _restore_help(self, token: str, query: str) -> None:
            """The guide to getting files back. Open to everyone: it holds no secrets."""
            session = ctx.auth.session(token) if token else None
            csrf = session.csrf if session else None
            printing = parse_qs(query).get("print") == ["1"]
            self._send(
                200, web_p6.guide_page(ctx.guide(), csrf, nonce=self.nonce, printing=printing)
            )

        def _login_page(self, message: str = "", status: int = 200, *, done: str = "") -> None:
            if not ctx.auth.has_password():
                return self._send(
                    status, login_page(NO_PASSWORD, ctx.problems(), can_try=False, done=done)
                )
            until = ctx.auth.locked_until()
            if until and not message:
                message = lock_message(until)
            self._send(status, login_page(message, ctx.problems(), can_try=not until, done=done))

        def _login(self, form: dict[str, str]) -> None:
            password = form.get("password", "")
            if len(password) > 500:
                return self._send(400, error_page("That request was not understood."))
            result = ctx.auth.attempt(password)
            if result.kind == "ok":
                return self._send(303, "", cookie=self._cookie(result.token), location="/")
            if result.kind == "locked":
                pairing.log(f"Sign-in refused from {self.client_address[0]}: too many wrong tries.")
                return self._send(
                    429, login_page(lock_message(result.until), ctx.problems(), can_try=False)
                )
            if result.kind == "no_password":
                return self._login_page(status=200)
            pairing.log(f"Sign-in failed from {self.client_address[0]}: wrong password.")
            self._send(401, login_page("That password is not right.", ctx.problems()))

        def _keeper(self, keeper_id: str) -> store.Keeper | None:
            return next((k for k in store.load(ctx.directory) if k.id == keeper_id), None)

        def _logo(self) -> None:
            data = web_ui.LOGO
            if data is None:
                return self._send(404, error_page("There is nothing here."))
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def _static(self, name: str) -> None:
            if name == "screen.js":
                data, kind = web_screen.SCRIPT.encode("utf-8"), "text/javascript; charset=utf-8"
            elif ctx.assets and name in ctx.assets:
                data, kind = ctx.assets[name]
            else:
                return self._send(404, error_page("There is nothing here."))
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "private, max-age=3600")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def _get(self, path: str, query: str, csrf: str) -> None:
            if ctx.waiting():  # no keys yet: only setup, password and static assets
                if path == "/":
                    return self._send(200, web_p4.setup_page(csrf, len(store.load(ctx.directory))))
                if path == "/setup/fresh":
                    return self._send(200, web_p4.fresh_page(csrf, len(store.load(ctx.directory))))
                if path == "/setup/rebuild":
                    return self._send(200, web_p4.rebuild_page(csrf, self.nonce))
                if path not in ("/password", "/account", "/logo.png") and not path.startswith(
                    "/static/"
                ):
                    return self._send(303, "", location="/")
            if path in web_notices.BACKS:
                notices = ctx.hidden_notices.page(csrf, path, ctx.now())
                return self._send(200, self._notice_page(path, query, notices))
            match = re.fullmatch(r"/static/([a-z.-]{1,30})", path)
            if match:
                return self._static(match[1])
            match = re.fullmatch(r"/space/([0-9a-f]{6})", path)
            if match:
                keeper = self._keeper(match[1])
                if keeper is None:
                    return self._send(404, error_page("That Keeper is not here any more.", csrf))
                if not commands.ready(ctx.directory, keeper):
                    return self._send(
                        403, error_page("Use the remote screen for this Keeper.", csrf)
                    )
                row = ctx.monitor.snapshot()[0].get(keeper.id)
                return self._send(200, web_commands.space_page(keeper, csrf, row))
            match = re.fullmatch(r"/logs/([0-9a-f]{6})", path)
            if match:
                keeper = self._keeper(match[1])
                if keeper is None:
                    return self._send(404, error_page("That Keeper is not here any more.", csrf))
                if not commands.ready(ctx.directory, keeper):
                    return self._send(
                        403, error_page("Use the remote screen for this Keeper.", csrf)
                    )
                return self._send(200, web_logs.logs_page(keeper, csrf))
            match = re.fullmatch(r"/(screen|stops|email)/([0-9a-f]{6})", path)
            if match:
                params = parse_qs(query)
                return self._keeper_page(
                    match[1],
                    match[2],
                    csrf,
                    review_stop=params.get("task") == ["stop"],
                    screen=params.get("screen") == ["1"],
                )
            if path == "/password":
                return self._send(303, "", location="/account")
            if path == "/account":
                return self._send(200, web_p6.account_page(csrf))
            if path == "/recovery":
                page = web_p6.recovery_page(
                    csrf,
                    web_kit.saved_date(ctx.directory),
                    web_kit.tested_date(ctx.directory),
                )
                return self._send(200, page)
            match = NOTIFY_ROUTE.fullmatch(path)
            if match and match[2] in (None, "remove"):
                done = parse_qs(query).get("done", [""])[0]
                return self._notifications(match[1], match[2], csrf, done)
            if path == "/kit":
                view = parse_qs(query).get("view", [""])[0]
                return self._send(200, web_p6.kit_ask_page(csrf, view=view))
            if path == "/kit/check":
                return self._send(200, web_p6.kit_check_page(csrf, self.nonce))
            if path == "/skip":
                done = parse_qs(query).get("done", [""])[0]
                return self._send(200, web_p6.skip_page(skip.load(ctx.directory), csrf, done=done))
            if path == "/skip/defaults":
                return self._send(200, web_p6.skip_defaults_page(csrf))
            match = FOLDER_SKIP_ROUTE.fullmatch(path)
            if match:
                return self._folder_skip(path, match, csrf, query=query)
            if path == "/working":
                return self._working(query, csrf)
            if path == "/add":
                return self._send(303, "", location="/keepers/add")
            if path == "/keepers/add":
                return self._send(200, web_p3.add_page(csrf))
            if path == "/keepers":
                done = parse_qs(query).get("done", [""])[0]
                return self._send(
                    200,
                    web_p3.keepers_page(
                        store.load(ctx.directory),
                        pending(ctx.directory),
                        ctx.monitor.snapshot()[0],
                        csrf,
                        done,
                    ),
                )
            match = re.fullmatch(r"/keeper/([0-9a-f]{6})", path)
            if match:
                keeper = self._keeper(match[1])
                if keeper is None:
                    return self._send(404, error_page("That Keeper is not here any more.", csrf))
                return self._keeper_detail(keeper, csrf)
            match = re.fullmatch(r"/remove/([0-9a-f]{6})", path)
            if match:
                keeper = next((k for k in store.load(ctx.directory) if k.id == match[1]), None)
                if keeper is None:
                    return self._send(404, error_page("That Keeper is not here any more.", csrf))
                return self._send(200, web_p3.remove_page(keeper, csrf))
            self._send(404, error_page("There is nothing here.", csrf))

        def _keeper_detail(
            self, keeper: store.Keeper, csrf: str, *, messages: web_ui.HTML | str = ""
        ) -> None:
            address_status = self._address_status(store.load(ctx.directory))
            return self._send(
                200,
                web_p3.keeper_page(
                    keeper,
                    ctx.monitor.snapshot()[0].get(keeper.id),
                    csrf,
                    kit_saved=bool(web_kit.saved_date(ctx.directory)),
                    can_run_missed=commands.ready(ctx.directory, keeper),
                    messages=messages,
                    has_address=address_status.get(keeper.id),
                    endpoint=ctx.sender_address.endpoint if address_status else "",
                    nonce=self.nonce,
                ),
            )

        def _notice_page(self, path, query, notices):
            keepers = store.load(ctx.directory)
            snapshot = ctx.monitor.snapshot()
            links = ctx.links()
            scan = ctx.folders() if ctx.folders else None
            if path == "/":
                address = ctx.sender_address
                return home_page(
                    keepers,
                    pending(ctx.directory),
                    *snapshot,
                    notices.csrf,
                    parse_qs(query).get("done", [""])[0],
                    links[0],
                    kit_saved=bool(web_kit.saved_date(ctx.directory)),
                    password_saved=ctx.env_password in ("saved", "unchanged"),
                    quiet_keepers=ctx.monitor.quiet_notices(),
                    folder_snapshot=scan,
                    address_status=address.change_status(
                        keepers, notices.now, include_finished=True
                    )
                    if address
                    else {},
                    folder_problem=skip.folder_problem(ctx.directory),
                    url=f"/?{query}" if query else "/",
                    notices=notices,
                    link_paths=links[1],
                    address_endpoint=address.endpoint if address else "",
                )
            try:
                lists = skip.load_folders(ctx.directory)
                orphans = skip.orphan_lists(ctx.directory)
                problem = None
            except st.StateError as exc:
                lists, orphans, problem = {}, {}, str(exc)
            return web_p6.files_page(
                notices.csrf,
                scan or (False, None, None),
                keepers,
                snapshot,
                links,
                lists,
                orphans,
                problem,
                notices=notices,
            )

        def _notice_post(self, path, form, csrf):
            back = form.get("back", "/" if path == "/notices/show-all" else "")
            if back not in web_notices.BACKS:
                return self._send(400, error_page("That page is not available.", csrf))
            try:
                if path == "/notices/show-all":
                    ctx.hidden_notices.show_all()
                else:
                    key = form.get("key", "")
                    notices = ctx.hidden_notices.page(csrf, back, ctx.now(), checking=True)
                    self._notice_page(back, "", notices)
                    if key in notices.visible:
                        ctx.hidden_notices.hide(key, notices.visible[key], notices.now)
            except OSError:
                return self._send(500, error_page("The Sender could not save that change.", csrf))
            return self._send(303, "", location=back)

        def _read_stops(self, keeper: store.Keeper) -> list[web_stops.Stop] | None:
            try:
                return ctx.stops(keeper)
            except (OSError, web_stops.Unreadable):
                return None

        def _email_current(self, keeper: store.Keeper) -> int:
            row = ctx.monitor.snapshot()[0].get(keeper.id)
            if row is None:
                return 1
            if row.email_current:
                return row.email_current
            return (
                4
                if not row.email_step
                and row.level != "bad"
                and row.text != "Checking this Keeper..."
                else 1
            )

        def _keeper_page(
            self, kind: str, keeper_id: str, csrf: str, *, review_stop: bool, screen: bool
        ) -> None:
            keeper = self._keeper(keeper_id)
            if keeper is None:
                return self._send(404, error_page("That Keeper is not here any more.", csrf))
            available = bool(ctx.assets)
            capable = kind != "screen" and commands.ready(ctx.directory, keeper)
            if kind == "stops":
                return self._send(
                    200,
                    web_p5.stops_page(
                        keeper,
                        self._read_stops(keeper),
                        csrf,
                        folders.job_names(ctx.directory),
                        can_approve=capable,
                    ),
                )
            saved = bool(web_kit.saved_date(ctx.directory))
            if kind == "email" and saved and capable and not screen:
                return self._send(
                    200, web_commands.email_page(keeper, csrf, self._email_current(keeper))
                )
            ticket = ctx.tickets.issue(self.session.sha, keeper.id) if available else ""
            if kind == "screen":
                page = web_p5.screen_page(keeper, csrf, ticket, available, review_stop=review_stop)
            else:
                row = ctx.monitor.snapshot()[0].get(keeper.id)
                page = web_p5.email_page(
                    keeper, row, saved, csrf, ticket, available, automatic=capable
                )
            self._send(200, page, terminal=True)

        def _approve_stop(self, keeper: store.Keeper, form: dict[str, str], csrf: str) -> None:
            stop_id = form.get("stop", "")
            action = form.get("action", "")
            if not commands.stop_id_ok(stop_id) or action not in {"send", "approve"}:
                return self._send(400, error_page("That request was not understood.", csrf))
            stops = self._read_stops(keeper)
            names = folders.job_names(ctx.directory)
            stop = next((stop for stop in stops or [] if stop.id == stop_id), None)
            folder = names.get(stop.job, stop.job) if stop else ""
            fields = {"stop": stop_id}
            if action == "approve":
                fields["code"] = "".join(form.get("code", "").split())
            if stops is None:
                answer = commands.Answer()
            elif stop is None:
                answer = commands.Answer("not_open")
            elif stop.groups is None and not stop.spot_check:
                answer = commands.Answer("refused")
            elif "code" in fields and not re.fullmatch(r"[0-9]{8}", fields["code"]):
                answer = commands.Answer("bad_code")
            else:
                answer = ctx.command_runner.run(keeper, "stop-approve", fields)
            if answer.result == "approved":
                refreshed = self._read_stops(keeper)
                stops = [
                    stop
                    for stop in (stops if refreshed is None else refreshed)
                    if stop.id != stop_id
                ]
                ctx.monitor.trigger()
            elif answer.result in {"stop_changed", "not_open"}:
                stops = self._read_stops(keeper)
            return self._send(
                200,
                web_p5.stops_page(
                    keeper,
                    stops,
                    csrf,
                    names,
                    can_approve=True,
                    feedback=(stop_id, folder, answer),
                ),
            )

        def _email_command(self, keeper: store.Keeper, form: dict[str, str], csrf: str) -> None:
            if not web_kit.saved_date(ctx.directory):
                return self._send(403, error_page("Save your recovery kit first.", csrf))
            step = form.get("action", "")
            action = web_commands.EMAIL_ACTIONS.get(step)
            if action is None:
                return self._send(400, error_page("That request was not understood.", csrf))
            view = web_commands.EmailView(action=step)
            current = self._email_current(keeper)
            fields: dict[str, str | int] = {}
            status = 200
            if step == "save":
                mail_password = form.get("password", "")
                web_password = form.get("web_password", "")
                # Keep only non-secret fields and do not echo a password copied into another field.
                values = {key: form.get(key, "").strip() for key in web_commands.EMAIL_FIELDS}
                view.values = {
                    key: value
                    if not any(s and s in value for s in (mail_password, web_password))
                    else ""
                    for key, value in values.items()
                }
                if len(web_password) > 500:
                    return self._send(400, error_page("That request was not understood.", csrf))
                checked = ctx.auth.attempt(web_password, new_session=False)
                if checked.kind == "locked":
                    view.password_error = lock_message(checked.until)
                    status = 429
                elif checked.kind != "ok":
                    view.password_error = "That password is not right."
                    status = 401
                elif not (
                    values["security"] in {"starttls", "ssl"}
                    and re.fullmatch(r"[0-9]{1,5}", values["port"])
                    and 1 <= int(values["port"]) <= 65535
                    and values["server"]
                    and values["to"]
                    and "@" in values["to"]
                    and (not values["from"] or "@" in values["from"])
                    and all(len(value) <= 1000 for value in (*values.values(), mail_password))
                ):
                    view.answer = commands.Answer("invalid_mail")
                    status = 400
                else:
                    fields = {**values, "port": int(values["port"]), "password": mail_password}
                    if not values["from"]:
                        if "@" in values["user"]:
                            fields["from"] = values["user"]
                        else:
                            del fields["from"]
            elif step in {"confirm", "save-confirm"}:
                code = "".join(form.get("code", "").split())
                if re.fullmatch(r"[0-9]{8}", code):
                    fields["code"] = code
                else:
                    view.answer = commands.Answer("bad_code")
            if view.answer is None and not view.password_error:
                view.answer = ctx.command_runner.run(keeper, action, fields)
                if view.answer.result in {"saved", "confirmed"}:
                    ctx.monitor.trigger()
            return self._send(status, web_commands.email_page(keeper, csrf, current, view))

        def _space_command(self, keeper: store.Keeper, form: dict[str, str], csrf: str) -> None:
            row = ctx.monitor.snapshot()[0].get(keeper.id)
            step = form.get("action", "")
            if step == "set":
                values = {name: form.get(name, "").strip() for name in ("warning", "critical")}
                levels, errors = web_commands.check_levels(values["warning"], values["critical"])
                if levels is None:
                    return self._send(
                        400, web_commands.space_page(keeper, csrf, row, values, errors)
                    )
                answer = ctx.command_runner.run(
                    keeper,
                    "space-levels-set",
                    {"warning": levels[0], "critical": levels[1]},
                )
                return self._send(
                    200,
                    web_commands.space_page(keeper, csrf, row, values, answer=answer, step=step),
                )
            if step == "confirm":
                code = "".join(form.get("code", "").split())
                if re.fullmatch(r"[0-9]{8}", code):
                    answer = ctx.command_runner.run(keeper, "space-levels-confirm", {"code": code})
                else:
                    answer = commands.Answer("bad_code")
                if answer.result == "saved":
                    ctx.monitor.trigger()
                    return self._keeper_detail(
                        keeper, csrf, messages=web_ui.message("success", web_commands.SPACE_SAVED)
                    )
                return self._send(
                    200, web_commands.space_page(keeper, csrf, row, answer=answer, step=step)
                )
            return self._send(400, error_page("That request was not understood.", csrf))

        def _logs_command(self, keeper: store.Keeper, form: dict[str, str], csrf: str) -> None:
            chosen = form.get("range", "")
            if form.get("action") != "download" or chosen not in web_logs.RANGE_WORDS:
                return self._send(400, error_page("That request was not understood.", csrf))
            when = ctx.now()
            result = ctx.command_runner.download_logs(
                keeper,
                chosen,
                lambda first, second: web_logs.build_file(first, second, when),
            )
            if result.word == "ok":
                return self._send(
                    200,
                    result.data,
                    attachment=web_logs.file_name(keeper.name, when),
                    content_type="application/zip",
                )
            problem = web_logs.PROBLEMS.get(result.word, web_logs.PROBLEMS["unreadable"])
            return self._send(200, web_logs.logs_page(keeper, csrf, chosen=chosen, problem=problem))

        def _keeper_command(
            self, kind: str, keeper_id: str, form: dict[str, str], csrf: str
        ) -> None:
            keeper = self._keeper(keeper_id)
            if keeper is None:
                return self._send(404, error_page("That Keeper is not here any more.", csrf))
            if kind == "run-missed":
                answer = ctx.command_runner.run(keeper, "run-missed", {})
                return self._keeper_detail(
                    keeper, csrf, messages=web_commands.run_missed_message(answer)
                )
            if not commands.ready(ctx.directory, keeper):
                return self._send(403, error_page("Use the remote screen for this Keeper.", csrf))
            if kind == "logs":
                return self._logs_command(keeper, form, csrf)
            if kind == "space":
                return self._space_command(keeper, form, csrf)
            if kind == "stops":
                return self._approve_stop(keeper, form, csrf)
            return self._email_command(keeper, form, csrf)

        def _refuse(self, status: int, message: str) -> None:
            self._send(status, error_page(message))

        def _screen_socket(self, path: str, query: str, token: str) -> None:
            """Open a remote screen: a WebSocket, for a live session, from this page only."""
            if web_screen.upgrade_error(dict(self.headers.items()), "GET"):
                return self._refuse(400, "That request was not understood.")
            origin, host = self.headers.get("Origin"), self.headers.get("Host", "")
            if not origin or not host or urlsplit(origin).netloc != host:
                return self._refuse(403, "That request did not come from this page.")
            session = ctx.auth.session(token)
            if session is None:
                return self._refuse(401, "Please log in again.")
            keeper = self._keeper(path.split("/")[2])
            if keeper is None:
                return self._refuse(404, "That Keeper is not here any more.")
            ticket = parse_qs(query).get("t", [""])[0]
            if not ctx.assets or not ctx.tickets.use(ticket, session.sha, keeper.id):
                return self._refuse(403, "That request was not allowed. Open the page again.")
            self.close_connection = True
            sock = self.connection
            sock.sendall(web_screen.handshake_reply(self.headers["Sec-WebSocket-Key"]))
            if not ctx.screens.take(keeper.id):
                web_screen._closing(sock, "in_use")
                return
            try:
                web_screen.run(
                    sock,
                    ctx.directory,
                    keeper,
                    alive=lambda: ctx.auth.session(token, touch=False) is not None,
                    touch=lambda: ctx.auth.session(token),
                    idle_seconds=ctx.screen_idle,
                    runner=ctx.screen_runner,
                )
            finally:
                ctx.screens.release(keeper.id)

        def _notifications(self, method, action, csrf, done="") -> None:
            settings = ctx.notifier.settings()
            if method is None:
                failed = {m: ctx.notifier.failed_at(m) for m in notify.METHODS}
                return self._send(200, web_notify.main_page(settings, failed, csrf, done=done))
            if action == "remove":
                if not settings.methods[method]:
                    return self._send(303, "", location="/notifications")
                return self._send(200, web_notify.remove_page(method, csrf))
            return self._method_page(method, csrf, saved=done == "saved")

        def _method_page(self, method, csrf, *, status=200, **shown) -> None:
            shown.setdefault("pending", bool(ctx.bot_keys.get(self.session.sha)))
            settings = ctx.notifier.settings().methods[method]
            self._send(status, web_notify.method_page(method, settings, csrf, **shown))

        def _notify_post(self, path: str, form: dict[str, str], csrf: str) -> None:
            method, action = NOTIFY_ROUTE.fullmatch(path).groups()
            settings = ctx.notifier.settings()
            if method is None:
                timing, errors = notify.check_timing(form)
                ticks = {
                    event: {m: f"{event}_{m}" in form for m in notify.METHODS}
                    for event in notify.EVENTS
                }
                if errors:
                    failed = {m: ctx.notifier.failed_at(m) for m in notify.METHODS}
                    page = web_notify.main_page(
                        settings, failed, csrf, errors=errors, values=form, ticks=ticks
                    )
                    return self._send(400, page)
                settings.events, settings.timing = ticks, timing
                ctx.notifier.save(settings)
                return self._send(303, "", location="/notifications?done=choices")
            saved = settings.methods[method]
            if action == "remove":
                if form.get("confirm") != "yes":
                    return self._send(303, "", location=f"/notifications/{method}")
                ctx.notifier.remove(method)
                if method == "telegram":
                    ctx.bot_keys.pop(self.session.sha, None)
                return self._send(303, "", location=f"/notifications?done={method}")
            if action == "test":
                if not saved:
                    return self._send(303, "", location=f"/notifications/{method}")
                return self._method_page(method, csrf, result=ctx.notifier.test(method))
            if action == "find":
                return self._find_chat(method, form, saved, csrf)
            if method == "telegram":
                pending = ctx.bot_keys.get(self.session.sha, "")
                new, errors = notify.check_telegram(form, saved, pending)
            else:
                check = notify.check_email if method == "email" else notify.check_ntfy
                new, errors = check(form, saved, ctx.notifier.check_destination)
            if errors:
                return self._method_page(method, csrf, status=400, form=form, errors=errors)
            settings.methods[method] = new
            ctx.notifier.save(settings)
            if method == "telegram":
                ctx.bot_keys.pop(self.session.sha, None)
            return self._send(303, "", location=f"/notifications/{method}?done=saved")

        def _find_chat(self, method, form, saved, csrf) -> None:
            if method != "telegram":
                return self._send(404, error_page("There is nothing here.", csrf))
            typed = form.get("key", "").strip()
            token = typed or ctx.bot_keys.get(self.session.sha) or (saved or {}).get("token", "")
            if not notify.bot_key_ok(token):
                errors = {"key": "Paste the whole key from BotFather."}
                return self._method_page(method, csrf, status=400, form=form, errors=errors)
            if typed:
                if len(ctx.bot_keys) >= 20:
                    ctx.bot_keys.clear()
                ctx.bot_keys[self.session.sha] = typed
            chats, problem = ctx.notifier.find_chats(token)
            shown = {**form, "chat": chats[0][0] if len(chats) == 1 else ""}
            return self._method_page(method, csrf, form=shown, found=(chats, problem))

        def _kit(self, form: dict[str, str], csrf: str) -> None:
            password = form.get("password", "")
            if len(password) > 500:
                return self._send(400, error_page("That request was not understood.", csrf))
            view = form.get("view", "")
            result = ctx.auth.attempt(password, new_session=False)
            if result.kind == "locked":
                page = web_p6.kit_ask_page(
                    csrf, lock_message(result.until), can_try=False, view=view
                )
                return self._send(429, page)
            if result.kind != "ok":
                pairing.log(f"Recovery kit: wrong password typed from {self.client_address[0]}.")
                page = web_p6.kit_ask_page(
                    csrf, "That password is not right.", view=view, field_error=True
                )
                return self._send(401, page)
            try:
                kit = ctx.kit(ctx.directory, ctx.now())
            except st.StateError as exc:
                return self._send(500, error_page(str(exc), csrf))
            guide = ctx.guide()
            if view == "download":
                return self._send(200, web_kit.kit_text(kit, guide), attachment=web_kit.FILE_NAME)
            if view == "print":
                return self._send(200, web_p6.print_page(kit, guide, self.nonce))
            page = web_p6.kit_page(
                kit, web_kit.saved_date(ctx.directory), csrf, guide,
                ctx.print_tickets.issue(self.session.sha, "print"),
                ctx.print_tickets.issue(self.session.sha, "download"),
            )  # fmt: skip
            self._send(200, page)

        def _password(self, form: dict[str, str], csrf: str) -> None:
            current, new, again = (form.get(k, "") for k in ("current", "new", "again"))
            if max(len(current), len(new), len(again)) > 500:
                return self._send(400, error_page("That request was not understood.", csrf))

            def refuse(message: str, status: int = 400, field: str = "") -> None:
                self._send(status, web_p6.account_page(csrf, message, field=field))

            if len(new) < web_auth.MIN_LENGTH:
                return refuse(
                    f"The new password must have at least {web_auth.MIN_LENGTH} characters.",
                    field="n",
                )
            if new != again:
                return refuse("The two new passwords are not the same.", field="m")
            if new == current:
                return refuse("The new password must be different from the current one.", field="n")
            result = ctx.auth.change_password(current, new)
            if result.kind == "locked":
                page = web_p6.account_page(csrf, lock_message(result.until), can_try=False)
                return self._send(429, page)
            if result.kind != "ok":
                pairing.log(
                    f"Password change refused from {self.client_address[0]}: "
                    "the current password was wrong."
                )
                return refuse("The current password is not right.", 401, "c")
            pairing.log("The web page password was changed.")
            self._send(
                200,
                login_page(PASSWORD_CHANGED, ctx.problems()),
                cookie=self._cookie("", end=True),
            )

        def _kit_check(self, form: dict[str, str], csrf: str) -> None:
            """Compare a kit with this Sender's keys. Not a password try, so it never counts
            towards the login lock-out; but limited per session. Of a match only the date is
            saved."""

            def show(status: int, message: str, level: str) -> None:
                self._send(
                    status,
                    web_p6.kit_check_page(
                        csrf,
                        self.nonce,
                        message,
                        level,
                        field_error=level == "error" and status != 429,
                    ),
                )

            text = form.get("kit", "")
            if not text.strip():
                return show(400, "Choose your recovery kit file or paste its text.", "error")
            if not ctx.check_allowed(self.session.sha):
                return show(
                    429, "That is too many checks. Please try again in a few minutes.", "error"
                )
            try:
                if ctx.check_kit is None:
                    raise st.StateError("The Sender could not check that recovery kit.")
                result = ctx.check_kit(text)
            except st.StateError as exc:
                return show(400, str(exc), "error")
            if result.matched:
                web_kit.mark_tested(ctx.directory, ctx.now())
            word = "matched" if result.matched else "did not match"
            pairing.log(f"A recovery kit was checked: it {word}.")
            show(200, result.message(), "good" if result.matched else "error")

        def _kit_export(self, mode: str, form: dict[str, str], csrf: str) -> None:
            if not ctx.print_tickets.use(form.get("ticket", ""), self.session.sha, mode):
                message = f"Type your password again to {mode} the kit."
                return self._send(403, web_p6.kit_ask_page(csrf, message, view=mode))
            try:
                kit = ctx.kit(ctx.directory, ctx.now())
            except st.StateError as exc:
                return self._send(500, error_page(str(exc), csrf))
            guide = ctx.guide()
            if mode == "download":
                return self._send(200, web_kit.kit_text(kit, guide), attachment=web_kit.FILE_NAME)
            self._send(200, web_p6.print_page(kit, guide, self.nonce))

        def _setup(self, path: str, form: dict[str, str], csrf: str) -> None:
            text = form.get("kit", "")
            try:
                if path == "/setup/fresh":
                    ctx.start_fresh()
                else:
                    if not text.strip():
                        raise st.StateError("Choose your recovery kit file or paste its text.")
                    ctx.rebuild(text)
            except st.StateError as exc:
                if path == "/setup/fresh":
                    page = web_p4.fresh_page(csrf, len(store.load(ctx.directory)), str(exc))
                else:
                    page = web_p4.rebuild_page(csrf, self.nonce, text=text, error=str(exc))
                return self._send(400, page)
            pairing.log(
                "Encryption keys chosen on the web page: "
                + ("made new ones." if path == "/setup/fresh" else "restored from a recovery kit.")
            )
            self._send(303, "", location="/?done=rebuilt" if path == "/setup/rebuild" else "/kit")

        def _address_status(self, keepers):
            return (
                ctx.sender_address.change_status(keepers, ctx.now()) if ctx.sender_address else {}
            )

        def _current_folders(self):
            return {job_id(f.enc): f.name for f in folders.load_record(ctx.directory).folders}

        def _working(self, query, csrf):
            options = parse_qs(query)
            source = options.get("from", [""])[0]
            done = "defaults" if options.get("done") == ["defaults"] else "saved"
            back = ("Files to skip", "/skip")
            location = f"/skip?done={done}"
            if re.fullmatch(FOLDER_ID, source):
                name = self._current_folders().get(source)
                if name is not None:
                    back = (f"Files to skip in {name}", f"/files/skip/{source}")
                    location = f"{back[1]}?done=saved"
                else:
                    back = ("Your files", "/files")
                    location = "/files"
            elif source == "files":
                back = ("Your files", "/files")
                location = "/files"
            if ctx.skip_pending():
                url = f"/working?{query}" if query else "/working"
                return self._send(
                    200, web_p6.working_page(csrf, ctx.skip_waiting(), url=url, back=back)
                )
            return self._send(303, "", location=location)

        def _folder_skip(self, path, match, csrf, *, query="", form=None):
            ident, action = match.groups()
            targets = self._current_folders()
            if action:
                name = skip.orphan_lists(ctx.directory).get(ident)
            else:
                name = targets.get(ident)
            if name is None:
                return self._send(
                    404, error_page("That folder or list is not here any more.", csrf)
                )

            if action is None and not skip.folder_name_supported(name):
                return self._send(400, web_p6.unsupported_folder_skip_page(csrf))
            if action == "move":
                targets = {
                    ident: target
                    for ident, target in targets.items()
                    if skip.folder_name_supported(target)
                }

            lines = skip.load_folders(ctx.directory).get(name, [])
            options = parse_qs(query)
            preferred = options.get("to", [None])[0]
            if preferred is not None and (action != "move" or preferred not in targets):
                return self._send(404, error_page("That folder is not here any more.", csrf))
            text = "\n".join(lines)
            error = None
            if form is not None:
                try:
                    if action == "move":
                        target = form.get("to", "")
                        if target not in targets:
                            return self._send(
                                404, error_page("That folder is not here any more.", csrf)
                            )
                        preferred = target
                        skip.move_folder(ctx.directory, ident, target)
                    elif action == "delete":
                        if form.get("confirm") != "yes":
                            return self._send(303, "", location=path)
                        skip.delete_orphan(ctx.directory, ident)
                    else:
                        text = form.get("skip", "")
                        skip.save_folder(ctx.directory, name, text)
                except (st.StateError, OSError) as exc:
                    error = (
                        str(exc) if isinstance(exc, st.StateError) else "Could not save the list."
                    )
                    if (
                        action == "move"
                        and error == f"There are too many lines (at most {skip.MAX_PATTERNS})."
                    ):
                        error = "That folder's list would be too long."
                    elif error == "A line in a folder's list cannot start with !.":
                        error = "Lines can't start with !"
                else:
                    what = {"move": "moved", "delete": "deleted"}.get(action, "changed")
                    pairing.log(f"A list of files to skip for a folder was {what}.")
                    ctx.skip_changed()
                    source = "files" if action else ident
                    return self._send(303, "", location=f"/working?from={source}")

            if action == "move":
                page = web_p6.move_list_page(
                    csrf, path, name, targets, preferred=preferred, error=error
                )
            elif action == "delete":
                page = web_p6.delete_list_page(csrf, path, name, len(lines), error=error)
            else:
                page = web_p6.folder_skip_page(
                    csrf,
                    path,
                    name,
                    skip.load(ctx.directory),
                    text,
                    error=error,
                    saved=options.get("done") == ["saved"],
                )
            return self._send(400 if error else 200, page)

        def _skip(self, path: str, form: dict[str, str], csrf: str) -> None:
            defaults = path == "/skip/defaults"
            if defaults and form.get("confirm") != "yes":
                return self._send(303, "", location="/skip/defaults")
            text = form.get("skip", "")
            if not defaults:
                if form.get("edit") == "defaults":
                    return self._send(200, web_p6.skip_defaults_page(csrf, draft=text))
                if form.get("edit") == "keep":
                    return self._send(200, web_p6.skip_page([], csrf, text=text))
            try:
                if defaults:
                    skip.reset(ctx.directory)
                else:
                    skip.save(ctx.directory, text)
            except (st.StateError, OSError) as exc:
                error = str(exc) if isinstance(exc, st.StateError) else "Could not save the list."
                return self._send(
                    400,
                    web_p6.skip_page(
                        skip.load(ctx.directory), csrf, error=error, text=None if defaults else text
                    ),
                )
            pairing.log(
                "The list of files to skip was "
                + ("set back to the standard list." if defaults else "changed.")
            )
            ctx.skip_changed()
            self._send(303, "", location="/working?done=defaults" if defaults else "/working")

        def _post(self, path: str, form: dict[str, str], token: str, csrf: str) -> None:
            if path in ("/setup/fresh", "/setup/rebuild"):
                return self._setup(path, form, csrf)
            if ctx.waiting() and path not in ("/password", "/logout"):
                return self._send(303, "", location="/")
            if path in ("/notices/hide", "/notices/show-all"):
                return self._notice_post(path, form, csrf)
            command = COMMAND_ROUTE.fullmatch(path)
            if command:
                return self._keeper_command(command[1], command[2], form, csrf)
            if path == "/kit":
                return self._kit(form, csrf)
            if NOTIFY_ROUTE.fullmatch(path):
                try:
                    return self._notify_post(path, form, csrf)
                except Exception:  # its text could hold a secret, so it is not logged
                    pairing.log("Notification page failed.")
                    return self._send(500, error_page("The Sender could not do that.", csrf))
            if path == "/password":
                return self._password(form, csrf)
            if path == "/kit/check":
                return self._kit_check(form, csrf)
            if path in ("/kit/print", "/kit/download"):
                return self._kit_export(path.rsplit("/", 1)[1], form, csrf)
            if path == "/kit/saved":
                web_kit.mark_saved(ctx.directory, ctx.now())
                target = "/recovery" if form.get("return") == "recovery" else "/?done=kit"
                return self._send(303, "", location=target)
            if path == "/logout":
                ctx.bot_keys.pop(self.session.sha, None)  # a typed, unsaved Telegram key
                ctx.auth.end(token)
                return self._send(
                    303, "", cookie=self._cookie("", end=True), location="/?done=logout"
                )
            if path in ("/skip", "/skip/defaults"):
                return self._skip(path, form, csrf)
            match = FOLDER_SKIP_ROUTE.fullmatch(path)
            if match:
                return self._folder_skip(path, match, csrf, form=form)
            if path in ("/add", "/keepers/add"):
                name = form.get("name", "").strip()
                try:
                    text, entry, _ = pairing.invite_and_apply(
                        ctx.directory, ctx.net, ctx.endpoint(), name, ctx.reload
                    )
                except st.StateError as exc:
                    return self._send(400, web_p3.add_page(csrf, name, str(exc)))
                pairing.log(f"Pairing '{entry.name}': made a pairing code on the web page.")
                ctx.monitor.trigger()
                return self._send(
                    200, web_p3.code_page(entry.name, text, entry.expires, csrf, self.nonce)
                )
            match = re.fullmatch(r"/remove/([0-9a-f]{6})", path)
            if match:
                if all(k.id != match[1] for k in store.load(ctx.directory)):
                    raise st.StateError("That Keeper is not here any more.")
                gone, _ = pairing.remove_and_apply(ctx.directory, match[1], ctx.reload)
                pairing.log(f"Keeper {gone.name} was removed on the web page.")
                ctx.monitor.trigger()
                return self._send(303, "", location="/keepers?done=removed")
            match = re.fullmatch(r"/cancel/([0-9a-f]{8})", path)
            if match:
                found = pairing.cancel_and_apply(ctx.directory, match[1], ctx.reload)
                pairing.log(
                    f"Pairing '{found.name}': the pairing code was cancelled on the web page."
                )
                ctx.monitor.trigger()
                target = "/keepers" if form.get("return") == "keepers" else "/"
                return self._send(303, "", location=f"{target}?done=cancelled")
            self._send(404, error_page("There is nothing here.", csrf))

    server = ThreadingHTTPServer((address, port), Handler)
    server.daemon_threads = True
    return server
