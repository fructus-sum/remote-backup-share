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
from rbs.sender import (
    folders,
    kitcheck,
    pairing,
    render,
    skip,
    store,
    web_auth,
    web_guide,
    web_kit,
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
    if scan.files:
        many = scan.files != 1
        notice = (
            f'<div class="notice">{scan.files} file{"s" if many else ""} sit'
            f"{'' if many else 's'} directly in /data and {'are' if many else 'is'} not "
            "backed up. Put them in a folder.</div>"
        )
        if messages is None:
            body += notice
        else:
            messages.append(notice)
    for label, found in (("hidden", scan.hidden), ("name too long", scan.too_long)):
        if found:
            body += (
                f'<p class="small">Not backed up ({label}): '
                + ", ".join(esc(n) for n in found)
                + "</p>"
            )
    for g in record.gone:
        old = esc(g.name)
        if g.renamed_to:
            what = f"&#39;{old}&#39; was renamed to &#39;{esc(g.renamed_to)}&#39; (or is gone)."
        else:
            what = f"&#39;{old}&#39; is no longer in /data."
        notice = (
            f'<div class="notice">{what} Its backups stay on each Keeper. To stop the warnings, '
            "remove the old job on each Keeper's remote screen: More, Settings, "
            f"{old}, Remove this job.</div>"
        )
        if messages is None:
            body += notice
        else:
            messages.append(notice)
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
    url: str = "/",
) -> str:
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
    if unreachable and unreachable == len(active_rows):
        who = "Keeper" if unreachable == 1 else "Keepers"
        status = web_ui.status_line(
            f"Backups are not running: {unreachable} {who} cannot be reached.", "unreachable"
        )
    elif needs_you:
        word = "thing needs" if needs_you == 1 else "things need"
        status = web_ui.status_line(f"{needs_you} {word} you.", "attention")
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
            web_ui.message(
                "attention",
                f"{links} link{'s' if links != 1 else ''} in your files "
                f"{'are' if links != 1 else 'is'} not being backed up, because a Keeper cannot "
                "copy links the way they are.",
            )
        )
    messages.extend(web_ui.message("problem", text) for text in silent or [])
    folder_messages: list[str] = []
    folder_html = (
        folders_section(
            *folder_snapshot,
            rows=tuple((k.name, row) for k, row in shown),
            messages=folder_messages,
        )
        if folder_snapshot
        else ""
    )
    messages.extend(map(web_ui.HTML, folder_messages))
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
            web_ui.button("Files to skip", "/skip", kind="quiet"),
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
    links: Callable[[], int] = lambda: 0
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
    checks: dict[str, list[float]] = field(default_factory=dict)  # kit checks per session
    checks_lock: threading.Lock = field(default_factory=threading.Lock)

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
            page: str,
            cookie: str = "",
            location: str = "",
            *,
            terminal: bool = False,
            attachment: str = "",
        ) -> None:
            data = page.encode("utf-8")
            self.send_response(status)
            if attachment:
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
            else:
                self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            if terminal:  # the pages with the terminal: our own files and our own WebSocket
                policy = (
                    "default-src 'none'; style-src 'self' 'unsafe-inline'; "
                    f"script-src 'self' 'nonce-{self.nonce}'; connect-src 'self'; "
                )
            else:
                policy = (
                    "default-src 'none'; style-src 'unsafe-inline'; "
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

        def _form(self, limit: int = MAX_BODY) -> dict[str, str] | None:
            kind = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return None
            if kind != "application/x-www-form-urlencoded" or not 0 <= length <= limit:
                return None
            try:
                raw = self.rfile.read(length).decode("utf-8")
                fields = parse_qs(raw, keep_blank_values=True, max_num_fields=20)
            except ValueError:
                return None
            return {k: v[0] for k, v in fields.items()}

        # --- routing ---

        def _handle(self, method: str) -> None:
            self.nonce = secrets.token_urlsafe(16)
            try:
                self._route(method)
            except st.StateError as exc:
                self._send(400, error_page(str(exc)))
            except OSError:
                pass  # the browser went away
            except Exception as exc:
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
                big = path in ("/setup/rebuild", "/kit/check", "/skip")
                form = self._form(MAX_KIT_BODY if big else MAX_BODY)
                if form is None:
                    return self._send(400, error_page("That request was not understood."))
                if path == "/login":
                    return self._login(form)
            else:
                form = {}
            token = self._token()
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
                return self._send(
                    429, login_page(lock_message(result.until), ctx.problems(), can_try=False)
                )
            if result.kind == "no_password":
                return self._login_page(status=200)
            self._send(401, login_page("That password is not right.", ctx.problems()))

        def _keeper(self, keeper_id: str) -> store.Keeper | None:
            return next((k for k in store.load(ctx.directory) if k.id == keeper_id), None)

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
                if path not in ("/password", "/account") and not path.startswith("/static/"):
                    return self._send(303, "", location="/")
            if path == "/":
                done = parse_qs(query).get("done", [""])[0]
                rows, checked = ctx.monitor.snapshot()
                page = home_page(
                    store.load(ctx.directory), pending(ctx.directory), rows, checked, csrf,
                    done, ctx.links(), kit_saved=bool(web_kit.saved_date(ctx.directory)),
                    password_saved=ctx.env_password in ("saved", "unchanged"), silent=ctx.silent(),
                    folder_snapshot=ctx.folders() if ctx.folders else None,
                    url=f"/?{query}" if query else "/",
                )  # fmt: skip
                return self._send(200, page)
            match = re.fullmatch(r"/static/([a-z.-]{1,30})", path)
            if match:
                return self._static(match[1])
            match = re.fullmatch(r"/(screen|stops|email)/([0-9a-f]{6})", path)
            if match:
                return self._keeper_page(
                    match[1], match[2], csrf, review_stop=parse_qs(query).get("task") == ["stop"]
                )
            if path == "/password":
                return self._send(303, "", location="/account")
            if path == "/account":
                return self._send(200, web_p6.account_page(csrf))
            if path == "/recovery":
                return self._send(
                    200, web_p6.recovery_page(csrf, web_kit.saved_date(ctx.directory))
                )
            if path == "/kit":
                view = parse_qs(query).get("view", [""])[0]
                return self._send(200, web_p6.kit_ask_page(csrf, view=view))
            if path == "/kit/check":
                return self._send(200, web_p6.kit_check_page(csrf, self.nonce))
            if path == "/files":
                scan = ctx.folders() if ctx.folders else (False, None, None)
                return self._send(
                    200,
                    web_p6.files_page(
                        csrf, scan, store.load(ctx.directory), ctx.monitor.snapshot(), ctx.links()
                    ),
                )
            if path == "/skip":
                done = parse_qs(query).get("done", [""])[0]
                return self._send(200, web_p6.skip_page(skip.load(ctx.directory), csrf, done=done))
            if path == "/skip/defaults":
                return self._send(200, web_p6.skip_defaults_page(csrf))
            if path == "/working":
                if ctx.skip_pending():
                    url = f"/working?{query}" if query else "/working"
                    return self._send(200, web_p6.working_page(csrf, ctx.skip_waiting(), url=url))
                done = "defaults" if parse_qs(query).get("done") == ["defaults"] else "saved"
                return self._send(303, "", location=f"/skip?done={done}")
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
                return self._send(
                    200,
                    web_p3.keeper_page(
                        keeper,
                        ctx.monitor.snapshot()[0].get(keeper.id),
                        csrf,
                        kit_saved=bool(web_kit.saved_date(ctx.directory)),
                    ),
                )
            match = re.fullmatch(r"/remove/([0-9a-f]{6})", path)
            if match:
                keeper = next((k for k in store.load(ctx.directory) if k.id == match[1]), None)
                if keeper is None:
                    return self._send(404, error_page("That Keeper is not here any more.", csrf))
                return self._send(200, web_p3.remove_page(keeper, csrf))
            self._send(404, error_page("There is nothing here.", csrf))

        def _keeper_page(self, kind: str, keeper_id: str, csrf: str, *, review_stop: bool) -> None:
            keeper = self._keeper(keeper_id)
            if keeper is None:
                return self._send(404, error_page("That Keeper is not here any more.", csrf))
            available = bool(ctx.assets)
            if kind == "stops":
                try:
                    stops = ctx.stops(keeper)
                except (OSError, web_stops.Unreadable):
                    stops = None
                return self._send(
                    200,
                    web_p5.stops_page(keeper, stops, csrf, folders.job_names(ctx.directory)),
                )
            ticket = ctx.tickets.issue(self.session.sha, keeper.id) if available else ""
            if kind == "screen":
                page = web_p5.screen_page(keeper, csrf, ticket, available, review_stop=review_stop)
            else:
                row = ctx.monitor.snapshot()[0].get(keeper.id)
                saved = bool(web_kit.saved_date(ctx.directory))
                page = web_p5.email_page(keeper, row, saved, csrf, ticket, available)
            self._send(200, page, terminal=True)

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
                return refuse("The current password is not right.", 401, "c")
            self._send(
                200,
                login_page(PASSWORD_CHANGED, ctx.problems()),
                cookie=self._cookie("", end=True),
            )

        def _kit_check(self, form: dict[str, str], csrf: str) -> None:
            """Compare a kit with this Sender's keys. Not a password try, so it never counts
            towards the login lock-out; but limited per session. Nothing is saved."""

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
            self._send(303, "", location="/?done=rebuilt" if path == "/setup/rebuild" else "/kit")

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
            ctx.skip_changed()
            self._send(303, "", location="/working?done=defaults" if defaults else "/working")

        def _post(self, path: str, form: dict[str, str], token: str, csrf: str) -> None:
            if path in ("/setup/fresh", "/setup/rebuild"):
                return self._setup(path, form, csrf)
            if ctx.waiting() and path not in ("/password", "/logout"):
                return self._send(303, "", location="/")
            if path == "/kit":
                return self._kit(form, csrf)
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
                ctx.auth.end(token)
                return self._send(
                    303, "", cookie=self._cookie("", end=True), location="/?done=logout"
                )
            if path in ("/skip", "/skip/defaults"):
                return self._skip(path, form, csrf)
            if path in ("/add", "/keepers/add"):
                name = form.get("name", "").strip()
                try:
                    text, entry, _ = pairing.invite_and_apply(
                        ctx.directory, ctx.net, ctx.endpoint(), name, ctx.reload
                    )
                except st.StateError as exc:
                    return self._send(400, web_p3.add_page(csrf, name, str(exc)))
                ctx.monitor.trigger()
                return self._send(
                    200, web_p3.code_page(entry.name, text, entry.expires, csrf, self.nonce)
                )
            match = re.fullmatch(r"/remove/([0-9a-f]{6})", path)
            if match:
                if all(k.id != match[1] for k in store.load(ctx.directory)):
                    raise st.StateError("That Keeper is not here any more.")
                pairing.remove_and_apply(ctx.directory, match[1], ctx.reload)
                ctx.monitor.trigger()
                return self._send(303, "", location="/keepers?done=removed")
            match = re.fullmatch(r"/cancel/([0-9a-f]{8})", path)
            if match:
                pairing.cancel_and_apply(ctx.directory, match[1], ctx.reload)
                ctx.monitor.trigger()
                target = "/keepers" if form.get("return") == "keepers" else "/"
                return self._send(303, "", location=f"{target}?done=cancelled")
            self._send(404, error_page("There is nothing here.", csrf))

    server = ThreadingHTTPServer((address, port), Handler)
    server.daemon_threads = True
    return server
