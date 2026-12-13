# ruff: noqa: F811
"""Files, skip-list changes, recovery and account routes."""

import json
import re
from dataclasses import replace
from http.client import HTTPResponse
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from test_web import PASSWORD, app, auth, clock, log_in, site  # noqa: F401 - fixtures
from test_web_part2 import site2  # noqa: F401 - fixture

from rbs.folderlist import job_id
from rbs.sender import folders, skip, web, web_p6, web_status
from rbs.sender import store as sender_store


def hide_keys(page):
    return re.findall(r'name="key" value="([0-9a-f]{16})"', page)


@pytest.mark.parametrize("back", ["/", "/files"])
def test_hiding_a_notice_is_saved_and_shared_until_its_details_change(local_page, back):
    site = local_page
    paths = ["photos/latest", "docs/latest"]
    site.ctx.links = lambda: (len(paths), paths)
    log_in(site)
    _, page = site.go("GET", back)
    (key,) = hide_keys(page)
    form = {"token": site.token(back), "key": key, "back": back}
    reply, _ = site.go("POST", "/notices/hide", form)
    assert (reply.status, reply.getheader("Location")) == (303, back)

    saved = site.ctx.directory / "web" / "hidden-notices.json"
    assert json.loads(saved.read_text()) == {
        key: {"hidden": site.ctx.now(), "label": "Links left out of backups"}
    }
    site.restart()

    paths.reverse()
    for path in ("/", "/files"):
        _, page = site.go("GET", path)
        assert "not being backed up" not in page
        assert "1 notice is hidden." in page and "Show them again" in page

    reply, _ = site.go("POST", "/notices/show-all", form)
    assert (reply.status, reply.getheader("Location")) == (303, back)
    assert hide_keys(site.go("GET", back)[1]) == [key]
    assert site.go("POST", "/notices/hide", form)[0].status == 303

    paths[0] = "docs/replacement"
    _, page = site.go("GET", back)
    assert "2 links in your files" in page and hide_keys(page) != [key]
    assert "notice is hidden." not in page


def test_notice_routes_require_a_post_and_token_and_check_the_return_page(local_page):
    site = local_page
    site.ctx.links = lambda: (1, ["photos/latest"])
    log_in(site)
    _, page = site.go("GET", "/")
    (key,) = hide_keys(page)
    token = site.token()
    for path in ("/notices/hide", "/notices/show-all"):
        assert site.go("GET", path)[0].status == 404
        assert site.go("POST", path, {"key": key, "back": "/"})[0].status == 403
        for back in ("//other.example", "/files?next=/", "/keepers"):
            fields = {"token": token, "key": key, "back": back}
            assert site.go("POST", path, fields)[0].status == 400
    reply, _ = site.go("POST", "/notices/hide", {"token": token, "key": "0" * 16, "back": "/"})
    assert reply.status == 303
    assert hide_keys(site.go("GET", "/")[1]) == [key]
    assert not (site.ctx.directory / "web" / "hidden-notices.json").exists()


def test_setup_cards_and_one_shot_messages_have_no_hide_button(local_page):
    site = local_page
    site.ctx.env_password = "saved"
    log_in(site)
    _, page = site.go("GET", "/?done=kit")
    assert "Save your recovery kit" in page and "Finish setting up your password" in page
    assert web.DONE["kit"] in page
    assert "Hide this notice" not in page


def test_scan_warnings_have_hide_buttons_and_track_the_names(local_page):
    site = local_page
    scan = folders.Scan(files=1, hidden=[".settings"], file_names=["first"])
    site.ctx.folders = lambda: (True, scan, folders.Record())
    log_in(site)
    _, page = site.go("GET", "/files")
    loose, hidden = hide_keys(page)
    for key in (loose, hidden):
        form = {"token": site.token("/files"), "key": key, "back": "/files"}
        assert site.go("POST", "/notices/hide", form)[0].status == 303
    _, page = site.go("GET", "/")
    assert "2 notices are hidden." in page
    assert "1 file sits directly" not in page and ".settings" not in page
    scan.file_names[:] = ["replacement"]
    _, page = site.go("GET", "/")
    assert "1 file sits directly" in page and "1 notice is hidden." in page


def test_quiet_keeper_notice_tracks_when_the_keeper_went_quiet(local_page, monkeypatch):
    site = local_page
    keeper = sender_store.Keeper("abcdef", "North", "", "", "", "", "", "")
    sender_store.save([keeper], site.ctx.directory)
    quiet = {keeper.id: (site.ctx.now() - 3 * 86400, 3 * 86400)}
    monkeypatch.setattr(site.ctx.monitor, "quiet_notices", lambda: quiet)
    log_in(site)
    (key,) = hide_keys(site.go("GET", "/")[1])
    fields = {"token": site.token(), "key": key, "back": "/"}
    assert site.go("POST", "/notices/hide", fields)[0].status == 303
    since, seconds = quiet[keeper.id]
    quiet[keeper.id] = (since, seconds + 86400)
    assert hide_keys(site.go("GET", "/")[1]) == []
    quiet[keeper.id] = (since + 86400, seconds)
    (new_key,) = hide_keys(site.go("GET", "/")[1])
    assert new_key != key


def test_hidden_notice_store_keeps_the_200_newest_entries(local_page):
    notices = local_page.ctx.hidden_notices
    for number in range(201):
        notices.hide(f"{number:016x}", "Notice", number)
    local_page.restart()
    entries = local_page.ctx.hidden_notices.entries
    assert len(entries) == 200 and "0" * 16 not in entries
    assert entries[f"{200:016x}"] == {"hidden": 200, "label": "Notice"}


def test_new_pages_require_a_login(site):
    for path in ("/files", "/skip/defaults", "/working", "/recovery", "/account"):
        response, _ = site.go("GET", path)
        assert response.status == 303 and response.getheader("Location") == "/"


def test_removed_folder_notice_uses_each_keepers_job_inventory(local_page, monkeypatch):
    site = local_page
    setup_folder_lists(site, monkeypatch)
    _, _, record = site.ctx.folders()
    gone = record.gone[0]
    keepers = [
        sender_store.Keeper("aaaaaa", "Alice", "10.254.0.2", "", "", "", "", ""),
        sender_store.Keeper("bbbbbb", "Bob", "10.254.0.3", "", "", "", "", ""),
    ]
    sender_store.save(keepers, site.ctx.directory)
    now = site.ctx.now()
    reported = {"jobs": [{"id": job_id(gone.enc), "enabled": False}]}
    rows = {
        "aaaaaa": web_status.describe(now, now, reported),
        "bbbbbb": web_status.describe(now, 0, None),
    }
    monkeypatch.setattr(site.ctx.monitor, "snapshot", lambda: (rows, now))
    log_in(site)
    for path in ("/", "/files"):
        _, page = site.go("GET", path)
        assert "The old job is still on Alice." in page
        assert "Remove this job" in page
        assert "Could not check for the old job on Bob." in page

    (key,) = hide_keys(page)
    fields = {"token": site.token(), "key": key, "back": "/files"}
    assert site.go("POST", "/notices/hide", fields)[0].status == 303
    assert "old photos was renamed" not in site.go("GET", "/")[1]

    replacement = {"jobs": [{"id": job_id(record.folders[0].enc)}]}
    rows["aaaaaa"] = web_status.describe(now, now, replacement)
    for path in ("/", "/files"):
        _, page = site.go("GET", path)
        assert "Remove this job" not in page
        assert "Could not check for the old job on Bob." in page

    rows["bbbbbb"] = web_status.describe(now, now, {"jobs": []})
    for path in ("/", "/files"):
        _, page = site.go("GET", path)
        assert "old photos was renamed" not in page
    assert folders.load_record(site.ctx.directory).gone == [gone]


def test_files_shows_folder_state_and_scan_warnings(site, monkeypatch):
    folder = folders.Folder("Photos <2026>", "encrypted")
    scan = folders.Scan(files=2, hidden=[".settings"])
    site.ctx.folders = lambda: (True, scan, folders.Record([folder]))
    site.ctx.links = lambda: (3, ["mail/sieve/current <script>.sieve", "mail/other.sieve"])
    now = site.ctx.now()
    row = web_status.Row(
        "Backing up normally.",
        folders=[(folder.name, "Last copy failed.", "bad")],
        folder_copies={folder.name: now - 3600},
    )
    keeper = sender_store.Keeper("id", "Sam <b>", "", "", "", "", "", "")
    monkeypatch.setattr(sender_store, "load", lambda directory: [keeper])
    monkeypatch.setattr(site.ctx.monitor, "snapshot", lambda: ({"id": row}, now))
    log_in(site)
    reply, page = site.go("GET", "/files")
    assert reply.status == 200 and "<h1>Your files</h1>" in page
    assert "Photos &lt;2026&gt;" in page and "Needs you" in page
    assert "Sam &lt;b&gt;: Last copy failed. Last successful copy 1 hour ago." in page
    assert "2 files sit directly in /data" in page and ".settings" in page
    assert "3 links in your files" in page and 'href="/skip"' in page
    assert "<p>mail</p>" in page and "<code>sieve/current &lt;script&gt;.sieve</code>" in page
    assert "Some link names could not be read." in page


def test_folder_copy_time_is_available_even_when_a_copy_fails():
    copied = "2026-12-01T04:05:00Z"
    timestamp = web_status.parse_time(copied)
    row = web_status.describe(
        timestamp + 1,
        timestamp,
        {"jobs": [{"id": "f-1", "name": "Photos", "status": "failed", "last_success": copied}]},
    )
    assert row.folders == [("Photos", "Last copy failed.", "bad")]
    assert row.folder_copies == {"Photos": timestamp}


def test_skip_editor_orders_examples_and_warning_and_keeps_bad_input(site):
    log_in(site)
    _, page = site.go("GET", "/skip")
    assert page.index("*.tmp") < page.index("About the format") < page.index("<textarea")
    assert page.index(web_p6.SKIP_NOTICE) < page.index(">Save</button>")
    token = site.token("/skip")
    response, page = site.go("POST", "/skip", {"token": token, "skip": "images\nbad(pattern"})
    assert response.status == 400
    assert "images\nbad(pattern" in page and "Line 2" in page
    assert re.search(r'<textarea[^>]+aria-describedby="skip-error"[^>]+aria-invalid="true"', page)
    assert skip.load(site.ctx.directory) == list(skip.DEFAULTS)


def test_saving_waits_for_the_keeper_then_returns_to_the_editor(site):
    log_in(site)
    site.ctx.skip_waiting = lambda: ["Sam <b>"]
    pending = []
    site.ctx.skip_pending = lambda: bool(pending)
    site.ctx.skip_changed = lambda: pending.append(True)
    response, _ = site.go("POST", "/skip", {"token": site.token("/skip"), "skip": "*.log"})
    assert response.status == 303 and response.getheader("Location") == "/working"
    response, page = site.go("GET", "/working")
    assert response.status == 200 and '<meta http-equiv="refresh" content="5">' in page
    assert re.search(r'<h1>Working</h1><a [^>]+href="/working\?pause=1">Pause updates</a>', page)
    _, paused = site.go("GET", "/working?done=defaults&pause=1")
    assert 'http-equiv="refresh"' not in paused
    assert 'href="/working?done=defaults">Updates paused. Turn them back on' in paused
    assert "Waiting for a backup on Sam &lt;b&gt; to finish." in page
    pending.clear()
    response, _ = site.go("GET", "/working")
    assert response.status == 303 and response.getheader("Location") == "/skip?done=saved"
    _, page = site.go("GET", response.getheader("Location"))
    assert "Saved." in page and "*.log" in page


def test_restore_defaults_confirms_before_it_changes_the_saved_list(site):
    log_in(site)
    skip.save(site.ctx.directory, "*.log")
    token = site.token("/skip")
    _, page = site.go("GET", "/skip/defaults")
    assert page.index("Keep my list") < page.index(">Restore the defaults</button>")
    reply, page = site.go("POST", "/skip", {"token": token, "skip": "*.tmp", "edit": "defaults"})
    assert reply.status == 200 and 'name="skip" value="*.tmp"' in page
    reply, page = site.go("POST", "/skip", {"token": token, "skip": "*.tmp", "edit": "keep"})
    assert reply.status == 200 and re.search(r"<textarea[^>]+>\s*\*\.tmp</textarea>", page)
    assert skip.load(site.ctx.directory) == ["*.log"]
    response, _ = site.go("POST", "/skip/defaults", {"token": token})
    assert response.status == 303 and response.getheader("Location") == "/skip/defaults"
    assert skip.load(site.ctx.directory) == ["*.log"]
    assert site.go("POST", "/skip/defaults", {"confirm": "yes"})[0].status == 403
    response, _ = site.go("POST", "/skip/defaults", {"token": token, "confirm": "yes"})
    assert response.status == 303 and response.getheader("Location") == "/working?done=defaults"
    assert skip.load(site.ctx.directory) == list(skip.DEFAULTS)


def test_recovery_status_disclosure_and_download(site2):
    _, page = site2.go("GET", "/recovery")
    assert "Not saved yet" in page and "Test my kit" in page
    assert "aaaaaaaa-bbbbbbbb" not in page
    token = site2.token("/kit")
    _, page = site2.go("POST", "/kit", {"token": token, "password": PASSWORD})
    assert '<details class="ui-disclosure"><summary>Show the text</summary>' in page
    assert "aaaaaaaa-bbbbbbbb" in page
    response, _ = site2.go("POST", "/kit/download", {"token": token})
    assert response.status == 403
    download = re.search(r'action="/kit/download".*?name="ticket" value="([^"]+)"', page)[1]
    form = {"token": token, "ticket": download}
    response, _ = site2.go("POST", "/kit/print", form)
    assert response.status == 403
    response, text = site2.go(
        "POST", "/kit", {"token": token, "password": PASSWORD, "view": "download"}
    )
    assert response.getheader("Content-Disposition") == 'attachment; filename="recovery-kit.txt"'
    assert response.getheader("Cache-Control") == "no-store" and "aaaaaaaa-bbbbbbbb" in text
    _, page = site2.go("POST", "/kit", {"token": token, "password": PASSWORD})
    download = re.search(r'action="/kit/download".*?name="ticket" value="([^"]+)"', page)[1]
    form = {"token": token, "ticket": download}
    response, text = site2.go("POST", "/kit/download", form)
    assert response.status == 200 and "aaaaaaaa-bbbbbbbb" in text
    assert site2.go("POST", "/kit/download", form)[0].status == 403
    response, page = site2.go(
        "POST", "/kit", {"token": token, "password": PASSWORD, "view": "print"}
    )
    assert response.status == 200 and "<h1>Remote Backup Share recovery kit</h1>" in page
    response, _ = site2.go("POST", "/kit/saved", {"token": token, "return": "recovery"})
    assert response.status == 303 and response.getheader("Location") == "/recovery"
    _, page = site2.go("GET", "/recovery")
    assert "Saved on" in page and "Not saved yet" not in page


def test_public_guide_has_three_steps_copyable_commands_and_a_print_view(site):
    source = Path(__file__).resolve().parents[1] / "docs" / "restore.md"
    site.ctx.guide = lambda: source.read_text(encoding="utf-8")
    response, page = site.go("GET", "/restore-help")
    assert response.status == 200 and "<nav" not in page
    assert page.count("<h1>") == 1
    assert page.index("What you need") < page.index('class="restore-steps"')
    assert all(
        f"<li><h2>{step}</h2>" in page
        for step in (
            "Get a copy from your friend",
            "Restore your files with Docker",
            "Keep your files and kit safe",
        )
    )
    assert page.count('class="ui-copy"') == 5
    assert re.findall(r'aria-label="(Copy: Command \d+)">Copy</button>', page) == [
        f"Copy: Command {number}" for number in range(1, 6)
    ]
    assert "docker run --rm" in page and "cp -a ~/unlocked/. ~/restored/" in page
    assert "<summary>Option B" in page and "<summary>Option C" in page
    assert 'href="/restore-help?print=1"' in page
    _, printed = site.go("GET", "/restore-help?print=1")
    assert "browser’s Print command" in printed and "<details" not in printed
    assert "docker run --rm" in printed and "cp -a ~/unlocked/. ~/restored/" in printed


def test_old_password_address_redirects_to_the_existing_form_and_logout(site):
    log_in(site)
    response, _ = site.go("GET", "/password")
    assert response.status == 303 and response.getheader("Location") == "/account"
    _, page = site.go("GET", "/account")
    assert "<h1>Account</h1>" in page
    assert 'action="/password"' in page and 'action="/logout"' in page
    assert "Remove the password from the container settings" not in page


@pytest.fixture
def local_page(app, auth, clock, monkeypatch):
    """Run HTTP requests through the real handler using in-memory streams."""
    monkeypatch.setattr(
        web, "ThreadingHTTPServer", lambda addr, handler: SimpleNamespace(handler=handler)
    )
    ctx = web.Context(
        directory=app,
        net=sender_store.Network.parse(None, None),
        auth=auth,
        monitor=web_status.Monitor(app, now=clock),
        endpoint=lambda: "old.example.org:51820",
        reload=lambda: True,
        now=clock,
    )

    class Page:
        cookie = ""
        handler_class = web.make_server(ctx).handler

        def restart(self):
            self.ctx = replace(self.ctx)
            self.handler_class = web.make_server(self.ctx).handler

        def go(self, method, path, form=None, headers=None):
            data = urlencode(form or {})
            head = {"Host": "backup.example.org", "Cookie": self.cookie, **(headers or {})}
            if method == "POST":
                head.update(
                    {
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Content-Length": str(len(data)),
                    }
                )
            header_lines = "".join(f"{key}: {value}\r\n" for key, value in head.items())
            handler = object.__new__(self.handler_class)
            handler.rfile = BytesIO(
                f"{method} {path} HTTP/1.1\r\n{header_lines}\r\n{data}".encode()
            )
            handler.wfile = BytesIO()
            handler.log_message = lambda *args: None
            handler.handle_one_request()
            response = HTTPResponse(
                SimpleNamespace(makefile=lambda _: BytesIO(handler.wfile.getvalue()))
            )
            response.begin()
            cookie = response.getheader("Set-Cookie")
            if cookie:
                self.cookie = cookie.split(";", 1)[0]
            return response, response.read().decode()

        def token(self, path="/"):
            return re.search(r'name="token" value="([^"]+)"', self.go("GET", path)[1])[1]

    page = Page()
    page.ctx = ctx
    return page


def setup_folder_lists(site, monkeypatch):
    folder = folders.Folder("photos", "encrypted")
    gone = folders.Gone("old photos", "old encrypted", "", "photos")
    record = folders.Record([folder], [gone])
    folders.save_record(site.ctx.directory, record)
    monkeypatch.setattr(skip.render, "DATA_DIR", str(site.ctx.directory))
    site.ctx.folders = lambda: (True, folders.Scan(), record)
    ids = {name: ident for ident, name in record.names_by_job().items()}
    return f"/files/skip/{ids[folder.name]}", f"/files/skip/{ids[gone.name]}"


def test_folder_skip_page_checks_ids_and_keeps_field_errors(local_page, monkeypatch):
    site = local_page
    editor, orphan = setup_folder_lists(site, monkeypatch)
    assert site.go("POST", editor, {"skip": "*.log"})[0].status == 403
    log_in(site)
    _, home = site.go("GET", "/")
    _, files = site.go("GET", "/files")
    for page in (home, files):
        assert "Files to skip for all folders" in page
    assert editor in files and editor not in home
    assert 'aria-label="Files to skip in photos"' in files
    reply, page = site.go("GET", editor)
    assert reply.status == 200 and "<h1>Files to skip in photos</h1>" in page
    assert '<details class="ui-disclosure"><summary>Shared list (applies to every folder)' in page
    assert "Thumbs.db" in page and "Change the shared list" in page
    assert "Also skip in photos (at most 200 lines)" in page and 'rows="14"' in page
    assert "Restore the defaults" not in page
    token = site.token(editor)
    for path in ("/files/skip/photos", "/files/skip/f-0000000000", editor + "/delete", orphan):
        assert site.go("GET", path)[0].status == 404
        assert site.go("POST", path, {"token": token})[0].status == 404
    assert site.go("POST", editor, {"skip": "*.log"})[0].status == 403
    assert (
        site.go("POST", editor, {"token": token}, {"Origin": "http://example.org"})[0].status == 403
    )
    for value, error in (
        ("!keep", "Lines can&#x27;t start with !"),
        ("**", "This would skip the whole folder."),
    ):
        reply, page = site.go("POST", editor, {"token": token, "skip": value})
        assert reply.status == 400 and error in page and "Check the list below." in page
        assert 'aria-describedby="skip-error"' in page and 'aria-invalid="true"' in page
    assert skip.load_folders(site.ctx.directory) == {}


def test_unsupported_folder_skip_page_and_orphan_actions(local_page, monkeypatch):
    site = local_page
    editor, _ = setup_folder_lists(site, monkeypatch)
    directory = site.ctx.directory
    record = folders.load_record(directory)
    record.folders.append(folders.Folder("q?", "question"))
    folders.save_record(directory, record)
    site.ctx.folders = lambda: (True, folders.Scan(), record)
    (directory / "q?").mkdir()
    (directory / skip.FOLDERS_FILE).write_text('{"format":1,"folders":{"q?":["old"]}}')
    ident = next(ident for ident, name in record.names_by_job().items() if name == "q?")
    path = f"/files/skip/{ident}"
    log_in(site)
    token = site.token()
    _, files = site.go("GET", "/files")
    assert 'aria-label="Files to skip in q?"' not in files
    assert "A list for only this folder isn&#x27;t available for this name." in files
    assert f'href="{path}/move"' in files and f'href="{path}/delete"' in files

    for method, form in (("GET", None), ("POST", {"token": token, "skip": "new"})):
        reply, page = site.go(method, path, form)
        assert reply.status == 400
        assert (
            "A list for only this folder can&#x27;t be used because of the characters in its name. "
            "Rename the folder, or use the shared list."
        ) in page
        assert 'href="/skip"' in page
    assert skip.load_folders(directory) == {"q?": ["old"]}
    assert "Use for q?" not in site.go("GET", path + "/move")[1]
    assert site.go("POST", path + "/move", {"token": token, "to": ident})[0].status == 404
    target = editor.rsplit("/", 1)[1]
    assert site.go("POST", path + "/move", {"token": token, "to": target})[0].status == 303
    assert skip.load_folders(directory) == {"photos": ["old"]}

    (directory / skip.FOLDERS_FILE).write_text('{"format":1,"folders":{"q?":["old"]}}')
    assert site.go("POST", path + "/delete", {"token": token, "confirm": "yes"})[0].status == 303
    assert skip.load_folders(directory) == {}


def test_folder_skip_saves_full_size_list_and_returns_to_editor(local_page, monkeypatch):
    site = local_page
    editor, _ = setup_folder_lists(site, monkeypatch)
    log_in(site)
    token = site.token(editor)
    lines = [f"{i:03d}" + "🌿" * 197 for i in range(200)]
    reply, _ = site.go("POST", editor, {"token": token, "skip": "\n".join(lines)})
    assert reply.status == 303
    working = reply.getheader("Location")
    site.ctx.skip_pending = lambda: True
    _, page = site.go("GET", working)
    assert "Waiting to apply your lists." in page and f'href="{editor}"' in page
    site.ctx.skip_pending = lambda: False
    reply, _ = site.go("GET", working)
    assert reply.getheader("Location") == f"{editor}?done=saved"
    _, page = site.go("GET", reply.getheader("Location"))
    assert "Saved." in page and lines[-1] in page
    assert "200 extra lines to skip." in site.go("GET", "/files")[1]
    assert site.go("POST", editor, {"token": token, "skip": ""})[0].status == 303
    assert skip.load_folders(site.ctx.directory) == {}


def test_orphan_move_merges_and_delete_requires_confirmation(local_page, monkeypatch):
    site = local_page
    editor, orphan = setup_folder_lists(site, monkeypatch)
    move, delete = f"{orphan}/move", f"{orphan}/delete"
    target = editor.rsplit("/", 1)[1]
    directory = site.ctx.directory
    skip.save_folder(directory, "old photos", "repeat\nold")
    skip.save_folder(directory, "photos", "new\nrepeat")
    log_in(site)
    token = site.token()
    _, page = site.go("GET", "/files")
    assert "Lists for folders that are gone" in page
    assert "2 lines. Not used while the folder is missing." in page
    assert "Move its skip list to photos" in page and f"{move}?to={target}" in page
    assert move in page and delete in page
    (key,) = hide_keys(page)
    fields = {"token": token, "key": key, "back": "/files"}
    assert site.go("POST", "/notices/hide", fields)[0].status == 303
    _, page = site.go("GET", "/files")
    assert "The skip list for old photos can be moved." not in page
    assert "Lists for folders that are gone" in page
    assert "Use for photos" in site.go("GET", move)[1]
    assert site.go("GET", f"{move}?to=photos")[0].status == 404
    assert site.go("POST", move, {"to": target})[0].status == 403
    assert site.go("POST", delete, {"confirm": "yes"})[0].status == 403
    assert site.go("POST", move, {"token": token, "to": "photos"})[0].status == 404

    full = [f"file{i}" for i in range(200)]
    skip.save_folder(directory, "photos", "\n".join(full))
    reply, page = site.go("POST", move, {"token": token, "to": target})
    assert reply.status == 400 and "That folder&#x27;s list would be too long." in page
    assert skip.load_folders(directory) == {"photos": full, "old photos": ["repeat", "old"]}
    skip.save_folder(directory, "photos", "new\nrepeat")
    assert site.go("POST", move, {"token": token, "to": target})[0].status == 303
    assert skip.load_folders(directory) == {"photos": ["new", "repeat", "old"]}
    assert site.go("GET", move)[0].status == 404

    skip.save_folder(directory, "old photos", "repeat\nold")
    _, page = site.go("GET", delete)
    assert "<title>Delete the skip list?</title>" in page
    assert "Delete this list?" in page
    assert (
        "The 2 lines for &#x27;old photos&#x27; are deleted. Nothing is skipped for that name."
        in page
    )
    assert page.index("Keep the list") < page.index("Delete the list")
    assert site.go("POST", delete, {"token": token})[0].getheader("Location") == delete
    assert "old photos" in skip.load_folders(directory)
    assert site.go("POST", delete, {"token": token, "confirm": "yes"})[0].status == 303
    assert skip.load_folders(directory) == {"photos": ["new", "repeat", "old"]}


def test_address_change_messages_on_home_and_keeper(local_page, monkeypatch, clock):
    site = local_page
    keepers = [
        sender_store.Keeper("abcdef", "Alice", "", "", "", "", "", ""),
        sender_store.Keeper("012345", "Bob", "", "", "", "", "", ""),
    ]
    monkeypatch.setattr(sender_store, "load", lambda directory: keepers)
    directory = site.ctx.directory
    previous, current = "old.example.org:51820", "new.example.org:51821"
    address = folders.SenderAddress(directory, previous, now=clock)
    site.ctx.sender_address = address
    log_in(site)

    def home():
        return site.go("GET", "/")[1]

    def keeper():
        return site.go("GET", "/keeper/abcdef")[1]

    assert "new address" not in home() and "Keeper was off?" not in keeper()
    address = folders.SenderAddress(directory, current, now=clock)
    site.ctx.sender_address = address
    assert "Alice and Bob don&#x27;t have your new address yet." in home()
    assert 'href="/keepers">See Keepers' in home()
    assert "Doesn&#x27;t have the new address yet." in keeper()
    assert '<details class="ui-disclosure"><summary>Keeper was off?</summary>' in keeper()
    assert f"Add SENDER_ADDRESS={current}" in keeper()

    (key,) = hide_keys(home())
    fields = {"token": site.token(), "key": key, "back": "/"}
    assert site.go("POST", "/notices/hide", fields)[0].status == 303
    assert "don&#x27;t have your new address yet" not in home()
    assert "1 notice is hidden." in home()

    address.reply(keepers[0].id, current)
    assert "Bob doesn&#x27;t have your new address yet." in home()
    assert "Has the new address." in keeper()
    address.reply(keepers[1].id, current)
    clock.t += 3600
    assert "Every Keeper has your new address. You can now change your router or port." in home()

    site.restart()
    site.ctx.sender_address = folders.SenderAddress(directory, current, now=clock)
    first_shown = clock()
    site.ctx.now = lambda: first_shown + 86400 - 1
    assert "Every Keeper has your new address." in home()
    site.ctx.now = lambda: first_shown + 86400
    assert "Every Keeper has your new address." not in home()
    site.ctx.now = lambda: first_shown + 7 * 86400
    assert "Keeper was off?" not in keeper()
