# ruff: noqa: F811
"""Files, skip-list changes, recovery and account routes."""

import re
from pathlib import Path

from test_web import PASSWORD, app, auth, clock, log_in, site  # noqa: F401 - fixtures
from test_web_part2 import site2  # noqa: F401 - fixture

from rbs.sender import folders, skip, web_p6, web_status
from rbs.sender import store as sender_store


def test_new_pages_require_a_login(site):
    for path in ("/files", "/skip/defaults", "/working", "/recovery", "/account"):
        response, _ = site.go("GET", path)
        assert response.status == 303 and response.getheader("Location") == "/"


def test_files_shows_folder_state_and_scan_warnings(site, monkeypatch):
    folder = folders.Folder("Photos <2026>", "encrypted")
    scan = folders.Scan(files=2, hidden=[".settings"])
    site.ctx.folders = lambda: (True, scan, folders.Record([folder]))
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
