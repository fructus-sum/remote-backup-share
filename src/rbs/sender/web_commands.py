"""Forms and plain feedback for the Keeper's web commands."""

import re
from dataclasses import dataclass
from html import escape

from rbs.sender import commands, store, web_status
from rbs.sender import web_ui as ui

SECURITY = (
    ("starttls", "Encrypted, started after connecting (STARTTLS)"),
    ("ssl", "Encrypted from the start (SSL)"),
)
EMAIL_FIELDS = ("server", "port", "security", "user", "to", "from")
EMAIL_ACTIONS = {
    "save": "email-save",
    "save-confirm": "email-save-confirm",
    "test": "email-test",
    "send": "email-confirm-send",
    "confirm": "email-confirm",
}
EMAIL_STEPS = ("Set up email", "Confirm the address", "Start the backups")
WRONG = "That code is not right."
EXPIRED = "That code has run out of time. Send a new code."
TOO_MANY = "Too many wrong codes. Wait a little, then ask for a new code."
COOLDOWN = "Wait a minute before asking for another code."
BUSY = "The Keeper is doing something for you. Try again in a moment."
BAD_CODE = "Enter the eight numbers from the email."
MAIL_FAILED = "The mail server said no. Check the server, port, security and password."
# The Keeper answers "too_many" for its test email limit too (three an hour, sent or not).
TOO_MANY_TESTS = (
    "Too many test emails in the last hour (the Keeper allows three, sent or not). Try again later."
)
STOP_CHANGED = (
    "More files changed while you were looking. Check the new list, then ask for a new code."
)
NOT_OPEN = "This stop has already been dealt with."
NO_EMAIL = "No email address is set up for this Keeper yet."
NOT_CONFIRMED = "The email address has not been confirmed yet."
SAVED = "Saved. Send a test email to check it works."
TEST_SENT = "Test email sent. Check your inbox."
CONFIRMED = "Address confirmed."
REFUSED = "The Keeper could not use these details. Check them and try again."
# What each answer word from a Keeper means, in the words the page uses (for the log)
ANSWER_TEXT = {
    "code_sent": "A code was sent to the Keeper's email address.",
    "approved": "The change was approved.",
    "wrong_code": WRONG,
    "expired": EXPIRED,
    "too_many": TOO_MANY,
    "cooldown": COOLDOWN,
    "busy": BUSY,
    "stop_changed": STOP_CHANGED,
    "not_open": NOT_OPEN,
    "no_email": NO_EMAIL,
    "not_confirmed": NOT_CONFIRMED,
    "saved": SAVED,
    "sent": TEST_SENT,
    "confirmed": CONFIRMED,
    "refused": REFUSED,
}
AUTO_START = "Backups start by themselves once the address is confirmed"

RUN_MISSED_FEEDBACK = {
    "nothing_to_do": ("success", "There are no missed backups to run. Everything is up to date."),
    "busy": ("attention", "A backup is running now. Try again when it has finished."),
    "paused": ("attention", "Backups are paused on this Keeper, so nothing was started."),
    "cooldown": (
        "attention",
        "The Sender is still waiting for this Keeper's last answer. Try again in a moment.",
    ),
    "refused": ("problem", "This Keeper can't do this yet. Ask its owner to update it."),
    "unreadable": ("problem", web_status.unreachable(None, True).text),
}


def run_missed_message(answer: commands.Answer) -> ui.HTML:
    if answer.result == "started":
        folders = "the missed folders"
        if answer.jobs is not None:
            noun = "folder" if answer.jobs == 1 else "folders"
            folders = f"{answer.jobs} missed {noun}"
        return ui.message(
            "success", f"Started backing up {folders}. The Keeper starts within about a minute."
        )
    return ui.message(*RUN_MISSED_FEEDBACK.get(answer.result, RUN_MISSED_FEEDBACK["unreadable"]))


def _form(url: str, csrf: str, action: str, fields: str, button: str, *, stop: str = "") -> str:
    values = {"token": csrf, "action": action}
    if stop:
        values["stop"] = stop
    hidden = "".join(
        f'<input type="hidden" name="{key}" value="{escape(value)}">'
        for key, value in values.items()
    )
    return (
        f'<form class="keeper-command" method="post" action="{escape(url)}">{hidden}{fields}'
        f'<button type="submit" class="btn primary">{escape(button)}</button></form>'
    )


def _send(url: str, csrf: str, *, stop: str = "", again: bool = False) -> str:
    return ui.button(
        "Send a new code" if again else "Email me a code",
        kind="default" if again else "primary",
        form={"csrf": csrf, "action": url, "hidden": {"action": "send", "stop": stop}},
    )


def _code_field(*, error: str | None = None, ident: str = "code") -> str:
    return ui.field(
        "Code from the email",
        "code",
        ident=ident,
        hint="Type the numbers. Spaces are fine.",
        inputmode="numeric",
        autocomplete="one-time-code",
        error=error,
        required=True,
    )


def _sent(answer: commands.Answer, *, old: bool = False, short: bool = False) -> str:
    if old:
        to = f", {answer.to}" if answer.to else ""
        return f"Saved. We sent a code to your old address{to}. Type it to confirm the change."
    to = answer.to or "the address on this Keeper"
    return f"We sent a code to {to}." + (" It works for a short time." if short else "")


def _problem(answer: commands.Answer) -> str | None:
    if answer.result == "wrong_code":
        if answer.tries_left is None:
            return WRONG
        return f"{WRONG} You have {answer.tries_left} tries left."
    return {
        "expired": EXPIRED,
        "too_many": TOO_MANY,
        "cooldown": COOLDOWN,
        "busy": BUSY,
        "bad_code": BAD_CODE,
    }.get(answer.result)


def stop_message(k: store.Keeper, result: commands.Answer, folder: str) -> str:
    word = result.result
    if word == "code_sent":
        return ui.message("success", _sent(result, short=True))
    if word == "approved":
        return ui.message(
            "success",
            f"Approved. Backups for {folder} will carry on."
            if folder
            else "Approved. Backups for this folder will carry on.",
        )
    problems = {
        "stop_changed": (STOP_CHANGED, None),
        "not_open": (
            NOT_OPEN,
            (f"Back to {k.name}", f"/keeper/{k.id}"),
        ),
        "no_email": (
            NO_EMAIL,
            ("Set up email", f"/email/{k.id}"),
        ),
        "not_confirmed": (
            NOT_CONFIRMED,
            ("Confirm it", f"/email/{k.id}"),
        ),
    }
    text, link = problems.get(
        word,
        (
            _problem(result)
            or "The Keeper could not do this. Try again, or use the remote screen.",
            None,
        ),
    )
    return ui.message("problem", text, action=link)


def stop_controls(
    k: store.Keeper,
    stop_id: str,
    csrf: str,
    result: commands.Answer | None,
) -> str:
    url = f"/stops/{k.id}"
    word = result.result if result else ""
    if word in {"code_sent", "wrong_code", "bad_code", "cooldown", "busy"}:
        error = _problem(result) if word in {"wrong_code", "bad_code"} else None
        controls = _form(
            url,
            csrf,
            "approve",
            _code_field(error=error, ident=f"code-{stop_id}"),
            "Approve",
            stop=stop_id,
        ) + _send(url, csrf, stop=stop_id, again=True)
    else:
        controls = _send(url, csrf, stop=stop_id, again=word == "expired")
    return ui.section(
        "Approve these changes",
        ui.HTML(
            "<p>Approving lets backups carry on and accepts these changes. "
            "We email a code to confirm it is you.</p>" + controls
        ),
    )


@dataclass
class EmailView:
    action: str = ""
    answer: commands.Answer | None = None
    values: dict[str, str] | None = None
    password_error: str = ""


def _email_message(view: EmailView) -> str:
    if view.password_error:
        return ui.message("problem", view.password_error)
    answer = view.answer
    if answer is None:
        return ""
    word = answer.result
    success = {
        "saved": SAVED,
        "sent": TEST_SENT,
        "confirmed": CONFIRMED,
    }
    if word == "code_sent":
        return ui.message("success", _sent(answer, old=view.action == "save"))
    if word in success:
        return ui.message("success", success[word])
    if view.action == "test" and word == "refused":
        return ui.message("problem", MAIL_FAILED)
    if view.action == "test" and word == "too_many":
        return ui.message("problem", TOO_MANY_TESTS)
    text = {
        "refused": REFUSED,
        "unreadable": "The Keeper gave an answer the Sender does not understand.",
        "invalid_mail": (
            "Enter a mail server, a valid port and address, and choose STARTTLS or SSL."
        ),
        "no_email": NO_EMAIL,
        "not_confirmed": NOT_CONFIRMED,
    }
    return ui.message("problem", _problem(answer) or text.get(word, text["refused"]))


def _mail_fields(values: dict[str, str]) -> str:
    return "".join(
        (
            ui.field(
                "Mail server",
                "server",
                value=values.get("server", ""),
                required=True,
                hint="Looks like mail.example.com. Your email provider lists it.",
            ),
            ui.field(
                "Port",
                "port",
                value=values.get("port", "587"),
                required=True,
                inputmode="numeric",
                hint="Usually 587, or 465 for SSL.",
            ),
            ui.radios("Security", "security", SECURITY, value=values.get("security", "starttls")),
            ui.field(
                "User name",
                "user",
                value=values.get("user", ""),
                hint="Often your full email address.",
            ),
            ui.field(
                "Password",
                "password",
                kind="password",
                autocomplete="new-password",
                hint="Not shown again and not kept on the Sender.",
            ),
            ui.field(
                "Send alerts to", "to", kind="email", value=values.get("to", ""), required=True
            ),
            ui.field(
                "Send from (optional)",
                "from",
                kind="email",
                value=values.get("from", ""),
                hint="Leave empty to use the user name.",
            ),
            ui.field(
                "Sender web password",
                "web_password",
                kind="password",
                required=True,
                autocomplete="current-password",
                hint="Enter it again to save email settings.",
            ),
        )
    )


def email_page(
    k: store.Keeper,
    csrf: str,
    current: int,
    view: EmailView | None = None,
) -> str:
    view = view or EmailView()
    url = f"/email/{k.id}"
    word = view.answer.result if view.answer else ""
    replacing = (
        view.action == "save"
        and word == "code_sent"
        or (view.action == "save-confirm" and word != "saved")
    )
    confirmed = word == "confirmed" or (
        current >= 3 and view.action not in {"save", "save-confirm", "send", "confirm"}
    )
    saved = current >= 2 or view.action in {"test", "send", "confirm"} or word == "saved"
    code_error = _problem(view.answer) if word in {"wrong_code", "bad_code"} else None
    body = ui.steps(EMAIL_STEPS, 4 if confirmed else 2 if saved and not replacing else 1)
    body += ui.section(
        "1. Where alerts are sent from",
        ui.HTML(
            "<p>The Keeper machine keeps the mail password. Use an app password or a send-only "
            "account. Never use your main mailbox password.</p>"
            + _form(url, csrf, "save", _mail_fields(view.values or {}), "Save")
            + (
                _form(url, csrf, "save-confirm", _code_field(error=code_error), "Confirm")
                if replacing and word not in {"expired", "too_many"}
                else ""
            )
        ),
    )
    if saved and not replacing:
        body += ui.section(
            "2. Send a test email", ui.HTML(_form(url, csrf, "test", "", "Send a test email"))
        )
        if confirmed:
            body += ui.section(
                "3. Confirm the address", ui.status_line("Address confirmed.", "success")
            )
        elif word == "sent" or view.action in {"send", "confirm"}:
            confirm = view.action in {"send", "confirm"} and word in {
                "code_sent",
                "wrong_code",
                "bad_code",
                "cooldown",
                "busy",
                "unreadable",
            }
            controls = (
                _form(url, csrf, "confirm", _code_field(error=code_error), "Confirm")
                if confirm
                else ""
            )
            body += ui.section(
                "3. Confirm the address",
                ui.HTML(controls + _send(url, csrf, again=confirm or word == "expired")),
            )
    if confirmed:
        body += ui.status_line(AUTO_START, "success")
    body += ui.disclosure(
        "Use the remote screen instead",
        ui.button("Open the remote screen", f"{url}?screen=1"),
    )
    return ui.page(
        f"Set up email for {k.name}",
        ui.HTML(body),
        nav="Keepers",
        csrf=csrf,
        messages=ui.HTML(_email_message(view)),
        back=("Keepers", "/keepers"),
        head=ui.HTML("""<style>
@media(max-width:40rem){.keeper-command .ui-field input{width:100%;box-sizing:border-box}}
</style>"""),
    )


SPACE_SAVED = "Saved. The new levels apply from this Keeper's next backup."
SPACE_OLD = "This Keeper can't do this yet. Ask its owner to update it."
SPACE_ANSWER_TEXT = {
    "code_sent": "A code was sent to the Keeper's email address.",
    "saved": "The new levels were saved.",
    "wrong_code": WRONG,
    "expired": EXPIRED,
    "too_many": TOO_MANY,
    "cooldown": COOLDOWN,
    "busy": BUSY,
    "no_email": NO_EMAIL,
    "not_confirmed": NOT_CONFIRMED,
    "refused": "The Keeper did not accept it.",
}


def space_sentence(row: web_status.Row | None) -> str:
    """The current levels in plain words, or nothing when they are not known."""
    if row is None or row.space_warning is None or row.space_critical is None:
        return ""
    of = "of its size limit" if row.space_limited else "of the space"
    return (
        f"Warns when less than {row.space_warning}% {of} is left. Keeps {row.space_critical}% free."
    )


def check_levels(warning: str, critical: str) -> tuple[tuple[int, int] | None, dict[str, str]]:
    errors: dict[str, str] = {}
    numbers: dict[str, int] = {}
    for name, text in (("warning", warning), ("critical", critical)):
        if re.fullmatch(r"[0-9]{1,3}", text):
            numbers[name] = int(text)
        else:
            errors[name] = "Enter a whole number, such as 10."
    if not errors:
        low, high = numbers["critical"], numbers["warning"]
        if low < 1:
            errors["critical"] = "Keep at least 1% free."
        if high >= 100:
            errors["warning"] = "Warn at less than 100%."
        if not errors and low > high:
            errors["critical"] = "The amount kept free can't be more than the warning level."
    if errors:
        return None, errors
    return (numbers["warning"], numbers["critical"]), {}


def _space_problem(answer: commands.Answer, step: str) -> str:
    if answer.result == "refused":  # the levels are checked here first, so an older Keeper
        return SPACE_OLD
    if answer.result == "unreadable":
        return web_status.unreachable(None, True).text
    return (
        _problem(answer)
        or {"no_email": NO_EMAIL, "not_confirmed": NOT_CONFIRMED}.get(answer.result)
        or SPACE_OLD
    )


def space_page(
    k: store.Keeper,
    csrf: str,
    row: web_status.Row | None,
    values: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    *,
    answer: commands.Answer | None = None,
    step: str = "",
) -> str:
    url = f"/space/{k.id}"
    values = values or {}
    errors = errors or {}
    word = answer.result if answer else ""
    warning = values.get("warning") or str(row.space_warning if row and row.space_warning else 10)
    critical = values.get("critical") or str(
        row.space_critical if row and row.space_critical else 5
    )
    code_step = (step == "set" and word == "code_sent") or (
        step == "confirm" and word in {"wrong_code", "bad_code", "cooldown", "busy", "unreadable"}
    )
    if answer is None:
        message = ""
    elif word == "code_sent":
        message = ui.message("success", _sent(answer, short=True))
    else:
        message = ui.message("problem", _space_problem(answer, step))
    if code_step:
        code_error = _problem(answer) if word in {"wrong_code", "bad_code"} else None
        body = ui.HTML(
            "<p>Type the code to save the new levels. It works once.</p>"
            + _form(url, csrf, "confirm", _code_field(error=code_error), "Save the levels")
        )
    else:
        fields = ui.field(
            "Warn when less than this % is left",
            "warning",
            value=warning,
            error=errors.get("warning"),
            inputmode="numeric",
            required=True,
            maxlength=3,
        ) + ui.field(
            "Keep this % free",
            "critical",
            value=critical,
            hint="Backups that would use it are skipped.",
            error=errors.get("critical"),
            inputmode="numeric",
            required=True,
            maxlength=3,
        )
        sentence = space_sentence(row)
        body = ui.HTML(
            (f"<p>{escape(sentence)}</p>" if sentence else "")
            + "<p>A code is emailed to the address this Keeper sends alerts to.</p>"
            + _form(url, csrf, "set", fields, "Email me a code")
        )
    if errors:
        message = ui.message("problem", "Check the levels below. Nothing was sent.")
    return ui.page(
        f"Free space warnings for {k.name}",
        body,
        nav="Keepers",
        csrf=csrf,
        messages=ui.HTML(message),
        back=(k.name, f"/keeper/{k.id}"),
    )
