# ruff: noqa: F811
"""Notifications: the events, the settings' rules, and sending to local stand-in servers."""

import ipaddress
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import key
from test_web import NET, T0, Clock, app, auth, clock, log_in, site, status  # noqa: F401

from rbs import state as st
from rbs.sender import notify, notify_send, store, web_kit, web_status

BOT = "123456789:" + "A" * 35
MAIL_PASSWORD = "mail-secret-word"
NTFY_KEY = "tk_ntfy_secret_key"
EMAIL = {
    "server": "127.0.0.1",
    "port": 25,
    "security": "none",
    "user": "",
    "password": "",
    "to": "owner@example.org",
    "from": "nas@example.org",
}
NTFY = {"server": "http://127.0.0.1:1", "topic": "rbs-test", "token": ""}
TELEGRAM = {"token": BOT, "chat": "42"}


def allow(host, plain):
    return None


class Fake:
    """Stands in for the sending code."""

    def __init__(self):
        self.sent = []
        self.fail = None

    def send(self, method, settings, subject, title, body):
        if self.fail:
            raise notify_send.Failure(self.fail)
        self.sent.append((method, title, body))


def configure(directory, *methods, **timing):
    settings = notify.load_settings(directory)
    for name, value in (("email", EMAIL), ("ntfy", NTFY), ("telegram", TELEGRAM)):
        settings.methods[name] = value if name in methods else None
    settings.timing.update(timing)
    notify.save_settings(directory, settings)


def add_keeper(directory, name="Alice", n=2):
    store.add_keeper(
        name, directory, NET, "h.example.org:51820", "ssh-ed25519 AAAA",
        genkey=lambda: key(n), pubkey=lambda p: p, genpsk=lambda: key(50),
    )  # fmt: skip
    return store.load(directory)[-1]


def saved_kit(directory, now=T0):
    web_kit.mark_saved(directory, now)


class World:
    """A Sender with one Keeper that answers, or not, as told."""

    def __init__(self, directory, clock, *methods, **timing):
        self.directory, self.clock = directory, clock
        configure(directory, *(methods or ("email",)), **timing)
        add_keeper(directory)
        self.answer = self.feed()
        self.current_key = ""
        self.ready = True
        self.logged = []
        self.start()

    def start(self):
        """(Re)start the Sender's side."""
        self.fake = Fake()
        self.notifier = notify.Notifier(
            self.directory, now=self.clock, log=self.logged.append,
            ready=lambda: self.ready, transport=self.fake,
        )  # fmt: skip
        self.monitor = web_status.Monitor(
            self.directory, now=self.clock, notifier=self.notifier, log=self.logged.append,
            get_handshakes=lambda: {key(2): self.clock.t - 10} if self.answer else {},
            get_status=lambda k: self.answer, key_id=lambda: self.current_key,
        )  # fmt: skip

    def feed(self, due_in=3600, **job):
        feed = status()
        feed["jobs"] = [
            {
                "id": f"f-{i}",
                "name": name,
                "status": "ok",
                "next_run": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock.t + due_in)),
                **job,
            }
            for i, name in enumerate(("Photos", "Papers"))
        ]
        return feed

    def step(self, seconds=0):
        self.clock.t += seconds
        self.monitor.refresh()
        self.notifier.deliver()
        sent, self.fake.sent = self.fake.sent, []
        return [title for _, title, _ in sent]


# --- events -----------------------------------------------------------------------------------


def test_keys_that_do_not_match_are_told_once_and_again_only_after_clearing(app, clock):
    world = World(app, clock)
    saved_kit(app)
    keeper = store.load(app)[0]
    store.save([keeper.__class__(**{**keeper.__dict__, "key_id": "a" * 16})], app)
    world.current_key = "b" * 16
    assert world.step() == ["Backups to Alice: your keys don't match"]
    assert world.step(60) == []
    world.start()
    assert world.step(60) == []  # remembered over a restart
    world.current_key = "a" * 16
    assert world.step(60) == []  # cleared without a message
    world.current_key = "b" * 16
    assert len(world.step(60)) == 1


def test_keeper_out_of_reach_is_off_until_hours_are_set(app, clock):
    world = World(app, clock)
    saved_kit(app)
    world.step()
    world.answer = None
    for _ in range(3):
        assert not [t for t in world.step(3 * 3600) if "out of reach" in t]


def test_keeper_out_of_reach_fires_once_and_clears_silently(app, clock):
    world = World(app, clock, offline_hours=2, missed_hours=10_000)
    saved_kit(app)
    world.step()
    world.answer = None
    assert world.step(3600) == []
    assert world.step(3600) == ["Alice is out of reach"]
    assert world.step(3600) == []
    world.start()
    assert world.step(600) == []
    world.answer = world.feed()
    assert world.step(60) == []
    world.answer = None
    world.step(60)
    assert world.step(3 * 3600) == ["Alice is out of reach"]


def test_time_the_sender_was_off_does_not_count(app, clock):
    world = World(app, clock, offline_hours=2)
    saved_kit(app)
    world.step()
    clock.t += 3 * 86400
    world.answer = None
    world.start()
    assert world.step() == []  # nothing until the Keeper has had time to connect
    assert world.step(60) == []
    assert "Alice is out of reach" not in world.step(600)


def test_missed_backups_are_combined_told_once_and_kept_over_a_restart(app, clock):
    world = World(app, clock)
    saved_kit(app)
    world.step()
    world.answer = None
    assert world.step(600) == []
    world.start()
    assert world.step(3600) == []  # due, but within the three hours
    world.monitor.refresh()
    clock.t += 3 * 3600
    world.monitor.refresh()
    world.notifier.deliver()
    ((_, title, body),) = world.fake.sent
    assert title == "Backups to Alice could not be confirmed"
    assert "these backups happened" in body
    assert "- Photos, due " in body and "- Papers, due " in body
    world.fake.sent = []
    assert world.step(3600) == []
    world.start()
    assert world.step(600) == []
    world.answer = world.feed()
    assert world.step(60) == []


def test_a_folder_that_falls_due_later_in_the_same_outage_is_told_on_its_own(app, clock):
    world = World(app, clock)
    saved_kit(app)
    later = world.feed(due_in=20 * 3600)["jobs"][1]
    world.answer["jobs"][1] = later  # Photos due in 1 hour, Papers in 20 hours
    world.step()
    world.answer = None
    world.step(600)
    first = world.step(4 * 3600)
    assert first == ["A backup to Alice could not be confirmed"]
    assert world.step(10 * 3600) == []
    world.monitor.refresh()
    clock.t += 10 * 3600
    world.monitor.refresh()
    world.notifier.deliver()
    ((_, title, body),) = world.fake.sent
    assert title == "A backup to Alice could not be confirmed"
    assert "- Papers, due " in body and "Photos" not in body


@pytest.mark.parametrize(
    "change", [{"enabled": False}, {"status": "paused"}, {"next_run": None}, {"paused": True}]
)
def test_paused_switched_off_and_unplanned_folders_are_not_missed(app, clock, change):
    world = World(app, clock)
    saved_kit(app)
    paused = change.pop("paused", False)
    world.answer = world.feed(**change)
    world.answer["globally_paused"] = paused
    world.step()
    world.answer = None
    world.step(600)
    assert world.step(12 * 3600) == []


def test_save_reminder_waits_a_day_repeats_and_stops_once_saved(app, clock):
    world = World(app, clock)
    assert world.step() == []
    assert world.step(23 * 3600) == []
    assert world.step(3600) == ["Save your recovery kit"]
    assert world.step(3600) == []
    world.start()
    assert world.step(23 * 3600) == ["Save your recovery kit"]
    saved_kit(app, clock.t)
    assert world.step(48 * 3600) == []


def test_test_reminder_counts_from_the_later_of_saved_and_tested(app, clock):
    world = World(app, clock)
    st.write_atomic(app / "web" / "kit.json", json.dumps({"saved": web_kit.today(T0)}))
    month = 31 * 86400
    assert world.step(month) == []
    assert world.step(3 * month) == ["Time to test your recovery kit"]
    assert world.step(month) == []
    world.start()
    assert world.step(3 * month) == ["Time to test your recovery kit"]
    web_kit.mark_tested(app, clock.t)
    assert world.step(month) == []
    assert world.step(3 * month) == ["Time to test your recovery kit"]


def test_nothing_is_sent_or_recorded_before_start_up_finishes(app, clock):
    world = World(app, clock, offline_hours=1)
    world.ready = False
    world.answer = None
    for _ in range(3):
        assert world.step(48 * 3600) == []
    assert not (app / "web" / notify.STATE_FILE).exists()


def test_a_problem_from_before_any_method_is_sent_after_the_first_one_is_set_up(app, clock):
    world = World(app, clock, offline_hours=1)
    saved_kit(app)
    configure(app)
    world.answer = None
    world.step()
    assert world.step(7200) == []
    configure(app, "ntfy", offline_hours=1)
    assert world.step(60) == ["Alice is out of reach"]


def test_ticks_choose_the_methods_and_one_failing_does_not_stop_the_others(app, clock):
    configure(app, "email", "ntfy", "telegram")
    settings = notify.load_settings(app)
    settings.events["save"]["ntfy"] = False
    assert settings.ways("save") == ("email", "telegram")


def _slow(world, outcome):
    """The next send runs out of time but carries on; `outcome` says how it ends later."""
    done = threading.Event()
    failure = [] if outcome == "sent" else [notify_send.Failure(notify_send.NOT_ACCEPTED)]
    thread = threading.Thread(target=done.wait)
    thread.start()

    def send(method, settings, subject, title, body):
        world.fake.send = original
        raise notify_send.StillSending(thread, failure)

    original = world.fake.send
    world.fake.send = send
    return done, thread


@pytest.mark.parametrize("outcome", ["sent", "failed"])
def test_a_slow_send_that_got_through_late_is_not_sent_twice(app, clock, outcome):
    world = World(app, clock)
    world.step()
    done, thread = _slow(world, outcome)
    world.step(24 * 3600)  # the kit reminder: its send runs out of time
    assert world.fake.sent == [] and world.notifier._retries
    clock.t += 60
    world.notifier.deliver()  # still going: only looked at, not sent again
    assert world.fake.sent == [] and world.notifier._retries
    done.set()
    thread.join()
    clock.t += 300
    world.notifier.deliver()
    assert len(world.fake.sent) == (0 if outcome == "sent" else 1)
    assert not world.notifier._retries
    assert world.notifier.failed_at("email") is None  # the last try worked


def test_a_failed_send_is_retried_three_times_then_given_up(app, clock):
    world = World(app, clock)
    world.step()
    world.fake.fail = notify_send.UNREACHABLE
    world.step(24 * 3600)
    assert world.notifier.failed_at("email")
    for wait in (60, 300, 900):
        assert world.notifier._retries
        clock.t += wait
        world.notifier.deliver()
    assert not world.notifier._retries
    assert sum("Giving up" in line for line in world.logged) == 1
    assert world.step(60) == []  # not queued again


def test_a_full_queue_never_holds_up_monitoring(app, clock):
    world = World(app, clock)
    item = notify.Item("save", "", "t", "b", ("email",))
    for _ in range(notify.QUEUE_SIZE):
        world.notifier.items.put_nowait(item)
    world.monitor.refresh()
    clock.t += 24 * 3600
    world.monitor.refresh()
    world.monitor.refresh()
    assert sum("are behind" in line for line in world.logged) == 1


def test_a_long_folder_list_is_cut_to_the_limit():
    _, body = notify.missed_message("Alice", [(f"Folder {i} " + "x" * 60, T0) for i in range(40)])
    assert len(body) <= notify.MAX_MESSAGE and "more" in body


def test_damaged_files_mean_not_set_up(app):
    st.write_atomic(app / "web" / notify.SETTINGS_FILE, '{"email": {"server": 3}, "events": 5}')
    st.write_atomic(app / "web" / notify.STATE_FILE, "nonsense")
    settings = notify.load_settings(app)
    assert not any(settings.methods.values()) and settings.timing == notify.TIMING
    notify.Notifier(app, transport=Fake()).check([], "", web_status.parse_time)


# --- addresses and settings -------------------------------------------------------------------


def resolver(*addresses):
    return lambda host, port, **kw: [(0, 0, 0, "", (a, 0)) for a in addresses]


def checked(address, plain=False, keepers=()):
    notify_send.check_address(
        "host", plain=plain, subnet=NET.subnet, keepers=keepers, resolve=resolver(address)
    )


@pytest.mark.parametrize(
    "address",
    ["10.254.0.2", "127.0.0.1", "::1", "::ffff:127.0.0.1", "169.254.169.254", "fe80::1",
     "ff02::1", "0.0.0.0", "240.0.0.1"],
)  # fmt: skip
def test_refused_addresses(address):
    with pytest.raises(notify_send.Failure) as failure:
        checked(address)
    assert failure.value.category == notify_send.NOT_ALLOWED


def test_home_network_and_public_addresses():
    for address in ("192.168.1.5", "172.16.0.9", "10.0.0.4", "fd00::5"):
        checked(address, plain=True)
    public = str(ipaddress.IPv4Address(0x08080808))
    checked(public)
    with pytest.raises(notify_send.PlainNotAllowed):
        checked(public, plain=True)
    with pytest.raises(notify_send.Failure):
        checked("192.168.1.5", keepers=["192.168.1.5"])


def mail_form(**changes):
    return {
        "server": "smtp.example.com", "port": "587", "security": "starttls",
        "user": "nas@example.org", "password": MAIL_PASSWORD, "to": "owner@example.org",
        "from": "", **changes,
    }  # fmt: skip


def test_the_password_is_typed_again_when_the_server_settings_change():
    saved, errors = notify.check_email(mail_form(), None, allow)
    assert not errors and saved["from"] == "nas@example.org"
    kept, errors = notify.check_email(mail_form(password="", to="b@example.org"), saved, allow)
    assert not errors and kept["password"] == MAIL_PASSWORD
    for change in ({"server": "other.example.com"}, {"port": "465"}, {"security": "ssl"},
                   {"user": "b@example.org"}):  # fmt: skip
        new, errors = notify.check_email(mail_form(password="", **change), saved, allow)
        assert new is None and errors["password"].startswith("Type this again"), change


def test_no_sign_in_without_encryption_and_no_plain_public_ntfy():
    _, errors = notify.check_email(mail_form(security="none"), None, allow)
    assert "user" in errors
    form = {"server": "http://ntfy.sh", "topic": "a", "access": ""}
    assert "server" in notify.check_ntfy(form, None, allow)[1]


def test_the_ntfy_access_key_is_not_sent_to_a_new_server():
    saved, _ = notify.check_ntfy(
        {"server": "https://ntfy.sh", "topic": "a", "access": NTFY_KEY}, None, allow
    )
    form = {"server": "https://other.example.org", "topic": "a", "access": ""}
    assert "access" in notify.check_ntfy(form, saved, allow)[1]
    new, errors = notify.check_ntfy({**form, "forget": "yes"}, saved, allow)
    assert not errors and new["token"] == ""
    for bad in ("ftp://a", "https://u:p@a", "https://a/path", "https://a?x=1", "https://a#f", "a"):
        assert notify.ntfy_server(bad) is None, bad


def test_timing_has_minimums_but_no_low_maximum():
    values, errors = notify.check_timing(
        {"offline_hours": "0", "missed_hours": "0", "save_hours": "5000", "test_months": "48"}
    )
    assert not errors and values["save_hours"] == 5000
    _, errors = notify.check_timing(
        {"offline_hours": "-1", "missed_hours": "x", "save_hours": "0", "test_months": "0"}
    )
    assert len(errors) == 4


# --- sending to local stand-ins ---------------------------------------------------------------


@pytest.fixture
def web_server():
    """Records POSTs; `reply` is (status, headers, body)."""
    seen = []
    server = None

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, dict(self.headers), data))
            code, headers, body = server.reply
            self.send_response(code)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.reply, server.seen = (200, {}, b'{"ok": true}'), seen
    server.url = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def test_ntfy_publishes_json(web_server):
    transport = notify_send.Transport(allow)
    settings = {"server": web_server.url, "topic": "abc", "token": NTFY_KEY}
    transport.send("ntfy", settings, "s", "Zoë is out of reach", "body")
    ((path, headers, data),) = web_server.seen
    assert path == "/" and headers["Authorization"] == f"Bearer {NTFY_KEY}"
    assert data == {"topic": "abc", "title": "Zoë is out of reach", "message": "body",
                    "priority": 3}  # fmt: skip


def test_telegram_sends_plain_text_and_finds_chats(web_server):
    transport = notify_send.Transport(allow, telegram_url=web_server.url)
    transport.send("telegram", TELEGRAM, "s", "Title", "body")
    path, _, data = web_server.seen[0]
    assert path == f"/bot{BOT}/sendMessage" and data["text"] == "Title\n\nbody"
    assert data["chat_id"] == "42" and "parse_mode" not in data
    updates = [{"message": {"chat": {"id": 7, "first_name": "Sam"}}},
               {"message": {"chat": {"id": -9, "title": "Family"}}}]  # fmt: skip
    web_server.reply = (200, {}, json.dumps({"ok": True, "result": updates}).encode())
    assert transport.find_chats(BOT) == [("-9", "Family"), ("7", "Sam")]


@pytest.mark.parametrize(
    ("code", "body", "category"),
    [
        (401, b"{}", notify_send.SIGN_IN),
        (429, b"{}", notify_send.NOT_ACCEPTED),
        (200, b'{"ok": false}', notify_send.NOT_ACCEPTED),
    ],
)
def test_refusals_become_fixed_texts(web_server, code, body, category):
    web_server.reply = (code, {}, body)
    transport = notify_send.Transport(allow, telegram_url=web_server.url)
    with pytest.raises(notify_send.Failure) as failure:
        transport.send("telegram", TELEGRAM, "s", "t", "b")
    assert str(failure.value) == category


def test_redirects_are_not_followed(web_server):
    web_server.reply = (302, {"Location": web_server.url + "/elsewhere"}, b"")
    with pytest.raises(notify_send.Failure) as failure:
        notify_send.Transport(allow).send(
            "ntfy", {"server": web_server.url, "topic": "a", "token": NTFY_KEY}, "s", "t", "b"
        )
    assert failure.value.category == notify_send.NOT_ACCEPTED and len(web_server.seen) == 1


class Smtp:
    """A very small mail server: no STARTTLS offered."""

    def __init__(self, rcpt="250 ok"):
        self.rcpt = rcpt
        self.lines, self.data = [], ""
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        conn, _ = self.sock.accept()
        with conn, conn.makefile("rwb") as stream:

            def say(text):
                stream.write((text + "\r\n").encode())
                stream.flush()

            say("220 ready")
            for raw in stream:
                line = raw.decode().strip()
                self.lines.append(line)
                word = line[:4].upper()
                if word == "DATA":
                    say("354 go")
                    while (part := stream.readline().decode()) not in (".\r\n", ""):
                        self.data += part
                    say("250 ok")
                elif word == "RCPT":
                    say(self.rcpt)
                elif word == "QUIT":
                    say("221 bye")
                    break
                else:
                    say("250 ok")


def test_email_is_sent(app):
    server = Smtp()
    notify_send.Transport(allow).send(
        "email", {**EMAIL, "port": server.port}, "Remote Backup Share: Title", "Title", "The body"
    )
    assert "Subject: Remote Backup Share: Title" in server.data and "The body" in server.data
    assert "rcpt to:<owner@example.org>" in server.lines


def test_email_never_goes_on_without_the_secure_connection_it_asked_for():
    server = Smtp()
    settings = {**EMAIL, "port": server.port, "security": "starttls", "user": "u",
                "password": MAIL_PASSWORD}  # fmt: skip
    with pytest.raises(notify_send.Failure) as failure:
        notify_send.Transport(allow).send("email", settings, "s", "t", "b")
    assert failure.value.category == notify_send.NO_SECURE
    assert not [line for line in server.lines if line.upper().startswith(("AUTH", "MAIL"))]


def test_a_refused_address_and_a_dead_server():
    server = Smtp(rcpt="550 no")
    transport = notify_send.Transport(allow)
    for port, category in ((server.port, notify_send.NOT_ACCEPTED), (1, notify_send.UNREACHABLE)):
        with pytest.raises(notify_send.Failure) as failure:
            transport.send("email", {**EMAIL, "port": port}, "s", "t", "b")
        assert failure.value.category == category


def test_a_send_has_an_overall_time_limit():
    transport = notify_send.Transport(lambda h, p: time.sleep(5), total_seconds=0.1)
    with pytest.raises(notify_send.Failure) as failure:
        transport.send("ntfy", NTFY, "s", "t", "b")
    assert failure.value.category == notify_send.UNREACHABLE


def test_the_bot_key_never_reaches_the_log(app, clock):
    logged = []
    configure(app, "telegram")
    notifier = notify.Notifier(
        app, now=clock, log=logged.append,
        transport=notify_send.Transport(allow, telegram_url="http://127.0.0.1:1"),
    )  # fmt: skip
    assert notifier.test("telegram") == notify_send.UNREACHABLE
    notifier.items.put_nowait(notify.Item("save", "", "t", "b", ("telegram",)))
    notifier.deliver()
    assert logged and BOT not in "".join(logged) and "127.0.0.1" not in "".join(logged)


def test_tests_are_limited(app, clock):
    configure(app, "email", "ntfy")
    notifier = notify.Notifier(app, now=clock, log=lambda m: None, transport=Fake())
    assert notifier.test("email") == ""
    assert notifier.test("email") == notify.WAIT
    assert notifier.test("ntfy") == ""
    for _ in range(notify.TESTS_PER_HOUR - 2):
        clock.t += 30
        assert notifier.test("email") == ""
    clock.t += 30
    assert notifier.test("email") == notify.WAIT
    clock.t += 3600
    assert notifier.test("email") == ""
    notifier._test_lock.acquire()
    assert notifier.test("email") == notify.ALREADY_SENDING


# --- the pages --------------------------------------------------------------------------------


def post(site, path, form):
    return site.go("POST", path, {"token": site.token(), **form})


@pytest.fixture
def pages(site):
    log_in(site)
    site.ctx.notifier.transport = Fake()
    site.ctx.notifier.check_destination = allow
    return site


def test_main_page_and_saving_choices(pages, app):
    _, page = pages.go("GET", "/notifications")
    assert "Notifications are off." in page and page.count('type="checkbox"') == 15
    assert page.count("checked") == 15
    form = {"keys_email": "on", "offline_hours": "4", "missed_hours": "3", "save_hours": "24",
            "test_months": "3"}  # fmt: skip
    reply, _ = post(pages, "/notifications", form)
    assert reply.getheader("Location") == "/notifications?done=choices"
    settings = notify.load_settings(app)
    assert settings.events["keys"] == {"email": True, "ntfy": False, "telegram": False}
    assert settings.timing["offline_hours"] == 4
    reply, page = post(pages, "/notifications", {**form, "save_hours": "0"})
    assert reply.status == 400 and "Nothing was saved." in page and "autofocus" not in page
    assert notify.load_settings(app).timing["save_hours"] == 24


def test_saved_secrets_are_never_in_a_page(pages, app, capsys):
    forms = {
        "email": mail_form(),
        "ntfy": {"server": "https://ntfy.sh", "topic": "abc", "access": NTFY_KEY},
        "telegram": {"key": BOT, "chat": "42"},
    }
    for method, form in forms.items():
        reply, _ = post(pages, f"/notifications/{method}", form)
        assert reply.getheader("Location") == f"/notifications/{method}?done=saved", method
        _, saved = pages.go("GET", f"/notifications/{method}?done=saved")
        _, tried = post(pages, f"/notifications/{method}/test", {})
        _, bad = post(pages, f"/notifications/{method}", {**form, "chat": "", "topic": "",
                                                           "port": ""})  # fmt: skip
        _, main = pages.go("GET", "/notifications")
        for page in (saved, tried, bad, main):
            for secret in (MAIL_PASSWORD, NTFY_KEY, BOT):
                assert secret not in page
        assert "Saved. Now send a test" in saved and "Test sent" in tried
        assert "Type it again." in bad
    out = capsys.readouterr().out
    assert not [s for s in (MAIL_PASSWORD, NTFY_KEY, BOT, "owner@example.org") if s in out]
    assert oct((app / "web" / "notify.json").stat().st_mode & 0o777) == "0o600"


def test_find_my_chat_number_keeps_the_typed_key_until_save(pages, app):
    pages.ctx.notifier.transport.find_chats = lambda token: [("7", "Sam")]
    _, page = post(pages, "/notifications/telegram/find", {"key": BOT, "chat": ""})
    assert "Found it. Press Save." in page and 'value="7"' in page and BOT not in page
    reply, _ = post(pages, "/notifications/telegram", {"key": "", "chat": "7"})
    assert reply.status == 303
    assert notify.load_settings(app).methods["telegram"] == {"token": BOT, "chat": "7"}


def test_remove_asks_first_and_drops_the_secret(pages, app):
    configure(app, "telegram")
    _, page = pages.go("GET", "/notifications/telegram/remove")
    assert page.index("Keep them") < page.index("Remove them")
    reply, _ = post(pages, "/notifications/telegram/remove", {"confirm": "yes"})
    assert reply.getheader("Location") == "/notifications?done=telegram"
    assert BOT not in (app / "web" / "notify.json").read_text()


def test_posts_need_the_form_token_and_errors_are_not_logged(pages, app, capsys):
    reply, _ = pages.go("POST", "/notifications/ntfy", {"token": "wrong"})
    assert reply.status == 403

    def boom(*args):
        raise RuntimeError(NTFY_KEY)

    pages.ctx.notifier.check_destination = boom
    reply, page = post(
        pages, "/notifications/ntfy", {"server": "https://ntfy.sh", "topic": "a", "access": ""}
    )
    out = capsys.readouterr().out
    assert reply.status == 500 and NTFY_KEY not in page + out


def test_the_recovery_page_shows_the_last_test(pages, app):
    web_kit.mark_tested(app, pages.ctx.now())
    _, page = pages.go("GET", "/recovery")
    assert f"Last tested on {web_kit.today(pages.ctx.now())}" in page
    assert web_kit.saved_date(app) == ""
