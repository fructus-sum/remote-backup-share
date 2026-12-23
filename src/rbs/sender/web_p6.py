"""The Sender's files, recovery and account pages."""

from html import escape

from rbs.folderlist import job_id
from rbs.sender import skip, web_auth, web_guide, web_kit, web_notices, web_status
from rbs.sender import web_ui as ui

SKIP_NOTICE = (
    "Saving opens the encrypted view again. Your Keepers lose the connection for a moment "
    "and reconnect by themselves."
)
FOLDER_BADGES = {
    "ok": ("ok", "Backed up"),
    "busy": ("busy", "Copying now"),
    "retry": ("attention", "Retrying"),
    "missed": ("stop", "Missed"),
    "owner": ("attention", "Needs attention"),
    "warn": ("attention", "Needs you"),
    "bad": ("stop", "Needs you"),
    "wait": ("wait", "Waiting"),
}


def paragraph(text):
    return ui.HTML(f"<p>{escape(text)}</p>")


def line_count(count, *, extra=False):
    adjective = "extra " if extra else ""
    noun = "line" if count == 1 else "lines"
    return f"{count} {adjective}{noun}"


def token(csrf):
    return f'<input type="hidden" name="token" value="{escape(csrf)}">'


def folder_rows(names, keeper_rows, checked=None, *, ids=None, lists=None):
    by_folder = {}
    unavailable = []
    for keeper_name, status in keeper_rows:
        if not status.folders and (status.level == "bad" or status.email_step):
            unavailable.append((status.level, f"{keeper_name}: {status.text}"))
        for name, sentence, level in status.folders:
            if status.email_step:
                sentence, level = status.text, status.level
            last = status.folder_copies.get(name)
            if last is not None:
                if checked is None:
                    when = f"Last copy {web_status.clock(last)}."
                    sentence = when if level == "ok" else f"{sentence} {when}"
                elif checked is not None and level != "ok":
                    sentence += f" Last successful copy {web_status.ago(last, checked)}."
            by_folder.setdefault(name, []).append((level, f"{keeper_name}: {sentence}"))
    result = []
    for name in names:
        statuses = [*by_folder.get(name, []), *unavailable]
        level = max((level for level, _ in statuses), key=web_status.LEVEL_RANK.get, default="wait")
        kind, label = FOLDER_BADGES[level]
        detail = " ".join(sentence for _, sentence in statuses) or "No backup status yet."
        actions = ()
        supported = skip.folder_name_supported(name)
        if not supported:
            detail += " A list for only this folder isn't available for this name."
        elif ids and name in ids:
            actions = (
                ui.button(
                    "Files to skip",
                    f"/files/skip/{ids[name]}",
                    aria_label=f"Files to skip in {name}",
                ),
            )
        if supported and lists and lists.get(name):
            detail += f" {line_count(len(lists[name]), extra=True)} to skip."
        result.append(ui.row(name, detail, badge=ui.badge(kind, label), actions=actions))
    return result


def scan_notices(scan, notices):
    messages = []
    if scan.files:
        loose = (
            "1 file sits directly in /data and is not backed up. Put it in a folder."
            if scan.files == 1
            else f"{scan.files} files sit directly in /data and are not backed up. "
            "Put them in a folder."
        )
        messages.append(
            notices.message(
                "attention", loose, "loose", [scan.files, sorted(scan.file_names)], "Loose files"
            )
        )
    for kind, label, found in (
        ("hidden", "Folders with hidden names", scan.hidden),
        ("long", "Folder names that are too long", scan.too_long),
    ):
        if found:
            messages.append(
                notices.message(
                    "attention",
                    f"{label} are left out of backups. {', '.join(found)}",
                    kind,
                    sorted(found),
                    label,
                )
            )
    return messages


def gone_notice(gone, keeper_rows, *, action=None, notices=None, keeper_ids=None):
    ident = job_id(gone.enc)
    present, unknown = [], []
    present_ids, unknown_ids = set(), set()
    for index, (name, row) in enumerate(keeper_rows):
        keeper_id = keeper_ids[index] if keeper_ids is not None else name
        if row is None or row.job_ids is None:
            unknown.append(name)
            unknown_ids.add(keeper_id)
        elif ident in row.job_ids:
            present.append(name)
            present_ids.add(keeper_id)
    details_key = [
        gone.enc,
        gone.renamed_to,
        sorted(present_ids),
        sorted(unknown_ids),
    ]
    notices = notices or web_notices.Page("", "/files")
    if not present and not unknown:
        if action:
            return notices.message(
                "info",
                f"The skip list for {gone.name} can be moved.",
                "move-list",
                details_key,
                "Skip list can be moved",
                action=action,
            )
        return ""
    change = (
        f"{gone.name} was renamed to {gone.renamed_to} (or is gone)."
        if gone.renamed_to
        else f"{gone.name} is no longer in /data."
    )
    details = [change]
    if present:
        details.append(
            f"The old job is still on {', '.join(present)}. Open the remote screen there and "
            f"choose More, Settings, {gone.name}, then Remove this job. Existing backups stay."
        )
    if unknown:
        details.append(f"Could not check for the old job on {', '.join(unknown)}.")
    return notices.message(
        "attention",
        " ".join(details),
        "gone",
        details_key,
        "Folder removed or renamed",
        action=action,
    )


def files_page(csrf, folders, keepers, snapshot, links, lists, orphans, problem, *, notices=None):
    notices = notices or web_notices.Page(csrf, "/files")
    rows, checked = snapshot
    ready, scan, record = folders
    inventory = [(keeper.name, rows.get(keeper.id)) for keeper in keepers]
    names = (
        [folder.name for folder in record.folders]
        if ready
        else list(dict.fromkeys(name for row in rows.values() for name, _, _ in row.folders))
    )
    ids = {f.name: job_id(f.enc) for f in record.folders} if ready else {}
    body = folder_rows(
        names,
        ((name, row) for name, row in inventory if row is not None),
        checked,
        ids=ids,
        lists=lists,
    )
    if not body:
        body.append(
            ui.empty(
                "Put your files in a folder inside /data." if ready else "Checking your folders…"
            )
        )
    else:
        body.append(paragraph("Your Keepers can see the folder names, but nothing inside them."))
        body.append(
            paragraph(
                "To change a folder’s backup rules, open the Keeper’s remote screen, then "
                "choose More, Settings and the folder’s name."
            )
        )
    if ready:
        body.extend(scan_notices(scan, notices))
        for gone in record.gone:
            ident = job_id(gone.enc)
            target = ids.get(gone.renamed_to)
            notice = gone_notice(
                gone,
                inventory,
                notices=notices,
                keeper_ids=[k.id for k in keepers],
                action=(
                    f"Move its skip list to {gone.renamed_to}",
                    f"/files/skip/{ident}/move?to={target}",
                )
                if ident in orphans and target and skip.folder_name_supported(gone.renamed_to)
                else None,
            )
            if notice:
                body.append(notice)
    link_count, link_paths = links
    if link_count:
        noun = (
            "1 link in your files is"
            if link_count == 1
            else f"{link_count} links in your files are"
        )
        link_details = []
        by_folder = {}
        for path in link_paths:
            folder, sep, relative = path.partition("/")
            if sep:
                by_folder.setdefault(folder, []).append(relative)
        for folder, paths in by_folder.items():
            items = "".join(f"<li><code>{escape(path)}</code></li>" for path in paths)
            link_details.extend((paragraph(folder), ui.HTML(f"<ul>{items}</ul>")))
        if sum(map(len, by_folder.values())) < link_count:
            link_details.append(paragraph("Some link names could not be read."))
        notice = notices.message(
            "attention",
            f"{noun} not being backed up.",
            "links",
            [link_count, sorted(link_paths)],
            "Links left out of backups",
        )
        if notice:
            details = ui.disclosure("Show links", link_details, open=True)
            body.append(ui.HTML(f'<div id="unbacked-links">{notice}{details}</div>'))
    if problem:
        body.append(notices.message("problem", problem, "folder-problem", problem, "Folder lists"))
    body.append(notices.summary())
    gone_rows = [
        ui.row(
            name,
            f"{line_count(len(lists[name]))}. "
            + (
                "Not used while the folder is missing."
                if skip.folder_name_supported(name)
                else "This list can't be used because of the characters in the folder name."
            ),
            actions=(
                ui.button("Move to another folder", f"/files/skip/{ident}/move"),
                ui.button("Delete", f"/files/skip/{ident}/delete"),
            ),
        )
        for ident, name in orphans.items()
        if name in lists
    ]
    return ui.page(
        "Your files",
        (
            ui.section("Your folders", body),
            ui.section("Lists for folders that are gone", gone_rows) if gone_rows else (),
            ui.button("Files to skip for all folders", "/skip"),
        ),
        nav="Your files",
        csrf=csrf,
        back=("Home", "/"),
    )


def skip_page(patterns, csrf, *, error=None, text=None, done=""):
    saved = {"saved": "Saved.", "defaults": "The defaults are back."}.get(done)
    editor = ui.field(
        f"Files to skip (at most {skip.MAX_PATTERNS} lines)",
        "skip",
        kind="textarea",
        value="\n".join(patterns) if text is None else text,
        error=error,
        autocomplete="off",
        rows=14,
    )
    editor = editor.replace('id="skip"', 'id="skip" spellcheck="false"')
    body = (
        ui.HTML(
            "<p>Use <code>Thumbs.db</code> to skip files with that name or "
            "<code>*.tmp</code> to skip temporary files with names ending in .tmp. "
            "The list applies to all folders and all Keepers. To skip files in only one folder, "
            "choose Files to skip next to it on Your files.</p>"
        ),
        skip_format(),
        ui.HTML(
            f'<form method="post" action="/skip">{token(csrf)}{editor}'
            f"{paragraph(SKIP_NOTICE)}{paragraph(skip.WARNING)}"
            '<div class="ui-buttons"><button class="btn primary">Save</button>'
            '<button class="btn quiet" name="edit" value="defaults">Restore the defaults</button>'
            "</div></form>"
        ),
    )
    return ui.page(
        "Files to skip",
        body,
        csrf=csrf,
        nav="Your files",
        back=("Your files", "/files"),
        messages=(
            ui.message("problem", "Check the list below.")
            if error
            else ui.message("success", saved)
            if saved
            else ()
        ),
    )


def skip_format(name=None):
    extra = (
        (
            paragraph(f"Names here only match inside {name}."),
            paragraph(
                "You can't start a line with !. "
                "A list for one folder can only add to the shared list."
            ),
        )
        if name is not None
        else ()
    )
    return ui.disclosure(
        "About the format",
        (
            ui.HTML(
                "<p>Write one name on each line. A <code>*</code> matches any number of "
                "characters and a <code>?</code> matches one. A line starting with "
                "<code>#</code> is a note. To skip a name starting with #, write "
                "<code>\\#</code> first. You can’t use <code>( ) [ ] { } + | ^</code> "
                "or a backslash anywhere else. Use up to 200 characters on each line. "
                "A name without a slash matches in every folder.</p>"
            ),
            extra,
        ),
    )


def unsupported_folder_skip_page(csrf):
    return ui.page(
        "Files to skip",
        ui.button("Use the shared list", "/skip"),
        csrf=csrf,
        nav="Your files",
        back=("Your files", "/files"),
        messages=ui.message("problem", skip.UNSUPPORTED_NAME),
    )


def folder_skip_page(csrf, path, name, shared, text, *, error=None, saved=False):
    shared_text = "\n".join(shared)
    editor = ui.field(
        f"Also skip in {name} (at most {skip.MAX_PATTERNS} lines)",
        "skip",
        kind="textarea",
        value=text,
        error=error,
        autocomplete="off",
        rows=14,
    ).replace('id="skip"', 'id="skip" spellcheck="false"')
    return ui.page(
        f"Files to skip in {name}",
        (
            paragraph(f"Use *.tmp to skip temporary files, only inside {name}."),
            ui.disclosure(
                "Shared list (applies to every folder)",
                (
                    ui.HTML(f"<pre>{escape(shared_text)}</pre>"),
                    ui.button("Change the shared list", "/skip"),
                ),
            ),
            skip_format(name),
            ui.HTML(
                f'<form method="post" action="{escape(path)}">{token(csrf)}{editor}'
                f"{paragraph(SKIP_NOTICE)}{paragraph(skip.WARNING)}"
                '<button class="btn primary">Save</button></form>'
            ),
        ),
        csrf=csrf,
        nav="Your files",
        back=("Your files", "/files"),
        messages=ui.message("problem", "Check the list below.")
        if error
        else ui.message("success", "Saved.")
        if saved
        else (),
    )


def move_list_page(csrf, path, name, targets, *, preferred=None, error=None):
    buttons = [
        ui.button(f"Use for {target}", form={"action": path, "csrf": csrf, "hidden": {"to": ident}})
        for ident, target in sorted(targets.items(), key=lambda item: item[0] != preferred)
    ]
    return ui.page(
        "Move to another folder",
        (
            paragraph(f"Choose a folder for the list from '{name}'."),
            buttons or ui.empty("There are no folders to move this list to."),
        ),
        csrf=csrf,
        nav="Your files",
        back=("Your files", "/files"),
        messages=ui.message("problem", error) if error else (),
    )


def delete_list_page(csrf, path, name, count, *, error=None):
    verb = "is" if count == 1 else "are"
    return ui.page(
        "Delete the skip list?",
        ui.confirm(
            "Delete this list?",
            f"The {line_count(count)} for '{name}' {verb} deleted. "
            "Nothing is skipped for that name.",
            ui.button(
                "Delete the list",
                kind="danger",
                form={"action": path, "csrf": csrf, "hidden": {"confirm": "yes"}},
            ),
            ui.button("Keep the list", "/files"),
        ),
        csrf=csrf,
        nav="Your files",
        back=("Your files", "/files"),
        messages=ui.message("problem", error) if error else (),
    )


def skip_defaults_page(csrf, draft=None):
    keep_list = (
        ui.button("Keep my list", "/skip")
        if draft is None
        else ui.button(
            "Keep my list",
            form={"action": "/skip", "csrf": csrf, "hidden": {"edit": "keep", "skip": draft}},
        )
    )
    return ui.page(
        "Restore the defaults",
        ui.confirm(
            "Restore the default list?",
            f"This replaces your list with the original list. {SKIP_NOTICE} {skip.WARNING}",
            ui.button(
                "Restore the defaults",
                form={"action": "/skip/defaults", "csrf": csrf, "hidden": {"confirm": "yes"}},
            ),
            keep_list,
        ),
        csrf=csrf,
        nav="Your files",
        back=("Files to skip", "/skip") if draft is None else None,
    )


def working_page(csrf, waiting, *, url, back=("Files to skip", "/skip")):
    return ui.page(
        "Working",
        (
            paragraph("Waiting to apply your lists."),
            *(paragraph(f"Waiting for a backup on {name} to finish.") for name in waiting),
        ),
        csrf=csrf,
        nav="Your files",
        back=back,
        refresh=5,
        url=url,
    )


def kit_status(saved):
    return ui.status_line(
        f"Saved on {saved}" if saved else "Not saved yet", "ok" if saved else "attention"
    )


def recovery_page(csrf, saved, tested=""):
    return ui.page(
        "Recovery",
        (
            kit_status(saved),
            paragraph(f"Last tested on {tested}") if tested else "",
            paragraph(
                "Your recovery kit opens your backups if this NAS is lost. Keep it somewhere safe."
            ),
            ui.button_row(
                ui.button("Download the kit", "/kit?view=download", kind="primary"),
                ui.button("Print", "/kit?view=print"),
                ui.button("Test my kit", "/kit/check"),
            ),
            ui.button("Show the kit", "/kit", kind="quiet"),
            ui.button(
                "I've saved it somewhere safe",
                form={"action": "/kit/saved", "csrf": csrf, "hidden": {"return": "recovery"}},
            )
            if not saved
            else "",
            ui.button("Getting files back", "/restore-help", kind="quiet"),
        ),
        csrf=csrf,
        nav="Recovery",
        back=("Home", "/"),
    )


KIT_ACTIONS = {"download": "Download the kit", "print": "Print"}


def kit_ask_page(csrf, error="", *, can_try=True, view="", field_error=False):
    submit = KIT_ACTIONS.get(view, "Show the recovery kit")
    password = ui.field(
        "Type your web page password again",
        "password",
        kind="password",
        autocomplete="current-password",
        maxlength=500,
        error=error if field_error else None,
    )
    form = ui.HTML(
        '<form method="post" action="/kit">'
        f'{token(csrf)}<input type="hidden" name="view" value="{escape(view)}">'
        f'{password}<button class="primary">{submit}</button></form>'
    )
    return ui.page(
        "Recovery kit",
        (
            paragraph(
                "The kit opens your backups. Anyone with the kit can read them, so keep it private."
            ),
            form if can_try else "",
        ),
        csrf=csrf,
        nav="Recovery",
        back=("Recovery", "/recovery"),
        messages=ui.message("problem", error) if error else (),
    )


def kit_page(kit, saved, csrf, guide, print_ticket, download_ticket):
    download = ui.button(
        "Download the kit",
        kind="primary",
        form={"action": "/kit/download", "csrf": csrf, "hidden": {"ticket": download_ticket}},
    )
    print_kit = ui.HTML(
        '<form method="post" action="/kit/print" target="_blank">'
        f'{token(csrf)}<input type="hidden" name="ticket" value="{escape(print_ticket)}">'
        "<button>Print</button></form>"
    )
    body = (
        kit_status(saved),
        paragraph(
            "It never changes, so you only need to save it once. Keep it away from this NAS, "
            "for example in a password manager or on paper."
        ),
        ui.button_row(print_kit, download, ui.button("Test my kit", "/kit/check")),
        ui.disclosure(
            "Show the text", ui.HTML(f'<pre id="kit">{escape(web_kit.kit_text(kit, guide))}</pre>')
        ),
        ui.button("I've saved it somewhere safe", form={"action": "/kit/saved", "csrf": csrf})
        if not saved
        else "",
        ui.button("Getting files back", "/restore-help", kind="quiet"),
    )
    return ui.page("Recovery kit", body, csrf=csrf, nav="Recovery", back=("Recovery", "/recovery"))


def kit_check_page(csrf, nonce, message="", level="", *, field_error=False):
    invalid = ' aria-describedby="k-error" aria-invalid="true"' if field_error else ""
    feedback = ui.message("success" if level == "good" else "problem", message) if message else ""
    body = (
        paragraph(
            "Choose your recovery kit file or paste its text. If you only have the paper kit, "
            "paste the master key line."
        ),
        ui.HTML(
            f'<form method="post" action="/kit/check">{token(csrf)}'
            '<label for="f">Recovery kit file</label>'
            '<input id="f" type="file" accept=".txt,text/plain">'
            '<label for="k">Or paste the text of the kit</label>'
            '<textarea id="k" name="kit" spellcheck="false" autocomplete="off" '
            f'maxlength="100000"{invalid}></textarea>'
            '<p><button class="primary">Test my kit</button></p></form>'
            f'<script nonce="{escape(nonce)}">'
            "var f=document.getElementById('f'),k=document.getElementById('k');"
            "f.addEventListener('change',function(){var r=new FileReader();"
            "r.onload=function(){k.value=String(r.result)};"
            "if(f.files.length){r.readAsText(f.files[0])}});</script>"
        ),
    )
    return ui.page(
        "Test my kit",
        body,
        csrf=csrf,
        nav="Recovery",
        back=("Recovery", "/recovery"),
        messages=ui.HTML(f'<div id="k-error">{feedback}</div>') if field_error else feedback,
    )


def account_page(csrf, message="", *, can_try=True, field=""):
    def password(label, ident, name, autocomplete):
        invalid = ' aria-invalid="true" aria-describedby="pw-error"' if ident == field else ""
        return (
            f'<label for="{ident}">{label}</label><input id="{ident}" type="password" '
            f'name="{name}" autocomplete="{autocomplete}" maxlength="500" required{invalid}>'
        )

    body = ()
    if can_try:
        body = (
            ui.HTML(
                f'<form method="post" action="/password">{token(csrf)}'
                f"{password('Current password', 'c', 'current', 'current-password')}"
                f"{password('New password', 'n', 'new', 'new-password')}"
                f"{password('New password again', 'm', 'again', 'new-password')}"
                f"<p>Use at least {web_auth.MIN_LENGTH} characters. Changing your password "
                "logs you out everywhere.</p>"
                '<button class="primary">Change password</button></form>'
            ),
        )
    return ui.page(
        "Account",
        (
            ui.section("Change password", body),
            ui.HTML("<p>End your session on this device.</p>"),
            ui.button("Log out", form={"action": "/logout", "csrf": csrf}),
        ),
        csrf=csrf,
        nav="Account",
        back=("Home", "/"),
        messages=ui.HTML(f'<div id="pw-error">{ui.message("problem", message)}</div>')
        if message
        else (),
    )


def guide_body(guide, nonce, printing):
    command_number = 0

    def copy_command(text):
        nonlocal command_number
        command_number += 1
        return ui.copy_box(f"Command {command_number}", text, nonce=nonce)

    def render(markdown, *, shift=2):
        if printing:
            return ui.HTML(web_guide.to_html(markdown, shift=shift))
        return ui.HTML(
            web_guide.to_html(
                markdown,
                shift=shift,
                code_block=copy_command,
            )
        )

    # The shipped guide supplies all the instructions, including the commands used in the kit.
    parts = guide.split("\n## Part ", 2)
    if len(parts) != 3:
        return ui.section("What you need", render(guide, shift=1))

    intro, friend, owner = parts
    friend = friend.partition("\n")[2]
    owner_intro, *options = owner.split("\n### Option ")
    if len(options) != 3:
        return ui.section("What you need", render(guide, shift=1))

    _, _, docker = options[0].partition("\n")
    linux_title, _, linux = options[1].partition("\n")
    paper_title, _, paper = options[2].partition("\n")
    paper, _, problems = paper.partition("\n## If something goes wrong")

    def alternative(title, instructions):
        return ui.section(title, instructions) if printing else ui.disclosure(title, instructions)

    # The last two Linux commands are inline in the source guide. Give each a copy box here.
    linux = linux.replace(
        "Copy your files out: `cp -a ~/unlocked/. ~/restored/`",
        "Copy your files out:\n\n   ```\n   cp -a ~/unlocked/. ~/restored/\n   ```",
    ).replace(
        "Lock it again: `fusermount -u ~/unlocked`",
        "Lock it again:\n\n   ```\n   fusermount -u ~/unlocked\n   ```",
    )
    owner_instructions = owner_intro.partition("\n")[2]
    return (
        ui.section(
            "What you need", render(intro.partition("\n")[2].replace("(part 1)", "(step 1)"))
        ),
        ui.HTML(
            '<ol class="restore-steps">'
            f"<li><h2>Get a copy from your friend</h2>{render(friend)}</li>"
            "<li><h2>Restore your files with Docker</h2>"
            f"{render(owner_instructions)}{render(docker)}"
            f"{alternative('Option ' + linux_title, render(linux))}"
            f"{alternative('Option ' + paper_title, render(paper))}</li>"
            "<li><h2>Keep your files and kit safe</h2>"
            "<p>Open a few of the restored files to check them. Keep the original locked copy "
            "until you have the files you need. Store your recovery kit somewhere safe.</p></li>"
            "</ol>"
        ),
        alternative("If something goes wrong", render(problems)),
    )


def guide_page(guide, csrf=None, *, nonce=None, printing=False):
    body = guide_body(guide, nonce, printing) if guide else ui.message("info", web_guide.MISSING)
    print_controls = ()
    if guide:
        print_controls = (
            ui.HTML('<p class="noprint">Use your browser’s Print command to print this page.</p>')
            if printing
            else ui.button("Print this page", "/restore-help?print=1", kind="quiet")
        )
    return ui.page(
        "Getting files back",
        (body, print_controls),
        csrf=csrf if not printing else None,
        nav="Recovery",
        back=("Recovery", "/recovery") if csrf and not printing else ("Home", "/"),
        head=ui.HTML("<style>@media print{.ui-back,footer{display:none}}</style>"),
    )


PRINT_STYLE = """
<style>
main{color:#000}
.key{font:bold 1.15rem/1.5 monospace;border:2px solid currentColor;padding:.6rem;
overflow-wrap:anywhere;word-break:break-all}
@media print{
  .page2{break-before:page;page-break-before:always}
  main{max-width:none;padding:0}
  .ui-back,footer{display:none}
}
</style>
"""


def print_page(kit, guide, nonce):
    return ui.page(
        "Remote Backup Share recovery kit",
        (
            ui.HTML(
                '<div class="noprint"><button id="print" type="button">Print</button>'
                "<p>Or use the Print command in your browser.</p></div>"
            ),
            paragraph(f"Made on {kit.made}"),
            ui.message(
                "attention",
                "Keep this safe and away from this NAS. Anyone with it and a copy of your "
                "backups can open them.",
            ),
            ui.section("Master key", ui.HTML(f'<div class="key">{escape(kit.master_key)}</div>')),
            ui.section("Password", ui.HTML(f'<div class="key">{escape(kit.password)}</div>')),
            ui.section(
                "Settings file (gocryptfs.conf)",
                ui.HTML(f"<pre>{escape(kit.config.rstrip())}</pre>"),
            ),
            ui.HTML(
                f'<section class="page2"><h2>Getting files back</h2>'
                f"{web_guide.to_html(guide, shift=2) if guide else paragraph(web_guide.MISSING)}"
                "</section>"
                f'<script nonce="{escape(nonce)}">'
                "document.getElementById('print').addEventListener('click',function(){window.print()});"
                "window.addEventListener('load',function(){window.print()});</script>"
            ),
        ),
        back=("Recovery", "/recovery"),
        head=ui.HTML(PRINT_STYLE),
    )
