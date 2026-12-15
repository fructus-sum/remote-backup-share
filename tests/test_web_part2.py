# ruff: noqa: F811
"""Sender web page, part 2: WebSocket, tickets, safety-stop names, recovery kit, email step,
silent Keepers."""

import http.client
import json
import os
import re
import socket
import struct
import threading
from pathlib import Path

import pytest
from conftest import key
from test_web import (  # noqa: F401 - fixtures
    NET,
    PASSWORD,
    T0,
    app,
    auth,
    clock,
    log_in,
    site,
    status,
)

from rbs import state as st
from rbs.sender import store, web, web_kit, web_screen, web_status, web_stops, web_ws

THIRD_PARTY = Path(__file__).resolve().parents[1] / "third_party" / "xterm"


def masked(opcode, payload=b"", *, fin=True, mask=b"\x01\x02\x03\x04"):
    first = (0x80 if fin else 0) | opcode
    size = len(payload)
    if size < 126:
        head = bytes([first, 0x80 | size])
    elif size < 65536:
        head = bytes([first, 0x80 | 126]) + struct.pack(">H", size)
    else:
        head = bytes([first, 0x80 | 127]) + struct.pack(">Q", size)
    body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return head + mask + body


# --- WebSocket ----------------------------------------------------------------------------------


def test_handshake_key_from_the_rfc():
    assert web_ws.accept_key("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
    assert web_ws.key_ok("dGhlIHNhbXBsZSBub25jZQ==")
    assert not web_ws.key_ok("short") and not web_ws.key_ok("")


def test_masked_text_frame_from_the_rfc():
    frame = bytes.fromhex("818537fa213d7f9f4d5158")
    assert web_ws.Parser().feed(frame) == [(web_ws.TEXT, b"Hello")]


def test_frames_arriving_in_pieces():
    p = web_ws.Parser()
    frame = masked(web_ws.BINARY, b"x" * 300)
    out = []
    for i in range(0, len(frame), 7):
        out += p.feed(frame[i : i + 7])
    assert out == [(web_ws.BINARY, b"x" * 300)]


def test_a_split_message_is_joined_and_pings_may_come_between():
    p = web_ws.Parser()
    data = (
        masked(web_ws.TEXT, b"Hel", fin=False)
        + masked(web_ws.PING, b"p")
        + masked(web_ws.CONT, b"lo")
    )
    assert p.feed(data) == [(web_ws.PING, b"p"), (web_ws.TEXT, b"Hello")]


def test_close_stops_the_parser():
    p = web_ws.Parser()
    got = p.feed(masked(web_ws.CLOSE, b"\x03\xe8") + masked(web_ws.BINARY, b"late"))
    assert got == [(web_ws.CLOSE, b"\x03\xe8")] and p.closed


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (web_ws.encode(web_ws.TEXT, b"hi"), web_ws.PROTOCOL),  # not masked
        (bytes([0xC1, 0x80]) + b"\0\0\0\0", web_ws.PROTOCOL),  # reserved bit
        (masked(0x3, b"x"), web_ws.PROTOCOL),  # unknown type
        (masked(web_ws.CONT, b"x"), web_ws.PROTOCOL),  # nothing to continue
        (masked(web_ws.PING, b"x" * 126), web_ws.PROTOCOL),  # control frame too long
        (masked(web_ws.PING, b"x", fin=False), web_ws.PROTOCOL),  # control frame split
        (masked(web_ws.BINARY, b"x" * 20000), web_ws.TOO_BIG),
        (masked(web_ws.TEXT, b"\xff\xfe"), web_ws.BAD_DATA),
        (masked(web_ws.TEXT, b"a", fin=False) + masked(web_ws.TEXT, b"b"), web_ws.PROTOCOL),
    ],
)
def test_bad_frames_are_refused(data, code):
    with pytest.raises(web_ws.ProtocolError) as err:
        web_ws.Parser().feed(data)
    assert err.value.code == code


def test_a_split_message_over_the_limit_is_refused():
    p = web_ws.Parser(max_message=100)
    p.feed(masked(web_ws.BINARY, b"x" * 60, fin=False))
    with pytest.raises(web_ws.ProtocolError) as err:
        p.feed(masked(web_ws.CONT, b"x" * 60))
    assert err.value.code == web_ws.TOO_BIG


def test_server_frames_are_not_masked():
    assert web_ws.encode(web_ws.TEXT, b"Hello") == b"\x81\x05Hello"
    assert web_ws.encode(web_ws.BINARY, b"x" * 200)[:4] == b"\x82\x7e\x00\xc8"


# --- tickets ------------------------------------------------------------------------------------


def test_a_ticket_works_once_for_its_session_and_keeper(clock):
    t = web_screen.Tickets(now=clock, seconds=60)
    a = t.issue("session1", "aaaaaa")
    assert t.use(a, "session1", "aaaaaa")
    assert not t.use(a, "session1", "aaaaaa")  # used
    b = t.issue("session1", "aaaaaa")
    assert not t.use(b, "session2", "aaaaaa")  # another session
    c = t.issue("session1", "aaaaaa")
    assert not t.use(c, "session1", "bbbbbb")  # another Keeper
    assert not t.use("nonsense", "session1", "aaaaaa")


def test_a_ticket_runs_out(clock):
    t = web_screen.Tickets(now=clock, seconds=60)
    a = t.issue("s", "aaaaaa")
    clock.t += 61
    assert not t.use(a, "s", "aaaaaa")


def test_there_is_a_cap_on_waiting_tickets(clock):
    t = web_screen.Tickets(now=clock)
    for _ in range(web_screen.MAX_TICKETS + 20):
        t.issue("s", "aaaaaa")
    assert len(t._items) <= web_screen.MAX_TICKETS


def test_one_screen_per_keeper():
    s = web_screen.Screens()
    assert s.take("a") and not s.take("a") and s.take("b")
    s.release("a")
    assert s.take("a")


def test_the_terminal_files_are_checked(tmp_path):
    assert set(web_screen.load_assets(THIRD_PARTY)) == {"xterm.js", "addon-fit.js", "xterm.css"}
    copy = tmp_path / "x"
    copy.mkdir()
    for f in THIRD_PARTY.iterdir():
        (copy / f.name).write_bytes(f.read_bytes())
    assert web_screen.load_assets(copy)
    (copy / "xterm.js").write_bytes(b"changed")
    assert web_screen.load_assets(copy) == {}
    assert web_screen.load_assets(tmp_path / "missing") == {}


def test_window_size_messages():
    assert web_screen.parse_size(b'{"cols": 100, "rows": 30}') == (100, 30)
    assert web_screen.parse_size(b'{"cols": 5000, "rows": 1}') == (500, 5)
    for bad in (b"x", b'{"cols": "a", "rows": 3}', b'{"cols": true, "rows": 3}', b"[]", b"{}"):
        assert web_screen.parse_size(bad) is None


def test_the_bridge_carries_bytes_and_ends_with_the_program():
    a, b = socket.socketpair()
    result = {}

    def go():
        result["why"] = web_screen.bridge(
            a, ["cat"], alive=lambda: True, touch=lambda: None, idle_seconds=30
        )

    thread = threading.Thread(target=go)
    thread.start()
    b.sendall(masked(web_ws.TEXT, b'{"cols": 90, "rows": 20}'))
    b.sendall(masked(web_ws.BINARY, b"hello\n"))
    b.settimeout(5)
    got = b""
    while b"hello" not in got:
        got += b.recv(4096)
    b.sendall(masked(web_ws.PING, b"p"))
    b.sendall(masked(web_ws.BINARY, b"\x04"))  # end of input: cat ends
    thread.join(10)
    assert result["why"] == "ended" and not thread.is_alive()
    tail = b""
    try:
        while True:
            chunk = b.recv(4096)
            if not chunk:
                break
            tail += chunk
    except OSError:
        pass
    assert b'{"closed": "ended"}' in tail


def test_the_bridge_ends_when_the_session_ends_or_nothing_is_typed():
    for kwargs, why in (({"alive": lambda: False}, "logout"), ({"idle_seconds": -1}, "idle")):
        a, b = socket.socketpair()
        args = {"alive": lambda: True, "touch": lambda: None, "idle_seconds": 30, **kwargs}
        assert web_screen.bridge(a, ["sleep", "30"], **args) == why
        b.settimeout(3)
        assert f'"closed": "{why}"'.encode() in b.recv(4096)


def test_a_program_that_cannot_connect_says_unreachable():
    a, b = socket.socketpair()
    why = web_screen.bridge(a, ["sh", "-c", "exit 255"], alive=lambda: True, touch=lambda: None)
    assert why == "unreachable"


# --- the file names of a safety stop ------------------------------------------------------------

GOOD = "WafNg2dpjPBC7tEHrmJvqw/qCEtV3CPSpitk-pCVwDWYA"


def fake_decrypt(cipher):
    return {GOOD: "photos/<b>holiday</b>.jpg"}.get(cipher)


def test_stop_names_are_decrypted_and_the_bad_ones_have_plain_words():
    data = {
        "stops": [
            {
                "id": "sender-20261129T170000Z",
                "job": "sender",
                "created": "2026-11-29T17:00:00Z",
                "counts": {"new": 1, "modified": 2, "deleted": 3, "bad": "x", "ok": True},
                "paths": [GOOD, "../etc/passwd", "/abs/path", "a" * 2000, 5, None, "a//b",
                          "nokey/zzzz", "x\x00y", "gocryptfs.longname.AbC-_=.name"],
            }
        ]
    }  # fmt: skip
    (stop,) = web_stops.clean(data, fake_decrypt)
    assert stop.names[0] == "photos/<b>holiday</b>.jpg"
    assert stop.names[1:] == [web_stops.UNREADABLE] * 9
    assert stop.counts == {"new": 1, "modified": 2, "deleted": 3}


def test_hostile_stop_lists_are_cut_down():
    many = {"stops": [{"id": f"s{i}", "job": "j", "created": "c", "paths": [GOOD] * 400}
                      for i in range(60)]}  # fmt: skip
    stops = web_stops.clean(many, fake_decrypt)
    assert len(stops) == web_stops.MAX_STOPS
    assert sum(len(s.names) for s in stops) == web_stops.MAX_NAMES
    assert sum(s.more for s in stops) == 400 * len(stops) - web_stops.MAX_NAMES
    odd = {"stops": [5, {"id": "bad id!", "paths": []}, {"id": "ok", "job": 5, "paths": "x"}]}
    (only,) = web_stops.clean(odd, fake_decrypt)
    assert only.id == "ok" and only.job == "" and only.names == []
    for bad in (None, [], {"stops": "x"}, {"other": []}):
        with pytest.raises(web_stops.Unreadable):
            web_stops.clean(bad, fake_decrypt)


def test_a_decrypted_name_that_escapes_is_not_shown():
    for plain in ("../x", "/etc/passwd", "a/../b", "a\nb", "", "a/./b", "a" * 5000):
        assert not web_stops.plain_ok(plain)
    assert web_stops.plain_ok("docs/ünï cöde.txt")
    (stop,) = web_stops.clean(
        {"stops": [{"id": "a", "paths": [GOOD]}]}, lambda c: "../../etc/passwd"
    )  # fmt: skip
    assert stop.names == [web_stops.UNREADABLE]


def test_decryptor_talks_to_the_control_socket(tmp_path):
    path = tmp_path / "s.sock"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen(1)

    def serve():
        conn, _ = server.accept()
        while data := conn.recv(4096):
            ask = json.loads(data)["DecryptPath"]
            if ask == GOOD:
                reply = {"Result": "a/b.txt", "ErrNo": 0, "ErrText": ""}
            elif ask == "evil":
                reply = {"Result": "../x", "ErrNo": 0, "ErrText": ""}
            else:
                reply = {"Result": "", "ErrNo": 2, "ErrText": "no such file or directory"}
            conn.sendall(json.dumps(reply).encode() + b"\n")
        conn.close()

    threading.Thread(target=serve, daemon=True).start()
    with web_stops.Decryptor(path) as d:
        assert d.decrypt(GOOD) == "a/b.txt"
        assert d.decrypt("nothing") is None
        assert d.decrypt("evil") is None
    server.close()
    with web_stops.Decryptor(tmp_path / "none.sock") as d:
        assert d.decrypt(GOOD) is None  # no socket: the plain fallback, not an error


# --- the pages ----------------------------------------------------------------------------------


def add_keeper(site, name="Pat", n=30):
    k, _, _ = store.add_keeper(
        name, site.ctx.directory, NET, "h.example.org:51820", "ssh-ed25519 AAAA",
        genkey=lambda: key(n), pubkey=lambda p: key(n + 1), genpsk=lambda: key(n + 2),
    )  # fmt: skip
    return k


def fake_kit(directory, now):
    return web_kit.Kit(config="{conf}", password="pw <x>", master_key="aaaaaaaa-bbbbbbbb", made="d")


@pytest.fixture
def site2(site):
    site.ctx.assets = web_screen.load_assets(THIRD_PARTY)
    site.ctx.kit = fake_kit
    log_in(site)
    return site


def test_the_kit_page_needs_the_password_and_wrong_ones_count(site2):
    token = site2.token()
    assert "Type your web page password again" in site2.go("GET", "/kit")[1]
    reply, text = site2.go("POST", "/kit", {"token": token, "password": "wrong"})
    assert reply.status == 401 and "not right" in text and "{conf}" not in text
    reply, text = site2.go("POST", "/kit", {"token": token, "password": ""})
    assert reply.status == 401
    assert "{conf}" not in site2.go("POST", "/kit", {"password": PASSWORD})[1]  # no form token
    reply, text = site2.go("POST", "/kit", {"token": token, "password": PASSWORD})
    assert reply.status == 200 and reply.getheader("Cache-Control") == "no-store"
    assert "{conf}" in text and "pw &lt;x&gt;" in text and "aaaaaaaa-bbbbbbbb" in text
    assert "It never changes" in text and "I've saved it somewhere safe" in text.replace(
        "&#x27;", "'"
    )
    # two wrong tries so far; three more lock the login for the kit page and the login page
    for _ in range(2):
        site2.go("POST", "/kit", {"token": token, "password": "x"})
    reply, text = site2.go("POST", "/kit", {"token": token, "password": "x"})
    assert reply.status == 401
    site2.go("POST", "/kit", {"token": token, "password": "x"})
    reply, text = site2.go("POST", "/kit", {"token": token, "password": "x"})
    assert reply.status == 429 and "try again at" in text
    reply, _ = site2.go("POST", "/kit", {"token": token, "password": PASSWORD})
    assert reply.status == 429  # even the right one while locked


def test_a_right_password_clears_the_wrong_tries_and_makes_no_session(site2, auth):
    token = site2.token()
    for _ in range(3):
        site2.go("POST", "/kit", {"token": token, "password": "x"})
    site2.go("POST", "/kit", {"token": token, "password": PASSWORD})
    for _ in range(4):
        assert site2.go("POST", "/kit", {"token": token, "password": "x"})[0].status == 401
    assert len(json.loads((site2.ctx.directory / "web" / "sessions.json").read_text())) == 1


def test_the_kit_task_stays_until_it_is_saved(site2):
    _, home = site2.go("GET", "/")
    assert (
        "Save your recovery kit" in home and "Without it your backups can&#x27;t be opened" in home
    )
    token = site2.token()
    reply, _ = site2.go("POST", "/kit/saved", {"token": token})
    assert reply.status == 303
    saved = json.loads((site2.ctx.directory / "web" / "kit.json").read_text())
    assert re.fullmatch(r"\d{1,2} [A-Z][a-z]{2} \d{4}", saved["saved"])
    _, home = site2.go("GET", "/?done=kit")
    assert "Save your recovery kit" not in home and "marked as saved" in home
    assert oct((site2.ctx.directory / "web" / "kit.json").stat().st_mode & 0o777) == "0o600"


def test_the_kit_text_names_everything(tmp_path):
    kit = web_kit.Kit("CONF", "PASSWORD1", "aaaaaaaa-bbbbbbbb", "29 Nov 2026")
    text = web_kit.kit_text(kit)
    for part in ("CONF", "PASSWORD1", "aaaaaaaa-bbbbbbbb", "29 Nov 2026", "gocryptfs -ro"):
        assert part in text
    assert web_kit.group("a" * 16) == "aaaaaaaa-aaaaaaaa"


def test_the_kit_is_read_from_the_saved_files(tmp_path):
    (tmp_path / "gocryptfs.conf").write_text("{}")
    (tmp_path / "gocryptfs.pass").write_text("secret\n")
    calls = []

    class Done:
        returncode = 0
        stdout = "ab" * 32 + "\n"

    def runner(cmd, **kw):
        calls.append((cmd, kw["input"]))
        return Done()

    kit = web_kit.build(tmp_path, T0, runner)
    assert kit.master_key == "-".join(["abababab"] * 8) and kit.password == "secret"
    assert calls[0][0][:2] == ["gocryptfs-xray", "-dumpmasterkey"] and calls[0][1] == "secret\n"
    Done.stdout = "not a key"
    with pytest.raises(st.StateError):
        web_kit.build(tmp_path, T0, runner)


def test_email_step_only_after_the_kit_is_saved(site2):
    k = add_keeper(site2)
    site2.ctx.monitor.rows[k.id] = web_status.describe(T0, T0 - 5, status(confirmed=False))
    _, home = site2.go("GET", "/")
    assert f"Set up email for {k.name}" in home and "Save your recovery kit first" in home
    assert f'href="/screen/{k.id}"' not in home
    _, page = site2.go("GET", f"/email/{k.id}")
    assert "Save your recovery kit first" in page and 'id="term"' not in page
    token = site2.token()
    site2.go("POST", "/kit/saved", {"token": token})
    _, home = site2.go("GET", "/")
    assert f'href="/email/{k.id}"' in home
    reply, page = site2.go("GET", f"/email/{k.id}")
    assert 'id="term"' in page and "Confirm this address" in page
    assert "Resume all frozen jobs" in page and "choose Settings, then Email" in page
    assert "script-src 'self'" in reply.getheader("Content-Security-Policy")
    assert "connect-src 'self'" in reply.getheader("Content-Security-Policy")
    # once the Keeper shows email confirmed and not paused, the step is over
    site2.ctx.monitor.rows[k.id] = web_status.describe(T0, T0 - 5, status())
    _, home = site2.go("GET", "/")
    assert "Set up email" not in home and "Backing up normally" in home
    assert "finished for this Keeper" in site2.go("GET", f"/email/{k.id}")[1]


def test_the_pause_after_confirming_the_address_is_part_of_the_email_step():
    row = web_status.describe(T0, T0 - 5, status(paused=True), email_done=False)
    assert row.email_step and row.text == "Waiting for you to finish the email step."
    done = web_status.describe(T0, T0 - 5, status(paused=True), email_done=True)
    assert not done.email_step and done.text == "Paused."
    assert web_status.describe(T0, T0 - 5, status()).email_step is False


def test_the_monitor_remembers_who_finished_the_email_step(app):
    k, _, _ = store.add_keeper(
        "A", app, NET, "h.example.org:51820", "ssh-ed25519 AAAA",
        genkey=lambda: key(2), pubkey=lambda p: p, genpsk=lambda: key(50),
    )  # fmt: skip
    answers = [status(confirmed=False), status(paused=True), status(), status(paused=True)]
    mon = web_status.Monitor(
        app, now=lambda: T0, get_handshakes=lambda: {key(2): T0 - 5},
        get_status=lambda keeper: answers.pop(0),
    )  # fmt: skip
    seen = []
    for _ in range(4):
        mon.refresh()
        seen.append(mon.snapshot()[0][k.id].text)
    assert seen == [
        "Waiting for you to set up email.",
        "Waiting for you to finish the email step.",
        "Backing up normally. Last copy 3 hours ago.",
        "Paused.",  # a pause the owner chose later is not the email step
    ]
    again = web_status.Monitor(app, now=lambda: T0)
    assert k.id in again._email_done


def test_see_the_files_shows_on_the_row_and_the_page_has_the_names(site2):
    k = add_keeper(site2)
    site2.ctx.monitor.rows[k.id] = web_status.describe(T0, T0 - 5, status(stops=2))
    _, home = site2.go("GET", "/")
    assert f'href="/stops/{k.id}"' in home and "Review the stop" in home
    site2.ctx.stops = lambda keeper: web_stops.clean(
        {"stops": [{"id": "s1", "job": "sender", "created": "2026-11-29T17:00:00Z",
                    "counts": {"deleted": 3}, "paths": [GOOD, "../bad"]}]},
        fake_decrypt,
    )  # fmt: skip
    _, page = site2.go("GET", f"/stops/{k.id}")
    assert "photos/&lt;b&gt;holiday&lt;/b&gt;.jpg" in page and "<b>holiday" not in page
    assert "(a file name that could not be read)" in page and "<strong>3</strong> deleted" in page
    assert "The Keeper does not say which of these were deleted." in page

    def broken(keeper):
        raise OSError("down")

    site2.ctx.stops = broken
    reply, page = site2.go("GET", f"/stops/{k.id}")
    assert reply.status == 200 and "could not read the list of files" in page
    assert site2.go("GET", "/stops/ffffff")[0].status == 404


# --- the WebSocket on the server ----------------------------------------------------------------


class Client:
    def __init__(self, site):
        self.site = site

    def upgrade(
        self, keeper_id, ticket, *, origin="same", cookie=None, key_="dGhlIHNhbXBsZSBub25jZQ=="
    ):
        port = self.site.port
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        lines = [
            f"GET /screen/{keeper_id}/ws?t={ticket} HTTP/1.1",
            f"Host: 127.0.0.1:{port}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            "Sec-WebSocket-Version: 13",
            f"Sec-WebSocket-Key: {key_}",
        ]
        if origin == "same":
            lines.append(f"Origin: http://127.0.0.1:{port}")
        elif origin:
            lines.append(f"Origin: {origin}")
        cookie = self.site.cookie if cookie is None else cookie
        if cookie:
            lines.append(f"Cookie: {cookie}")
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        return sock, data


def echo_runner(sock, command, *, alive, touch, idle_seconds, **_):
    sock.settimeout(5)
    sock.sendall(web_ws.encode(web_ws.BINARY, b"SCREEN " + command[0].encode()))
    try:
        sock.recv(4096)
    except OSError:
        pass
    return "ended"


def ticket_from(site, keeper_id):
    _, page = site.go("GET", f"/screen/{keeper_id}")
    return re.search(r'data-ticket="([^"]+)"', page)[1]


@pytest.fixture
def screen_site(site2):
    k = add_keeper(site2)
    path = store.screen_key_path(k.id, site2.ctx.directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("key")
    file = site2.ctx.directory / "keepers.json"
    data = json.loads(file.read_text())
    data["keepers"][0]["ssh_host_key"] = "ssh-ed25519 AAAA"
    file.write_text(json.dumps(data))
    site2.ctx.screen_runner = echo_runner
    return site2, store.load(site2.ctx.directory)[0]


@pytest.mark.parametrize("waiting", [False, True])
def test_the_logo_needs_no_session(site, waiting):
    site.ctx.waiting = lambda: waiting
    conn = http.client.HTTPConnection("127.0.0.1", site.port, timeout=10)
    try:
        conn.request("GET", "/logo.png")
        reply = conn.getresponse()
        assert reply.status == 200
        assert reply.getheader("Content-Type") == "image/png"
        assert reply.getheader("Cache-Control") == "public, max-age=86400"
        assert reply.read().startswith(b"\x89PNG")
    finally:
        conn.close()


def test_the_page_shows_the_logo_and_favicon(site2):
    _, page = site2.go("GET", "/")
    assert 'src="/logo.png" alt=""' in page
    assert '<link rel="icon" type="image/png" href="/logo.png">' in page


def test_the_screen_page_and_its_files(site2):
    k = add_keeper(site2)
    reply, page = site2.go("GET", f"/screen/{k.id}")
    assert 'id="term"' in page and "/static/xterm.js" in page
    csp = reply.getheader("Content-Security-Policy")
    assert "script-src 'self' 'nonce-" in csp and "connect-src 'self'" in csp
    assert "img-src 'self'" in csp
    assert "default-src 'none'" in csp
    reply, body = site2.go("GET", "/static/xterm.js")
    assert reply.status == 200 and "javascript" in reply.getheader("Content-Type")
    assert site2.go("GET", "/static/screen.js")[1].startswith("(function()")
    assert site2.go("GET", "/static/other.js")[0].status == 404
    site2.cookie = ""
    assert site2.go("GET", "/static/xterm.js")[0].status == 303  # a session is needed
    assert site2.go("GET", f"/screen/{k.id}")[0].status == 303


def test_the_other_pages_keep_the_strict_policy(site2):
    csp = site2.go("GET", "/")[0].getheader("Content-Security-Policy")
    assert "img-src 'self'" in csp
    assert "connect-src" not in csp and "script-src 'nonce-" in csp


def test_upgrade_needs_a_session_origin_and_a_fresh_ticket(site2):
    k = add_keeper(site2)
    client = Client(site2)
    ticket = ticket_from(site2, k.id)
    _, head = client.upgrade(k.id, ticket, origin="http://evil.example")
    assert head.startswith(b"HTTP/1.0 403") or head.startswith(b"HTTP/1.1 403")
    _, head = client.upgrade(k.id, ticket, origin=None)
    assert b" 403 " in head.split(b"\r\n")[0]
    _, head = client.upgrade(k.id, ticket, cookie="rbs_session=nonsense")
    assert b" 401 " in head.split(b"\r\n")[0]
    _, head = client.upgrade(k.id, "wrong")
    assert b" 403 " in head.split(b"\r\n")[0]
    _, head = client.upgrade(k.id, ticket, key_="short")
    assert b" 400 " in head.split(b"\r\n")[0]
    _, head = client.upgrade("ffffff", ticket)
    assert b" 404 " in head.split(b"\r\n")[0]
    # none of those used the ticket up except the ones that got as far as the ticket check
    sock, head = client.upgrade(k.id, ticket_from(site2, k.id))
    assert b" 101 " in head.split(b"\r\n")[0]
    sock.close()


def test_a_ticket_opens_one_screen_only(screen_site):
    site, k = screen_site
    client = Client(site)
    ticket = ticket_from(site, k.id)
    sock, head = client.upgrade(k.id, ticket)
    assert b" 101 " in head.split(b"\r\n")[0]
    assert b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo=" in head
    sock.close()
    _, again = client.upgrade(k.id, ticket)
    assert b" 403 " in again.split(b"\r\n")[0]


def test_a_ticket_from_another_session_is_refused(site2):
    k = add_keeper(site2)
    ticket = ticket_from(site2, k.id)
    first = site2.cookie
    site2.cookie = ""
    log_in(site2)
    assert site2.cookie != first
    _, head = Client(site2).upgrade(k.id, ticket)
    assert b" 403 " in head.split(b"\r\n")[0]


def test_a_second_screen_for_the_same_keeper_is_told_it_is_in_use(site2):
    k = add_keeper(site2)
    site2.ctx.screens.take(k.id)
    sock, head = Client(site2).upgrade(k.id, ticket_from(site2, k.id))
    assert b" 101 " in head.split(b"\r\n")[0]
    sock.settimeout(3)
    rest = head.split(b"\r\n\r\n", 1)[1]
    while b"in_use" not in rest:
        rest += sock.recv(4096)
    assert b'"closed": "in_use"' in rest
    sock.close()


def test_the_command_is_the_pinned_remote_screen_ssh(site2, tmp_path):
    k = add_keeper(site2)
    k.ssh_host_key = "ssh-ed25519 AAAAhostkey"
    cmd = web_screen.pairing.remote_screen_command(k, Path("/k/key"), tmp_path / "known")
    assert cmd[0] == "ssh" and "-tt" in cmd and cmd[-1] == f"rbs-remote@{k.addr}"
    for option in ("BatchMode=yes", "StrictHostKeyChecking=yes", "IdentitiesOnly=yes"):
        assert option in cmd
    assert (tmp_path / "known").read_text() == f"{k.addr} ssh-ed25519 AAAAhostkey\n"


def test_a_keeper_without_a_key_closes_with_unreachable(site2):
    k = add_keeper(site2)  # no screen key saved, no host key
    sock, head = Client(site2).upgrade(k.id, ticket_from(site2, k.id))
    sock.settimeout(3)
    rest = head.split(b"\r\n\r\n", 1)[1]
    while b"unreachable" not in rest:
        rest += sock.recv(4096)
    sock.close()


# --- silent Keepers -----------------------------------------------------------------------------

DAY = 86400


def silent_monitor(app, now, answer=None, **kw):
    logged = []
    mon = web_status.Monitor(
        app, now=now, get_handshakes=lambda: {key(2): now() - 5 if answer else 0},
        get_status=lambda keeper: answer, log=logged.append, **kw,
    )  # fmt: skip
    return mon, logged


def one_keeper(app, created_ago, clock):
    store.add_keeper(
        "Sam", app, NET, "h.example.org:51820", "ssh-ed25519 AAAA",
        genkey=lambda: key(2), pubkey=lambda p: p, genpsk=lambda: key(50),
        now=lambda: __import__("datetime").datetime.fromtimestamp(
            clock() - created_ago, __import__("datetime").UTC
        ),
    )  # fmt: skip


def test_a_silent_keeper_gets_a_notice_after_two_days(app, clock):
    one_keeper(app, 10 * DAY, clock)
    mon, logged = silent_monitor(app, clock)
    mon._last_ok[store.load(app)[0].id] = clock.t - 1 * DAY
    mon.refresh()
    assert mon.silent_keepers() == {}
    assert not any("not been in touch" in m for m in logged)  # one day: nothing
    clock.t += 2 * DAY  # now three days since it last answered
    mon.refresh()
    (kid, seconds) = next(iter(mon.silent_keepers().items()))
    assert 3 * DAY <= seconds < 3 * DAY + 5
    touch = [m for m in logged if "not been in touch" in m]
    assert touch == [
        "Sam has not been in touch for 3 days. Ask its owner to check that the NAS and the "
        "Keeper container are on."
    ]
    mon.refresh()
    assert len([m for m in logged if "not been in touch" in m]) == 1  # once a day
    clock.t += DAY + 1
    mon.refresh()
    assert len([m for m in logged if "not been in touch" in m]) == 2


def test_the_notice_is_on_the_home_page_and_goes_when_it_answers(app, clock, auth):
    one_keeper(app, 5 * DAY, clock)
    kid = store.load(app)[0].id
    answer = {"v": None}
    mon = web_status.Monitor(
        app, now=clock, get_handshakes=lambda: {key(2): clock.t - 5},
        get_status=lambda keeper: answer["v"], log=lambda m: None,
    )  # fmt: skip
    ctx = web.Context(
        directory=app, net=NET, auth=auth, monitor=mon, endpoint=lambda: "x:1",
        reload=lambda: True, now=clock, assets={},
    )  # fmt: skip
    mon.refresh()
    (text,) = ctx.silent()
    assert text.startswith("Sam has not been in touch for 5 days.")
    answer["v"] = status()
    mon.refresh()
    assert ctx.silent() == [] and kid not in mon.silent_keepers()


def test_a_new_keeper_is_not_silent(app, clock):
    one_keeper(app, 100, clock)
    mon, _ = silent_monitor(app, clock)
    mon.refresh()
    assert mon.silent_keepers() == {}


def test_the_clock_survives_a_restart_but_not_the_senders_own_downtime(app, clock):
    one_keeper(app, 10 * DAY, clock)
    mon, _ = silent_monitor(app, clock)
    old = clock.t - 3 * DAY
    kid = store.load(app)[0].id
    mon._last_ok[kid] = old
    mon.refresh()
    assert kid in mon.silent_keepers()
    mon2, _ = silent_monitor(app, clock)
    assert mon2._last_ok[kid] == pytest.approx(old, abs=1)
    saved = json.loads((app / "web" / "seen.json").read_text())
    saved["alive"] = clock.t - 10 * DAY
    (app / "web" / "seen.json").write_text(json.dumps(saved))
    mon3, _ = silent_monitor(app, clock)
    assert mon3._last_ok[kid] == clock.t  # shifted by the ten days, but never into the future


def test_the_silent_limit_can_be_shortened_for_tests(app, clock):
    one_keeper(app, 100, clock)
    mon, logged = silent_monitor(app, clock, silent_seconds=60)
    mon.refresh()
    assert mon.silent_keepers()
    assert any("has not been in touch for 1 minute" in m for m in logged)


def test_silent_words():
    assert "for 2 days." in web_status.silent_text("A", 2.5 * DAY)
    assert "for 1 day." in web_status.silent_text("A", 1.5 * DAY)
    assert "for 3 hours." in web_status.silent_text("A", 3 * 3600 + 5)
    assert "for 1 minute." in web_status.silent_text("A", 5)
    assert "<" not in os.environ.get("NOTHING", "")


# --- the restore guide, the kit instructions and the print view ---------------------------------


GUIDE_TEXT = "# Getting files back\n\nOption A: run `docker run <x>`.\n"


def test_the_guide_page_is_open_without_a_login(site):
    site.ctx.guide = lambda: GUIDE_TEXT
    reply, page = site.go("GET", "/restore-help")
    assert (
        reply.status == 200 and "Option A" in page and "<code>docker run &lt;x&gt;</code>" in page
    )
    assert "Log out" not in page
    assert reply.getheader("Cache-Control") == "no-store"
    csp = reply.getheader("Content-Security-Policy")
    assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp
    assert reply.getheader("X-Content-Type-Options") == "nosniff"
    assert "/restore-help" in site.go("GET", "/")[1]  # the login page links to it
    log_in(site)
    reply, page = site.go("GET", "/restore-help")
    assert reply.status == 200 and "Log out" in page
    assert "/restore-help" in site.go("GET", "/")[1]  # and so does the home page


def test_a_missing_guide_is_a_plain_message(site):
    site.ctx.guide = lambda: None
    reply, page = site.go("GET", "/restore-help")
    assert reply.status == 200 and "not part of this copy" in page


def test_the_kit_text_carries_the_instructions_after_the_kit():
    kit = web_kit.Kit("{CONF}", "pw", "aaaaaaaa-bbbbbbbb", "29 Nov 2026")
    text = web_kit.kit_text(kit, GUIDE_TEXT)
    assert text.index("{CONF}") < text.index("RESTORE INSTRUCTIONS") < text.index("Option A")
    assert web_kit.kit_text(kit) == web_kit.kit_text(kit, None)
    assert "RESTORE INSTRUCTIONS" not in web_kit.kit_text(kit)


def test_the_downloaded_kit_with_instructions_still_reads_back():
    from rbs.sender import restore

    kit = web_kit.Kit('{"Version": 2}', "pw", "0123456789abcdef" * 4, "d")
    parts = restore.parse_kit_text(web_kit.kit_text(kit, GUIDE_TEXT))
    assert parts.config_text == '{"Version": 2}\n' and parts.password == "pw"
    assert parts.master_key == "0123456789abcdef" * 4


def ticket_of(page):
    return re.search(r'action="/kit/print"[^>]*>.*?name="ticket" value="([^"]+)"', page)[1]


def test_the_print_view_needs_the_password_step_and_is_never_cached(site2):
    site2.ctx.guide = lambda: GUIDE_TEXT
    token = site2.token()
    assert site2.go("GET", "/kit/print")[0].status == 404  # not a link anyone can follow
    assert 'action="/kit/print"' not in site2.go("GET", "/kit")[1]
    reply, text = site2.go("POST", "/kit/print", {"token": token})
    assert reply.status == 403 and "aaaaaaaa-bbbbbbbb" not in text and "Type your password" in text
    reply, text = site2.go("POST", "/kit/print", {"token": token, "ticket": "made-up"})
    assert reply.status == 403 and "aaaaaaaa-bbbbbbbb" not in text
    _, kit_page = site2.go("POST", "/kit", {"token": token, "password": PASSWORD})
    assert re.search(r'action="/kit/print"[^>]*>.*?<button>Print</button>', kit_page)
    ticket = ticket_of(kit_page)
    reply, text = site2.go("POST", "/kit/print", {"token": token, "ticket": ticket})
    assert reply.status == 200
    assert reply.getheader("Cache-Control") == "no-store"
    assert (
        "Keep this safe and away from this NAS. Anyone with it and a copy of your backups" in text
    )
    assert "aaaaaaaa-bbbbbbbb" in text and "pw &lt;x&gt;" in text and "{conf}" in text
    assert "Option A" in text and "page-break-before:always" in text and "@media print" in text
    assert "window.print()" in text and "http://" not in text and "https://" not in text
    nonce = re.search(r"script-src 'nonce-([^']+)'", reply.getheader("Content-Security-Policy"))[1]
    assert f'<script nonce="{nonce}">' in text
    reply, text = site2.go("POST", "/kit/print", {"token": token, "ticket": ticket})
    assert reply.status == 403 and "aaaaaaaa-bbbbbbbb" not in text  # one use only


def test_a_ticket_from_another_session_does_not_print(site2):
    token = site2.token()
    _, kit_page = site2.go("POST", "/kit", {"token": token, "password": PASSWORD})
    ticket = ticket_of(kit_page)
    site2.cookie = ""
    log_in(site2)
    reply, text = site2.go("POST", "/kit/print", {"token": site2.token(), "ticket": ticket})
    assert reply.status == 403 and "aaaaaaaa-bbbbbbbb" not in text


def test_the_key_bar_is_on_the_screen_pages_only(site2):
    k = add_keeper(site2)
    _, page = site2.go("GET", f"/screen/{k.id}")
    assert 'id="keybar"' in page and page.count('type="button" data-key=') == 13
    assert 'aria-label="Open the keyboard to type"' in page
    assert "Turn your phone sideways for a bigger screen." in page
    assert "onclick" not in page
    _, home = site2.go("GET", "/")
    assert 'id="keybar"' not in home


def test_the_key_bar_bytes_match_what_the_terminal_sends(site2):
    _, script = site2.go("GET", "/static/screen.js")
    assert "var keys=" in script and "%s" not in script
    assert web_screen.KEYS["up"] == "\x1b[A" and web_screen.KEYS["down"] == "\x1b[B"
    assert web_screen.KEYS["right"] == "\x1b[C" and web_screen.KEYS["left"] == "\x1b[D"
    assert web_screen.KEYS["pageup"] == "\x1b[5~" and web_screen.KEYS["pagedown"] == "\x1b[6~"
    assert web_screen.KEYS["enter"] == "\r" and web_screen.KEYS["esc"] == "\x1b"
    assert web_screen.KEYS["tab"] == "\t" and web_screen.KEYS["backspace"] == "\x7f"
    assert web_screen.KEYS["redraw"] == "\x0c"
    names = {n for n, _, _ in web_screen.KEY_BUTTONS}
    assert names - {"keyboard"} == set(web_screen.KEYS)


def test_names_are_decrypted_with_the_jobs_folder_in_front():
    from rbs import folderlist as fl

    seen = []

    def decrypt(path):
        seen.append(path)
        return "files/" + path.split("/", 1)[1]

    data = {"stops": [{"id": "s1", "job": fl.job_id("ENCF"), "paths": ["aaa/bbb"]}]}
    (stop,) = web_stops.clean(data, decrypt, {fl.job_id("ENCF"): "ENCF"})
    assert seen == ["ENCF/aaa/bbb"] and stop.names == ["files/aaa/bbb"]
    seen.clear()
    web_stops.clean(data, decrypt, {})  # an unknown job: the path as it came
    assert seen == ["aaa/bbb"]


def test_the_closing_texts_say_that_started_work_keeps_running():
    from rbs.sender import web_screen

    for why in ("ended", "idle", "logout"):
        assert "keeps running on the Keeper" in web_screen.REASONS[why]
    assert "30 minutes" in web_screen.REASONS["idle"]


def test_a_keepers_status_is_logged_only_when_it_changes(app, clock):
    one_keeper(app, 100, clock)
    answers = {"v": None}
    logged = []
    mon = web_status.Monitor(
        app, now=clock, get_handshakes=lambda: {key(2): clock() - 5},
        get_status=lambda keeper: answers["v"], log=logged.append,
    )  # fmt: skip
    mon.refresh()
    first = len(logged)
    assert any("connected through the private tunnel" in m for m in logged)
    mon.refresh()
    mon.refresh()
    assert len(logged) == first  # nothing changed: nothing said


def test_no_summary_is_logged_before_the_keeper_has_answered(app, clock):
    one_keeper(app, 100, clock)
    mon, logged = silent_monitor(app, clock)
    mon.refresh()
    assert not any(m.startswith("Keeper Sam:") for m in logged if "private tunnel" not in m)


def test_an_outage_is_logged_once(app, clock):
    one_keeper(app, 100, clock)
    shake = {"at": clock() - 5}
    logged = []
    mon = web_status.Monitor(
        app, now=clock, get_handshakes=lambda: {key(2): shake["at"]},
        get_status=lambda keeper: {"jobs": []} if clock() - shake["at"] < 60 else None,
        log=logged.append,
    )  # fmt: skip
    mon.refresh()
    logged.clear()
    shake["at"] = clock() - 1000  # the private connection goes down
    mon.refresh()
    mon.refresh()
    lines = [m for m in logged if m.startswith("Keeper ")]
    assert len(lines) == 1 and "Can't reach this Keeper" in lines[0]
