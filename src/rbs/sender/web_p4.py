"""First-run pages for a new or replacement Sender."""

from html import escape

from rbs.sender import web_ui as ui

WELCOME = "Is this your first time setting up Remote Backup Share?"


def _paired_warning(keepers: int):
    if not keepers:
        return ()
    return ui.message(
        "problem",
        f"{keepers} Keeper{'s are' if keepers != 1 else ' is'} "
        "already paired with this Sender. If you start fresh, the backups they already hold "
        "cannot be continued. To keep them going, rebuild from your recovery kit instead.",
    )


def setup_page(csrf: str, keepers: int) -> str:
    return ui.page(
        WELCOME,
        (
            ui.button_row(
                ui.button("Yes, this is a new setup", "/setup/fresh", kind="primary"),
                ui.button("No, I am replacing a lost Sender", "/setup/rebuild"),
            ),
            ui.HTML(
                f"<p>{ui.button('Change password', '/account', kind='quiet')} "
                f"{ui.button('Getting files back', '/restore-help', kind='quiet')}</p>"
            ),
        ),
        csrf=csrf,
        nav="Home",
        messages=_paired_warning(keepers),
    )


def fresh_page(csrf: str, keepers: int, error: str = "") -> str:
    return ui.page(
        "Start fresh",
        ui.confirm(
            "Create new keys?",
            "This creates the lock on your backups. You can't undo this. "
            "Next, you'll save your recovery kit.",
            ui.button(
                "Create new keys",
                kind="primary",
                form={"action": "/setup/fresh", "csrf": csrf},
            ),
            ui.button("Back to setup", "/"),
        ),
        csrf=csrf,
        nav="Home",
        messages=(ui.message("problem", error) if error else (), _paired_warning(keepers)),
    )


def rebuild_page(csrf: str, nonce: str, *, text: str = "", error: str = "") -> str:
    kit_field = ui.field(
        "Or paste the text of the kit",
        "kit",
        kind="textarea",
        value=text,
        error=error or None,
        autocomplete="off",
        maxlength=100000,
        spellcheck=False,
    )
    body = ui.HTML(
        "<p>Use your recovery kit to carry on with the backups from your lost Sender.</p>"
        '<form method="post" action="/setup/rebuild">'
        '<div class="ui-field"><label for="kit-file">Recovery kit file</label>'
        '<input id="kit-file" type="file" accept=".txt,text/plain"></div>'
        f'{kit_field}<input type="hidden" name="token" value="{escape(csrf)}">'
        '<button class="primary" type="submit">Rebuild this Sender</button></form>'
        f'<script nonce="{escape(nonce)}">'
        "var f=document.getElementById('kit-file'),k=document.getElementById('kit');"
        "f.addEventListener('change',function(){var r=new FileReader();"
        "r.onload=function(){k.value=String(r.result)};"
        "if(f.files.length){r.readAsText(f.files[0])}});</script>"
    )
    return ui.page(
        "Rebuild this Sender",
        body,
        csrf=csrf,
        nav="Home",
        back=("Setup", "/"),
        messages=ui.message("problem", "Check your recovery kit and try again.") if error else (),
    )
