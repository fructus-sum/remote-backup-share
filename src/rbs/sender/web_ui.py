"""Shared presentation for the Sender's web pages."""

from html import escape
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from rbs.version import banner


def _read_logo() -> bytes | None:
    try:
        return Path(__file__).with_name("logo.png").read_bytes()
    except FileNotFoundError:
        return None


LOGO = _read_logo()

CSS = """
:root{
  color-scheme:light;
  --bg:#f5f6f8;
  --surface:#ffffff;
  --ink:#141b27;
  --muted:#4a5568;
  --line:#6b778c;
  --hair:#d9dee6;
  --accent:#1b4f9c;
  --accent-ink:#ffffff;
  --ok:#1b6b39;
  --ok-bg:#e6f4ea;
  --attn:#7a4b00;
  --attn-bg:#fff3d6;
  --bad:#a8271f;
  --bad-bg:#fdeceb;
  --wait:#4a5568;
  --wait-bg:#eceff3;
  --s1:.25rem;
  --s2:.5rem;
  --s3:.75rem;
  --s4:1rem;
  --s5:1.5rem;
  --s6:2rem;
  --s7:3rem;
  --r-control:.5rem;
  --r-box:.75rem;
  --font:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
}
*{box-sizing:border-box}
html{font-size:106.25%;line-height:1.5}
body{font-family:var(--font);margin:0;background:var(--bg);color:var(--ink)}
a{color:var(--accent)}
:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
.page{position:relative}
.top{background:var(--surface);border-bottom:1px solid var(--hair)}
.top-inner{max-width:46rem;margin:auto;padding:var(--s2) var(--s4)}
.brand{font-weight:bold;display:flex;align-items:center;min-height:48px;
color:var(--ink);text-decoration:none;width:fit-content}
.brand-logo{flex:none;width:36px;height:36px;margin-right:var(--s2)}
.signed-in .brand{max-width:calc(100% - 6rem)}
.top nav{margin-top:var(--s2);gap:var(--s2);align-items:flex-start}
.nav-wide{display:flex}
.nav-compact{display:none}
.top nav.nav-wide{flex-wrap:wrap}
.nav-wide .btn{white-space:nowrap}
.top nav .btn:hover{background:var(--wait-bg)}
.top nav [aria-current=page]{background:var(--wait-bg);border:2px solid var(--accent);
padding:calc(var(--s2) - 1px) calc(var(--s4) - 1px);font-weight:bold;color:var(--accent)}
.nav-compact>.btn{white-space:nowrap}
.more{flex:1}
.more summary{list-style:none;gap:var(--s1)}
.more summary::-webkit-details-marker{display:none}
.more summary::after{content:"";border-inline:.3em solid transparent;
border-top:.35em solid currentColor}
.more[open] summary::after{transform:rotate(180deg)}
.more ul{display:grid;gap:var(--s2);list-style:none;margin:var(--s2) 0 0;padding:0}
.more li .btn{width:100%}
.logout{position:absolute;top:var(--s2);right:max(var(--s4),calc((100% - 44rem) / 2))}
@media(max-width:35.99rem){
  .nav-wide{display:none}
  .nav-compact{display:flex}
}
main{max-width:46rem;margin:0 auto;padding:var(--s4);overflow-wrap:anywhere}
h1{font-size:1.65rem;font-weight:bold;margin:var(--s2) 0 var(--s4)}
h2{font-size:1.2rem;font-weight:bold;margin:var(--s6) 0 var(--s2)}
p{max-width:38rem}
.skip{position:absolute;left:-999rem;top:0;background:var(--surface);padding:var(--s3) var(--s4);
border:2px solid var(--line);z-index:10}
.skip:focus{left:var(--s2);top:var(--s2)}
.card{background:var(--surface);border:1px solid var(--hair);border-radius:var(--r-box);
padding:var(--s4);margin:var(--s2) 0;display:flex;gap:var(--s4);align-items:center;
justify-content:space-between;flex-wrap:wrap}
.card>div{flex:1 1 14rem;min-width:0;overflow-wrap:anywhere}
.card>.actions{flex:0 1 auto;display:flex;gap:var(--s2);flex-wrap:wrap;max-width:100%}
@media(max-width:30rem){
  .brand-logo{width:32px;height:32px}
  .card>.actions{flex:1 1 100%;flex-direction:column}
  .card .btn,.card form,.card button{width:100%}
}
@media(max-width:24rem){.signed-in .brand-logo{display:none}}
.small{font-size:.85rem;color:var(--muted)}
.vh{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;
clip:rect(0,0,0,0);clip-path:inset(50%);white-space:nowrap;border:0}
.card.ok{border-left:4px solid var(--ok)}
.card.busy{border-left:4px solid var(--accent)}
.card.warn{border-left:4px solid var(--attn)}
.card.bad{border-left:4px solid var(--bad)}
.card.wait{border-left:4px solid var(--line)}
.notice{background:var(--attn-bg);color:var(--attn);border-radius:var(--r-control);
padding:var(--s3) var(--s4);margin:var(--s2) 0}
.notice.error{background:var(--bad-bg);color:var(--bad)}
.notice.good{background:var(--ok-bg);color:var(--ok)}
button,.btn{font:inherit;padding:var(--s2) var(--s4);border-radius:var(--r-control);
border:1px solid var(--line);background:var(--surface);color:var(--ink);
text-decoration:none;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;
min-height:48px;text-align:center;max-width:100%}
.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-ink)}
.danger{background:var(--bad);border-color:var(--bad);color:var(--accent-ink)}
input[type=text],input[type=password],input[type=email],input[type=file],textarea{font:inherit;width:100%;
padding:var(--s2);border:1px solid var(--line);border-radius:var(--r-control);min-height:48px;
background:var(--surface);color:var(--ink)}
input[type=file]{height:48px}
textarea{font-family:monospace;font-size:.8rem;height:10rem}
#skip{height:22rem}
label{display:block;margin:var(--s2) 0 var(--s1)}
form{margin:0}
main form+form{margin-top:var(--s2)}
ol li{margin:var(--s2) 0}
pre{background:var(--surface);border:1px solid var(--hair);border-radius:var(--r-control);
padding:var(--s3);white-space:pre-wrap;overflow-wrap:anywhere;font-size:.85rem}
.guide h3{font-size:1.1rem}
footer{color:var(--muted);font-size:.9rem;margin-top:var(--s6)}
@media print{.top,.logout,.skip,.noprint{display:none}body{background:var(--surface)}}
.ui-info,.ui-wait,.ui-unreachable{--state-ink:var(--wait);--state-bg:var(--wait-bg)}
.ui-success,.ui-ok{--state-ink:var(--ok);--state-bg:var(--ok-bg)}
.ui-problem,.ui-stop{--state-ink:var(--bad);--state-bg:var(--bad-bg)}
.ui-attention{--state-ink:var(--attn);--state-bg:var(--attn-bg)}
.ui-busy{--state-ink:var(--accent);--state-bg:var(--wait-bg)}
.ui-message,.ui-status,.ui-badge{display:flex;align-items:center;gap:var(--s2);
color:var(--state-ink)}
.ui-message,.ui-badge{background:var(--state-bg);border-radius:var(--r-control)}
.ui-message{padding:var(--s3) var(--s4);margin:var(--s2) 0}
.ui-message>form{margin-inline-start:auto;flex:none;font-size:.875rem}
.ui-notice-summary{display:flex;align-items:center;flex-wrap:wrap;gap:var(--s2)}
.ui-message svg,.ui-status svg,.ui-badge svg{flex:none}
.ui-status{font-size:1.4rem;font-weight:bold}
.ui-badge{display:inline-flex;padding:var(--s1) var(--s2);font-size:.85rem;max-width:100%}
.ui-badge svg{width:1em;height:1em}
.ui-todo,.ui-confirm,.ui-disclosure,.ui-copy,.ui-keyhelp,.ui-empty{
background:var(--surface);border:1px solid var(--hair);border-radius:var(--r-box);
padding:var(--s4);margin:var(--s2) 0}
.ui-todo{border-left:4px solid var(--state-ink)}
.ui-todo .btn{width:100%;background:var(--accent);border-color:var(--accent);
color:var(--accent-ink)}
.ui-todo p,.ui-confirm p:first-child,.ui-empty p{margin-top:0}
.btn.quiet{background:transparent;border-color:transparent;color:var(--accent);
text-decoration:underline}
.ui-buttons{display:flex;flex-wrap:wrap;gap:var(--s2)}
.ui-buttons>*{max-width:100%}
.ui-confirm .ui-buttons>.btn:last-child,.ui-confirm .ui-buttons>:last-child .btn{
background:var(--bad);border-color:var(--bad);color:var(--accent-ink)}
@media(max-width:30rem){
  .ui-buttons>*,.ui-buttons .btn{width:100%}
}
.ui-back,.ui-inline{display:inline-flex;align-items:center;min-height:48px;max-width:100%}
.ui-field{margin:var(--s3) 0}
.ui-field input,.ui-field textarea{max-width:100%}
.ui-field textarea[rows]{height:auto}
.ui-field.has-error :is(input,textarea){border-color:var(--bad)}
.ui-field .ui-problem{color:var(--state-ink)}
.ui-radios{border:0;padding:0;margin:var(--s3) 0}
.ui-radios label{display:flex;align-items:baseline;gap:var(--s2);margin:var(--s2) 0}
.ui-radios input{width:auto;height:auto;flex:none}
.ui-steps{padding-inline-start:var(--s6)}
.ui-steps [aria-current=step]{font-weight:bold}
.ui-disclosure summary{min-height:48px;cursor:pointer;padding:var(--s3) 0}
.ui-keyhelp kbd{padding:var(--s1);border:1px solid var(--line);border-radius:var(--r-control)}
.notify{width:100%;border-collapse:collapse;background:var(--surface);border:1px solid var(--hair)}
.notify caption{text-align:left;padding:0 0 var(--s2)}
.notify th,.notify td{border-bottom:1px solid var(--hair);vertical-align:middle}
.notify th{text-align:left;padding:var(--s2)}
.notify thead th{font-size:.85rem}
.notify thead th+th{text-align:center;padding:var(--s2) var(--s1);white-space:nowrap;
overflow-wrap:normal}
.notify tbody th{font-weight:normal}
.notify tbody th strong{display:block}
.notify td{width:4.25rem;text-align:center;padding:0}
.notify td label{display:flex;align-items:center;justify-content:center;min-height:56px;margin:0;
cursor:pointer}
.notify input{width:1.4rem;height:1.4rem;margin:0}
@media(max-width:23rem){
  .notify thead th{font-size:.7rem}
  .notify th{padding:var(--s2) var(--s1)}
  .notify thead th+th{padding:var(--s2) 2px}
  .notify td{width:3rem}
  .notify tbody .small{display:block;font-size:.75rem}
}
"""

NAV_ITEMS = (
    ("Home", "/"),
    ("Keepers", "/keepers"),
    ("Your files", "/files"),
    ("Recovery", "/recovery"),
    ("Notifications", "/notifications"),
    ("Account", "/account"),
)


def header(logged_in: bool, current: str | None) -> str:
    nav = ""
    if logged_in:
        links = []
        other_items = []
        selected = ""
        for label, target in NAV_ITEMS:
            marker = ' aria-current="page"' if label == current else ""
            link = f'<a href="{target}" class="btn"{marker}>{label}</a>'
            links.append(link)
            if marker:
                selected = link
            else:
                other_items.append(f"<li>{link}</li>")
        summary = "More" if selected else "Menu"
        nav = (
            f'<nav class="nav-wide" aria-label="Main">{"".join(links)}</nav>'
            f'<nav class="nav-compact" aria-label="Main">{selected}'
            f'<details class="more"><summary class="btn">{summary}</summary>'
            f"<ul>{''.join(other_items)}</ul></details></nav>"
        )
    return (
        '<header class="top"><div class="top-inner">'
        '<a class="brand" href="/">'
        '<img class="brand-logo" src="/logo.png" alt="" width="36" height="36">'
        "Remote Backup Share</a>"
        f"{nav}</div></header>"
    )


class HTML(str):
    """Markup from a UI helper or an existing server-rendered template."""


def _render(value):
    if isinstance(value, HTML):
        return value
    if isinstance(value, (tuple, list)):
        return "".join(map(_render, value))
    return escape(value)


def _url(value):
    # Browsers ignore some whitespace in URL schemes and treat backslashes as slashes.
    normalized = "".join(char for char in value if ord(char) > 32).replace("\\", "/")
    try:
        if urlsplit(normalized).scheme not in ("", "http", "https"):
            return "#"
    except ValueError:
        return "#"
    return escape(value)


def _link(label, href, css=""):
    return f'<a class="{css}" href="{_url(href)}">{escape(label)}</a>'


def page(
    title, body, *, nav=None, csrf=None, back=None, messages=(), head="", refresh=None, url=None
):
    logout = ""
    if csrf:
        logout = (
            '<form class="logout" method="post" action="/logout">'
            f'<input type="hidden" name="token" value="{escape(csrf)}">'
            "<button>Log out</button></form>"
        )
    back_link = _link("← " + back[0], back[1], "ui-back") if back else ""
    refresh_meta = ""
    updates = ""
    if refresh is not None:
        seconds = escape(str(int(refresh)))
        refresh_meta = f'<meta http-equiv="refresh" content="{seconds}">'
        if url is not None:
            parts = urlsplit(url)
            query = parse_qsl(parts.query, keep_blank_values=True)
            paused = ("pause", "1") in query
            query = [(key, value) for key, value in query if key != "pause"]
            if paused:
                refresh_meta = ""
                label = "Updates paused. Turn them back on"
            else:
                query.append(("pause", "1"))
                label = "Pause updates"
            target = urlunsplit(parts._replace(query=urlencode(query)))
            updates = _link(label, target, "ui-back small noprint")
    page_class = "page signed-in" if csrf else "page"
    return HTML(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<link rel="icon" type="image/png" href="/logo.png">'
        f"{_render(head)}{refresh_meta}<title>{escape(title)}</title>"
        f"<style>{CSS}</style></head><body>"
        '<a class="skip" href="#main">Skip to the content</a>'
        f'<div class="{page_class}">{header(bool(csrf), nav)}'
        f'<main id="main">{back_link}<h1>{escape(title)}</h1>{updates}'
        f'<div class="messages">{_render(messages)}</div>{_render(body)}'
        f"<footer>{escape(banner())}</footer></main>{logout}</div></body></html>"
    )


_ICONS = {
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v6m0-10v2"/>',
    "success": '<path d="m5 12 4 4L19 6"/>',
    "problem": '<path d="m6 6 12 12M18 6 6 18"/>',
    "attention": '<path d="M12 3 2 21h20ZM12 9v5m0 2v2"/>',
    "busy": '<path d="M20 10a8 8 0 1 0-1 7m1-12v5h-5"/>',
    "wait": '<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
    "unreachable": '<path d="M3 9a15 15 0 0 1 18 0M6 13a10 10 0 0 1 12 0m-9 4a5 5 0 0 1 6 0'
    'm-3 3h0M3 3l18 18"/>',
}
_STATUS_ICONS = {"ok": "success", "stop": "problem"}


def _icon(kind):
    path = _ICONS[_STATUS_ICONS.get(kind, kind)]
    return (
        '<svg aria-hidden="true" focusable="false" width="24" height="24" viewBox="0 0 24 24" '
        f'fill="none" stroke="currentColor" stroke-width="2">{path}</svg>'
    )


def message(kind, text, *, action=None, hide=None):
    role = {"success": ' role="status"', "problem": ' role="alert"'}.get(kind, "")
    link = " " + _link(*action, "ui-inline") if action else ""
    control = ""
    if hide:
        key, csrf, back = hide
        control = button(
            "Hide",
            kind="quiet",
            aria_label="Hide this notice",
            form={"action": "/notices/hide", "csrf": csrf, "hidden": {"key": key, "back": back}},
        )
    return HTML(
        f'<div class="ui-message ui-{escape(kind)}"{role}>'
        f"{_icon(kind)}<div>{escape(text)}{link}</div>{control}</div>"
    )


def status_line(text, kind):
    return HTML(f'<p class="ui-status ui-{escape(kind)}">{_icon(kind)}{escape(text)}</p>')


def badge(kind, text):
    return HTML(f'<span class="ui-badge ui-{escape(kind)}">{_icon(kind)}{escape(text)}</span>')


def todo(title, text, button, *, kind="attention"):
    return HTML(
        f'<article class="ui-todo ui-{escape(kind)}"><strong>{escape(title)}</strong>'
        f"<p>{escape(text)}</p>{_render(button)}</article>"
    )


def row(title, detail, *, badge=None, actions=(), href=None):
    heading = _link(title, href, "ui-inline") if href is not None else escape(title)
    status = _render(badge) if badge is not None else ""
    controls = f'<div class="actions">{_render(actions)}</div>' if actions else ""
    return HTML(
        f'<div class="card"><div><strong>{heading}</strong> {status}'
        f'<div class="small">{escape(detail)}</div></div>{controls}</div>'
    )


def button(label, href=None, *, kind="default", form=None, aria_label=None):
    css = f"btn {escape(kind)}"
    aria = f' aria-label="{escape(aria_label)}"' if aria_label is not None else ""
    if href is not None:
        return HTML(f'<a class="{css}" href="{_url(href)}"{aria}>{escape(label)}</a>')
    button_type = "submit" if form is not None else "button"
    control = f'<button type="{button_type}" class="{css}"{aria}>{escape(label)}</button>'
    if form is None:
        return HTML(control)
    fields = {"token": form["csrf"], **form.get("hidden", {})}
    hidden = "".join(
        f'<input type="hidden" name="{escape(name)}" value="{escape(value)}">'
        for name, value in fields.items()
    )
    return HTML(f'<form method="post" action="{_url(form["action"])}">{hidden}{control}</form>')


def button_row(*buttons):
    """Lay out controls in caller-supplied order, starting with the safe action."""
    return HTML(f'<div class="ui-buttons">{_render(buttons)}</div>')


def confirm(question, consequence, yes, no):
    return HTML(
        f'<div class="ui-confirm"><p>{escape(consequence)}</p><p><strong>{escape(question)}'
        f"</strong></p>{button_row(no, yes)}</div>"
    )


def field(
    label,
    name,
    *,
    kind="text",
    value="",
    hint=None,
    error=None,
    autocomplete=None,
    rows=None,
    required=False,
    maxlength=None,
    spellcheck=None,
    inputmode=None,
    ident=None,
    autofocus=False,
):
    ident = escape(ident or name)
    descriptions = []
    feedback = ""
    if hint is not None:
        descriptions.append(f"{ident}-hint")
        feedback += f'<div id="{ident}-hint" class="small">{escape(hint)}</div>'
    if error is not None:
        descriptions.append(f"{ident}-error")
        feedback += f'<div id="{ident}-error" class="ui-problem">{escape(error)}</div>'
    attrs = f'id="{ident}" name="{escape(name)}"'
    if required:
        attrs += " required"
    if autofocus:
        attrs += " autofocus"
    if maxlength is not None:
        attrs += f' maxlength="{escape(str(maxlength))}"'
    if descriptions:
        attrs += f' aria-describedby="{" ".join(descriptions)}"'
    if error is not None:
        attrs += ' aria-invalid="true"'
    if autocomplete is not None:
        attrs += f' autocomplete="{escape(autocomplete)}"'
    if inputmode is not None:
        attrs += f' inputmode="{escape(inputmode)}"'
    if spellcheck is not None:
        attrs += f' spellcheck="{str(bool(spellcheck)).lower()}"'
    if kind == "textarea":
        size = f' rows="{escape(str(rows))}"' if rows is not None else ""
        control = f"<textarea {attrs}{size}>\n{escape(value)}</textarea>"
    else:
        preset = f' value="{escape(value)}"' if kind != "file" else ""
        control = f'<input type="{escape(kind)}" {attrs}{preset}>'
    css = "ui-field has-error" if error is not None else "ui-field"
    return HTML(
        f'<div class="{css}"><label for="{ident}">{escape(label)}</label>{control}{feedback}</div>'
    )


def radios(label, name, choices, *, value):
    options = []
    for key, text in choices:
        checked = " checked" if key == value else ""
        options.append(
            f'<label><input type="radio" name="{escape(name)}" value="{escape(key)}"'
            f"{checked}> {escape(text)}</label>"
        )
    return HTML(
        f'<fieldset class="ui-radios"><legend>{escape(label)}</legend>{"".join(options)}</fieldset>'
    )


def steps(items, current):
    entries = []
    for number, item in enumerate(items, 1):
        state = "Done" if number < current else "Current" if number == current else "To do"
        mark = {"Done": "✓", "Current": "●", "To do": "○"}[state]
        aria = ' aria-current="step"' if number == current else ""
        entries.append(
            f'<li{aria}><span aria-hidden="true">{mark}</span> {escape(item)}'
            f' <span class="vh">({state})</span></li>'
        )
    return HTML(f'<ol class="ui-steps">{"".join(entries)}</ol>')


def disclosure(summary, body, *, open=False):
    expanded = " open" if open else ""
    return HTML(
        f'<details class="ui-disclosure"{expanded}><summary>{escape(summary)}</summary>'
        f"{_render(body)}</details>"
    )


def copy_box(label, text, *, nonce=None):
    script = ""
    if nonce:
        # Use the pairing page's clipboard API and selection-based fallback.
        script = (
            f'<script nonce="{escape(nonce)}">'
            "(()=>{const box=document.currentScript.parentElement,"
            "b=box.querySelector('button'),t=box.querySelector('textarea'),"
            "name=b.getAttribute('aria-label');let reset;"
            "b.addEventListener('click',()=>{t.focus();t.select();const done=()=>{"
            "b.textContent='Copied';b.setAttribute('aria-label','Copied'+name.slice(4));"
            "clearTimeout(reset);"
            "reset=setTimeout(()=>{b.textContent='Copy';b.setAttribute('aria-label',name)},3000)};"
            "const fallback=()=>{if(document.execCommand('copy'))done()};"
            "if(navigator.clipboard&&window.isSecureContext){"
            "navigator.clipboard.writeText(t.value).then(done,fallback)"
            "}else{fallback()}})})();</script>"
        )
    return HTML(
        f'<div class="ui-copy"><label>{escape(label)}<textarea readonly>\n{escape(text)}'
        f'</textarea></label><button class="primary" type="button" '
        f'aria-label="Copy: {escape(label)}">Copy</button>'
        f"{script}</div>"
    )


def keyhelp(lines):
    items = "".join(f"<li><kbd>{escape(key)}</kbd> {escape(text)}</li>" for key, text in lines)
    return HTML(
        f'<div class="ui-keyhelp"><strong>On the remote screen</strong><ul>{items}</ul></div>'
    )


def section(title, body, *, id=None):
    ident = f' id="{escape(id)}"' if id is not None else ""
    return HTML(f"<section{ident}><h2>{escape(title)}</h2>{_render(body)}</section>")


def empty(text, action=None):
    control = _render(action) if action is not None else ""
    return HTML(f'<div class="ui-empty"><p>{escape(text)}</p>{control}</div>')
