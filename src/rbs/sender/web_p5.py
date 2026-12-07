"""Guided remote-screen and safety-stop pages."""

import json
from html import escape
from math import isfinite

from rbs.sender import commands, store, web_commands, web_screen, web_status, web_stops
from rbs.sender import web_ui as ui

NO_SCREEN = "The remote screen is not available in this copy of the Sender."
KEEPERS = "/keepers"
EMAIL_STEPS = ("Set up email", "Confirm the address", "Start the backups")
SCREEN_EXIT = "To leave the remote screen with the keyboard, press F6."
LEAVE_KEY = ("F6", "Leave the remote screen with the keyboard and go to the Done button.")
CHOICE = (
    "Did you make these changes? If yes, approve. If not, keep the stop and look into it first."
)
STOP_KEYS = (
    ("s", "Open Safety stops and choose the stop."),
    (
        "Enter",
        "Choose Show the files. If you made the changes, go back and choose Approve. "
        "Then enter the code from the email.",
    ),
    ("Esc", "Go back without approving to keep the stop in place."),
)
SCREEN_STYLE = """<style>
#screen-task{border:1px solid var(--hair);border-radius:var(--r-box);
background:var(--surface);padding:var(--s4)}
#screen-task h2{margin-top:0}
.screen-actions{display:flex;flex-wrap:wrap;align-items:center;gap:var(--s2);
padding-block:var(--s2)}
.screen-actions p{flex:1 1 12rem;margin:0}
#keybar{display:none}
#keybar button{min-width:48px;padding:var(--s1);font-size:.85rem;overflow-wrap:anywhere}
#term{height:calc(100vh - var(--screen-actions-height, 7rem));
height:calc(100dvh - var(--screen-actions-height, 7rem));
background:var(--ink);padding:.3rem;overflow:auto;max-width:100%}
#screen-msg:empty{display:none}
#screen-msg:empty + .screen-reopen,#screen-msg:not(:empty) ~ #keybar{display:none}
@media(pointer:coarse){
  #keybar{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));
  gap:var(--s1);margin-top:var(--s1)}
  .desktop-keys{display:none}
}
</style>"""
STOP_STYLE = """<style>
.stop-counts{display:flex;flex-wrap:wrap;gap:var(--s4);list-style:none;padding:0}
.stop-counts strong{font-size:1.55rem}
@media(max-width:40rem){.keeper-command .ui-field input{width:100%;box-sizing:border-box}}
</style>"""


def _terminal(k: store.Keeper, ticket: str, url: str) -> str:
    reasons = escape(json.dumps({**web_screen.REASONS, "refused": web_screen.REFUSED}))
    keys = "".join(
        f'<button type="button" data-key="{name}" aria-label="{escape(aria)}">'
        f"{escape(label)}</button>"
        for name, label, aria in web_screen.KEY_BUTTONS
    )
    return (
        "<noscript><p>Turn on JavaScript to use the remote screen.</p></noscript>"
        '<div class="screen-actions">'
        f"{ui.button(f'Done, back to {k.name}', f'/keeper/{k.id}')}"
        '<p class="small">Click the remote screen to type. It closes after 30 minutes '
        f"without typing. {SCREEN_EXIT}</p></div>"
        f'<div id="term" role="region" aria-label="Remote screen for {escape(k.name)}" '
        f'data-path="/screen/{escape(k.id)}/ws" data-ticket="{escape(ticket)}" '
        f'data-reasons="{reasons}"></div>'
        '<p id="screen-hint" class="small" hidden>Turn your phone sideways for a bigger screen.</p>'
        '<script src="/static/xterm.js"></script><script src="/static/addon-fit.js"></script>'
        '<script src="/static/screen.js" defer></script>'
        '<p id="screen-msg" class="notice" role="status"></p>'
        f'<div class="screen-reopen">{ui.button("Open it again", url)}</div>'
        f'<div id="keybar" role="group" aria-label="Keys for the remote screen">{keys}</div>'
    )


def _screen_page(
    k: store.Keeper, title: str, body: str, csrf: str, ticket: str, available: bool, url: str
) -> str:
    head = SCREEN_STYLE
    messages = ()
    if available:
        keys = ui.disclosure(
            "Keys",
            "Use the arrow keys to move, Enter to choose, and Esc to go back. Tab moves "
            "between fields. Page Up and Page Down move through long lists. Press ? for help "
            f"or Ctrl+L to redraw the screen. {SCREEN_EXIT}",
        )
        body += f'<div class="desktop-keys">{keys}</div>'
        body += _terminal(k, ticket, url)
        head += (
            '<link rel="stylesheet" href="/static/xterm.css">'
            "<noscript><style>#term,#keybar{display:none}</style></noscript>"
        )
    else:
        messages = ui.message("problem", NO_SCREEN)
        body += ui.button(f"Done, back to {k.name}", f"/keeper/{k.id}")
    return ui.page(
        title, ui.HTML(body), nav="Keepers", csrf=csrf, messages=messages, head=ui.HTML(head)
    )


def screen_page(
    k: store.Keeper, csrf: str, ticket: str, available: bool, *, review_stop: bool = False
) -> str:
    if review_stop:
        task = f"<p>Review the changes that stopped backups on {escape(k.name)}. {CHOICE}</p>"
        help_box = ui.keyhelp((*STOP_KEYS, LEAVE_KEY))
        finish = "When you have made your choice, use Done to leave the remote screen."
        url = f"/screen/{k.id}?task=stop"
    else:
        task = f"<p>Use {escape(k.name)}’s remote screen to change backup rules for a folder.</p>"
        help_box = ui.keyhelp(
            (
                ("m", "Open More, choose Settings, then choose the folder’s name."),
                ("Arrow keys and Enter", "Move through the choices and select one."),
                ("Esc", "Go back."),
                LEAVE_KEY,
            )
        )
        finish = "When you have finished making changes, use Done to leave the remote screen."
        url = f"/screen/{k.id}"
    body = ui.section("What to do", ui.HTML(f"{task}{help_box}<p>{finish}</p>"), id="screen-task")
    return _screen_page(k, f"Remote screen: {k.name}", body, csrf, ticket, available, url)


def email_page(
    k: store.Keeper,
    row: web_status.Row | None,
    kit_saved: bool,
    csrf: str,
    ticket: str,
    available: bool,
    *,
    automatic: bool = False,
) -> str:
    title = f"Set up email for {k.name}"
    if not kit_saved:
        body = ui.button("Open the recovery kit", "/kit", kind="primary")
        messages = ui.message(
            "problem",
            "Save your recovery kit first. Without it your backups can't be opened "
            "if this NAS is lost.",
        )
    elif (
        row and not row.email_step and row.level != "bad" and row.text != "Checking this Keeper..."
    ):
        body = ui.steps(EMAIL_STEPS, 4)
        messages = ui.message("success", "The email step is finished for this Keeper.")
    else:
        email_keys = (
            (
                "m",
                "Open More, choose Settings, then Email. Choose Set up email and enter "
                "the mailbox details.",
            ),
            (
                "Enter",
                "Under Email, choose Confirm this address and type the code sent to the mailbox.",
            ),
        )
        if not automatic:
            email_keys += (
                (
                    "b",
                    'Go back to the first screen. To clear "Waiting for the owner to confirm '
                    'the email address", open Backups, choose Resume all frozen jobs and confirm. '
                    "If it asks you to type yes, type it.",
                ),
            )
        help_box = ui.keyhelp((*email_keys, LEAVE_KEY))
        finish = (
            web_commands.AUTO_START + "."
            if automatic
            else (
                "Use Done after you clear the pause. It can take a minute for the Sender "
                "to see that you’ve finished."
            )
        )
        body = ui.section(
            "What to do",
            ui.HTML(
                f"<p>Set the address that {escape(k.name)} sends alerts to.</p>"
                f"{help_box}<p>{finish}</p>"
            ),
            id="screen-task",
        )
        body += ui.section(
            "Your progress",
            ui.HTML(
                f"{ui.steps(EMAIL_STEPS, row.email_current if row else 0)}"
                '<p class="small">This list updates when you reload the page</p>'
            ),
        )
        url = f"/email/{k.id}?screen=1" if automatic else f"/email/{k.id}"
        return _screen_page(k, title, body, csrf, ticket, available, url)
    return ui.page(
        title, body, nav="Keepers", csrf=csrf, messages=messages, back=("Keepers", KEEPERS)
    )


def _file_list(names: list[str]) -> str:
    return "<ul>" + "".join(f"<li>{escape(name)}</li>" for name in names) + "</ul>"


def _stop_names(stop: web_stops.Stop) -> str:
    if stop.groups is not None:
        names = "".join(
            ui.disclosure(
                f"{label} ({stop.totals[key]:,})",
                ui.HTML(_file_list(stop.groups[key])),
                open=key == "deleted" and stop.totals[key] <= 20,
            )
            for key, label in (("deleted", "Deleted"), ("modified", "Changed"), ("new", "New"))
            if key != "new" or stop.totals[key]
        )
        if stop.cut:
            shown = sum(map(len, stop.groups.values()))
            total = sum(stop.totals.values())
            detail = f": showing {shown:,} of {total:,}" if shown < total else ""
            names += f'<p class="small">The list is cut short{detail}.</p>'
        return names
    names = _file_list(stop.names[:20]) if stop.names else "<p>No file names are available.</p>"
    if len(stop.names) > 20:
        names += ui.disclosure(
            f"Show all {len(stop.names)} files", ui.HTML(_file_list(stop.names[20:]))
        )
    if stop.more:
        names += f'<p class="small">The Sender could not show {stop.more} more file names.</p>'
    if not stop.spot_check:
        names += "<p>The Keeper does not say which of these were deleted.</p>"
    return ui.disclosure("File names", ui.HTML(names), open=True)


def _stop_counts(stop: web_stops.Stop) -> str:
    counts = []
    kinds = (("modified", "changed"), ("deleted", "deleted"), ("new", "new"))
    if stop.spot_check:
        kinds = (("mismatched", "different"),)
    for key, label in kinds:
        count = stop.totals.get(key, stop.counts.get(key))
        amount = (
            "—"
            if count is None or (isinstance(count, float) and not isfinite(count))
            else str(int(count))
        )
        counts.append(f"<li><strong>{amount}</strong> {label}</li>")
    return f'<ul class="stop-counts">{"".join(counts)}</ul>'


def _stop_section(
    k: store.Keeper,
    stop: web_stops.Stop,
    folder: str,
    number: int,
    csrf: str,
    can_approve: bool,
    result: commands.Answer | None,
) -> str:
    when = web_status.parse_time(stop.created)
    heading = f"Stopped {web_status.clock(when)}" if when is not None else "Safety stop"
    if folder:
        heading = f"{folder} · {heading}"
    content = _stop_counts(stop) + f"<p>{CHOICE}</p>" + _stop_names(stop)
    keep = (
        "<p>To keep the stop, do nothing. Backups of this folder stay stopped "
        "until you approve.</p>"
    )
    remote = f"/screen/{k.id}?task=stop"
    if can_approve and (stop.groups is not None or stop.spot_check):
        content += web_commands.stop_controls(k, stop.id, csrf, result)
        content += ui.section("Keep the stop", ui.HTML(keep))
        content += ui.disclosure(
            "Other options",
            ui.HTML(ui.button("Open the remote screen", remote) + ui.keyhelp(STOP_KEYS)),
        )
    else:
        content += ui.section("Keep the stop", ui.HTML(keep))
        content += ui.message(
            "info",
            "This Keeper must be updated before you can approve here. "
            "Use the remote screen for now.",
        )
        content += ui.keyhelp(STOP_KEYS) + ui.button(
            "Open the remote screen", remote, kind="primary"
        )
    return ui.section(heading, ui.HTML(content), id=f"stop-{number}")


def stops_page(
    k: store.Keeper,
    stops: list[web_stops.Stop] | None,
    csrf: str,
    job_names: dict[str, str] | None = None,
    *,
    can_approve: bool = False,
    feedback: tuple[str, str, commands.Answer] | None = None,
) -> str:
    title = f"Safety stops for {k.name}"
    messages = ()
    control = ui.button("Open the remote screen", f"/screen/{k.id}?task=stop", kind="primary")
    if feedback:
        stop_id, folder, answer = feedback
        messages = ui.HTML(web_commands.stop_message(k, answer, folder))
    else:
        stop_id, answer = "", None
    if stops is None:
        messages = (
            messages,
            ui.message(
                "problem",
                "The Sender could not read the list of files from this Keeper. "
                "Try again in a moment.",
            ),
        )
        body = control
    elif not stops:
        body = ui.empty("This Keeper has no safety stops waiting.", control)
    else:
        title = f"{k.name}: backups stopped to protect your files"
        sections = [
            _stop_section(
                k,
                stop,
                (job_names or {}).get(stop.job, ""),
                number,
                csrf,
                can_approve,
                answer if stop.id == stop_id else None,
            )
            for number, stop in enumerate(stops, 1)
        ]
        body = ui.HTML("".join(sections))
    return ui.page(
        title,
        body,
        nav="Keepers",
        csrf=csrf,
        back=("Keepers", KEEPERS),
        messages=messages,
        head=ui.HTML(STOP_STYLE),
    )
