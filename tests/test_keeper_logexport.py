import gzip
import json
import os
import stat
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from rbs.keeper import logexport, render, savedlog, start

KEY = "kP9xQ2mL7vR4tY8wZ1bN5cD3fG6hJ0sA-_uIoEeR"  # a made-up secret


@pytest.fixture
def box(tmp_path, monkeypatch, state):
    """A Keeper's folders in tmp_path and a fake backupctl."""
    zone = os.environ.get("TZ")
    root = tmp_path / "state"
    (root / "logs").mkdir(parents=True, mode=0o700, exist_ok=True)
    (root / "wg").mkdir(exist_ok=True)
    (root / "wg" / "private.key").write_text(KEY + "\n")
    names = tmp_path / "names.key"
    names.write_text("namesKeyNamesKeyNamesKeyNamesKeyNamesKey\n")
    monkeypatch.setattr(start, "NAMES_KEY", names)
    monkeypatch.setattr(logexport, "SWITCH_FILE", tmp_path / "switch.json")
    monkeypatch.setattr(logexport, "LOCK_FILE", tmp_path / "lock")
    monkeypatch.setattr(logexport, "_settle", lambda: None)  # not for the tests' own process
    monkeypatch.setattr(logexport, "read_config", lambda: (True, None))
    fake = tmp_path / "backupctl"
    fake.write_text(
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            import os, sys, time
            open({str(tmp_path / "args")!r}, "w").write(" ".join(sys.argv[1:]))
            open({str(tmp_path / "pid")!r}, "w").write(str(os.getpid()))
            mode = open({str(tmp_path / "mode")!r}).read()
            if mode == "sleep":
                time.sleep(60)
            if mode == "fail":
                sys.stderr.write("boom")
                sys.exit(3)
            sys.stdout.write(open({str(tmp_path / "export.txt")!r}).read())
            """
        )
    )
    fake.chmod(0o755)
    (tmp_path / "mode").write_text("ok")
    (tmp_path / "export.txt").write_text("2026-12-24 10:00:00 backup said hi\n")
    monkeypatch.setattr(render, "BACKUPCTL", str(fake))
    logexport.write_switch(lambda text: None)
    yield tmp_path
    if zone is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = zone
    time.tzset()


def job(box, word="24h", **options):
    out = box / "out"
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        code = logexport.logs_job(word, directory=box / "state", out_fd=fd, **options)
    finally:
        os.close(fd)
    data = out.read_bytes()
    line, _, rest = data.partition(b"\n")
    return code, json.loads(line), rest


def texts(head, rest):
    raw = gzip.decompress(rest)
    return raw[: head["keeper"]].decode(), raw[head["keeper"] :].decode()


def test_switch_values():
    for value in (None, "", "  ", "yes", "YES", "1", "true", "on", "y"):
        assert logexport.parse_switch(value) == (True, "")
    for value in ("no", "0", "false", "off", "n"):
        allowed, note = logexport.parse_switch(value)
        assert not allowed and "switched off" in note
    for value in ("maybe", "2", "nope"):
        allowed, note = logexport.parse_switch(value)
        assert not allowed and "not understood" in note


def test_the_switch_file_is_written_private_with_the_time_zone(box, monkeypatch):
    said = []
    monkeypatch.setenv("TZ", "Europe/Paris")
    monkeypatch.setenv("ALLOW_LOG_DOWNLOAD", "perhaps")
    assert logexport.write_switch(said.append) is False
    assert said and "not understood" in said[0]
    assert stat.S_IMODE(logexport.SWITCH_FILE.stat().st_mode) == 0o600
    with pytest.raises(logexport.Refusal) as caught:
        logexport.read_switch()
    assert caught.value.word == "logs_off"
    monkeypatch.delenv("ALLOW_LOG_DOWNLOAD")
    assert logexport.write_switch(said.append) is True
    assert logexport.read_switch() == "Europe/Paris"


@pytest.mark.parametrize(
    "content", [None, "", "not json", "[]", '{"format":1,"allow":"yes","tz":""}',
                '{"format":2,"allow":true,"tz":""}', '{"format":1,"allow":true,"tz":"a b;c"}',
                '{"format":1,"allow":true}'],
)  # fmt: skip
def test_a_missing_or_odd_switch_file_means_off(box, content):
    path = logexport.SWITCH_FILE
    path.unlink()
    if content is not None:
        path.write_text(content)
        path.chmod(0o600)
    code, head, _ = job(box)
    assert (code, head["result"]) == (1, "logs_off")


def test_a_switch_file_others_can_read_or_a_link_means_off(box):
    logexport.SWITCH_FILE.chmod(0o644)
    assert job(box)[1]["result"] == "logs_off"
    logexport.SWITCH_FILE.unlink()
    real = box / "real.json"
    real.write_text('{"format":1,"allow":true,"tz":""}')
    real.chmod(0o600)
    logexport.SWITCH_FILE.symlink_to(real)
    assert job(box)[1]["result"] == "logs_off"


def test_success_for_each_range_asks_the_backup_program_for_the_same_time(box):
    now = time.time()
    for word, seconds in (("24h", 86400), ("7d", 7 * 86400), ("all", None)):
        code, head, rest = job(box, word, clock=lambda: now)
        assert code == 0 and head["result"] == "logs" and head["format"] == 1
        assert head["size"] == len(rest)
        keeper, program = texts(head, rest)
        assert program == "2026-12-24 10:00:00 backup said hi\n"
        args = (box / "args").read_text()
        assert args.startswith("logs export --max-bytes 16777216")
        if seconds:
            assert args.endswith(f"--since {int(now - seconds)}")
        else:
            assert "--since" not in args
    assert len(head_line(box)) < 4096


def head_line(box):
    return (box / "out").read_bytes().partition(b"\n")[0]


def test_the_two_texts_have_their_secrets_removed_and_the_download_is_noted(box):
    savedlog.write(box / "state" / "logs", "2999-01-01 00:00:00 keeper: key " + KEY)
    savedlog.write(box / "state" / "logs", "2999-01-01 00:00:01 keeper: mail bob@example.org")
    (box / "export.txt").write_text(f"2999-01-01 00:00:00 backup key {KEY} {KEY[:20]}\n")
    code, head, rest = job(box, "all")
    keeper, program = texts(head, rest)
    assert code == 0
    assert KEY not in keeper + program and "bob@" not in keeper
    assert "a***@example.com" in keeper
    saved = savedlog.read_all(box / "state" / "logs")
    assert saved.endswith(" keeper: Your friend downloaded the logs (everything).\n")
    code, head, rest = job(box, "7d")
    assert " keeper: Your friend downloaded the logs (last 7 days)." in savedlog.read_all(
        box / "state" / "logs"
    )
    job(box, "24h")
    assert "(last 24 hours)" in savedlog.read_all(box / "state" / "logs")


def test_the_keeper_text_follows_the_saved_time_zone(box, monkeypatch):
    monkeypatch.setenv("TZ", "Pacific/Auckland")
    time.tzset()
    logexport.write_switch(lambda text: None)
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    local = lambda seconds: time.strftime(  # noqa: E731
        "%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 13 * 3600 - seconds)
    )
    (box / "state" / "logs" / "keeper.log").write_text(
        f"{local(30 * 3600)} keeper: too old\n{local(3600)} keeper: recent\n"
    )
    code, head, rest = job(box, "24h")
    keeper, _ = texts(head, rest)
    assert "recent" in keeper and "too old" not in keeper


def test_a_failing_note_does_not_break_the_download(box, monkeypatch):
    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr(savedlog, "write", broken)
    assert job(box)[0] == 0


def test_remote_access_off_is_its_own_answer(box, monkeypatch):
    monkeypatch.setattr(logexport, "read_config", lambda: (False, None))
    assert job(box)[:2] == (1, job(box)[1]) and job(box)[1]["result"] == "remote_off"


def test_a_second_download_at_once_is_busy(box):
    other = logexport.take_lock(logexport.LOCK_FILE)
    try:
        code, head, _ = job(box)
    finally:
        os.close(other)
    assert (code, head["result"]) == (1, "busy")
    assert job(box)[0] == 0  # free again


@pytest.mark.parametrize("what", ["settings", "backup", "secret file"])
def test_anything_that_goes_wrong_is_a_plain_refusal(box, monkeypatch, what):
    if what == "settings":
        monkeypatch.setattr(logexport, "read_config", lambda: 1 / 0)
    elif what == "backup":
        (box / "mode").write_text("fail")
    else:
        (box / "state" / "wg" / "private.key").chmod(0)
        if os.geteuid() == 0:
            pytest.skip("root reads everything")
    code, head, rest = job(box)
    assert code == 1 and head["result"] == "refused"
    assert set(head) == {"format", "result", "message"} and "boom" not in head["message"]
    assert rest == b""


def test_the_whole_job_and_the_child_stop_after_the_time_limit(box):
    (box / "mode").write_text("sleep")
    start_time = time.monotonic()
    code, head, _ = job(box, seconds=1.0, exit_now=lambda code: None)
    assert (code, head["result"]) == (1, "refused")
    assert time.monotonic() - start_time < 10
    pid = int((box / "pid").read_text())
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_the_watchdog_answers_and_ends_the_program(box, monkeypatch):
    exits = []
    monkeypatch.setattr(logexport, "build", lambda *args: time.sleep(5))
    code, head, _ = job(box, seconds=0.2, exit_now=exits.append)
    assert exits == [1] and head["result"] == "refused" and code in (0, 1)


def test_the_request_is_read_like_the_backup_program_does(box):
    read, write = os.pipe()
    os.write(write, b'{"action":"logs","range":"all"}')  # the pipe stays open: no wait for the end
    started = time.monotonic()
    data, value = logexport.read_request(read, seconds=5)
    assert value == {"action": "logs", "range": "all"} and time.monotonic() - started < 2
    os.close(write)
    os.close(read)
    read, write = os.pipe()
    os.write(write, b"x" * 20000)
    data, value = logexport.read_request(read, seconds=1)
    assert value is logexport._NOT_JSON and len(data) > logexport.REQUEST_LIMIT
    os.close(read)
    os.close(write)
    read, write = os.pipe()
    os.write(write, b'{"action"')
    data, value = logexport.read_request(read, seconds=0.2)
    assert data == b'{"action"' and value is logexport._NOT_JSON


@pytest.mark.parametrize(
    "request_text",
    [
        '{"action":"logs"}',
        '{"action":"logs","range":"1y"}',
        '{"action":"logs","range":["all"]}',
        '{"action":"logs","range":"all","extra":1}',
        '{"action":"logs","range":"all","since":"x"}',
    ],
)
def test_other_keys_or_ranges_are_refused_and_not_passed_on(box, request_text, capfdbinary):
    read, write = os.pipe()
    os.write(write, request_text.encode())
    os.close(write)
    assert logexport.run(read) == 1
    out = capfdbinary.readouterr().out
    assert json.loads(out)["result"] == "refused" and request_text.encode() not in out
    assert not (box / "args").exists()


def run_entry(box, data: bytes, *args):
    code = (
        "import sys, rbs.keeper.logexport as L;"
        f"from rbs.keeper import render; render.BACKUPCTL={str(box / 'fake2')!r};"
        f"raise SystemExit(L.entry(['remote-command', *{list(args)!r}]))"
    )
    return subprocess.run(
        [sys.executable, "-I", "-c", code], input=data, capture_output=True, timeout=60,
        cwd="/",
    )  # fmt: skip


@pytest.mark.parametrize(
    "data",
    [
        b'{"action":"run-missed"}',
        b"not json at all",
        b"",
        b'{"action":"email-save","password":"x"}\n',
        b"x" * 20000,
        b'{"action":"logs',
        b'{"action":"stop-approve","stop":"s-1"}{"action":"logs","range":"all"}',
        bytes(range(256)),
    ],
)
def test_everything_else_goes_to_the_backup_program_byte_for_byte(box, data):
    fake = box / "fake2"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import sys, os\n"
        "data = sys.stdin.buffer.read()\n"
        "sys.stdout.buffer.write(b'args=' + ' '.join(sys.argv[1:]).encode() + b'\\n' + data)\n"
        "sys.stderr.write('E')\n"
        "sys.exit(7)\n"
    )
    fake.chmod(0o755)
    done = run_entry(box, data)
    assert done.returncode == 7
    assert done.stdout == b"args=remote-command\n" + data
    assert done.stderr == b"E"


def test_extra_arguments_never_start_a_keeper_or_reach_the_backup_program(
    box, capfdbinary, monkeypatch
):
    monkeypatch.chdir(box)  # the command moves to "/": put the test's folder back afterwards
    assert logexport.entry(["remote-command", "extra"]) == 1
    assert json.loads(capfdbinary.readouterr().out)["result"] == "refused"
    assert not (box / "args").exists()


def test_main_dispatches_remote_command_first(monkeypatch):
    seen = []
    monkeypatch.setattr(logexport, "entry", lambda args: seen.append(args) or 5)
    monkeypatch.setattr(start, "start", lambda directory: pytest.fail("started a Keeper"))
    assert start.main(["remote-command"]) == 5
    assert start.main(["remote-command", "x"]) == 5
    assert seen == [["remote-command"], ["remote-command", "x"]]


def test_start_sshd_writes_the_switch_before_sshd(tmp_path, state, monkeypatch):
    order = []
    monkeypatch.setattr(render, "SUDOERS_FILE", str(tmp_path / "sudoers"))
    monkeypatch.setattr(render, "SSHD_CONFIG", str(tmp_path / "sshd_config"))
    monkeypatch.setattr(render, "AUTHORIZED_KEYS", str(tmp_path / "authorized_keys"))
    monkeypatch.setattr(logexport, "SWITCH_FILE", tmp_path / "switch.json")
    monkeypatch.setattr(start, "ensure_host_key", lambda: None)
    monkeypatch.setattr(start.proc, "run_quiet", lambda argv: (0, ""))
    monkeypatch.setattr(
        start, "run", lambda argv: order.append((argv[0], (tmp_path / "switch.json").exists()))
    )
    monkeypatch.setenv("ALLOW_LOG_DOWNLOAD", "no")
    start.start_sshd(state)
    assert order == [("/usr/sbin/sshd", True)]
    assert json.loads((tmp_path / "switch.json").read_text())["allow"] is False


@pytest.mark.parametrize("action,settled", [("logs", True), ("run-missed", False)])
def test_only_a_log_download_changes_priority_and_file_modes(box, monkeypatch, action, settled):
    calls = []
    monkeypatch.setattr(logexport, "_settle", lambda: calls.append("settled"))
    monkeypatch.setattr(logexport, "logs_job", lambda wanted: 0)
    monkeypatch.setattr(logexport, "forward", lambda data: None)
    read_end, write_end = os.pipe()
    fields = {"action": action, **({"range": "all"} if action == "logs" else {})}
    os.write(write_end, json.dumps(fields).encode())
    os.close(write_end)
    logexport.run(read_end)
    os.close(read_end)
    assert calls == (["settled"] if settled else [])


def test_the_time_limit_also_ends_an_answer_nobody_reads(box, monkeypatch):
    logexport.write_switch(lambda message: None)
    monkeypatch.setattr(logexport, "build", lambda *args: b"x" * 1_000_000)
    read_end, write_end = os.pipe()  # never read: the write stops when the pipe is full
    ended = threading.Event()
    threading.Thread(
        target=logexport.logs_job,
        args=("all",),
        kwargs={
            "directory": box,
            "seconds": 0.2,
            "out_fd": write_end,
            "exit_now": lambda code: ended.set(),
        },
        daemon=True,
    ).start()
    assert ended.wait(5)
    os.close(read_end)  # lets the stuck write end
