"""The Sender's web page (standard library only): sign in, the Keeper list, add and remove.

Plain HTTP on the home network (the guides say never to forward the port). Every page is drawn
from Python strings with every value escaped; the only script is the Copy button on the
pairing-code page (allowed by a per-reply nonce). Every POST needs the session, the session's
form token and, when the browser sends one, an `Origin` / `Referer` that matches `Host`.

Part 2 will add, on the home page and its own pages: the remote screen, safety-stop names, the
recovery kit, the email step and the "Keeper silent" alert. The places are marked PART 2.
"""

from __future__ import annotations

import html
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from rbs import state as st
from rbs.sender import pairing, render, store, web_auth, web_status

MAX_BODY = 4096
PORT = render.WEB_PORT
COOKIE = "rbs_session"

NO_PASSWORD = (
    "No password has been set yet. Add SENDER_PASSWORD (at least 10 characters) to this "
    "container's settings and restart the container."
)
TOO_SHORT = (
    "The password in SENDER_PASSWORD is too short, so it was not saved. Use at least "
    "10 characters and restart the container."
)
ENV_NOTICE = "Remove the password from the container settings and restart. It has been saved."
DONE = {"removed": "The Keeper was removed.", "cancelled": "The code was cancelled."}

CSS = """
*{box-sizing:border-box}
body{font:16px/1.45 system-ui,sans-serif;margin:0;background:#f4f5f7;color:#1c2330}
main{max-width:42rem;margin:0 auto;padding:1rem}
h1{font-size:1.4rem;margin:.5rem 0 1rem}h2{font-size:1.1rem;margin:1.5rem 0 .5rem}
.card{background:#fff;border:1px solid #d5d9e0;border-radius:.5rem;padding:.8rem 1rem;
margin:.5rem 0;display:flex;gap:1rem;align-items:center;justify-content:space-between;
flex-wrap:wrap}
.card>div{flex:1 1 14rem;min-width:0;overflow-wrap:anywhere}
.small{font-size:.85rem;color:#556}
.ok{border-left:.4rem solid #2e9e4f}.busy{border-left:.4rem solid #2f6fd0}
.warn{border-left:.4rem solid #d9951a}.bad{border-left:.4rem solid #c8372d}
.wait{border-left:.4rem solid #8a8f99}
.notice{background:#fff7e0;border:1px solid #e3c36a;border-radius:.5rem;
padding:.6rem 1rem;margin:.5rem 0}
.error{background:#fdeceb;border-color:#e0a09b}
.good{background:#e8f6ec;border-color:#9bcfab}
button,.btn{font:inherit;padding:.5rem 1rem;border-radius:.4rem;border:1px solid #8a93a6;
background:#fff;color:#1c2330;text-decoration:none;cursor:pointer;display:inline-block}
.primary{background:#2f6fd0;border-color:#2f6fd0;color:#fff}
.danger{background:#c8372d;border-color:#c8372d;color:#fff}
input[type=text],input[type=password],textarea{font:inherit;width:100%;padding:.5rem;
border:1px solid #8a93a6;border-radius:.4rem}
textarea{font-family:monospace;font-size:.8rem;height:10rem}
label{display:block;margin:.5rem 0 .25rem}form{margin:0}
header{display:flex;justify-content:space-between;align-items:center;gap:1rem}
ol li{margin:.4rem 0}
"""


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


# --- pages ------------------------------------------------------------------------------------


def layout(
    title: str,
    body: str,
    *,
    csrf: str | None = None,
    notices: list[str] | None = None,
    head: str = "",
) -> str:
    out = ""
    if csrf:
        out = (
            '<form method="post" action="/logout">'
            f'<input type="hidden" name="token" value="{esc(csrf)}">'
            "<button>Log out</button></form>"
        )
    banner = "".join(f'<div class="notice">{esc(n)}</div>' for n in notices or [])
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"{head}<title>{esc(title)}</title><style>{CSS}</style></head><body><main>"
        f"<header><h1>{esc(title)}</h1>{out}</header>{banner}{body}</main></body></html>"
    )


def login_page(
    message: str = "", problems: list[str] | None = None, *, can_try: bool = True
) -> str:
    body = "".join(
        f'<div class="notice error">{esc(m)}</div>' for m in [*(problems or []), message] if m
    )
    if can_try:
        body += (
            '<form method="post" action="/login"><label for="p">Password</label>'
            '<input id="p" type="password" name="password" autocomplete="current-password" '
            'maxlength="500" autofocus><p><button class="primary">Log in</button></p></form>'
        )
    return layout("Remote Backup Share", body)


def error_page(message: str, csrf: str | None = None) -> str:
    return layout(
        "Something went wrong",
        f'<div class="notice error">{esc(message)}</div><p><a class="btn" href="/">Back</a></p>',
        csrf=csrf,
    )


def keeper_card(k: store.Keeper, row: web_status.Row | None) -> str:
    row = row or web_status.Row("Checking this Keeper...", "", "wait")
    detail = f'<div class="small">{esc(row.detail)}</div>' if row.detail else ""
    return (
        f'<div class="card {esc(row.level)}"><div><strong>{esc(k.name)}</strong>'
        f"<div>{esc(row.text)}</div>{detail}</div>"
        f'<a class="btn" href="/remove/{esc(k.id)}">Remove</a></div>'
    )


def waiting_card(w: store.Waiting, csrf: str) -> str:
    if w.state == "waiting":
        text = f"Waiting for {w.name} to pair."
        detail = f"Code runs out {web_status.clock(w.expires)}."
    else:
        text = f"{w.name} is pairing now."
        detail = "The Keeper is running its tests."
    return (
        f'<div class="card wait"><div><strong>{esc(text)}</strong>'
        f'<div class="small">{esc(detail)}</div></div>'
        f'<form method="post" action="/cancel/{esc(w.id)}">'
        f'<input type="hidden" name="token" value="{esc(csrf)}">'
        "<button>Cancel</button></form></div>"
    )


def home_page(
    keepers: list[store.Keeper],
    waiting: list[store.Waiting],
    rows: dict[str, web_status.Row],
    checked: float,
    csrf: str,
    notices: list[str],
    done: str = "",
    links: int = 0,
) -> str:
    body = ""
    if done in DONE:
        body += f'<div class="notice good">{esc(DONE[done])}</div>'
    if links > 0:
        body += (
            f'<div class="notice">{links} link{"s" if links != 1 else ""} in your files '
            f"{'are' if links != 1 else 'is'} not being backed up, because a Keeper cannot "
            "copy links the way they are.</div>"
        )
    # PART 2: the "Keeper silent" alert and the email step notices go here.
    body += "<h2>Your Keepers</h2>"
    pairing_ids = {w.keeper_id for w in waiting if w.keeper_id}
    shown = [k for k in keepers if k.id not in pairing_ids]
    body += "".join(keeper_card(k, rows.get(k.id)) for k in shown)
    body += "".join(waiting_card(w, csrf) for w in waiting)
    if not shown and not waiting:
        body += "<p>You have no Keepers yet. Add one to start backing up.</p>"
    if shown:
        when = f"Last checked {web_status.clock(checked)}." if checked else "Checking now..."
        body += f'<p class="small">{esc(when)} This page updates itself every minute.</p>'
    body += '<p><a class="btn primary" href="/add">Add a Keeper</a></p>'
    # PART 2: the remote screen, safety-stop names and the recovery kit go here.
    return layout(
        "Your Keepers",
        body,
        csrf=csrf,
        notices=notices,
        head='<meta http-equiv="refresh" content="60">',
    )


def add_page(csrf: str, notices: list[str], message: str = "") -> str:
    body = f'<div class="notice error">{esc(message)}</div>' if message else ""
    body += (
        '<form method="post" action="/add"><label for="n">Name of the Keeper</label>'
        '<input id="n" type="text" name="name" maxlength="64" required autofocus>'
        '<p class="small">Use a name you will recognise, such as the friend\'s name.</p>'
        f'<input type="hidden" name="token" value="{esc(csrf)}">'
        '<p><button class="primary">Make a pairing code</button> '
        '<a class="btn" href="/">Back</a></p></form>'
    )
    return layout("Add a Keeper", body, csrf=csrf, notices=notices)


def code_page(name: str, code: str, csrf: str, notices: list[str], nonce: str) -> str:
    body = (
        f"<p>This is the pairing code for <strong>{esc(name)}</strong>. Send it to your friend "
        "in a private message.</p>"
        f'<textarea id="code" readonly>{esc(code)}</textarea>'
        '<p><button id="copy" class="primary" type="button">Copy</button></p>'
        "<h2>What your friend does</h2><ol>"
        "<li>Put the code in the Keeper's container settings as <code>RBS_PAIRING_CODE</code>.</li>"
        "<li>Start the container.</li>"
        "<li>Wait until it says <strong>Paired</strong>.</li>"
        "<li>Remove the <code>RBS_PAIRING_CODE</code> setting.</li>"
        "<li>Start the container again.</li></ol>"
        '<div class="notice">The code works once and only for 24 hours. It cannot be shown '
        "again. If it is lost, cancel it on the main page and make a new one.</div>"
        '<p><a class="btn" href="/">Back to your Keepers</a></p>'
        f'<script nonce="{esc(nonce)}">'
        "var b=document.getElementById('copy'),t=document.getElementById('code');"
        "b.addEventListener('click',function(){t.focus();t.select();var d=function(){"
        "b.textContent='Copied'};if(navigator.clipboard&&window.isSecureContext){"
        "navigator.clipboard.writeText(t.value).then(d,function(){document.execCommand('copy');d()})"
        "}else{document.execCommand('copy');d()}});</script>"
    )
    return layout("Pairing code", body, csrf=csrf, notices=notices)


def remove_page(k: store.Keeper, csrf: str, notices: list[str]) -> str:
    body = (
        f"<p>Remove <strong>{esc(k.name)}</strong>? Backups to this Keeper stop. The copies "
        "already on it stay there but can't be updated, and it can't connect again without "
        "a new code.</p>"
        f'<form method="post" action="/remove/{esc(k.id)}">'
        f'<input type="hidden" name="token" value="{esc(csrf)}">'
        '<button class="danger">Yes, remove it</button> <a class="btn" href="/">No, keep it</a>'
        "</form>"
    )
    return layout("Remove this Keeper?", body, csrf=csrf, notices=notices)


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
    env_password: str = "none"  # what start-up did with SENDER_PASSWORD (see apply_env_password)
    now: Callable[[], float] = time.time

    def notices(self) -> list[str]:
        return [ENV_NOTICE] if self.env_password in ("saved", "unchanged") else []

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

        def _send(self, status: int, page: str, cookie: str = "", location: str = "") -> None:
            data = page.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; "
                f"script-src 'nonce-{self.nonce}'; form-action 'self'; frame-ancestors 'none'; "
                "base-uri 'none'",
            )
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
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

        def _form(self) -> dict[str, str] | None:
            kind = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return None
            if kind != "application/x-www-form-urlencoded" or not 0 <= length <= MAX_BODY:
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
                form = self._form()
                if form is None:
                    return self._send(400, error_page("That request was not understood."))
                if path == "/login":
                    return self._login(form)
            else:
                form = {}
            token = self._token()
            session = ctx.auth.session(token)
            if session is None:
                if method == "POST":
                    return self._send(403, error_page("Please log in again."))
                if path != "/":
                    return self._send(303, "", location="/")
                return self._login_page()
            csrf = session.csrf
            if method == "POST" and not web_auth.form_token_ok(session, form.get("token", "")):
                return self._send(
                    403, error_page("That request was not allowed. Please try again.")
                )
            if method == "GET":
                return self._get(path, split.query, csrf)
            return self._post(path, form, token, csrf)

        def _login_page(self, message: str = "", status: int = 200) -> None:
            if not ctx.auth.has_password():
                return self._send(status, login_page(NO_PASSWORD, ctx.problems(), can_try=False))
            until = ctx.auth.locked_until()
            if until and not message:
                message = lock_message(until)
            self._send(status, login_page(message, ctx.problems(), can_try=not until))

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

        def _get(self, path: str, query: str, csrf: str) -> None:
            if path == "/":
                done = parse_qs(query).get("done", [""])[0]
                rows, checked = ctx.monitor.snapshot()
                page = home_page(
                    store.load(ctx.directory), store.load_waiting(ctx.directory), rows, checked,
                    csrf, ctx.notices(), done, ctx.links(),
                )  # fmt: skip
                return self._send(200, page)
            if path == "/add":
                return self._send(200, add_page(csrf, ctx.notices()))
            match = re.fullmatch(r"/remove/([0-9a-f]{6})", path)
            if match:
                keeper = next((k for k in store.load(ctx.directory) if k.id == match[1]), None)
                if keeper is None:
                    return self._send(404, error_page("That Keeper is not here any more.", csrf))
                return self._send(200, remove_page(keeper, csrf, ctx.notices()))
            self._send(404, error_page("There is nothing here.", csrf))

        def _post(self, path: str, form: dict[str, str], token: str, csrf: str) -> None:
            if path == "/logout":
                ctx.auth.end(token)
                return self._send(303, "", cookie=self._cookie("", end=True), location="/")
            if path == "/add":
                name = form.get("name", "").strip()
                try:
                    text, entry, _ = pairing.invite_and_apply(
                        ctx.directory, ctx.net, ctx.endpoint(), name, ctx.reload
                    )
                except st.StateError as exc:
                    return self._send(400, add_page(csrf, ctx.notices(), str(exc)))
                ctx.monitor.trigger()
                return self._send(200, code_page(entry.name, text, csrf, ctx.notices(), self.nonce))
            match = re.fullmatch(r"/remove/([0-9a-f]{6})", path)
            if match:
                if all(k.id != match[1] for k in store.load(ctx.directory)):
                    raise st.StateError("That Keeper is not here any more.")
                pairing.remove_and_apply(ctx.directory, match[1], ctx.reload)
                ctx.monitor.trigger()
                return self._send(303, "", location="/?done=removed")
            match = re.fullmatch(r"/cancel/([0-9a-f]{8})", path)
            if match:
                pairing.cancel_and_apply(ctx.directory, match[1], ctx.reload)
                ctx.monitor.trigger()
                return self._send(303, "", location="/?done=cancelled")
            self._send(404, error_page("There is nothing here.", csrf))

    server = ThreadingHTTPServer((address, port), Handler)
    server.daemon_threads = True
    return server
