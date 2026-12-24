"""Keeper list, detail, and pairing pages."""

from html import escape

from rbs.sender import store, web_commands, web_logs, web_status
from rbs.sender import web_ui as ui

BACK = ("Keepers", "/keepers")
BADGES = {
    "ok": ("ok", "Backed up"),
    "busy": ("busy", "Copying now"),
    "retry": ("attention", "Retrying"),
    "missed": ("problem", "Missed"),
    "owner": ("attention", "Needs attention"),
    "warn": ("attention", "Needs you"),
    "bad": ("problem", "Needs you"),
    "wait": ("wait", "Waiting"),
}


def _status(row: web_status.Row | None) -> web_status.Row:
    return row or web_status.Row("Checking this Keeper...", level="wait")


def _badge(row: web_status.Row) -> tuple[str, str]:
    if row.unreachable:
        return "unreachable", "Can't reach"
    if row.stops:
        return "stop", "Stopped"
    if row.email_step:
        return "attention", "Needs you"
    return BADGES[row.level]


def keeper_card(k: store.Keeper, row: web_status.Row, *, home: bool = False) -> ui.HTML:
    kind, label = _badge(row)
    if home and (row.stops or row.email_step):
        label = "Stopped" if row.stops else "Waiting"
        kind = "stop" if row.stops else "wait"
        detail, actions = "", ()
    else:
        detail = " ".join(filter(None, (row.text, row.detail)))
        actions = (
            (
                ui.button(
                    "Remote screen", f"/screen/{k.id}", aria_label=f"Remote screen for {k.name}"
                ),
            )
            if home
            else ()
        )
    return ui.row(
        k.name, detail, badge=ui.badge(kind, label), actions=actions, href=f"/keeper/{k.id}"
    )


def waiting_card(w: store.Waiting, csrf: str, *, return_to_keepers: bool = False) -> ui.HTML:
    if w.state == "waiting":
        label = "Waiting"
        detail = f"Waiting for {w.name} to pair. Code runs out {web_status.clock(w.expires)}."
    else:
        label = "Pairing"
        detail = f"{w.name} is pairing now. The Keeper is running its tests."
    cancel = ui.button(
        "Cancel the code",
        form={
            "action": f"/cancel/{w.id}",
            "csrf": csrf,
            "hidden": {"return": "keepers"} if return_to_keepers else {},
        },
        aria_label=f"Cancel the code for {w.name}",
    )
    return ui.row(w.name, detail, badge=ui.badge("wait", label), actions=(cancel,))


def keepers_page(
    keepers: list[store.Keeper],
    waiting: list[store.Waiting],
    rows: dict[str, web_status.Row],
    csrf: str,
    done: str,
) -> str:
    pairing_ids = {entry.keeper_id for entry in waiting if entry.keeper_id}
    items = [
        keeper_card(keeper, _status(rows.get(keeper.id)))
        for keeper in keepers
        if keeper.id not in pairing_ids
    ]
    items.extend(waiting_card(entry, csrf, return_to_keepers=True) for entry in waiting)
    feedback = {"removed": "The Keeper was removed.", "cancelled": "The code was cancelled."}
    return ui.page(
        "Keepers",
        (
            ui.button("Add a Keeper", "/keepers/add", kind="primary"),
            items or ui.empty("You have no Keepers yet."),
        ),
        csrf=csrf,
        nav="Keepers",
        messages=(ui.message("success", feedback[done]),) if done in feedback else (),
    )


def keeper_page(
    keeper: store.Keeper,
    status: web_status.Row | None,
    csrf: str,
    *,
    kit_saved: bool,
    can_run_missed: bool = False,
    messages: ui.HTML | str = "",
    has_address: bool | None = None,
    endpoint: str = "",
    nonce: str | None = None,
) -> str:
    row = _status(status)
    tasks = []
    if row.stops:
        tasks.append(
            ui.todo(
                "A safety stop needs you",
                "Look at what changed before you let backups start again.",
                ui.button("Review the stop", f"/stops/{keeper.id}", kind="primary"),
                kind="stop",
            )
        )
    if row.email_step:
        tasks.append(
            ui.todo(
                "Set up email",
                "Confirm the address so backups can start."
                if kit_saved
                else "Save your recovery kit first.",
                ui.button(
                    "Set up email" if kit_saved else "Save the recovery kit",
                    f"/email/{keeper.id}" if kit_saved else "/kit",
                    kind="primary",
                ),
            )
        )
    checklist = (
        ui.section(
            "What to check",
            ui.HTML(
                "<ul><li>Is the Keeper switched on?</li>"
                "<li>Is its internet working?</li>"
                "<li>Has the Sender's address changed?</li></ul>"
            ),
        )
        if row.unreachable
        else ""
    )
    folder_rows = [
        ui.row(name, sentence, badge=ui.badge(*BADGES[level]))
        for name, sentence, level in row.folders
    ]
    detail = ui.HTML(f"<p>{escape(row.detail)}</p>") if row.detail else ""
    address = ()
    if has_address is not None:
        address = (
            ui.message("success", "Has the new address.")
            if has_address
            else ui.message(
                "attention",
                "Doesn't have the new address yet. It hasn't been in touch since you changed it.",
            ),
            ui.disclosure(
                "Keeper was off?",
                ui.copy_box(
                    "Message for your friend",
                    f"My Sender's address is now {endpoint}. Add SENDER_ADDRESS={endpoint} "
                    "to the Keeper's settings and restart it. You can remove it afterwards.",
                    nonce=nonce,
                ),
            ),
        )
    kind, label = _badge(row)
    return ui.page(
        keeper.name,
        (
            ui.status_line(row.text, kind),
            ui.badge(kind, label),
            detail,
            address,
            ui.section("Needs you", tasks) if tasks else "",
            ui.section("Folders", folder_rows) if folder_rows else "",
            ui.button(
                "Run missed backups",
                form={"action": f"/run-missed/{keeper.id}", "csrf": csrf},
            )
            if can_run_missed and not row.unreachable
            else "",
            checklist,
            _space_section(keeper, row) if can_run_missed and not row.unreachable else "",
            web_logs.section(keeper) if can_run_missed and not row.unreachable else "",
            ui.button("Open the remote screen", f"/screen/{keeper.id}", kind="quiet"),
            ui.HTML(
                f"<p>{ui.button('Remove this Keeper', f'/remove/{keeper.id}', kind='danger')}</p>"
            ),
        ),
        csrf=csrf,
        nav="Keepers",
        back=BACK,
        messages=messages,
    )


def _space_section(keeper: store.Keeper, row: web_status.Row) -> str:
    sentence = web_commands.space_sentence(row)
    return ui.section(
        "Free space warnings",
        ui.HTML(
            (f"<p>{escape(sentence)}</p>" if sentence else "")
            + str(ui.button("Change", f"/space/{keeper.id}"))
        ),
    )


def add_page(csrf: str, name: str = "", error: str | None = None) -> str:
    field = ui.field(
        "Name of the Keeper",
        "name",
        value=name,
        hint="Use a name you will recognise, such as your friend's name.",
        error=error,
        required=True,
        maxlength=64,
    )
    return ui.page(
        "Add a Keeper",
        ui.HTML(
            "<p>A Keeper is a friend's computer that keeps a locked copy of your files. "
            "They can't read them.</p>"
            '<form method="post" action="/keepers/add">'
            f'{field}<input type="hidden" name="token" value="{escape(csrf)}">'
            '<button class="primary">Create a code</button></form>'
        ),
        csrf=csrf,
        nav="Keepers",
        back=BACK,
        messages=(ui.message("problem", error),) if error else (),
    )


def code_page(name: str, code: str, expires: float, csrf: str, nonce: str) -> str:
    invitation = (
        "I'd like to back up my files to your Keeper. Here's how to connect it.\n\n"
        "1. Put the code below in the Keeper's container settings as RBS_PAIRING_CODE.\n"
        "2. Start the container.\n"
        "3. Wait until it says Paired.\n"
        "4. Remove the RBS_PAIRING_CODE setting.\n"
        "5. Start the container again.\n\n"
        f"{code}"
    )
    return ui.page(
        f"Code for {name}",
        (
            ui.HTML(
                f"<p>Code runs out {escape(web_status.clock(expires))}. Send the message "
                "to your friend privately. The code works once and only for 24 hours.</p>"
                "<p>This is your only chance to copy it. If you lose it, cancel the code "
                "on the Keepers page and create a new one.</p>"
            ),
            ui.copy_box("Copy the message for your friend", invitation, nonce=nonce),
            ui.disclosure("Show the code only", ui.HTML(f"<pre>{escape(code)}</pre>")),
        ),
        csrf=csrf,
        nav="Keepers",
        back=BACK,
    )


def remove_page(keeper: store.Keeper, csrf: str) -> str:
    return ui.page(
        "Remove this Keeper?",
        ui.confirm(
            f"Remove {keeper.name}?",
            "Backups to this Keeper stop. The copies already on it stay there but can't be "
            "updated, and it can't connect again without a new code.",
            ui.button(
                "Remove this Keeper",
                kind="danger",
                form={"action": f"/remove/{keeper.id}", "csrf": csrf},
            ),
            ui.button("Keep this Keeper", f"/keeper/{keeper.id}"),
        ),
        csrf=csrf,
        nav="Keepers",
        back=BACK,
    )
