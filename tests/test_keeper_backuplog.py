import os
import re
import signal
import sys

import pytest

from rbs import state as st
from rbs.keeper import backuplog, start

ID = "f-fd275d70bf"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def write_config(path, names):
    jobs = "".join(f"  {k}:\n    display_name: {v}\n" for k, v in names.items())
    path.write_text(f"jobs:\n{jobs}", encoding="utf-8")


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "config.yaml"
    write_config(path, {ID: "photos"})
    return path


@pytest.fixture
def rewriter(config):
    return backuplog.Rewriter(backuplog.FolderNames(config))


def said(rewriter, *lines):
    return [rewriter.rewrite(line + "\n") for line in lines]


# --- the line rewriter ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "container: started; finishing any run that was cut short",
        "names-endpoint listening on 10.254.0.2:8091",
        f"heal-sources: {ID}: ok",
        "no interrupted run to resume.",
        "container: resume finished",
        "backup run:",
        "",
        "   ",
        "  Switches off after this run: no (this copy runs in a container and never powers off)",
    ],
)
def test_routine_lines_are_hidden(rewriter, line):
    assert rewriter.rewrite(line + "\n") is None


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("container: starting the scheduled backup", "Starting the scheduled backup."),
        ("container: scheduled backup finished", "The scheduled backup finished."),
        ("container: catch-up backup finished", "The catch-up backup finished."),
        ("container: requested backup finished", "The requested backup finished."),
        (
            "container: scheduled backup ended with problems (exit 1); "
            "it is tried again at the next scheduled time",
            "The scheduled backup ended with problems (exit 1); "
            "it is tried again at the next scheduled time.",
        ),
        (
            "container: retry: another backup was already running; nothing to do",
            "The retry did not run: another backup was already running.",
        ),
        (
            "container: a scheduled backup was missed while stopped; running it now",
            "A scheduled backup was missed while stopped; running it now.",
        ),
        (
            "container: backing up what was missed or failed, as asked",
            "Backing up what was missed or failed, as asked.",
        ),
        ("container: the schedule changed", "Backup program: The schedule changed."),
        (
            "container: could not start retry: No such file",
            "Backup program: Could not start retry: No such file.",
        ),
    ],
)
def test_container_lines_are_said_in_plain_words(rewriter, line, expected):
    assert rewriter.rewrite(line) == expected


def test_a_result_line_names_the_folder(rewriter):
    out = said(rewriter, "backup run:", f"  {ID}   backed up", "", "  other-thing   x")
    assert out[1] == "Folder 'photos': backed up."
    # after the blank line the results are over, so a similar line is left alone
    assert out[3] == "Backup program says:   other-thing   x"


def test_result_words_keep_their_text(rewriter):
    out = said(rewriter, "backup run:", f"  {ID}   skipped: not enough space")
    assert out[1] == "Folder 'photos': skipped: not enough space."


def test_an_unknown_id_is_shown_as_it_is(rewriter):
    out = said(rewriter, "backup run:", "  f-0000000000   first backup done")
    assert out[1] == "Folder f-0000000000: first backup done."


def test_a_result_line_outside_the_results_is_unchanged(rewriter):
    assert rewriter.rewrite(f"  {ID}   backed up") == f"Backup program says:   {ID}   backed up"


def test_the_share_check_names_the_folder(rewriter):
    line = f"heal-sources: {ID}: STILL UNHEALTHY (the share is not mounted)"
    assert rewriter.rewrite(line) == (
        "Folder 'photos': the share check says still unhealthy (the share is not mounted)."
    )
    assert rewriter.rewrite("heal-sources: config not usable: bad file") == (
        "Backup program says: heal-sources: config not usable: bad file"
    )


def test_the_space_line_with_a_limit_is_in_gb(rewriter):
    line = (
        "  backup space, your limit: 363.4 GiB left of your 372.5 GiB limit (97.5%)"
        "   37.3 GiB always kept free"
    )
    assert rewriter.rewrite(line) == (
        "Backup space: 390.2 GB left of the 400 GB limit. 40.1 GB is always kept free."
    )


def test_the_space_line_without_a_limit(rewriter):
    line = "  free space: 12.3 GiB of 100.0 GiB (12.3%)   512.0 MiB always kept free"
    assert rewriter.rewrite(line) == (
        "Backup disk space: 13.2 GB free of 107.4 GB. 0.5 GB is always kept free."
    )


def test_a_space_line_that_does_not_match_is_unchanged(rewriter):
    line = "  backup space, your limit: lots left of your limit"
    assert rewriter.rewrite(line) == f"Backup program says: {line}"


@pytest.mark.parametrize(
    "line",
    [
        "Traceback (most recent call last):",
        "WARNING: the disk is nearly full",
        "  safety stops (see sudo backupctl incidents)",
    ],
)
def test_other_lines_are_shown_unchanged_and_errors_are_kept(rewriter, line):
    out = rewriter.rewrite(line)
    assert out is not None and out.endswith(line.strip())
    assert out.startswith("Backup program")


def test_helper_program_routine_lines_stay_hidden(rewriter):
    assert rewriter.rewrite("smbd version 4.22.11 started.") is None


# --- the folder names ---------------------------------------------------------------------


def test_names_are_read_again_for_an_unknown_id_at_most_once_a_minute(config):
    clock = Clock()
    names = backuplog.FolderNames(config, clock)
    assert names.name(ID) == "'photos'"
    write_config(config, {ID: "photos", "f-1": "docs"})
    assert names.name("f-1") == "f-1"  # looked at less than a minute ago
    clock.now += 61
    assert names.name("f-1") == "'docs'"
    write_config(config, {ID: "pictures", "f-1": "docs"})
    assert names.name(ID) == "'photos'"  # known ids are not read again


def test_a_missing_or_broken_file_keeps_the_names_and_never_fails(config):
    clock = Clock()
    names = backuplog.FolderNames(config, clock)
    assert names.name(ID) == "'photos'"
    config.write_text(": : not yaml [", encoding="utf-8")
    clock.now += 61
    assert names.name("f-2") == "f-2"
    assert names.name(ID) == "'photos'"
    config.unlink()
    clock.now += 61
    assert names.name("f-2") == "f-2"


def test_a_job_without_a_display_name_is_shown_by_id(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("jobs:\n  f-9:\n    enabled: true\n", encoding="utf-8")
    assert backuplog.FolderNames(path).name("f-9") == "f-9"


# --- running the program ------------------------------------------------------------------


def child(code):
    return [sys.executable, "-c", code]


def run_child(code, **kwargs):
    lines = []
    rewriter = backuplog.Rewriter(backuplog.FolderNames(kwargs.pop("config", None) or "/nope"))
    kwargs.setdefault("say", lines.append)
    return backuplog.run(child(code), rewriter=rewriter, **kwargs), lines


def test_the_exit_code_is_passed_on_and_every_last_line_is_kept():
    code = (
        "import sys\nfor i in range(300): print('line', i)\n"
        "print('last', file=sys.stderr)\nsys.exit(3)"
    )
    rc, lines = run_child(code)
    assert rc == 3
    assert len(lines) == 301
    assert lines[0] == "Backup program says: line 0"
    assert lines[-1] == "Backup program says: last"


def test_output_is_relayed_while_the_program_still_runs():
    lines = []
    code = "import time\nprint('first', flush=True)\ntime.sleep(0.3)\nprint('second')"
    rc, _ = run_child(code, say=lines.append)
    assert rc == 0
    assert lines == ["Backup program says: first", "Backup program says: second"]


def test_a_stop_signal_is_passed_to_the_program_which_is_waited_for():
    code = (
        "import signal, sys, time\n"
        "signal.signal(signal.SIGTERM, lambda *a: (time.sleep(0.3), print('stopped cleanly'),"
        " sys.exit(0)))\n"
        "print('ready', flush=True)\n"
        "time.sleep(30)"
    )
    sent = []

    def say(message):
        if message.endswith("ready") and not sent:
            sent.append(1)
            os.kill(os.getpid(), signal.SIGTERM)  # as docker stop does, via tini
        sent.append(message)

    before = signal.getsignal(signal.SIGTERM)
    rc, _ = run_child(code, say=say)
    assert rc == 0
    assert sent[-1] == "Backup program says: stopped cleanly"  # waited for, last line kept
    assert signal.getsignal(signal.SIGTERM) == before


def test_a_program_ended_by_a_signal_gives_128_plus_the_signal():
    rc, _ = run_child("import os, signal\nos.kill(os.getpid(), signal.SIGKILL)")
    assert rc == 128 + signal.SIGKILL


def test_a_failing_log_never_stops_the_program():
    count = []

    def say(message):
        count.append(message)
        raise BrokenPipeError

    code = "for i in range(20000): print('x' * 100)\nprint('done')"
    rc, _ = run_child(code, say=say)
    assert rc == 0
    assert len(count) >= 20000  # it kept reading to the end, so the program was never blocked


def test_the_program_runs_unbuffered():
    rc, lines = run_child("import os\nprint(os.environ['PYTHONUNBUFFERED'])")
    assert lines == ["Backup program says: 1"]


# --- the size limit -----------------------------------------------------------------------


def limit_file(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("text", "limit"),
    [
        ("storage:\n  limit: 400GB\n", "400GB"),
        ("storage:\n  minimum_free: 1GB\n", "none"),
    ],
)
def test_the_limit_is_left_alone_when_it_is_the_same(tmp_path, text, limit):
    runner = lambda cmd: pytest.fail("called")  # noqa: E731
    assert not start.ensure_limit(limit, runner, limit_file(tmp_path, text))


@pytest.mark.parametrize(
    ("text", "limit", "line"),
    [
        ("storage:\n  limit: 300GB\n", "400GB", "Backups may use up to 400 GB."),
        ("storage:\n  minimum_free: 1GB\n", "400GB", "Backups may use up to 400 GB."),
        (
            "storage:\n  limit: 300GB\n",
            "none",
            "Backups may use all free space (no limit set).",
        ),
    ],
)
def test_a_changed_limit_is_set_once_and_logged(tmp_path, capsys, text, limit, line):
    calls = []
    runner = lambda cmd: calls.append(cmd) or (0, "The backup limit is now x.")  # noqa: E731
    assert start.ensure_limit(limit, runner, limit_file(tmp_path, text))
    assert calls == [["backupctl", "storage", "set-limit", limit]]
    out = re.sub(r"(?m)^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ", "", capsys.readouterr().out)
    assert out == f"keeper: {line}\n"


def test_an_unreadable_file_sets_the_limit_again(tmp_path):
    calls = []
    runner = lambda cmd: calls.append(cmd) or (0, "")  # noqa: E731
    assert start.ensure_limit("400GB", runner, tmp_path / "missing.yaml")
    assert len(calls) == 1


def test_a_failure_to_set_the_limit_stops_the_start(tmp_path, capsys):
    runner = lambda cmd: (1, "The backup limit was not changed.\nmore")  # noqa: E731
    path = limit_file(tmp_path, "storage: {}\n")
    with pytest.raises(st.StateError, match=r"backupctl, exit 1\)\. It said: The backup limit"):
        start.ensure_limit("400GB", runner, path)
    assert "Backups may use" not in capsys.readouterr().out


def levels_file(tmp_path, warning, critical):
    return limit_file(
        tmp_path,
        f"storage:\n  warning_free_percent: {warning}\n  critical_free_percent: {critical}\n",
    )


@pytest.mark.parametrize(("warning", "critical"), [(20, 10), (20.0, 10.0)])
def test_old_space_levels_are_changed_once_and_logged(tmp_path, capsys, warning, critical):
    path = levels_file(tmp_path, warning, critical)
    calls = []
    runner = lambda cmd: calls.append(cmd) or (0, "")  # noqa: E731
    assert start.ensure_space_levels(tmp_path, runner, path)
    assert (tmp_path / "space-levels-10-5").read_bytes() == b""
    assert not start.ensure_space_levels(tmp_path, runner, path)
    assert calls == [["backupctl", "storage", "set-levels", "--warning", "10", "--critical", "5"]]
    out = re.sub(r"(?m)^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ", "", capsys.readouterr().out)
    assert out == "keeper: Free-space warning now at 10% left, and 5% is kept free.\n"


@pytest.mark.parametrize(("warning", "critical"), [(30, 15), (10, 5)])
def test_other_space_levels_are_left_alone(tmp_path, warning, critical):
    path = levels_file(tmp_path, warning, critical)
    runner = lambda cmd: pytest.fail("called")  # noqa: E731
    assert not start.ensure_space_levels(tmp_path, runner, path)
    assert (tmp_path / "space-levels-10-5").is_file()


def test_missing_config_leaves_space_levels_for_next_start(tmp_path):
    runner = lambda cmd: pytest.fail("called")  # noqa: E731
    assert not start.ensure_space_levels(tmp_path, runner, tmp_path / "missing.yaml")
    assert not (tmp_path / "space-levels-10-5").exists()


def test_a_failure_to_set_space_levels_stops_the_start(tmp_path, capsys):
    runner = lambda cmd: (1, "The levels were not changed.\nmore")  # noqa: E731
    path = levels_file(tmp_path, 20, 10)
    with pytest.raises(st.StateError, match=r"backupctl, exit 1\)\. It said: The levels"):
        start.ensure_space_levels(tmp_path, runner, path)
    assert not (tmp_path / "space-levels-10-5").exists()
    assert "Free-space warning" not in capsys.readouterr().out
