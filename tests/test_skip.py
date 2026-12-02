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
    starter.applied = list(skip.DEFAULTS)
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
