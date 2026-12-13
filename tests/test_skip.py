# ruff: noqa: F811
import threading

import pytest
from test_web import app, auth, clock, log_in, site  # noqa: F401 - fixtures

from rbs import state as st
from rbs.sender import skip, start


def test_the_defaults_apply_when_nothing_was_saved(app):
    assert skip.load(app) == list(skip.DEFAULTS)
    assert "Thumbs.db" in skip.DEFAULTS and "*.tmp" in skip.DEFAULTS
    assert not any(p.lower().startswith(("/home", "/users")) for p in skip.DEFAULTS)


def test_blank_lines_notes_and_repeats_are_dropped():
    text = "# my notes\n\n  Thumbs.db  \r\n*.tmp\nThumbs.db\n\\#recycle\n"
    assert skip.parse(text) == ["Thumbs.db", "*.tmp", "\\#recycle"]
    assert skip.parse("") == []


def test_too_many_lines_a_long_line_and_control_characters_are_refused():
    assert len(skip.parse("\n".join(f"p{i}" for i in range(200)))) == 200
    with pytest.raises(st.StateError, match="too many"):
        skip.parse("\n".join(f"p{i}" for i in range(201)))
    assert skip.parse("x" * 200) == ["x" * 200]
    with pytest.raises(st.StateError, match="Line 2 is too long"):
        skip.parse("ok\n" + "x" * 201)
    for bad in ("a\x00b", "a\tb", "a\x1bb", "a\x7fb", "a\u2028b"):
        with pytest.raises(st.StateError, match="Line 1 has a character"):
            skip.parse(bad)


@pytest.mark.parametrize("char", list("()[]{}+|^\\"))
def test_regex_characters_are_refused(char):
    with pytest.raises(st.StateError) as error:
        skip.parse(f"ok\na{char}b^")
    assert str(error.value) == f"Line 2 has a character that cannot be used here: {char}"


def test_supported_patterns_and_defaults_are_accepted():
    patterns = [r"\#recycle", "$RECYCLE.BIN", "~$*", "*.tmp", "?.txt"]
    assert skip.parse("\n".join(patterns)) == patterns
    assert skip.parse("\n".join(skip.DEFAULTS)) == list(skip.DEFAULTS)


def test_a_saved_list_replaces_the_defaults_and_reset_brings_them_back(app):
    assert skip.save(app, "*.bak\n") == ["*.bak"]
    assert skip.load(app) == ["*.bak"]
    assert oct((app / skip.FILE).stat().st_mode & 0o777) == "0o600"
    skip.save(app, "")
    assert skip.load(app) == []
    skip.reset(app)
    assert skip.load(app) == list(skip.DEFAULTS)


def test_a_pattern_is_only_ever_a_line_in_a_file_never_an_option(tmp_path):
    hostile = ["-config=/etc/passwd", "--exclude /x", "a b -fg", "$(id)"]
    path = tmp_path / "exclude.txt"
    options = skip.mount_options(hostile, path)
    assert options == ["-exclude-from", str(path)]
    assert path.read_text().splitlines() == [
        "-config=/etc/passwd", "--exclude /x", "a b -fg", "\\$(id)"
    ]  # fmt: skip
    assert skip.mount_options([], path) == [] and not path.exists()


def test_a_dollar_is_escaped_once():
    assert skip.exclude_text(["$RECYCLE.BIN", "~$*", "\\$ok"]) == "\\$RECYCLE.BIN\n~\\$*\n\\$ok\n"


def test_the_view_is_mounted_with_the_exclude_file(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(start, "ensure_reader", lambda: (1, 2))
    monkeypatch.setattr(start.render, "ENC_DIR", str(tmp_path / "enc"))
    monkeypatch.setattr(start.web_stops, "SOCKET", tmp_path / "ctl.sock")
    monkeypatch.setattr(skip, "EXCLUDE_FILE", tmp_path / "x.txt")
    monkeypatch.setattr(start.os.path, "ismount", lambda p: True)
    monkeypatch.setattr(start.subprocess, "Popen", lambda cmd, **k: seen.append(cmd) or object())
    start.mount_view(tmp_path, ["*.tmp"])
    cmd = seen[0]
    assert cmd[cmd.index("-exclude-from") + 1] == str(tmp_path / "x.txt")
    assert cmd[-2:] == ["/data", str(tmp_path / "enc")]
    start.mount_view(tmp_path, [])
    assert "-exclude-from" not in seen[1]


def test_files_open_reads_the_samba_report():
    class Out:
        def __init__(self, text, rc=0):
            self.stdout, self.returncode = text, rc

    def run(text, rc=0):
        return lambda *a, **k: Out(text, rc)

    quiet = 'not initialised\n{"timestamp": "now", "version": "4"}\n'
    assert not skip.files_open(run(quiet))
    assert skip.files_open(run('{"open_files": {"1": {}}}'))
    assert skip.files_open(run("", 1)) and skip.files_open(run("garbage {"))

    def broken(*a, **k):
        raise OSError("no smbstatus")

    assert skip.files_open(broken)


class FakeStarter:
    def __init__(self, pending):
        self.pending, self.remounts = pending, 0
        self.skip_wake = threading.Event()

    def skip_pending(self):
        return self.pending

    def remount(self):
        self.remounts += 1
        self.pending = False


def run_watch(starter, busy, clock, rounds, running=lambda: False):
    stop = threading.Event()
    calls = iter(range(rounds))

    class Wake(threading.Event):
        def wait(self, timeout=None):
            if next(calls, None) is None:
                stop.set()
            return False

    starter.skip_wake = Wake()
    start.watch_skip(starter, stop, busy=busy, clock=clock, backups_running=running)


def test_a_change_waits_while_files_are_open_then_applies(monkeypatch):
    monkeypatch.setenv("RBS_TEST_SKIP_SECONDS", "1")
    starter, now, open_files = FakeStarter(True), [0.0], [True]
    ticks = []

    def clock():
        ticks.append(1)
        return now[0]

    def busy():
        if len(ticks) > 6:
            open_files[0] = False
        return open_files[0]

    run_watch(starter, busy, clock, 5)
    assert starter.remounts == 1


@pytest.mark.parametrize("still_open", [True, False])
def test_a_change_applies_at_the_deadline_and_logs_only_if_files_are_open(monkeypatch, still_open):
    starter, now = FakeStarter(True), [0.0]
    messages = []
    monkeypatch.setattr(start, "log", messages.append)

    def clock():
        now[0] += start.SKIP_MAX_WAIT_SECONDS / 2
        return now[0]

    run_watch(starter, lambda: now[0] < start.SKIP_MAX_WAIT_SECONDS * 1.5 or still_open, clock, 4)
    assert starter.remounts == 1
    assert messages == (
        [
            "A Keeper had files open for 3 hours with no backup running, "
            "so the new list of files to skip is applied now; a copy using those "
            "files at this moment may need to run again."
        ]
        if still_open
        else []
    )


def test_a_running_backup_is_waited_for_past_three_hours_but_not_past_24(monkeypatch):
    starter, now = FakeStarter(True), [0.0]
    messages = []
    monkeypatch.setattr(start, "log", messages.append)

    def clock():
        now[0] += 3600
        return now[0]

    run_watch(starter, lambda: False, clock, 40, lambda: True)
    assert starter.remounts == 1
    assert now[0] >= 24 * 3600  # it did not apply earlier than 24 hours
    assert len(messages) == 1 and "24 hours" in messages[0] and "run again" in messages[0]


def test_a_running_backup_is_waited_for_past_three_hours(monkeypatch):
    starter, now = FakeStarter(True), [0.0]
    looks = []

    def clock():
        now[0] += start.SKIP_MAX_WAIT_SECONDS / 2
        return now[0]

    def still_running():
        looks.append(1)
        return len(looks) <= 5

    run_watch(starter, lambda: False, clock, 12, still_running)
    assert len(looks) == 6 and starter.remounts == 1  # applied once the backup was over


def test_with_nothing_running_and_no_files_open_it_applies_at_once():
    starter = FakeStarter(True)
    run_watch(starter, lambda: False, lambda: 0.0, 2, lambda: False)
    assert starter.remounts == 1


def test_a_running_backup_holds_it_back_even_with_no_files_open():
    starter = FakeStarter(True)
    run_watch(starter, lambda: False, lambda: 0.0, 3, lambda: True)
    assert starter.remounts == 0


def test_nothing_is_done_when_the_list_is_applied():
    starter = FakeStarter(False)
    run_watch(starter, lambda: pytest.fail("not asked"), lambda: 0.0, 2)
    assert starter.remounts == 0


def test_pending_means_the_open_view_has_another_list(app):
    starter = start.Starter(app, start.store.Network.parse(None, None))
    assert not starter.skip_pending()  # nothing is open yet
    starter.ready.set()
    starter.applied = skip.effective(app)
    assert not starter.skip_pending()
    skip.save(app, "*.bak")
    assert starter.skip_pending()
    starter.applied = ["*.bak"]
    assert not starter.skip_pending()


def test_the_page_shows_saves_waits_and_resets(site):
    log_in(site)
    reply, text = site.go("GET", "/skip")
    token = site.token("/skip")
    assert reply.status == 200 and "Thumbs.db" in text and "\\#recycle" in text
    assert "look deleted to the Keepers, so a safety stop may ask you to approve." in text
    assert "Restore the defaults" in text and "Waiting to apply" not in text
    changed = []
    site.ctx.skip_changed = lambda: changed.append(1)
    site.ctx.skip_pending = lambda: True
    reply, text = site.go("POST", "/skip", {"skip": "*.bak\n# x\n", "token": token})
    assert reply.status == 303 and reply.getheader("Location") == "/working"
    reply, text = site.go("GET", "/working")
    assert reply.status == 200 and "Waiting to apply" in text
    assert changed and skip.load(site.ctx.directory) == ["*.bak"]
    reply, _ = site.go("POST", "/skip/defaults", {"token": token, "confirm": "yes"})
    assert reply.status == 303 and reply.getheader("Location") == "/working?done=defaults"
    site.ctx.skip_pending = lambda: False
    reply, _ = site.go("GET", "/working?done=defaults")
    assert reply.status == 303
    reply, text = site.go("GET", reply.getheader("Location"))
    assert reply.status == 200 and "The defaults are back." in text
    assert skip.load(site.ctx.directory) == list(skip.DEFAULTS)


def test_a_bad_list_is_refused_and_kept_on_screen(site):
    log_in(site)
    token = site.token("/skip")
    reply, text = site.go("POST", "/skip", {"skip": "ok\nbad\x01line", "token": token})
    assert reply.status == 400 and "Line 2 has a character" in text and "ok" in text
    assert skip.load(site.ctx.directory) == list(skip.DEFAULTS)
    skip.save(site.ctx.directory, "*.bak")
    reply, text = site.go("POST", "/skip", {"skip": "ok\nzzz|b", "token": token})
    assert reply.status == 400
    assert "Line 2 has a character that cannot be used here: |" in text
    assert "zzz|b" in text and skip.load(site.ctx.directory) == ["*.bak"]
    big = "\n".join(f"{i:0200d}" for i in range(200))
    assert site.go("POST", "/skip", {"skip": big, "token": token})[0].status == 303
    assert site.go("POST", "/skip", {"skip": "x", "token": "bad"})[0].status == 403


def test_a_remount_stops_samba_then_the_view_and_opens_both_again(app, monkeypatch):
    calls = []
    monkeypatch.setattr(start, "log", lambda m: None)
    monkeypatch.setattr(start, "stop_child", lambda child, wait: calls.append(f"stop {child}"))
    monkeypatch.setattr(start, "stop_samba", lambda child, wait: calls.append(f"stop {child}"))
    monkeypatch.setattr(start, "run", lambda cmd, check=True: calls.append(cmd[0:3]))
    monkeypatch.setattr(start.os.path, "ismount", lambda p: False)
    monkeypatch.setattr(
        start, "mount_view", lambda d, patterns: calls.append(f"mount {patterns}") or "view2"
    )
    monkeypatch.setattr(start, "start_smbd", lambda: calls.append("smbd") or "smbd2")
    starter = start.Starter(app, start.store.Network.parse(None, None))
    starter.view, starter.smbd = "view1", "smbd1"
    starter.after_remount = lambda: calls.append("scan")
    skip.save(app, "*.bak")
    starter.remount()
    assert calls == [
        "stop smbd1",
        ["fusermount3", "-u", "/enc"],
        "stop view1",
        "mount ['*.bak']",
        "smbd",
        "scan",
    ]
    assert (starter.view, starter.smbd, starter.applied) == ("view2", "smbd2", ["*.bak"])


def test_samba_runs_in_its_own_session_so_stopping_it_cannot_stop_the_sender(monkeypatch):
    seen = {}
    monkeypatch.setattr(start.subprocess, "Popen", lambda args, **kw: seen.update(kw) or "smbd")
    assert start.start_smbd() == "smbd"
    assert seen.get("start_new_session") is True


def test_folder_lists_are_saved_and_only_apply_inside_the_named_folder(app):
    assert skip.load_folders(app) == {}
    assert skip.effective(app) == skip.exclude_text(list(skip.DEFAULTS)).splitlines()
    name = " a+b|c^d$*[1](x){y}\\ #!- "
    assert skip.save_folder(app, name, "*.tmp\ncache/\n/at-root\ninner/$file\n\\#junk") == [
        "*.tmp",
        "cache/",
        "/at-root",
        "inner/$file",
        r"\#junk",
    ]
    assert (app / skip.FOLDERS_FILE).stat().st_mode & 0o777 == 0o600
    prefix = r"/ a\+b\|c\^d\$\*\[1\]\(x\)\{y\}\\ #!- /"
    assert skip.effective(app)[len(skip.DEFAULTS) :] == [
        prefix + line
        for line in (r"**/*.tmp", "**/cache/", "at-root", r"inner/\$file", r"**/\#junk")
    ]


def test_unsupported_folder_lists_are_retained_without_applying_them(app):
    assert not skip.folder_name_supported("q?")
    saved = b'{"format":1,"folders":{"q?":["old"],"Photos":["keep"]}}'
    (app / skip.FOLDERS_FILE).write_bytes(saved)
    with pytest.raises(st.StateError) as error:
        skip.save_folder(app, "q?", "new")
    assert str(error.value) == skip.UNSUPPORTED_NAME
    assert (app / skip.FOLDERS_FILE).read_bytes() == saved
    assert skip.effective(app) == skip.exclude_text(list(skip.DEFAULTS)).splitlines() + [
        "/Photos/**/keep"
    ]


@pytest.mark.parametrize("line", ["*", "**", "/", "**/*"])
def test_whole_folder_patterns_require_turning_off_the_check(app, monkeypatch, line):
    with pytest.raises(st.StateError) as error:
        skip.save_folder(app, "Photos", line)
    assert str(error.value) == (
        "This would skip the whole folder. To stop backing up a folder, "
        "move it out of the shared folders."
    )
    monkeypatch.setattr(skip, "REFUSE_WHOLE_FOLDER", False)
    assert skip.save_folder(app, "Photos", line) == [line]


def test_folder_lines_cannot_undo_a_shared_line(app):
    skip.save(app, "Photos\n!keep")
    with pytest.raises(st.StateError, match="cannot start with !"):
        skip.save_folder(app, "Photos", " !keep ")
    skip.save_folder(app, "Photos", "skip")
    assert skip.effective(app) == ["Photos", "!keep", "/Photos/**/skip"]
    skip.reset(app)
    assert skip.load_folders(app) == {"Photos": ["skip"]}


def numbered(count):
    return "\n".join(f"line{i}" for i in range(count))


def test_each_save_and_reset_checks_the_combined_limit(app):
    skip.save(app, "")
    for number in range(5):
        skip.save_folder(app, f"folder{number}", numbered(200))
    assert len(skip.effective(app)) == 1000
    with pytest.raises(st.StateError, match="1,000"):
        skip.save_folder(app, "another", "one")
    with pytest.raises(st.StateError, match="1,000"):
        skip.save(app, "one")
    with pytest.raises(st.StateError, match="1,000"):
        skip.reset(app)
    with pytest.raises(st.StateError, match="at most 200"):
        skip.save_folder(app, "folder0", numbered(201))
    assert skip.load(app) == []
    assert len(skip.effective(app)) == 1000


@pytest.mark.parametrize(
    "contents",
    [
        b"\xff",
        b"{",
        b'{"format":true,"folders":{}}',
        b'{"format":1,"folders":{"x":[],"x":["a"]}}',
        b'{"format":1,"folders":{"x":"abc"}}',
        b'{"format":1,"folders":{"x":[1]}}',
        b'{"format":1,"folders":{"x":["a\\nb"]}}',
        b'{"format":1,"folders":{"x":["!a"]}}',
        b'{"format":1,"folders":{"../x":["a"]}}',
        b'{"format":1,"folders":{"x":["\\ud800"]}}',
    ],
)
def test_damaged_folder_files_are_never_read_as_empty(app, contents):
    (app / skip.FOLDERS_FILE).write_bytes(contents)
    assert skip.folder_problem(app) == skip.FOLDER_PROBLEM
    with pytest.raises(st.StateError, match=skip.FOLDER_PROBLEM):
        skip.effective(app)
    with pytest.raises(st.StateError, match=skip.FOLDER_PROBLEM):
        skip.save(app, "one")
    assert (app / skip.FOLDERS_FILE).read_bytes() == contents


def test_over_limit_file_keeps_the_applied_list(app, monkeypatch):
    skip.save_folder(app, "Photos", "old")
    applied = skip.effective(app)
    skip.record_applied(app, applied)
    starter = start.Starter(app, start.store.Network.parse(None, None))
    starter.ready.set()
    starter.applied = applied
    monkeypatch.setattr(skip, "MAX_TOTAL", len(skip.DEFAULTS))
    assert "1,000" in skip.folder_problem(app)
    assert not starter.skip_pending()
    monkeypatch.setattr(start, "stop_child", lambda *args: pytest.fail("The view was stopped"))
    with pytest.raises(st.StateError, match="1,000"):
        starter.remount()
    assert start._startup_patterns(app) == applied


def test_restart_applies_saved_master_and_folder_lists(app, monkeypatch):
    skip.save(app, "*.old")
    skip.save_folder(app, "Photos", "old")
    skip.record_applied(app, skip.effective(app))
    skip.save(app, "*.bak")
    skip.save_folder(app, "Photos", "new")
    mounted = []
    monkeypatch.setattr(start.keyid, "compute", lambda directory: "id")
    monkeypatch.setattr(start.keyid, "save", lambda current: None)
    monkeypatch.setattr(start, "record_key_ids", lambda directory, current: [])
    monkeypatch.setattr(start, "mount_view", lambda directory, patterns: mounted.append(patterns))
    restarted = start.Starter(app, start.store.Network.parse(None, None))
    restarted.prepare()
    restarted.ready.set()
    assert mounted == [["*.bak", "/Photos/**/new"]]
    assert restarted.applied == mounted[0]
    assert not restarted.skip_pending()


def test_orphan_ids_move_merge_and_delete(app, tmp_path, monkeypatch):
    from rbs import folderlist as fl
    from rbs.sender import folders, render

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(render, "DATA_DIR", str(data))
    record = folders.Record(
        [folders.Folder("New", "new")], [folders.Gone("Old", "old", "now", "New")]
    )
    folders.save_record(app, record)
    skip.save_folder(app, "Old", "same\nfrom-old")
    skip.save_folder(app, "New", "from-new\nsame")
    skip.save_folder(app, "Forgotten", "skip")
    old_id = fl.job_id("old")
    other_id = fl.job_id("Forgotten")
    assert skip.orphan_lists(app) == {old_id: "Old", other_id: "Forgotten"}
    assert "/Old/**/from-old" in skip.effective(app)
    (data / "Old").mkdir()
    assert skip.orphan_lists(app) == {other_id: "Forgotten"}
    (data / "Old").rmdir()
    with pytest.raises(st.StateError, match="folder to move it to"):
        skip.move_folder(app, old_id, "New")
    skip.move_folder(app, old_id, fl.job_id("new"))
    assert skip.load_folders(app)["New"] == ["from-new", "same", "from-old"]
    assert "Old" not in skip.load_folders(app)
    skip.delete_orphan(app, other_id)
    assert skip.orphan_lists(app) == {}
    with pytest.raises(st.StateError, match="missing folder"):
        skip.delete_orphan(app, fl.job_id("new"))


def test_merge_refuses_more_than_200_distinct_lines(app):
    from rbs import folderlist as fl
    from rbs.sender import folders

    folders.save_record(app, folders.Record([folders.Folder("New", "new")]))
    skip.save_folder(app, "Old", "one")
    skip.save_folder(app, "New", numbered(200))
    before = (app / skip.FOLDERS_FILE).read_bytes()
    with pytest.raises(st.StateError, match="at most 200"):
        skip.move_folder(app, fl.job_id("Old"), fl.job_id("new"))
    assert (app / skip.FOLDERS_FILE).read_bytes() == before
