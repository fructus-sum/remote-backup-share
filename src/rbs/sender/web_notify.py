"""The Sender's Notifications pages. Saved secrets are never put into a page."""

from html import escape

from rbs.sender import notify
from rbs.sender import web_ui as ui
from rbs.sender.web_kit import clock
from rbs.sender.web_p6 import paragraph, token

TITLE = "Notifications"
BACK = (TITLE, "/notifications")

EVENT_NAMES = {
    "keys": "Keys don't match",
    "offline": "Keeper out of reach",
    "missed": "Backup not confirmed",
    "save": "Save your recovery kit",
    "test": "Test your recovery kit",
}

TIMING_FIELDS = (
    (
        "offline_hours",
        "Keeper out of reach: tell me after this many hours",
        "0 means don't tell me.",
    ),
    ("missed_hours", "Backup not confirmed: wait this many hours after it was due", "Usually 3."),
    ("save_hours", "Save your recovery kit: remind me every this many hours", "Usually 24."),
    ("test_months", "Test your recovery kit: remind me every this many months", "Usually 3."),
)

NOTHING_SAVED = "Nothing was saved. Check the box marked below."


def _help(event, timing):
    if event == "offline":
        hours = timing["offline_hours"]
        if not hours:
            return "Off. Set the hours under Timing to turn this on."
        return f"Not reached for {hours} hour{'' if hours == 1 else 's'} or more."
    return {
        "keys": "A Keeper's backups were made with different keys.",
        "missed": "A Keeper was out of reach when a backup was due.",
        "save": "A reminder until you say it is saved.",
        "test": "A reminder to check the kit still works.",
    }[event]


def _method_row(method, settings, failed):
    name = notify.NAMES[method]
    if failed:
        badge = ui.badge("attention", "Last message failed")
        detail = (
            f"The last message didn't get through ({clock(failed)}). Press Change and send a test."
        )
    elif settings:
        badge = ui.badge("ok", "Set up")
        detail = {
            "email": lambda: f"Sends to {settings['to']}.",
            "ntfy": lambda: "Sends to your ntfy app.",
            "telegram": lambda: f"Sends to chat number {settings['chat']}.",
        }[method]()
    else:
        badge = ui.badge("wait", "Not set up")
        detail = {
            "email": "Messages to your email address.",
            "ntfy": "A free app that shows messages on your phone.",
            "telegram": "Messages in the Telegram app.",
        }[method]
    verb = "Change" if settings else "Set up"
    what = name if method != "email" else "email"
    button = ui.button(verb, f"/notifications/{method}", aria_label=f"{verb} {what}")
    return ui.row(name, detail, badge=badge, actions=(button,))


def _table(settings, ticks):
    heads = "".join(f'<th scope="col">{notify.NAMES[m]}</th>' for m in notify.METHODS)
    rows = []
    for event in notify.EVENTS:
        label = EVENT_NAMES[event]
        cells = "".join(
            f'<td><label><input type="checkbox" name="{event}_{m}"'
            f"{' checked' if ticks[event][m] else ''}>"
            f'<span class="vh">{escape(label)}: {notify.NAMES[m]}</span></label></td>'
            for m in notify.METHODS
        )
        rows.append(
            f'<tr><th scope="row"><strong>{escape(label)}</strong>'
            f'<span class="small">{escape(_help(event, settings.timing))}</span></th>{cells}</tr>'
        )
    return ui.HTML(
        '<table class="notify"><caption class="small">Tick how you want to hear about each thing. '
        "Ticks only count for the ways you have set up above.</caption>"
        f'<thead><tr><th scope="col">What happened</th>{heads}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def main_page(settings, failed, csrf, *, done="", errors=None, values=None, ticks=None):
    errors = errors or {}
    messages = []
    if errors:
        first = next(name for name, _, _ in TIMING_FIELDS if name in errors)
        text = (
            NOTHING_SAVED
            if len(errors) == 1
            else "Nothing was saved. Check the boxes marked below."
        )
        messages.append(ui.message("problem", text, action=("Go to it", f"#{first}")))
    elif done == "choices":
        messages.append(ui.message("success", "Your choices are saved."))
    elif done in notify.METHODS:
        messages.append(ui.message("success", f"{notify.NAMES[done]} settings removed."))
    if not any(settings.methods.values()):
        messages.append(
            ui.message(
                "info", "Notifications are off. Set up at least one way below to turn them on."
            )
        )
    fields = [
        ui.field(
            label,
            name,
            value=values.get(name, "") if values is not None else str(settings.timing[name]),
            hint=hint,
            error=errors.get(name),
            inputmode="numeric",
        )
        for name, label, hint in TIMING_FIELDS
    ]
    form = ui.HTML(
        f'<form method="post" action="/notifications">{token(csrf)}'
        f"{_table(settings, ticks or settings.events)}<h2>Timing</h2>{''.join(fields)}"
        '<button class="primary">Save choices</button></form>'
    )
    return ui.page(
        TITLE,
        (
            paragraph("Get a message when something needs you. This is optional."),
            ui.section(
                "How to reach you",
                [_method_row(m, settings.methods[m], failed.get(m)) for m in notify.METHODS],
            ),
            ui.section("What to tell you about", form),
        ),
        csrf=csrf,
        nav=TITLE,
        back=("Home", "/"),
        messages=messages,
    )


# the method pages' boxes, in the order they are shown
ORDER = ("server", "port", "user", "password", "to", "from", "topic", "access", "key", "chat")


class _Boxes:
    """The fields of one method form: values kept after an error, and the first bad box."""

    def __init__(self, settings, form, errors):
        self.settings = settings or {}
        self.form = form
        self.errors = errors
        self.first = next((name for name in ORDER if name in errors), None)

    def value(self, name, default=""):
        if self.form is not None:
            return self.form.get(name, "")
        return str(self.settings.get(name, default))

    def text(self, label, name, *, default="", **more):
        return self._field(label, name, value=self.value(name, default), **more)

    def secret(self, label, name, *, saved, hint="", pending=False):
        parts = []
        if pending:
            parts.append("Leave empty to use the key you typed.")
        elif saved:
            parts.append("Saved. Leave empty to keep it.")
        if hint:
            parts.append(hint)
        if self.errors and self.form and self.form.get(name):
            parts.append("Type it again.")
        return self._field(
            label,
            name,
            kind="password",
            hint=" ".join(parts) or None,
            autocomplete="new-password",
            spellcheck=False,
        )

    def _field(self, label, name, **more):
        return ui.field(
            label, name, error=self.errors.get(name), autofocus=name == self.first, **more
        )


def _email_form(boxes):
    saved = boxes.settings
    return (
        boxes.text(
            "Mail server",
            "server",
            hint="Looks like smtp.example.com. Your email provider lists it under “SMTP” "
            "(the service that sends mail).",
        ),
        boxes.text("Port", "port", default="587", hint="Usually 587, or 465.", inputmode="numeric"),
        ui.radios(
            "Security", "security", notify.SECURITY, value=boxes.value("security", "starttls")
        ),
        ui.HTML(
            '<p class="small">“Not encrypted” means others on your home network could read the '
            "messages. No password can be used with it.</p>"
        ),
        boxes.text(
            "User name",
            "user",
            hint="Often your full email address. Leave empty if your server needs no sign-in.",
        ),
        boxes.secret(
            "Password",
            "password",
            saved=saved.get("password"),
            hint="Usually an app password.",
        ),
        boxes.text("Send to", "to", kind="email", hint="The address that gets the messages."),
        boxes.text(
            "Send from (optional)",
            "from",
            kind="email",
            hint="Leave empty to use the user name.",
        ),
    )


def _ntfy_form(boxes):
    saved = boxes.settings.get("token")
    topic = "" if boxes.settings else notify.random_topic()
    forget = ""
    if saved:
        forget = ui.HTML(
            '<label><input type="checkbox" name="forget" value="yes"> '
            "Remove the saved access key</label>"
        )
    return (
        boxes.text(
            "Server address",
            "server",
            default=notify.NTFY_SERVER,
            hint="Leave this as it is unless you run your own ntfy server. An address that "
            "starts with http:// is not encrypted: use it only for a server on your home network.",
        ),
        boxes.text(
            "Topic name",
            "topic",
            default=topic,
            hint="Works like a private channel. Anyone who knows it can read your messages, so "
            "keep it long and hard to guess. Use letters, numbers, - and _.",
        ),
        boxes.secret(
            "Access key (optional)",
            "access",
            saved=saved,
            hint="Only if your server asks for one. ntfy calls it an “access token”; you make it "
            "under Account.",
        ),
        forget,
    )


def _telegram_form(boxes, pending, found):
    chats, problem = found or ([], None)
    notes = []
    if problem:
        notes.append(ui.message("problem", problem))
    elif found and not chats:
        notes.append(
            ui.message(
                "attention",
                "No message found. Open your bot, press Start or send it any word, then try again.",
            )
        )
    elif len(chats) == 1:
        notes.append(ui.message("success", "Found it. Press Save."))
    elif chats:
        notes.append(
            ui.radios(
                "Choose your chat, then press Save",
                "pick",
                [(number, f"{name} ({number})") for number, name in chats],
                value=chats[0][0],
            )
        )
    return (
        boxes.secret(
            "Bot key",
            "key",
            saved=boxes.settings.get("token"),
            pending=pending,
            hint="BotFather calls this the “token”. It looks like 123456789:AAH…",
        ),
        boxes.text(
            "Chat number",
            "chat",
            hint="Press Start in your bot first, then press Find my chat number.",
        ),
        notes,
    )


INTRO = {
    "email": ui.HTML(
        "<p>The NAS keeps this password. Use an app password (a separate password your email "
        "provider makes for one app) or a send-only account. Never use your main mailbox "
        "password.</p>"
    ),
    "ntfy": ui.HTML(
        "<ol><li>Install the free ntfy app on your phone.</li>"
        "<li>In the app, add a subscription with the same topic name as below.</li>"
        "<li>Save here, then send a test.</li></ol>"
        "<p>Messages include the names of your Keepers and folders, and pass through the server "
        "below.</p>"
    ),
    "telegram": ui.HTML(
        "<ol><li>In Telegram, search for BotFather (it has a blue tick). Send it /newbot and "
        "answer its questions. It gives you a long key.</li>"
        "<li>Open your new bot and press Start.</li>"
        "<li>Put the key below, then your chat number.</li></ol>"
        "<p>Messages include the names of your Keepers and folders, and pass through Telegram.</p>"
    ),
}


def _sent(method, settings):
    return {
        "email": f"Test sent to {settings.get('to')}. Check your inbox and your junk folder.",
        "ntfy": "Test sent. It should appear in the ntfy app within a minute. If not, check the "
        "app has the same server and topic name.",
        "telegram": "Test sent. Check your chat with your bot.",
    }[method]


def method_page(
    method,
    settings,
    csrf,
    *,
    saved=False,
    form=None,
    errors=None,
    result=None,
    found=None,
    pending=False,
):
    """`result` is None, "" for a test that went, or why it did not."""
    errors = errors or {}
    boxes = _Boxes(settings, form, errors)
    if method == "email":
        fields = _email_form(boxes)
    elif method == "ntfy":
        fields = _ntfy_form(boxes)
    else:
        fields = _telegram_form(boxes, pending, found)
    messages = []
    if errors:
        text = (
            NOTHING_SAVED
            if len(errors) == 1
            else "Nothing was saved. Check the boxes marked below."
        )
        messages.append(ui.message("problem", text))
    elif result is not None:
        kind, text = ("problem", result) if result else ("success", _sent(method, settings or {}))
        messages.append(ui.message(kind, text))
    elif saved:
        messages.append(ui.message("success", "Saved. Now send a test to check it works."))
    buttons = [ui.HTML('<button class="primary">Save</button>')]
    if method == "telegram":
        buttons.append(
            ui.HTML(
                '<button class="btn" formaction="/notifications/telegram/find">'
                "Find my chat number</button>"
            )
        )
    body = [
        INTRO[method],
        ui.HTML(
            f'<form method="post" action="/notifications/{method}" novalidate>{token(csrf)}'
            f"{ui._render(fields)}{ui.button_row(*buttons)}</form>"
        ),
    ]
    if settings:
        name = notify.NAMES[method]
        what = name if method != "email" else "email"
        body.append(
            ui.section(
                "Check it works",
                (
                    paragraph(
                        "Sends a short message using the saved settings. Save any changes first. "
                        "It can take up to 20 seconds."
                    ),
                    ui.button(
                        "Send a test",
                        form={"action": f"/notifications/{method}/test", "csrf": csrf},
                    ),
                ),
            )
        )
        body.append(
            ui.button(f"Remove {what} settings", f"/notifications/{method}/remove", kind="quiet")
        )
    name = notify.NAMES[method]
    return ui.page(
        f"{name} notifications", body, csrf=csrf, nav=TITLE, back=BACK, messages=messages
    )


def remove_page(method, csrf):
    name = notify.NAMES[method]
    what = name if method != "email" else "email"
    yes = ui.button(
        "Remove them",
        form={
            "action": f"/notifications/{method}/remove",
            "csrf": csrf,
            "hidden": {"confirm": "yes"},
        },
    )
    no = ui.button("Keep them", f"/notifications/{method}")
    body = ui.confirm(
        f"Remove the {name} settings?",
        f"No more messages will be sent by {what}. The saved settings are deleted.",
        yes,
        no,
    )
    return ui.page(f"{name} notifications", body, csrf=csrf, nav=TITLE, back=BACK)
