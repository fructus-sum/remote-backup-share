#!/usr/bin/env python3
"""Write a standalone gallery of Sender UI components."""

import argparse
from pathlib import Path

from rbs.sender import web_ui as ui


def gallery():
    save = {"action": "/skip", "csrf": "gallery-token", "hidden": {"folder": "photos"}}
    remove = {"action": "/remove/alice", "csrf": "gallery-token"}
    keep = ui.button("Keep Alice", "#rows")
    remove_alice = ui.button("Remove Alice", kind="danger", form=remove)
    examples = (
        ("info", "Your files are being copied to Alice.", ("See your files", "#rows")),
        ("success", "Your recovery kit is saved.", ("Show the text", "#disclosures")),
        ("problem", "Backups to Alice stopped.", ("Review the stop", "#to-do-items")),
        ("attention", "Bob needs an email address.", ("See the steps", "#steps")),
    )
    states = (
        ("ok", "Backed up", "Everything is backed up."),
        ("busy", "Copying now", "Alice is copying your photos."),
        ("wait", "Waiting", "Carol is waiting to connect."),
        ("attention", "Needs you", "2 things need you."),
        ("stop", "Stopped", "Alice stopped to protect your files."),
        ("unreachable", "Can't reach", "Bob's Keeper can't be reached."),
    )
    email_steps = ("Set up email", "Confirm the address", "Start the backups")
    recovery_text = "Remote Backup Share recovery kit\nKeep this kit somewhere safe."
    sections = (
        ui.section(
            "Header",
            (
                "Wide menu with Keepers selected",
                ui.HTML(f'<div class="gallery-wide">{ui.header(True, "Keepers")}</div>'),
                "Compact menu with Keepers selected",
                ui.HTML(f'<div class="gallery-compact">{ui.header(True, "Keepers")}</div>'),
                "Menus with no current page",
                ui.HTML(f'<div class="gallery-wide">{ui.header(True, None)}</div>'),
                ui.HTML(f'<div class="gallery-compact">{ui.header(True, None)}</div>'),
                "Signed-out header",
                ui.HTML(ui.header(False, None)),
            ),
        ),
        ui.section(
            "Messages",
            tuple(
                ui.message(kind, text, action=action)
                for kind, text, link in examples
                for action in (None, link)
            ),
        ),
        ui.section(
            "Status lines",
            (
                *(ui.status_line(text, kind) for kind, _, text in states),
                *(ui.status_line(text, kind) for kind, text, _ in examples if kind != "attention"),
            ),
        ),
        ui.section("Badges", tuple(ui.badge(kind, label) for kind, label, _ in states)),
        ui.section(
            "To-do items",
            (
                ui.todo(
                    "Set up email for Bob",
                    "Bob's Keeper sends backup alerts to this address.",
                    ui.button("Set up email", "#steps", kind="primary"),
                ),
                ui.todo(
                    "Review Alice's safety stop",
                    "Alice stopped after many files changed at once.",
                    ui.button("Review the stop", "#key-help", kind="primary"),
                    kind="stop",
                ),
            ),
            id="to-do-items",
        ),
        ui.section(
            "Rows",
            (
                ui.row("photos", "Copied today at 02:00."),
                ui.row(
                    "documents",
                    "Copy started 3 minutes ago.",
                    badge=ui.badge("busy", "Copying now"),
                ),
                ui.row("music", "Waiting for a Keeper.", href="/files#music"),
                ui.row(
                    "Alice",
                    "Copied your files today.",
                    actions=(ui.button("View Alice", "/keeper/alice"),),
                ),
                ui.row(
                    "Bob",
                    "Set up email to start copying.",
                    actions=(
                        ui.button("View Bob", "/keeper/bob"),
                        ui.button("Set up email", "#steps"),
                    ),
                ),
                ui.row(
                    "Carol",
                    "Carol's Keeper is waiting to connect.",
                    badge=ui.badge("wait", "Waiting"),
                    href="/keeper/carol",
                    actions=(
                        ui.button("View Carol", "/keeper/carol"),
                        ui.button("Show the code", "#copy-box"),
                        ui.button("Cancel code", "/remove/carol", kind="danger"),
                    ),
                ),
            ),
            id="rows",
        ),
        ui.section(
            "Buttons",
            (
                ui.button_row(
                    ui.button("View Alice", "/keeper/alice"),
                    ui.button("Add a Keeper", "/add", kind="primary"),
                    ui.button("Review removal", "#confirm", kind="danger"),
                    ui.button("See recovery options", "/kit", kind="quiet"),
                ),
                ui.button_row(
                    ui.button(
                        "Test the kit", form={"action": "/kit/check", "csrf": "gallery-token"}
                    ),
                    ui.button("Save files to skip", kind="primary", form=save),
                    remove_alice,
                    ui.button(
                        "Cancel code",
                        kind="quiet",
                        aria_label="Cancel Carol's code",
                        form={"action": "/remove/carol", "csrf": "gallery-token"},
                    ),
                ),
            ),
        ),
        ui.section(
            "Confirm block",
            ui.confirm("Remove Alice?", "Backups to Alice will stop.", remove_alice, keep),
            id="confirm",
        ),
        ui.section(
            "Fields",
            (
                ui.field("Keeper name", "keeper", value="Carol", autocomplete="off"),
                ui.radios(
                    "Security",
                    "security",
                    (
                        ("starttls", "Encrypted, started after connecting (STARTTLS)"),
                        ("ssl", "Encrypted from the start (SSL)"),
                    ),
                    value="starttls",
                ),
                ui.field(
                    "New password",
                    "password",
                    kind="password",
                    autocomplete="new-password",
                    hint="Use at least 10 characters.",
                ),
                ui.field(
                    "Keeper name",
                    "duplicate-keeper",
                    value="Alice",
                    hint="Use a name you will recognise.",
                    error="There is already a Keeper named Alice.",
                ),
                ui.field(
                    "Files to skip", "patterns", kind="textarea", value="*.tmp\n*.bak", rows=3
                ),
                ui.field(
                    "Recovery kit", "kit", kind="file", hint="Choose your saved recovery kit."
                ),
            ),
        ),
        ui.section(
            "Steps", tuple(ui.steps(email_steps, current) for current in (1, 2, 3)), id="steps"
        ),
        ui.section(
            "Disclosures",
            (
                ui.disclosure("Show the text", recovery_text),
                ui.disclosure("About the format", "Enter one pattern per line.", open=True),
            ),
            id="disclosures",
        ),
        ui.section(
            "Copy boxes",
            (
                ui.copy_box("Message for Carol", "Open your Keeper and enter the pairing code."),
                ui.copy_box("Recovery instructions", "Keep your recovery kit somewhere safe."),
            ),
            id="copy-box",
        ),
        ui.section(
            "Key help",
            ui.keyhelp(
                (
                    ("↑ / ↓", "Move between options."),
                    ("Enter", "Choose an option."),
                    ("Esc", "Go back."),
                )
            ),
            id="key-help",
        ),
        ui.section(
            "Empty state",
            (
                ui.empty("No Keepers yet."),
                ui.empty("No recovery kit yet.", ui.button("Save the kit", "/kit", kind="primary")),
            ),
        ),
        ui.section(
            "Back link", "The Keepers link above the page title returns to the Keeper list."
        ),
        ui.section(
            "Refresh and pause link",
            (
                ui.HTML(
                    '<p id="refresh-active">This page updates itself every minute. '
                    '<a href="#refresh-paused">Pause updates</a></p>'
                ),
                ui.HTML(
                    '<p id="refresh-paused">Updates paused. '
                    '<a href="#refresh-active">Turn them back on</a></p>'
                ),
            ),
            id="refresh",
        ),
    )
    styles = ui.HTML(
        "<style>"
        ".gallery-wide .nav-wide,.gallery-compact .nav-compact{display:flex;flex-wrap:wrap}"
        ".gallery-wide .nav-compact,.gallery-compact .nav-wide{display:none}"
        "</style>"
    )
    return ui.page(
        "Sender UI gallery",
        sections,
        nav="Keepers",
        csrf="gallery-token",
        back=("Keepers", "#rows"),
        head=styles,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, default=Path(".test-out/ui-gallery.html"))
    output = parser.parse_args().output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(gallery(), encoding="utf-8")


if __name__ == "__main__":
    main()
