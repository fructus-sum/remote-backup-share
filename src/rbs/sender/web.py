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
    web_screen,
    web_status,
    web_stops,
    web_ui,
)
from rbs.version import banner as version_text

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
ENV_NOTICE = "Remove the password from the container settings and restart. It has been saved."
DONE = {
    "removed": "The Keeper was removed.",
    "cancelled": "The code was cancelled.",
    "kit": "Thank you. Your recovery kit is marked as saved.",
    "rebuilt": (
        "Your Sender is rebuilt from your recovery kit. Add each Keeper again with a new code. "
        "Their backups continue where they left off."
    ),
}
CHOOSE = "Choose how to set up this Sender first."
NO_SCREEN = "The remote screen is not available in this copy of the Sender."

PRINT_CSS = """
*{box-sizing:border-box}
body{font:12pt/1.4 Georgia,serif;margin:0;background:#fff;color:#000}
main{max-width:46rem;margin:0 auto;padding:1rem}
h1{font-size:20pt;margin:0 0 .6rem}h2{font-size:15pt;margin:1.2rem 0 .4rem}
h3{font-size:13pt;margin:1rem 0 .3rem}
.warning{border:3px solid #000;padding:.6rem .8rem;font-weight:bold;margin:.8rem 0}
.label{font-weight:bold;margin:1rem 0 .2rem}
.key{font:bold 17pt/1.5 "Courier New",monospace;border:2px solid #000;padding:.6rem;
overflow-wrap:anywhere;word-break:break-all}
pre{font:10pt/1.3 "Courier New",monospace;border:1px solid #000;padding:.5rem;
white-space:pre-wrap;overflow-wrap:anywhere}
code{font-family:"Courier New",monospace}
.page2{break-before:page;page-break-before:always}
.bar{margin:0 0 1rem}
footer{margin:2rem 0 0;font-size:10pt}
button,.btn{font:inherit;padding:.4rem .9rem;border:1px solid #000;background:#fff;color:#000;
text-decoration:none;cursor:pointer;display:inline-block}
@media print{.noprint{display:none}main{max-width:none;padding:0}}
"""


INVALID = ' aria-invalid="true" aria-describedby="{}"'
ROLES = {"error": ' role="alert"', "good": ' role="status"'}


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
    out = ""
    if csrf:
        out = (
            '<form class="logout" method="post" action="/logout">'
            f'<input type="hidden" name="token" value="{esc(csrf)}">'
            "<button>Log out</button></form>"
        )
    banner = "".join(f'<div class="notice">{esc(n)}</div>' for n in notices or [])
    page_class = "page signed-in" if csrf else "page"
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"{head}<title>{esc(title)}</title><style>{web_ui.CSS}</style></head><body>"
        '<a class="skip" href="#main">Skip to the content</a>'
        f'<div class="{page_class}">{web_ui.header(bool(csrf), nav)}'
        f'<main id="main"><h1>{esc(title)}</h1><div class="messages">{banner}{messages}</div>{body}'
        f"<footer>{esc(version_text())}</footer></main>{out}</div></body></html>"
    )


def login_page(
    message: str = "", problems: list[str] | None = None, *, can_try: bool = True, done: str = ""
) -> str:
    messages = "".join(
        f'<div class="notice error" role="alert">{esc(m)}</div>'
        for m in [*(problems or []), message]
        if m
    )
    if done == "logout":
        messages += f'<div class="notice good" role="status">{esc(LOGGED_OUT)}</div>'
    body = ""
    if can_try:
        body += (
            '<form method="post" action="/login"><label for="p">Password</label>'
            '<input id="p" type="password" name="password" autocomplete="current-password" '
            'maxlength="500" autofocus><p><button class="primary">Log in</button></p></form>'
        )
    body += f'<p class="small">{GUIDE_LINK}</p>'
    return layout("Remote Backup Share", body, messages=messages)


def password_page(
    csrf: str, notices: list[str], message: str = "", *, can_try: bool = True, field: str = ""
) -> str:
    """`field` is the id of the field the message is about (c, n or m), if there is one."""
    messages = (
        f'<div id="pw-error" class="notice error" role="alert">{esc(message)}</div>'
        if message
        else ""
    )

    body = ""

    def bad(name: str) -> str:
        return INVALID.format("pw-error") if message and field == name else ""

    if can_try:
        body += (
            '<form method="post" action="/password">'
            '<label for="c">Current password</label>'
            '<input id="c" type="password" name="current" autocomplete="current-password" '
            'maxlength="500" required autofocus' + bad("c") + '><label for="n">New password</label>'
            '<input id="n" type="password" name="new" autocomplete="new-password" '
            'maxlength="500" required' + bad("n") + '><label for="m">New password again</label>'
            '<input id="m" type="password" name="again" autocomplete="new-password" '
            'maxlength="500" required'
            + bad("m")
            + f'><p class="small">At least {web_auth.MIN_LENGTH} characters. You will be logged '
            "out everywhere and log in again with the new password.</p>"
            f'<input type="hidden" name="token" value="{esc(csrf)}">'
            '<p><button class="primary">Change password</button> '
            '<a class="btn" href="/">Back</a></p></form>'
        )
    else:
        body += '<p><a class="btn" href="/">Back</a></p>'
    return layout(
        "Change password", body, csrf=csrf, notices=notices, nav="Account", messages=messages
    )


def error_page(message: str, csrf: str | None = None) -> str:
    return layout(
        "Something went wrong",
        '<p><a class="btn" href="/">Back</a></p>',
        csrf=csrf,
        messages=f'<div class="notice error" role="alert">{esc(message)}</div>',
    )


def keeper_card(k: store.Keeper, row: web_status.Row | None, kit_saved: bool = True) -> str:
    row = row or web_status.Row("Checking this Keeper...", "", "wait")
    detail = f'<div class="small">{esc(row.detail)}</div>' if row.detail else ""
    who = esc(k.name)
    buttons = (
        f'<a class="btn" href="/screen/{esc(k.id)}" aria-label="Remote screen for {who}">'
        "Remote screen</a>"
    )
    if row.stops > 0:
        buttons = (
            f'<a class="btn primary" href="/stops/{esc(k.id)}" '
            f'aria-label="See the files for {who}">'
            "See the files</a>" + buttons
        )
    if row.email_step:
        if kit_saved:
            buttons = (
                f'<a class="btn primary" href="/email/{esc(k.id)}" '
                f'aria-label="Set up email for {who}">Set up email</a>' + buttons
            )
        else:
            detail += (
                '<div class="small">Save your recovery kit first. Then you can set up email.</div>'
            )
    buttons += f'<a class="btn" href="/remove/{esc(k.id)}" aria-label="Remove {who}">Remove</a>'
    listing = ""
    if row.folders:
        listing = (
            '<ul class="small">'
            + "".join(f"<li>{esc(name)}: {esc(text)}</li>" for name, text, _level in row.folders)
            + "</ul>"
        )
    return (
        f'<div class="card {esc(row.level)}"><div><strong>{esc(k.name)}</strong>'
        f"<div>{esc(row.text)}</div>{listing}{detail}</div>"
        f'<div class="actions">{buttons}</div></div>'
    )


def folders_section(
    ready: bool, scan: object, record: object, *, messages: list[str] | None = None
) -> str:
    """Which folders in /data are backed up, and what is not, in plain words."""
    if not ready:
        return ""
    body = "<h2>Your folders</h2>"
    names = [f.name for f in record.folders]
    if names:
        body += (
            "<p>Each of these folders is backed up on its own:</p><ul>"
            + "".join(f"<li>{esc(n)}</li>" for n in names)
            + "</ul>"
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
    return body


def skip_page(
    patterns: list[str], pending: bool, csrf: str, notices: list[str], message: str = "",
    good: str = "", text: str | None = None, waiting_for: list[str] | None = None,
) -> str:  # fmt: skip
    """The list of files that are never backed up (on every Keeper), and how to change it."""
    messages = ""
    if message:
        messages += f'<div id="skip-error" class="notice error" role="alert">{esc(message)}</div>'
    if good:
        messages += f'<div class="notice good" role="status">{esc(good)}</div>'
    if pending:
        messages += (
            '<div class="notice">Waiting to apply&hellip; The new list starts when no Keeper is '
            "copying files, usually within a few minutes.</div>"
        )
        for name in waiting_for or []:
            messages += (
                f'<div class="notice">Waiting for the backup on {esc(name)} to finish.</div>'
            )
    shown = "\n".join(patterns) if text is None else text
    token = f'<input type="hidden" name="token" value="{esc(csrf)}">'
    messages += f'<div class="notice">{esc(skip.WARNING)}</div>'
    body = (
        "<p>Files with these names are left out of every backup, in all your folders and on "
        "all your Keepers. Write one name on each line. A <code>*</code> stands for any "
        "letters, for example <code>*.tmp</code>, and a <code>?</code> for any one letter. A "
        "line that starts with <code>#</code> is a note; to skip a name that really starts "
        "with #, write <code>\\#</code> first. "
        "These characters can't be used: ( ) [ ] { } + | ^ and \\ (except in \\# at the start).</p>"
        f'<form method="post" action="/skip">{token}'
        f'<label for="skip">Files to skip (at most {skip.MAX_PATTERNS} lines)</label>'
        '<textarea id="skip" name="skip" rows="14" spellcheck="false"'
        f"{INVALID.format('skip-error') if message else ''}>{esc(shown)}</textarea>"
        '<p><button class="primary" type="submit">Save</button></p></form>'
        f'<form method="post" action="/skip/defaults">{token}'
        '<p><button type="submit">Restore the defaults</button></p></form>'
        '<p><a class="btn" href="/">Back</a></p>'
    )
    return layout(
        "Files to skip", body, csrf=csrf, notices=notices, nav="Your files", messages=messages
    )


def pending(directory) -> list[store.Waiting]:
    """The pairing codes still to show (a finished pairing is not one of them)."""
    return [w for w in store.load_waiting(directory) if w.state != "done"]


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
        f'<button aria-label="Cancel the code for {esc(w.name)}">Cancel</button></form></div>'
    )


def setup_page(csrf: str, notices: list[str], keepers: int, nonce: str, message: str = "") -> str:
    """The first-run choice of a Sender that has no encryption keys yet."""
    messages = f'<div class="notice error" role="alert">{esc(message)}</div>' if message else ""
    body = f"<p><strong>{esc(CHOOSE)}</strong></p>"
    warn = ""
    if keepers:
        warn = (
            '<div class="notice error" role="alert">'
            f"{keepers} Keeper{'s are' if keepers != 1 else ' is'} "
            "already paired with this Sender. If you start fresh, the backups they already hold "
            "cannot be continued. To keep them going, rebuild from your recovery kit instead."
            "</div>"
        )
    messages += warn
    body += (
        "<h2>Start fresh</h2>"
        "<p>Use this for a new Sender. It makes new encryption keys. Afterwards you will be asked "
        "to save your recovery kit.</p>"
        '<form method="post" action="/setup/fresh">'
        f'<input type="hidden" name="token" value="{esc(csrf)}">'
        '<p><button class="primary">Start fresh</button></p></form>'
        "<h2>Rebuild from your recovery kit</h2>"
        "<p>Use this if your Sender was lost or its settings folder is gone. Choose your "
        "<code>recovery-kit.txt</code> file, or paste its text. Your backups then carry on with "
        "the same keys.</p>"
        '<form method="post" action="/setup/rebuild">'
        '<label for="f">Recovery kit file</label>'
        '<input id="f" type="file" accept=".txt,text/plain">'
        '<label for="k">Or paste the text of the kit</label>'
        '<textarea id="k" name="kit" spellcheck="false" autocomplete="off" '
        'maxlength="100000"></textarea>'
        f'<input type="hidden" name="token" value="{esc(csrf)}">'
        '<p><button class="primary">Rebuild this Sender</button></p></form>'
        f'<script nonce="{esc(nonce)}">'
        "var f=document.getElementById('f'),k=document.getElementById('k');"
        "f.addEventListener('change',function(){var r=new FileReader();"
        "r.onload=function(){k.value=String(r.result)};"
        "if(f.files.length){r.readAsText(f.files[0])}});</script>"
        '<p><a class="btn" href="/password">Change password</a> '
        '<a class="btn" href="/restore-help">Getting files back</a></p>'
    )
    return layout(
        "Set up this Sender", body, csrf=csrf, notices=notices, nav="Home", messages=messages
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
    kit_saved: bool = True,
    silent: list[str] | None = None,
    folders_html: str = "",
    folder_messages: tuple[str, ...] = (),
) -> str:
    messages = ""
    if done in DONE:
        messages += f'<div class="notice good" role="status">{esc(DONE[done])}</div>'
    if links > 0:
        messages += (
            f'<div class="notice">{links} link{"s" if links != 1 else ""} in your files '
            f"{'are' if links != 1 else 'is'} not being backed up, because a Keeper cannot "
            "copy links the way they are.</div>"
        )
    for text in silent or []:
        messages += f'<div class="notice error" role="alert">{esc(text)}</div>'
    pairing_ids = {w.keeper_id for w in waiting if w.keeper_id}
    shown = [k for k in keepers if k.id not in pairing_ids]
    body = '<section id="keepers" aria-label="Keepers">'
    body += "".join(keeper_card(k, rows.get(k.id), kit_saved) for k in shown)
    body += "".join(waiting_card(w, csrf) for w in waiting)
    if not shown and not waiting:
        body += "<p>You have no Keepers yet. Add one to start backing up.</p>"
    if shown:
        when = f"Last checked {web_status.clock(checked)}." if checked else "Checking now..."
        body += f'<p class="small">{esc(when)} This page updates itself every minute.</p>'
    body += '<p><a class="btn primary" href="/add">Add a Keeper</a></p>'
    body += "</section>"
    body += folders_html
    body += (
        '<p><a class="btn" href="/kit">Recovery kit</a> '
        '<a class="btn" href="/kit/check">Check my recovery kit</a> '
        '<a class="btn" href="/skip">Files to skip</a> '
        '<a class="btn" href="/restore-help">Getting files back</a> '
        '<a class="btn" href="/password">Change password</a></p>'
    )
    return layout(
        "Your Keepers",
        body,
        csrf=csrf,
        notices=notices,
        nav="Home",
        messages=messages + "".join(folder_messages),
        head='<meta http-equiv="refresh" content="60">',
    )


def add_page(csrf: str, notices: list[str], message: str = "") -> str:
    messages = f'<div class="notice error" role="alert">{esc(message)}</div>' if message else ""
    body = (
        '<form method="post" action="/add"><label for="n">Name of the Keeper</label>'
        '<input id="n" type="text" name="name" maxlength="64" required autofocus>'
        '<p class="small">Use a name you will recognise, such as the friend\'s name.</p>'
        f'<input type="hidden" name="token" value="{esc(csrf)}">'
        '<p><button class="primary">Make a pairing code</button> '
        '<a class="btn" href="/">Back</a></p></form>'
    )
    return layout(
        "Add a Keeper", body, csrf=csrf, notices=notices, nav="Keepers", messages=messages
    )


def code_page(name: str, code: str, csrf: str, notices: list[str], nonce: str) -> str:
    messages = (
        '<div class="notice">The code works once and only for 24 hours. It cannot be shown '
        "again. If it is lost, cancel it on the main page and make a new one.</div>"
    )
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
        '<p><a class="btn" href="/">Back to your Keepers</a></p>'
        f'<script nonce="{esc(nonce)}">'
        "var b=document.getElementById('copy'),t=document.getElementById('code');"
        "b.addEventListener('click',function(){t.focus();t.select();var d=function(){"
        "b.textContent='Copied'};if(navigator.clipboard&&window.isSecureContext){"
        "navigator.clipboard.writeText(t.value).then(d,function(){document.execCommand('copy');d()})"
        "}else{document.execCommand('copy');d()}});</script>"
    )
    return layout(
        "Pairing code", body, csrf=csrf, notices=notices, nav="Keepers", messages=messages
    )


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
    return layout("Remove this Keeper?", body, csrf=csrf, notices=notices, nav="Keepers")


def screen_page(
    k: store.Keeper, csrf: str, notices: list[str], ticket: str, available: bool
) -> str:
    if not available:
        messages = f'<div class="notice error" role="alert">{esc(NO_SCREEN)}</div>'
        body = ""
    else:
        messages = web_screen.SCREEN_MESSAGE
        body = (
            f"<p>This is the screen of the backup program on <strong>{esc(k.name)}</strong>. "
            "Use the keyboard. It closes by itself after 30 minutes without typing.</p>"
            + web_screen.screen_block(k.id, ticket)
        )
    body += '<p><a class="btn" href="/">Back to your Keepers</a></p>'
    return layout(
        f"Remote screen: {k.name}",
        body,
        csrf=csrf,
        notices=notices,
        nav="Keepers",
        messages=messages,
    )


def stops_page(
    k: store.Keeper,
    stops: list[web_stops.Stop] | None,
    csrf: str,
    notices: list[str],
    job_names: dict[str, str] | None = None,
) -> str:
    messages = ""
    body = ""
    if stops is None:
        messages = (
            '<div class="notice error" role="alert">'
            "The Sender could not read the list of files from this Keeper. "
            "Try again in a moment.</div>"
        )
    elif not stops:
        body = "<p>This Keeper has no safety stops waiting.</p>"
    else:
        body = (
            "<p>The backup program stopped, because many of your files changed or went missing "
            "at once. These are the files it is about. If you made these changes yourself, "
            "approve the stop. If you did not, keep it and look into it first.</p>"
            "<p><strong>Open the remote screen to look at it and approve or keep the "
            "stop.</strong></p>"
        )
        for stop in stops:
            words = {"modified": "changed", "deleted": "deleted", "new": "new"}
            facts = ", ".join(
                f"{int(v)} {words[key]}" for key, v in stop.counts.items() if key in words
            )
            when = web_status.parse_time(stop.created)
            title = f"Stopped {web_status.clock(when)}" if when else "A safety stop"
            folder = (job_names or {}).get(stop.job)
            if folder:
                title += f" (folder: {folder})"
            body += f'<h2>{esc(title)}</h2><div class="small">{esc(facts)}</div>'
            body += "<ul>" + "".join(f"<li>{esc(n)}</li>" for n in stop.names) + "</ul>"
            if stop.more:
                body += f'<p class="small">and {stop.more} more</p>'
    body += (
        f'<p><a class="btn primary" href="/screen/{esc(k.id)}">Open the remote screen</a> '
        '<a class="btn" href="/">Back to your Keepers</a></p>'
    )
    return layout(
        f"Files in the safety stop: {k.name}",
        body,
        csrf=csrf,
        notices=notices,
        nav="Keepers",
        messages=messages,
    )


def kit_check_page(
    csrf: str, notices: list[str], nonce: str, message: str = "", level: str = ""
) -> str:
    """The form to check a kit, with the one plain result. The kit is never put back."""
    role = ROLES.get(level, "")
    messages = f'<div class="notice {level}"{role}>{esc(message)}</div>' if message else ""
    body = (
        "<p>Check that the recovery kit you saved opens this Sender's backups. This page shows "
        "no secrets and changes nothing. Choose your <code>recovery-kit.txt</code> file, or "
        "paste its text. If you only have the paper, paste the master key line.</p>"
        '<form method="post" action="/kit/check">'
        '<label for="f">Recovery kit file</label>'
        '<input id="f" type="file" accept=".txt,text/plain">'
        '<label for="k">Or paste the text of the kit</label>'
        '<textarea id="k" name="kit" spellcheck="false" autocomplete="off" '
        'maxlength="100000"></textarea>'
        f'<input type="hidden" name="token" value="{esc(csrf)}">'
        '<p><button class="primary">Check my recovery kit</button> '
        '<a class="btn" href="/">Back</a></p></form>'
        f'<script nonce="{esc(nonce)}">'
        "var f=document.getElementById('f'),k=document.getElementById('k');"
        "f.addEventListener('change',function(){var r=new FileReader();"
        "r.onload=function(){k.value=String(r.result)};"
        "if(f.files.length){r.readAsText(f.files[0])}});</script>"
    )
    return layout(
        "Check my recovery kit", body, csrf=csrf, notices=notices, nav="Recovery", messages=messages
    )


def kit_ask_page(csrf: str, notices: list[str], message: str = "", *, can_try: bool = True) -> str:
    messages = f'<div class="notice error" role="alert">{esc(message)}</div>' if message else ""
    body = (
        "<p>The recovery kit opens your backups if this NAS is ever lost. Anyone who has it can "
        "read your backed-up files, so keep it private.</p>"
    )
    if can_try:
        body += (
            '<form method="post" action="/kit"><label for="p">Type your web page password '
            "again to see it</label>"
            '<input id="p" type="password" name="password" autocomplete="current-password" '
            'maxlength="500" autofocus>'
            f'<input type="hidden" name="token" value="{esc(csrf)}">'
            '<p><button class="primary">Show the recovery kit</button> '
            '<a class="btn" href="/">Back</a></p></form>'
        )
    else:
        body += '<p><a class="btn" href="/">Back</a></p>'
    return layout(
        "Recovery kit", body, csrf=csrf, notices=notices, nav="Recovery", messages=messages
    )


def guide_page(guide: str | None, csrf: str | None = None, notices: list[str] | None = None) -> str:
    messages = ""
    if guide is None:
        body = ""
        messages = f'<div class="notice">{esc(web_guide.MISSING)}</div>'
    else:
        body = (
            "<p>Use this if your NAS is lost, or if you want to check that your backups can "
            "be opened. It holds no secrets: the secret part is your recovery kit.</p>"
            f'<div class="guide">{web_guide.to_html(guide)}</div>'
        )
    body += '<p><a class="btn" href="/">Back</a></p>'
    return layout(
        "Getting files back", body, csrf=csrf, notices=notices, nav="Recovery", messages=messages
    )


def print_page(kit: web_kit.Kit, guide: str | None, nonce: str) -> str:
    """The recovery kit and the instructions for the printer: page 1 the kit, then the guide."""
    steps = (
        f'<div class="page2">{web_guide.to_html(guide)}</div>'
        if guide
        else f'<div class="page2"><p>{esc(web_guide.MISSING)}</p></div>'
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Recovery kit</title><style>{PRINT_CSS}</style></head><body><main>"
        '<p class="bar noprint"><button id="print" type="button">Print</button> '
        '<a class="btn" href="/">Back to your Keepers</a></p>'
        "<h1>Remote Backup Share recovery kit</h1>"
        f"<p>Made on {esc(kit.made)}</p>"
        '<p class="warning">Keep this safe and away from this NAS. Anyone with it and a copy '
        "of your backups can open them.</p>"
        f'<p class="label">Master key</p><div class="key">{esc(kit.master_key)}</div>'
        f'<p class="label">Password</p><div class="key">{esc(kit.password)}</div>'
        f'<p class="label">Settings file (gocryptfs.conf)</p><pre>{esc(kit.config.rstrip())}</pre>'
        f"{steps}"
        f'<script nonce="{esc(nonce)}">'
        "document.getElementById('print').addEventListener('click',function(){window.print()});"
        "window.addEventListener('load',function(){window.print()});</script>"
        "</main></body></html>"
    )


def kit_page(
    kit: web_kit.Kit,
    saved: str,
    csrf: str,
    notices: list[str],
    nonce: str,
    guide: str | None = None,
    ticket: str = "",
) -> str:
    body = (
        "<p>This is everything needed to open your backups, even if this NAS is lost. Save it "
        "somewhere safe that is not on this NAS, for example a password manager or a printed "
        "copy in a drawer.</p>"
        "<p><strong>It never changes, so you only need to save it once.</strong> Anyone who has "
        "it can read your backed-up files.</p>"
        f'<pre id="kit">{esc(web_kit.kit_text(kit, guide))}</pre>'
        '<p class="noprint"><button id="download" class="primary" type="button">'
        'Download as a text file</button> <button id="print" type="button">Print</button></p>'
        "<h2>If this NAS is lost</h2><ol>"
        "<li>Ask your friend for the dated backup folder you need.</li>"
        "<li>Follow the restore guide, using the kit above.</li></ol>"
    )
    if ticket:
        body += (
            '<form class="noprint" method="post" action="/kit/print" target="_blank">'
            f'<input type="hidden" name="token" value="{esc(csrf)}">'
            f'<input type="hidden" name="ticket" value="{esc(ticket)}">'
            '<p><button class="primary">Print kit with instructions</button></p></form>'
        )
    messages = ""
    if saved:
        messages = (
            f'<div class="notice good" role="status">You marked the kit as saved on {esc(saved)}.'
            "</div>"
        )
    body += (
        '<form class="noprint" method="post" action="/kit/saved">'
        f'<input type="hidden" name="token" value="{esc(csrf)}">'
        '<p><button class="primary">I\'ve saved it somewhere safe</button> '
        '<a class="btn" href="/">Back</a></p></form>'
        f'<script nonce="{esc(nonce)}">'
        "document.getElementById('print').addEventListener('click',function(){window.print()});"
        "document.getElementById('download').addEventListener('click',function(){"
        "var b=new Blob([document.getElementById('kit').textContent],{type:'text/plain'});"
        "var a=document.createElement('a');a.href=URL.createObjectURL(b);"
        f"a.download='{web_kit.FILE_NAME}';document.body.appendChild(a);a.click();a.remove();"
        "});</script>"
    )
    return layout(
        "Recovery kit", body, csrf=csrf, notices=notices, nav="Recovery", messages=messages
    )


def email_page(
    k: store.Keeper,
    row: web_status.Row | None,
    kit_saved: bool,
    csrf: str,
    notices: list[str],
    ticket: str,
    available: bool,
) -> str:
    if not kit_saved:
        messages = (
            '<div class="notice error" role="alert">'
            "Save your recovery kit first. Without it your backups "
            "can't be opened if this NAS is lost.</div>"
        )
        body = (
            '<p><a class="btn primary" href="/kit">Open the recovery kit</a> '
            '<a class="btn" href="/">Back</a></p>'
        )
        return layout(
            f"Set up email: {k.name}",
            body,
            csrf=csrf,
            notices=notices,
            nav="Keepers",
            messages=messages,
        )
    if row is not None and not row.email_step and row.text != "Checking this Keeper...":
        messages = (
            '<div class="notice good" role="status">'
            "The email step is finished for this Keeper.</div>"
        )
        body = '<p><a class="btn primary" href="/">Back to your Keepers</a></p>'
        return layout(
            f"Set up email: {k.name}",
            body,
            csrf=csrf,
            notices=notices,
            nav="Keepers",
            messages=messages,
        )
    body = (
        f"<p>Until <strong>{esc(k.name)}</strong> has a confirmed email address, no backup "
        "runs. The Keeper sends its alerts to this address. Use the remote screen below, with "
        "the keyboard.</p><ol>"
        "<li>Press <strong>m</strong> (More), then choose <strong>Settings</strong>, then "
        "<strong>Email</strong>. Choose <strong>Set up email</strong> and enter the mailbox "
        "details for this Keeper's alerts.</li>"
        "<li>Still under Email, choose <strong>Confirm this address</strong>, and type in the "
        "code that is sent to that mailbox.</li>"
        '<li>Then clear the pause ("Waiting for the owner to confirm the email address"): '
        "go back to the first screen, press <strong>b</strong> (Backups), choose "
        "<strong>Resume all frozen jobs</strong>, and confirm. If it asks you to type "
        "<code>yes</code>, type it.</li></ol>"
        '<p class="small">When this is done, the Keeper shows its normal wording on the main '
        "page (it can take a minute).</p>"
    )
    if available:
        messages = web_screen.SCREEN_MESSAGE
        body += web_screen.screen_block(k.id, ticket)
    else:
        messages = f'<div class="notice error" role="alert">{esc(NO_SCREEN)}</div>'
    body += '<p><a class="btn" href="/">Back to your Keepers</a></p>'
    return layout(
        f"Set up email: {k.name}",
        body,
        csrf=csrf,
        notices=notices,
        nav="Keepers",
        messages=messages,
    )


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

    def notices(self) -> list[str]:
        return [ENV_NOTICE] if self.env_password in ("saved", "unchanged") else []

    def home_notices(self) -> list[str]:
        """The notices of the home page: the settings notice, then the kit notice."""
        out = self.notices()
        if not web_kit.saved_date(self.directory):
            out.append(web_kit.NOTICE)
        return out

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
        ) -> None:
            data = page.encode("utf-8")
            self.send_response(status)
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
                return self._restore_help(token)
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

        def _restore_help(self, token: str) -> None:
            """The guide to getting files back. Open to everyone: it holds no secrets."""
            session = ctx.auth.session(token) if token else None
            csrf = session.csrf if session else None
            self._send(200, guide_page(ctx.guide(), csrf, ctx.notices() if session else None))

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

        def _setup_page(self, csrf: str, message: str = "", status: int = 200) -> None:
            page = setup_page(
                csrf, ctx.notices(), len(store.load(ctx.directory)), self.nonce, message
            )
            self._send(status, page)

        def _get(self, path: str, query: str, csrf: str) -> None:
            if ctx.waiting():  # no keys yet: only the choice, the password and the logout
                if path == "/":
                    return self._setup_page(csrf)
                if path not in ("/password",) and not path.startswith("/static/"):
                    return self._send(303, "", location="/")
            if path == "/":
                done = parse_qs(query).get("done", [""])[0]
                rows, checked = ctx.monitor.snapshot()
                folder_messages: list[str] = []
                folder_html = (
                    folders_section(*ctx.folders(), messages=folder_messages) if ctx.folders else ""
                )
                page = home_page(
                    store.load(ctx.directory), pending(ctx.directory), rows, checked,
                    csrf, ctx.home_notices(), done, ctx.links(),
                    kit_saved=bool(web_kit.saved_date(ctx.directory)), silent=ctx.silent(),
                    folders_html=folder_html, folder_messages=tuple(folder_messages),
                )  # fmt: skip
                return self._send(200, page)
            match = re.fullmatch(r"/static/([a-z.-]{1,30})", path)
            if match:
                return self._static(match[1])
            match = re.fullmatch(r"/(screen|stops|email)/([0-9a-f]{6})", path)
            if match:
                return self._keeper_page(match[1], match[2], csrf)
            if path == "/password":
                return self._send(200, password_page(csrf, ctx.notices()))
            if path == "/kit":
                return self._send(200, kit_ask_page(csrf, ctx.notices()))
            if path == "/kit/check":
                return self._send(200, kit_check_page(csrf, ctx.notices(), self.nonce))
            if path == "/skip":
                return self._send(
                    200,
                    skip_page(
                        skip.load(ctx.directory),
                        ctx.skip_pending(),
                        csrf,
                        ctx.notices(),
                        waiting_for=ctx.skip_waiting(),
                    ),
                )
            if path == "/add":
                return self._send(200, add_page(csrf, ctx.notices()))
            match = re.fullmatch(r"/remove/([0-9a-f]{6})", path)
            if match:
                keeper = next((k for k in store.load(ctx.directory) if k.id == match[1]), None)
                if keeper is None:
                    return self._send(404, error_page("That Keeper is not here any more.", csrf))
                return self._send(200, remove_page(keeper, csrf, ctx.notices()))
            self._send(404, error_page("There is nothing here.", csrf))

        def _keeper_page(self, kind: str, keeper_id: str, csrf: str) -> None:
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
                    stops_page(
                        keeper, stops, csrf, ctx.notices(), folders.job_names(ctx.directory)
                    ),
                )
            ticket = ctx.tickets.issue(self.session.sha, keeper.id) if available else ""
            if kind == "screen":
                page = screen_page(keeper, csrf, ctx.notices(), ticket, available)
            else:
                row = ctx.monitor.snapshot()[0].get(keeper.id)
                saved = bool(web_kit.saved_date(ctx.directory))
                page = email_page(keeper, row, saved, csrf, ctx.notices(), ticket, available)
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
            result = ctx.auth.attempt(password, new_session=False)
            if result.kind == "locked":
                page = kit_ask_page(csrf, ctx.notices(), lock_message(result.until), can_try=False)
                return self._send(429, page)
            if result.kind != "ok":
                page = kit_ask_page(csrf, ctx.notices(), "That password is not right.")
                return self._send(401, page)
            try:
                kit = ctx.kit(ctx.directory, ctx.now())
            except st.StateError as exc:
                return self._send(500, error_page(str(exc), csrf))
            ticket = ctx.print_tickets.issue(self.session.sha, "print")
            page = kit_page(
                kit, web_kit.saved_date(ctx.directory), csrf, ctx.notices(), self.nonce,
                ctx.guide(), ticket,
            )  # fmt: skip
            self._send(200, page)

        def _password(self, form: dict[str, str], csrf: str) -> None:
            current, new, again = (form.get(k, "") for k in ("current", "new", "again"))
            if max(len(current), len(new), len(again)) > 500:
                return self._send(400, error_page("That request was not understood.", csrf))

            def refuse(message: str, status: int = 400, field: str = "") -> None:
                self._send(status, password_page(csrf, ctx.notices(), message, field=field))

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
                page = password_page(csrf, ctx.notices(), lock_message(result.until), can_try=False)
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
                self._send(status, kit_check_page(csrf, ctx.notices(), self.nonce, message, level))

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

        def _kit_print(self, form: dict[str, str], csrf: str) -> None:
            """The print view: only with the one-time ticket the kit page gave out, which exists
            only after the password was typed again. Never cached."""
            if not ctx.print_tickets.use(form.get("ticket", ""), self.session.sha, "print"):
                message = "Type your password again to print the kit."
                return self._send(403, kit_ask_page(csrf, ctx.notices(), message))
            try:
                kit = ctx.kit(ctx.directory, ctx.now())
            except st.StateError as exc:
                return self._send(500, error_page(str(exc), csrf))
            self._send(200, print_page(kit, ctx.guide(), self.nonce))

        def _setup(self, path: str, form: dict[str, str], csrf: str) -> None:
            try:
                if path == "/setup/fresh":
                    ctx.start_fresh()
                else:
                    text = form.get("kit", "")
                    if not text.strip():
                        raise st.StateError("Choose your recovery kit file or paste its text.")
                    ctx.rebuild(text)
            except st.StateError as exc:
                return self._setup_page(csrf, str(exc), 400)
            self._send(303, "", location="/?done=rebuilt" if path == "/setup/rebuild" else "/")

        def _skip(self, path: str, form: dict[str, str], csrf: str) -> None:
            try:
                if path == "/skip":
                    skip.save(ctx.directory, form.get("skip", ""))
                else:
                    skip.reset(ctx.directory)
            except (st.StateError, OSError) as exc:
                text = form.get("skip", "")
                page = skip_page(
                    skip.load(ctx.directory), ctx.skip_pending(), csrf, ctx.notices(),
                    waiting_for=ctx.skip_waiting(),
                    message=(
                        str(exc) if isinstance(exc, st.StateError) else "Could not save the list."
                    ),
                    text=text,
                )  # fmt: skip
                return self._send(400, page)
            ctx.skip_changed()
            page = skip_page(
                skip.load(ctx.directory), ctx.skip_pending(), csrf, ctx.notices(),
                waiting_for=ctx.skip_waiting(),
                good="Saved." if path == "/skip" else "The defaults are back.",
            )  # fmt: skip
            self._send(200, page)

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
            if path == "/kit/print":
                return self._kit_print(form, csrf)
            if path == "/kit/saved":
                web_kit.mark_saved(ctx.directory, ctx.now())
                return self._send(303, "", location="/?done=kit")
            if path == "/logout":
                ctx.auth.end(token)
                return self._send(
                    303, "", cookie=self._cookie("", end=True), location="/?done=logout"
                )
            if path in ("/skip", "/skip/defaults"):
                return self._skip(path, form, csrf)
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
