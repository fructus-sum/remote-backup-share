# ruff: noqa: F811
"""Downloading a Keeper's logs from the Sender: the reader, the text, the pages."""

import gzip
import io
import json
import re
import sys
import threading
import zipfile
from html import unescape
from types import SimpleNamespace

import pytest
from test_sender_commands import ad_hoc_handler, command_page, keeper_at  # noqa: F401
from test_web import app, auth, clock  # noqa: F401 - fixtures

from rbs.keeper import logexport
from rbs.sender import commands, pairing, web, web_logs, web_status

REQUEST = b'{"action":"logs","range":"24h"}\n'


def head(**fields):
    return json.dumps({"format": 1, **fields}, separators=(",", ":")).encode() + b"\n"


def good(first=b"keeper line\n", second=b"program line\n", **over):
    packed = gzip.compress(first + second, mtime=0)
    fields = {
        "result": "logs",
        "size": len(packed),
        "keeper": len(first),
        "program": len(second),
        **over,
    }
    return head(**fields) + packed


def run_reader(tmp_path, output, code=0, *, seconds=20, sleep=0.0):
    data = tmp_path / "data"
    data.write_bytes(output)
    script = (
        "import sys,time\n"
        f"sys.stdin.buffer.read()\ntime.sleep({sleep})\n"
        f"sys.stdout.buffer.write(open({str(data)!r},'rb').read())\nsys.stdout.flush()\n"
        f"sys.exit({code})\n"
    )
    return commands.read_logs([sys.executable, "-c", script], REQUEST, seconds)


def test_reader_accepts_the_real_keeper_answer(tmp_path):
    keeper, program = "Keeper line é\n", "Program line\n"
    output = logexport.answer(keeper, program)
    assert run_reader(tmp_path, output) == (
        "ok",
        keeper.encode(),
        program.encode(),
    )
    assert run_reader(tmp_path, logexport.answer("", "")) == ("ok", b"", b"")


@pytest.mark.parametrize("word", sorted(commands.LOG_REFUSALS - {"refused"}))
def test_reader_refusals_use_the_keepers_word(tmp_path, word):
    output = logexport.refusal_line(word)
    assert run_reader(tmp_path, output, 1)[0] == word


def test_reader_tells_an_old_keeper_from_a_refusing_one(tmp_path):
    old = head(result="refused", message=commands.OLD_KEEPER)
    assert run_reader(tmp_path, old, 1)[0] == "old"
    assert run_reader(tmp_path, logexport.refusal_line("refused"), 1)[0] == "refused"
    # a refusal that ends with exit 0, or has more after it, is not a refusal
    assert run_reader(tmp_path, logexport.refusal_line("busy"), 0)[0] == "unreadable"
    assert run_reader(tmp_path, logexport.refusal_line("busy") + b"x", 1)[0] == "unreadable"


def test_reader_nothing_at_all_is_unreachable(tmp_path):
    assert run_reader(tmp_path, b"", 255)[0] == "unreachable"
    assert commands.read_logs(["/nonexistent/ssh"], REQUEST, 5)[0] == "unreachable"


def test_reader_slow_answer(tmp_path):
    assert run_reader(tmp_path, good(), seconds=1, sleep=5)[0] == "slow"


def bomb():
    packed = gzip.compress(b"\0" * (60 * 1024 * 1024), mtime=0)
    return head(result="logs", size=len(packed), keeper=1, program=1) + packed


def two_members():
    packed = gzip.compress(b"ab", mtime=0) + gzip.compress(b"cd", mtime=0)
    return head(result="logs", size=len(packed), keeper=2, program=2) + packed


def short_stream():
    packed = gzip.compress(b"abcd", mtime=0)[:-6]
    return head(result="logs", size=len(packed), keeper=2, program=2) + packed


BAD = {
    "bomb": bomb(),
    "two_members": two_members(),
    "cut_stream": short_stream(),
    "keeper_too_long": good(b"abc", b"def", keeper=4),
    "program_too_long": good(b"abc", b"def", program=4),
    "keeper_short": good(b"abc", b"def", keeper=2),
    "size_too_small": good(size=5),
    "size_too_big": good(size=10**6),
    "trailing_data": good() + b"more",
    "cut_off": good()[:-3],
    "no_body": head(result="logs", size=20, keeper=1, program=1),
    "not_gzip": head(result="logs", size=4, keeper=2, program=2) + b"abcd",
    "string_size": good(size="30"),
    "float_size": good(size=30.0),
    "bool_size": good(keeper=True),
    "negative": good(program=-1),
    "missing": head(result="logs"),
    "huge_packed": head(result="logs", size=20 * 1024 * 1024 + 1, keeper=1, program=1),
    "huge_text": head(result="logs", size=20, keeper=10 * 1024 * 1024 + 1, program=0),
    "wrong_format": good().replace(b'"format":1', b'"format":2', 1),
    "format_text": good().replace(b'"format":1', b'"format":"1"', 1),
    "unknown_word": head(result="started"),
    "two_lines": head(result="busy") + head(result="busy"),
    "not_json": b"hello\n",
    "no_newline": b"{" + b" " * 5000,
    "head_too_long": head(result="logs", pad="x" * 5000),
    "list": b"[1]\n",
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_reader_rejects_hostile_answers(tmp_path, name):
    assert run_reader(tmp_path, BAD[name])[0] == "unreadable", name


def test_reader_requires_exit_zero(tmp_path):
    assert run_reader(tmp_path, good(), 1)[0] == "unreadable"


def test_reader_oversized_text_is_not_read_into_memory(tmp_path):
    big = b"x" * (10 * 1024 * 1024)
    assert run_reader(tmp_path, good(big, big))[0] == "ok"
    assert run_reader(tmp_path, good(big + b"x", b""))[0] == "unreadable"


# --- the text -------------------------------------------------------------------------------


def test_text_drops_control_and_direction_characters():
    raw = "a\x00b\r\nc\td\x1b[31me\x85f\u202eg\u200fh\u2066i\x7fj\n".encode() + b"\xff"
    assert web_logs.clean_text(raw) == "ab\nc\td[31mefghij\n\ufffd"


def test_file_name_is_made_safe():
    when = 1_700_000_000
    day = web_logs.file_name("Alice", when)
    assert re.fullmatch(r"Alice-logs-20[0-9]{2}-[0-9]{2}-[0-9]{2}\.zip", day)
    name = web_logs.file_name('Al"ice/..\r\n<b>é' + "x" * 80, when)
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,40}-logs-[0-9-]{10}\.zip", name)
    assert web_logs.file_name('"/é', when).startswith("keeper-logs-")


FRONT = "FRONTENC"
NAMES = {
    f"{FRONT}/enc1": "Holiday/pics",
    FRONT: "Holiday",
    f"{FRONT}/enc1/enc2": "Holiday/pics/cat.jpg",
    "encA/encB": "Docs/a.txt",
    f"{FRONT}/gocryptfs.longname.AAA": "Holiday/a very long name.txt",
}


def names(**options):
    calls = []

    def decrypt(path):
        calls.append(path)
        return NAMES.get(path)

    return web_logs.Names(decrypt, {"f-0123456789": FRONT}, **options), calls


def test_names_only_decode_full_paths_under_a_known_folder():
    n, calls = names()
    text = (
        "copy /backups/FRONTENC/snapshots/2026-12-20_020000/enc1/enc2 done\n"
        "part /backups/FRONTENC/snapshots/.incomplete-2026-12-20_020000/enc1/enc2: failed\n"
        "last /backups/FRONTENC/latest/enc1\n"
        "place /backups/FRONTENC.\n"
        "old /backups/sender/snapshots/2026-12-20_020000/encA/encB\n"
        "view /mnt/sources/sender/encA/encB.\n"
        "bare encA/encB and encA and /elsewhere/encA/encB\n"
        "unknown /backups/OTHER/snapshots/2026-12-20_020000/enc1/enc2\n"
        "alike /backups/FRONTENCX/latest/enc1\n"
        "wrong /backups/FRONTENC/elsewhere/enc1/enc2\n"
    )
    out = n.decode(text)
    assert "copy /backups/Holiday/snapshots/2026-12-20_020000/pics/cat.jpg done" in out
    assert "/backups/Holiday/snapshots/.incomplete-2026-12-20_020000/pics/cat.jpg: failed" in out
    assert "last /backups/Holiday/latest/pics\n" in out
    assert "place /backups/Holiday.\n" in out
    assert "old /backups/sender/snapshots/2026-12-20_020000/Docs/a.txt" in out
    assert "view /mnt/sources/sender/Docs/a.txt." in out
    assert "bare encA/encB and encA and /elsewhere/encA/encB" in out
    assert "unknown /backups/OTHER/snapshots/2026-12-20_020000/enc1/enc2" in out
    assert "alike /backups/FRONTENCX/latest/enc1" in out
    assert "wrong /backups/Holiday/elsewhere/enc1/enc2" in out
    assert "encA" not in calls  # bare names are never asked about


def test_names_failures_keep_the_text_and_results_are_cached():
    n, calls = names()
    line = "x /mnt/sources/sender/nothing/here y\n"
    assert n.decode(line * 3) == line * 3
    assert calls == ["nothing/here"]  # asked once, remembered


def test_names_stop_at_their_limits():
    n, calls = names(max_paths=1)
    out = n.decode("/mnt/sources/sender/encA/encB /mnt/sources/sender/enc1\n")
    assert "Docs/a.txt" in out and "/mnt/sources/sender/enc1" in out and len(calls) == 1

    n, calls = names(max_long=1)
    long1 = "/backups/FRONTENC/snapshots/2026-12-20_020000/gocryptfs.longname.AAA"
    out = n.decode(long1 + " " + long1.replace("AAA", "BBB"))
    assert "a very long name.txt" in out and "longname.BBB" in out

    ticks = iter([0.0, 0.0, 99.0, 99.0, 99.0])
    n, calls = names(seconds=30, clock=lambda: next(ticks))
    out = n.decode("/mnt/sources/sender/encA/encB /mnt/sources/sender/enc1")
    assert "Docs/a.txt" in out and "/mnt/sources/sender/enc1" in out


def test_decoded_names_are_cleaned_too():
    n = web_logs.Names(lambda p: "a\u202eb", {})
    assert n.decode("/mnt/sources/sender/encA") == "/mnt/sources/sender/ab"


def test_the_file_holds_two_fixed_members(tmp_path):
    out = web_logs.build_file(b"one\n", b"two\n", 1_700_000_000, socket=tmp_path / "none")
    with zipfile.ZipFile(io.BytesIO(out)) as z:
        assert z.namelist() == ["keeper.txt", "backup-program.txt"]
        assert z.read("keeper.txt") == b"one\n" and z.read("backup-program.txt") == b"two\n"


# --- the page and the route -----------------------------------------------------------------


@pytest.fixture
def fake_ssh(tmp_path, monkeypatch):
    """A stand-in for the Keeper: returns `data`, records the request."""
    script = tmp_path / "ssh"
    script.write_text(
        f"#!{sys.executable}\nimport sys,os\nd=os.path.dirname(os.path.abspath(__file__))\n"
        "open(d+'/request','wb').write(sys.stdin.buffer.read())\n"
        "sys.stdout.buffer.write(open(d+'/data','rb').read())\n"
        "sys.exit(int(open(d+'/code').read()))\n"
    )
    script.chmod(0o755)
    (tmp_path / "code").write_text("0")
    monkeypatch.setattr(
        pairing, "remote_screen_command", lambda keeper, key, known: [str(script), "-tt"]
    )
    box = SimpleNamespace(
        request=lambda: (tmp_path / "request").read_bytes(),
        answer=lambda data, code=0: (
            (tmp_path / "data").write_bytes(data),
            (tmp_path / "code").write_text(str(code)),
        ),
    )
    return box


def page_post(request, k, token, **values):
    return request("POST", f"/logs/{k.id}", {"token": token, "action": "download", **values})


def test_download_end_to_end_with_the_real_keeper_answer(command_page, fake_ssh, monkeypatch):
    ctx, k, token, request = command_page
    monkeypatch.setattr(web_logs.web_stops, "SOCKET", web_logs.web_stops.SOCKET.parent / "none")
    keeper_text = "2026-12-20 10:00:00 keeper: hello\n"
    program_text = "2026-12-20 10:00:01 backup: all done\n"
    fake_ssh.answer(logexport.answer(keeper_text, program_text))
    logged = []
    monkeypatch.setattr(pairing, "log", logged.append)
    status, body = page_post(request, k, token, range="7d")
    assert status == 200 and isinstance(body, bytes)
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        assert z.read("keeper.txt").decode() == keeper_text
        assert z.read("backup-program.txt").decode() == program_text
    assert json.loads(fake_ssh.request()) == {"action": "logs", "range": "7d"}
    assert logged == [f"Keeper {k.name}: asked for its logs (7d): the logs arrived."]


def test_zip_reply_keeps_the_safety_headers(command_page, monkeypatch):
    ctx, *_ = command_page
    monkeypatch.setattr(
        web, "ThreadingHTTPServer", lambda addr, handler: SimpleNamespace(handler=handler)
    )
    cls = web.make_server(ctx).handler
    handler = cls.__new__(cls)
    handler.nonce = "n"
    sent = {}
    handler.send_response = lambda status: sent.setdefault("status", status)
    handler.send_header = lambda name, value: sent.__setitem__(name, value)
    handler.end_headers = lambda: None
    handler.wfile = io.BytesIO()
    handler._send(
        200, b"PK\x03\x04", attachment="Alice-logs-2026-12-24.zip", content_type="application/zip"
    )
    assert sent["Content-Type"] == "application/zip"
    assert sent["Content-Disposition"] == 'attachment; filename="Alice-logs-2026-12-24.zip"'
    assert sent["X-Content-Type-Options"] == "nosniff" and sent["Cache-Control"] == "no-store"
    assert sent["Content-Length"] == "4" and handler.wfile.getvalue() == b"PK\x03\x04"


@pytest.mark.parametrize(
    ("word", "text"),
    [
        ("unreachable", "The Keeper can't be reached right now."),
        ("old", "This Keeper needs an update before you can download its logs."),
        ("logs_off", "The Keeper's owner has turned off log downloads."),
        ("remote_off", "The Keeper's owner has turned off remote access."),
        ("slow", "The download took too long. Try a shorter time range."),
        ("busy", "A download is already running. Wait for it to finish."),
        ("refused", "The Keeper did not accept the request. Try again later."),
        ("unreadable", "The logs could not be read. Try again, or try a shorter time range."),
    ],
)
def test_each_problem_has_its_message_and_keeps_the_choice(command_page, monkeypatch, word, text):
    ctx, k, token, request = command_page
    monkeypatch.setattr(commands, "read_logs", lambda *a, **b: (word, b"", b""))
    monkeypatch.setattr(pairing, "remote_screen_command", lambda *a: ["ssh", "-tt"])
    logged = []
    monkeypatch.setattr(pairing, "log", logged.append)
    status, page = page_post(request, k, token, range="all")
    assert status == 200 and text in unescape(page)
    assert re.search(r'value="all" checked', page) and 'class="ui-message ui-problem"' in page
    assert "Download logs" in page and len(logged) == 1


def test_the_keepers_own_words_never_reach_the_page(command_page, fake_ssh):
    ctx, k, token, request = command_page
    fake_ssh.answer(head(result="refused", message="SECRET <b>words</b>"), 1)
    _, page = page_post(request, k, token, range="24h")
    assert "SECRET" not in page and "did not accept the request" in page


def test_page_and_section(command_page, monkeypatch):
    ctx, k, token, request = command_page
    row = web_status.Row("Backing up normally.")
    monkeypatch.setattr(ctx.monitor, "snapshot", lambda: ({k.id: row}, 0))
    _, keeper_page = request("GET", f"/keeper/{k.id}")
    assert "<h2>Logs</h2>" in keeper_page and f'href="/logs/{k.id}"' in keeper_page
    assert "See why a copy failed or what the Keeper did." in keeper_page
    assert keeper_page.index("Free space warnings") < keeper_page.index("<h2>Logs</h2>")
    status, page = request("GET", f"/logs/{k.id}")
    assert status == 200 and f"Logs for {k.name}" in page and f'href="/keeper/{k.id}"' in page
    assert page.index("with passwords and keys taken out") < page.index("How far back?")
    assert page.index("How far back?") < page.index("up to 3 minutes")
    assert page.index("up to 3 minutes") < page.index("Download logs")
    assert re.search(r'value="24h" checked', page)
    assert all(t in page for t in ("Last 24 hours", "Last 7 days", "Everything"))
    assert "<script" not in page
    row = web_status.Row("Can't reach", unreachable=True)
    monkeypatch.setattr(ctx.monitor, "snapshot", lambda: ({k.id: row}, 0))
    assert "<h2>Logs</h2>" not in request("GET", f"/keeper/{k.id}")[1]


def test_a_quoted_keeper_name_is_escaped_everywhere():
    k = SimpleNamespace(id="abc123", name='A"><script>x</script>')
    page = web_logs.logs_page(k, "tok")
    assert "<script>x" not in page and "&lt;script&gt;" in page


def test_logs_need_login_origin_and_form_check_and_a_known_range(command_page, monkeypatch):
    ctx, k, token, request = command_page
    path = f"/logs/{k.id}"
    monkeypatch.setattr(ctx.command_runner, "download_logs", lambda *a: pytest.fail("ran"))
    fields = {"action": "download", "range": "24h", "token": token}
    assert request("POST", path, fields, signed_in=False)[0] == 403
    assert request("POST", path, fields, origin="https://elsewhere.example.org")[0] == 403
    assert request("POST", path, {"action": "download", "range": "24h"})[0] == 403
    assert request("POST", path, {**fields, "token": "wrong"})[0] == 403
    assert request("GET", path, signed_in=False)[0] == 303
    assert request("POST", path, {**fields, "range": "1y"})[0] == 400
    assert request("POST", path, {**fields, "action": "other"})[0] == 400
    assert request("POST", path, {"token": token, "action": "download"})[0] == 400


# --- one at a time, and apart from the other actions ----------------------------------------


def test_a_download_does_not_block_other_actions_and_only_one_runs(command_page, monkeypatch):
    ctx, k, token, request = command_page
    runner = ctx.command_runner
    inside, release = threading.Event(), threading.Event()
    monkeypatch.setattr(pairing, "remote_screen_command", lambda *a: ["ssh", "-tt"])
    monkeypatch.setattr(pairing, "log", lambda text: None)

    def slow(argv, payload, seconds=0):
        inside.set()
        release.wait(10)
        return "slow", b"", b""

    monkeypatch.setattr(commands, "read_logs", slow)
    monkeypatch.setattr(commands, "_exchange", lambda argv, payload: commands.Answer("sent"))
    results = []
    worker = threading.Thread(target=lambda: results.append(runner.download_logs(k, "24h")))
    worker.start()
    assert inside.wait(10)
    try:
        assert not runner.active
        assert runner.run(k, "email-test", {}).result == "sent"
        assert runner.download_logs(k, "7d").word == "busy"
    finally:
        release.set()
        worker.join(10)
    assert results[0].word == "slow"
    assert runner.download_logs(k, "bogus").word == "refused"
    assert not runner.logs_active


def test_not_ready_keeper_is_refused_without_ssh(command_page, monkeypatch):
    ctx, k, *_ = command_page
    monkeypatch.setattr(commands, "ready", lambda directory, keeper: False)
    monkeypatch.setattr(commands, "read_logs", lambda *a, **b: pytest.fail("ssh ran"))
    monkeypatch.setattr(pairing, "log", lambda text: None)
    assert ctx.command_runner.download_logs(k, "24h").word == "refused"


def test_a_failure_while_building_the_file_is_unreadable(command_page, monkeypatch):
    ctx, k, *_ = command_page
    monkeypatch.setattr(commands, "read_logs", lambda *a, **b: ("ok", b"a", b"b"))
    monkeypatch.setattr(pairing, "remote_screen_command", lambda *a: ["ssh", "-tt"])
    monkeypatch.setattr(pairing, "log", lambda text: None)

    def boom(first, second):
        raise ValueError("no")

    assert ctx.command_runner.download_logs(k, "24h", boom).word == "unreadable"
    assert not ctx.command_runner.logs_active
