import http.client
import json
import re
import threading
import time
from urllib.parse import urlencode

import pytest
from conftest import key

from rbs import state as st
from rbs.sender import pairing, store, web, web_auth, web_p3, web_p6, web_status

NET = store.Network.parse(None, None)
T0 = 1_800_000_000.0
PASSWORD = "correct horse battery"


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t


@pytest.fixture
def app(tmp_path):
    st.write_atomic(tmp_path / "wg" / "public.key", key(1) + "\n")
    st.write_atomic(tmp_path / "wg" / "private.key", key(9) + "\n")
    return tmp_path


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def auth(app, clock):
    a = web_auth.Auth(app, now=clock)
    assert a.apply_env_password(PASSWORD) == "saved"
    return a


# --- password ---------------------------------------------------------------------------------


def test_password_is_stored_as_a_hash_and_only_changed_when_different(app, clock):
    a = web_auth.Auth(app, now=clock)
    assert a.apply_env_password(None) == "none"
    assert a.apply_env_password("") == "none"
    assert not a.has_password()
    assert a.apply_env_password(PASSWORD) == "saved"
    saved = (app / "web" / "password.json").read_text()
    assert PASSWORD not in saved
    assert oct((app / "web" / "password.json").stat().st_mode & 0o777) == "0o600"
    assert a.apply_env_password(PASSWORD) == "unchanged"
    assert (app / "web" / "password.json").read_text() == saved  # same salt, nothing rewritten
    assert a.attempt(PASSWORD).kind == "ok"


def test_new_password_ends_sessions_and_clears_the_lock(app, clock, auth):
    token = auth.attempt(PASSWORD).token
    assert auth.session(token)
    for _ in range(5):
        auth.attempt("wrong")
    assert auth.locked_until()
    assert auth.apply_env_password("another long password") == "saved"
    assert auth.session(token) is None
    assert not auth.locked_until()
    assert auth.attempt(PASSWORD).kind == "wrong"
    assert auth.attempt("another long password").kind == "ok"


def test_setting_does_not_undo_a_change_and_a_new_one_resets(app, clock, auth):
    assert auth.change_password(PASSWORD, "changed on the page").kind == "ok"
    again = web_auth.Auth(app, now=clock)  # a restart with the old setting still there
    assert again.apply_env_password(PASSWORD) == "unchanged"
    assert again.attempt("changed on the page").kind == "ok"
    assert again.attempt(PASSWORD).kind == "wrong"
    assert again.apply_env_password("a different setting") == "saved"
    assert again.attempt("a different setting").kind == "ok"
    assert again.apply_env_password("a different setting") == "unchanged"
    assert "a different setting" not in (app / "web" / "applied.json").read_text()


def test_install_from_before_the_record_existed(app, clock):
    a = web_auth.Auth(app, now=clock)
    a._store_hash("password.json", PASSWORD)  # saved by an older version, no applied.json
    assert not (app / "web" / "applied.json").exists()
    assert a.apply_env_password(PASSWORD) == "unchanged"
    assert (app / "web" / "applied.json").exists()
    assert a.apply_env_password("another long password") == "saved"


def test_change_password_ends_all_sessions_and_counts_wrong_tries(app, clock, auth):
    one, two = auth.attempt(PASSWORD).token, auth.attempt(PASSWORD).token
    for _ in range(4):
        assert auth.change_password("wrong", "new password here").kind == "wrong"
    assert auth.change_password("wrong", "new password here").kind == "locked"
    assert auth.change_password(PASSWORD, "new password here").kind == "locked"
    clock.t += 15 * 60 + 1
    assert auth.change_password(PASSWORD, "new password here").kind == "ok"
    assert auth.session(one) is None and auth.session(two) is None
    assert auth.attempt(PASSWORD).kind == "wrong"
    assert auth.attempt("new password here").kind == "ok"


def test_too_short_password_is_not_stored(app, clock):
    a = web_auth.Auth(app, now=clock)
    assert a.apply_env_password("short") == "too_short"
    assert not a.has_password()
    assert a.attempt("short").kind == "no_password"


def test_too_short_does_not_replace_an_existing_password(app, clock, auth):
    assert auth.apply_env_password("short") == "too_short"
    assert auth.attempt(PASSWORD).kind == "ok"


# --- lock-out ---------------------------------------------------------------------------------


def test_five_wrong_passwords_lock_for_fifteen_minutes(app, clock, auth):
    for _ in range(4):
        assert auth.attempt("nope").kind == "wrong"
    last = auth.attempt("nope")
    assert last.kind == "locked" and last.until == T0 + 900
    assert auth.attempt(PASSWORD).kind == "locked"  # the right one is refused too
    clock.t += 899
    assert auth.attempt(PASSWORD).kind == "locked"
    clock.t += 2
    assert auth.attempt(PASSWORD).kind == "ok"


def test_lock_survives_a_restart(app, clock, auth):
    for _ in range(5):
        auth.attempt("nope")
    again = web_auth.Auth(app, now=clock)
    assert again.apply_env_password(PASSWORD) == "unchanged"
    assert again.attempt(PASSWORD).kind == "locked"


def test_failed_count_survives_a_restart_and_resets_on_success(app, clock, auth):
    for _ in range(3):
        auth.attempt("nope")
    again = web_auth.Auth(app, now=clock)
    assert again.attempt("nope").kind == "wrong"  # the 4th
    assert again.attempt(PASSWORD).kind == "ok"  # resets the count
    for _ in range(4):
        assert again.attempt("nope").kind == "wrong"
    assert again.attempt("nope").kind == "locked"


def test_after_the_lock_ends_the_count_starts_again(app, clock, auth):
    for _ in range(5):
        auth.attempt("nope")
    clock.t += 901
    assert auth.attempt("nope").kind == "wrong"


def test_lock_time_can_be_shortened(app, clock):
    a = web_auth.Auth(app, now=clock, lockout_seconds=3)
    a.apply_env_password(PASSWORD)
    for _ in range(5):
        a.attempt("nope")
    clock.t += 4
    assert a.attempt(PASSWORD).kind == "ok"


# --- sessions ---------------------------------------------------------------------------------


def test_only_a_hash_of_the_session_token_is_saved(app, auth):
    token = auth.attempt(PASSWORD).token
    saved = (app / "web" / "sessions.json").read_text()
    assert token not in saved
    assert len(json.loads(saved)) == 1


def test_session_ends_after_two_idle_hours(app, clock, auth):
    token = auth.attempt(PASSWORD).token
    clock.t += 3600
    assert auth.session(token)
    clock.t += 7199
    assert auth.session(token)  # used again within two hours
    clock.t += 7201
    assert auth.session(token) is None


def test_session_ends_after_twelve_hours_even_when_busy(app, clock, auth):
    token = auth.attempt(PASSWORD).token
    for _ in range(11):
        clock.t += 3600
        assert auth.session(token)
    clock.t += 3601
    assert auth.session(token) is None


def test_log_out_ends_the_session(auth):
    token = auth.attempt(PASSWORD).token
    auth.end(token)
    assert auth.session(token) is None
    assert auth.session("") is None


def test_form_token_check(auth):
    session = auth.session(auth.attempt(PASSWORD).token)
    assert web_auth.form_token_ok(session, session.csrf)
    assert not web_auth.form_token_ok(session, "")
    assert not web_auth.form_token_ok(session, session.csrf + "x")


# --- words ------------------------------------------------------------------------------------

NOW = 1_800_000_000.0


def iso(seconds_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - seconds_ago))


def status(job_status="ok", *, confirmed=True, stops=0, running=None, paused=False, **job):
    return {
        "format": 1,
        "globally_paused": paused,
        "running": running,
        "email": {"configured": True, "confirmed": confirmed},
        "space": {"used_bytes": 5_000_000_000, "limit_bytes": 100_000_000_000},
        "jobs": [
            {
                "id": "sender",
                "status": job_status,
                "last_success": iso(3 * 3600),
                "next_run": iso(-3600),
                "open_safety_stops": stops,
                **job,
            }
        ],
    }


def words(**kw):
    return web_status.describe(NOW, NOW - 30, status(**kw))


@pytest.mark.parametrize(
    ("job_status", "text", "level"),
    [
        ("ok", "Backing up normally. Last copy 3 hours ago.", "ok"),
        ("running", "Copying now.", "busy"),
        ("warning", "Copy is overdue.", "warn"),
        ("failed", "Last copy failed.", "bad"),
        ("blocked", "The last copy was held back to protect your files.", "warn"),
        ("attention", "This Keeper needs your attention.", "warn"),
        ("paused", "Paused.", "warn"),
        ("never_run", "No copy yet.", "wait"),
        ("switched_off", "This backup is switched off.", "warn"),
        ("something_new", "This Keeper reports something this page does not know yet.", "warn"),
    ],
)
def test_every_job_status_has_plain_words(job_status, text, level):
    row = words(job_status=job_status)
    assert (row.text, row.level) == (text, level)


@pytest.mark.parametrize(
    ("code", "sentence"),
    [
        ("lost_during_copy", "Your NAS went out of reach during the copy."),
        ("source_unavailable", "The Keeper could not reach your files."),
        ("skipped_space", "The Keeper ran out of space."),
        ("safety_stop", "It was stopped to protect your files."),
        (
            "error",
            "Something went wrong on the Keeper. Its owner can see more in the Keeper's log.",
        ),
    ],
)
def test_failed_copy_explains_problem_first(code, sentence):
    row = words(job_status="failed", last_problem=code)
    assert row.detail == f"{sentence} {words(job_status='failed').detail}"


@pytest.mark.parametrize(
    "job", [{}, {"last_problem": None}, {"last_problem": "unknown"}, {"last_problem": []}]
)
def test_failed_copy_without_known_problem_keeps_detail(job):
    row = words(job_status="failed", **job)
    last = web_status.clock(NOW - 3 * 3600)
    assert row.detail == f"Last copy {last}. Using 5.0 GB of 100.0 GB."


def test_failed_copy_with_attention_required():
    feed = status(job_status="failed", retrying=False)
    feed["overall"] = "attention_required"
    row = web_status.describe(NOW, NOW - 30, feed)
    assert (row.text, row.level) == ("Last copy failed.", "bad")


def december_feed(*, count=1, **job):
    feed = status(
        last_success="2026-12-13T03:44:00",
        next_run="2026-12-15T02:00:00",
    )
    feed["overall"] = "attention_required"
    feed["jobs"] = [
        {**feed["jobs"][0], "id": f"f-{i}", "name": f"Folder {i}", **job} for i in range(count)
    ]
    return feed


def december_row(feed, when="2026-12-14T06:40:00"):
    now = web_status.parse_time(when)
    return now, web_status.describe(now, now - 30, feed)


@pytest.mark.parametrize(
    ("case", "level", "badge", "headline", "sentence", "summary"),
    [
        (
            "missed",
            "missed",
            "Missed",
            "Not everything is backed up: 3 folders missed their latest copy.",
            "Last night's copy didn't happen. Next try 15 Dec, 02:00.",
            "Last night's copy didn't happen for 3 folders. Next try 15 Dec, 02:00.",
        ),
        (
            "retry",
            "retry",
            "Retrying",
            "Not everything is backed up: 2 folders missed their latest copy.",
            "Last night's copy didn't happen. Trying again every 15 minutes.",
            "Last night's copy didn't happen for 2 folders. Trying again every 15 minutes.",
        ),
        (
            "owner",
            "owner",
            "Needs attention",
            "A Keeper needs its owner's attention.",
            "This Keeper needs its owner's attention.",
            "This Keeper needs its owner's attention.",
        ),
        ("normal", "ok", "Backed up", "Everything is backed up.", "Backing up normally.", None),
        ("running", "busy", "Copying now", "Copying now.", "Copying now.", "Copying now."),
    ],
)
def test_latest_planned_copy_on_home_and_folder_pages(
    case, level, badge, headline, sentence, summary
):
    if case == "missed":
        feed = december_feed(count=3, last_result="success")
    elif case == "retry":
        feed = december_feed(count=2, retrying=True)
        feed["jobs"][0]["status"] = "failed"
    elif case in ("owner", "normal"):
        feed = december_feed(last_success="2026-12-14T03:44:00")
        if case == "normal":
            feed["overall"] = "ok"
    else:
        feed = december_feed()
        feed["running"] = {"job": "f-0"}
    now, row = december_row(feed)
    assert row.level == level
    if summary:
        assert row.text == summary
    assert len(row.folders) == len(feed["jobs"])
    for _, folder_text, folder_level in row.folders:
        assert sentence in folder_text
        assert folder_level == level
    if level in ("missed", "retry"):
        assert "Last copy 13 Dec, 03:44." in row.detail
        assert "Next copy" not in row.detail

    keeper = store.Keeper("id", "Keeper", "", "", "", "", "", "")
    home = web.home_page([keeper], [], {keeper.id: row}, now, "token")
    detail = web_p3.keeper_page(keeper, row, "token", kit_saved=True)
    names = [name for name, _, _ in row.folders]
    files = "".join(web_p6.folder_rows(names, [(keeper.name, row)], now))
    for page in (home, detail, files):
        assert f">{badge}</span>" in page
        if level != "ok":
            assert "Everything is backed up" not in page
            assert ">Backed up</span>" not in page
            assert 'class="ui-badge ui-ok"' not in page
    headline_kind = level if level in ("ok", "busy") else "attention"
    assert f'class="ui-status ui-{headline_kind}"' in home
    assert headline in home.replace("&#x27;", "'")
    if level != "ok":
        assert 'class="ui-status ui-ok"' not in home
    if level in ("missed", "retry"):
        assert "Last successful copy 1 day ago." in files


@pytest.mark.parametrize(
    ("when", "next_run", "expected"),
    [
        ("2026-12-15T06:40:00", "2026-12-15T02:00:00", "The copy planned for 14 Dec, 02:00"),
        ("2026-12-14T16:40:00", "2026-12-15T14:00:00", "The copy planned for 14 Dec, 14:00"),
    ],
)
def test_missed_copy_outside_last_night(when, next_run, expected):
    _, row = december_row(december_feed(next_run=next_run), when)
    assert row.level == "missed"
    assert row.text.startswith(f"{expected} didn't happen. Next try ")


@pytest.mark.parametrize(
    "job_fields",
    [
        {"last_success": None},
        {"last_success": "garbled"},
        {"next_run": None},
        {"next_run": "garbled"},
        {"enabled": False},
        {"last_success": "2026-12-14T02:00:00"},
        {"status": "failed", "retrying": 1},
    ],
)
def test_missed_state_requires_an_enabled_ok_job_with_an_older_copy(job_fields):
    feed = december_feed(**job_fields)
    assert web_status.missed_state(feed["jobs"][0], feed) is None


def test_retry_without_a_planned_time():
    feed = december_feed(status="failed", retrying=True, next_run=None, enabled=False)
    assert web_status.missed_state(feed["jobs"][0], feed) == "retry"
    _, row = december_row(feed)
    assert row.level == "retry"
    assert row.text == "The latest copy didn't happen. Trying again every 15 minutes."


def test_email_not_confirmed_comes_first():
    row = words(job_status="paused", confirmed=False, stops=2)
    assert row.text == "Waiting for you to set up email."


def test_open_safety_stops():
    row = words(stops=2)
    assert row.text == "Paused: a safety stop needs you."
    assert "2 changes" in row.detail


def test_running_and_global_pause():
    assert words(running={"job": "sender", "started": iso(5)}).text == "Copying now."
    assert words(paused=True).text == "Paused."


def test_unreachable_without_a_connection():
    row = web_status.describe(NOW, NOW - 400, status(), last_ok=NOW - 500)
    assert row.text.startswith("Can't reach this Keeper since ")
    assert row.level == "bad" and "connection is down" in row.detail


def test_unreachable_when_the_status_does_not_answer():
    row = web_status.describe(NOW, NOW - 10, None, last_ok=None)
    assert row.text.startswith("Can't reach this Keeper since ")
    assert "did not answer" in row.detail


def test_never_connected():
    assert web_status.describe(NOW, 0, None).text == "Can't reach this Keeper yet."


def test_no_jobs():
    row = web_status.describe(NOW, NOW - 5, {"email": {"confirmed": True}, "jobs": []})
    assert row.text == "No backup is set up yet."


def test_odd_values_do_not_break_the_words():
    odd = {"email": "x", "jobs": [{"id": "sender", "open_safety_stops": "many"}, 5], "space": 3}
    assert web_status.describe(NOW, NOW - 5, odd).level == "warn"


def test_monitor_only_asks_keepers_with_a_connection(app):
    for name, n in (("A", 2), ("B", 3)):
        store.add_keeper(
            name, app, NET, "h.example.org:51820", "ssh-ed25519 AAAA",
            genkey=lambda n=n: key(n), pubkey=lambda p: p, genpsk=lambda: key(50),
        )  # fmt: skip
    asked = []

    def get_status(keeper):
        asked.append(keeper.name)
        return status()

    mon = web_status.Monitor(
        app, now=lambda: NOW, get_handshakes=lambda: {key(2): NOW - 20}, get_status=get_status
    )
    mon.refresh()
    rows, checked = mon.snapshot()
    assert asked == ["A"] and checked == NOW
    texts = {k.name: rows[k.id].text for k in store.load(app)}
    assert texts["A"].startswith("Backing up normally")
    assert texts["B"].startswith("Can't reach this Keeper")


def test_monitor_says_a_backup_is_running_only_from_a_recent_answer(app):
    store.add_keeper(
        "A", app, NET, "h.example.org:51820", "ssh-ed25519 AAAA",
        genkey=lambda: key(2), pubkey=lambda p: p, genpsk=lambda: key(50),
    )  # fmt: skip
    clock = [NOW]
    answer = [{**status(), "running": {"job": "sender"}}]
    mon = web_status.Monitor(
        app, now=lambda: clock[0], get_handshakes=lambda: {key(2): clock[0] - 20},
        get_status=lambda k: answer[0],
    )  # fmt: skip
    assert not mon.backups_running()  # nothing asked yet
    mon.refresh()
    assert mon.backups_running() and mon.running_keepers() == ["A"]
    clock[0] += web_status.RUNNING_MAX_AGE + 1  # no newer answer: it does not count
    assert not mon.backups_running()
    answer[0] = {**status(), "running": None}
    mon.refresh()
    assert not mon.backups_running()


# --- the server -------------------------------------------------------------------------------


class Page:
    def __init__(self, server, clock):
        self.port = server.server_address[1]
        self.cookie = ""

    def go(self, method, path, form=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        head = {"Host": f"127.0.0.1:{self.port}", **(headers or {})}
        if self.cookie:
            head["Cookie"] = self.cookie
        body = None
        if form is not None:
            body = urlencode(form)
            head["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request(method, path, body, head)
        reply = conn.getresponse()
        text = reply.read().decode("utf-8")
        cookie = reply.getheader("Set-Cookie")
        if cookie:
            self.cookie = cookie.split(";")[0] if not cookie.startswith(f"{web.COOKIE}=;") else ""
        conn.close()
        return reply, text

    def token(self, path="/"):
        return re.search(r'name="token" value="([^"]+)"', self.go("GET", path)[1])[1]


@pytest.fixture
def site(app, clock, auth, monkeypatch):
    original = pairing.invite
    monkeypatch.setattr(
        pairing,
        "invite",
        lambda name, d, net, ep: original(
            name, d, net, ep, now=clock, genkey=lambda: key(20), pubkey=lambda p: key(21),
            genpsk=lambda: key(22), token=lambda: "t" * 32,
        ),
    )  # fmt: skip
    reloads = []
    ctx = web.Context(
        directory=app, net=NET, auth=auth, monitor=web_status.Monitor(app, now=clock),
        endpoint=lambda: store.parse_endpoint("home.example.org:51820"),
        reload=lambda: reloads.append(1) or True, links=lambda: (3, []),
        env_password="saved", now=clock,
    )  # fmt: skip
    server = web.make_server(ctx, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    page = Page(server, clock)
    page.ctx, page.reloads = ctx, reloads
    yield page
    server.shutdown()
    server.server_close()


def log_in(site):
    reply, _ = site.go("POST", "/login", {"password": PASSWORD})
    assert reply.status == 303 and site.cookie


def test_every_reply_has_the_safety_headers(site):
    for method, path, form in (("GET", "/", None), ("GET", "/nothing", None),
                               ("POST", "/login", {"password": "x"})):  # fmt: skip
        reply, _ = site.go(method, path, form)
        assert reply.getheader("X-Content-Type-Options") == "nosniff"
        assert reply.getheader("Referrer-Policy") == "same-origin"
        assert reply.getheader("Cache-Control") == "no-store"
        csp = reply.getheader("Content-Security-Policy")
        assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp
        assert "form-action 'self'" in csp


def test_login_page_without_a_password(app, clock):
    a = web_auth.Auth(app, now=clock)
    ctx = web.Context(
        directory=app, net=NET, auth=a, monitor=web_status.Monitor(app),
        endpoint=lambda: "x:1", reload=lambda: True, env_password="too_short",
    )  # fmt: skip
    server = web.make_server(ctx, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        _, text = Page(server, clock).go("GET", "/")
    finally:
        server.shutdown()
        server.server_close()
    assert "No password has been set yet" in text and "SENDER_PASSWORD" in text
    assert "too short" in text and '<input id="p"' not in text


def test_login_logout_and_cookie_flags(site):
    reply, text = site.go("GET", "/")
    assert "Log in" in text and web.ENV_NOTICE not in text
    reply, _ = site.go("POST", "/login", {"password": "wrong"})
    assert reply.status == 401
    reply, _ = site.go("POST", "/login", {"password": PASSWORD})
    cookie = reply.getheader("Set-Cookie")
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Path=/" in cookie
    assert "Secure" not in cookie
    _, text = site.go("GET", "/")
    assert "<h1>Home</h1>" in text
    assert web.ENV_NOTICE in text
    assert "3 links in your files are not being backed up" in text
    token = site.token()
    site.go("POST", "/logout", {"token": token})
    assert "Log in" in site.go("GET", "/")[1]


def test_home_refresh_can_be_paused_and_the_password_notice_stays_on_home(site):
    site.go("POST", "/login", {"password": PASSWORD})
    _, home = site.go("GET", "/")
    assert '<meta http-equiv="refresh" content="60">' in home
    assert 'href="/?pause=1">Pause updates</a>' in home
    _, paused = site.go("GET", "/?pause=1")
    assert 'http-equiv="refresh"' not in paused
    assert 'href="/">Updates paused. Turn them back on</a>' in paused
    for path in ("/add", "/kit", "/skip", "/password", "/restore-help"):
        assert web.ENV_NOTICE not in site.go("GET", path)[1]


def test_secure_flag_only_behind_https_proxy(site):
    reply, _ = site.go("POST", "/login", {"password": PASSWORD}, {"X-Forwarded-Proto": "https"})
    assert "Secure" in reply.getheader("Set-Cookie")


def test_five_wrong_passwords_lock_the_page(site):
    for _ in range(4):
        assert site.go("POST", "/login", {"password": "x"})[0].status == 401
    reply, text = site.go("POST", "/login", {"password": "x"})
    assert reply.status == 429 and "try again at" in text
    reply, text = site.go("POST", "/login", {"password": PASSWORD})
    assert reply.status == 429 and not site.cookie
    assert "try again at" in site.go("GET", "/")[1]


def test_posts_need_the_form_token_and_a_matching_origin(site):
    log_in(site)
    token = site.token()
    form = {"name": "Sam", "token": token}
    assert site.go("POST", "/add", {"name": "Sam"})[0].status == 403
    assert site.go("POST", "/add", {"name": "Sam", "token": "bad"})[0].status == 403
    bad = {"Origin": "http://evil.example"}
    assert site.go("POST", "/add", form, bad)[0].status == 403
    assert site.go("POST", "/add", form, {"Referer": "http://evil.example/x"})[0].status == 403
    assert site.go("POST", "/add", form, {"Origin": "null"})[0].status == 403
    assert store.load_waiting(site.ctx.directory) == []
    ok = {"Origin": f"http://127.0.0.1:{site.port}"}
    assert site.go("POST", "/add", form, ok)[0].status == 200


def test_post_without_a_session_is_refused(site):
    assert site.go("POST", "/add", {"name": "Sam", "token": "x"})[0].status == 403
    assert site.go("GET", "/add")[0].status == 303


def test_big_or_odd_bodies_are_refused(site):
    log_in(site)
    assert site.go("POST", "/add", {"name": "x" * 9000})[0].status == 400
    conn = http.client.HTTPConnection("127.0.0.1", site.port, timeout=5)
    conn.request("POST", "/login", b"{}", {"Content-Type": "application/json"})
    assert conn.getresponse().status == 400


def test_add_shows_the_code_once_and_cancel_removes_it(site):
    log_in(site)
    token = site.token("/keepers/add")
    reply, text = site.go("POST", "/add", {"name": "Sam <b>&", "token": token})
    assert reply.status == 200
    code = re.search(r"<pre>(RBS1-[A-Za-z0-9_-]+)</pre>", text)[1]
    assert code.startswith("RBS1-")
    assert "RBS_PAIRING_CODE" in text and "Copy" in text
    assert "<b>" not in text and "Sam &lt;b&gt;&amp;" in text
    nonce = re.search(r'<script nonce="([^"]+)"', text)[1]
    assert f"'nonce-{nonce}'" in reply.getheader("Content-Security-Policy")
    assert site.reloads
    _, home = site.go("GET", "/")
    assert code not in home
    assert "Waiting for Sam &lt;b&gt;&amp; to pair." in home and "Code runs out" in home
    entry = store.load_waiting(site.ctx.directory)[0]
    reply, _ = site.go("POST", f"/cancel/{entry.id}", {"token": token})
    assert reply.status == 303
    assert store.load_waiting(site.ctx.directory) == []
    assert "The code was cancelled." in site.go("GET", "/?done=cancelled")[1]


def test_add_with_a_used_name_or_no_endpoint_gives_plain_errors(site):
    log_in(site)
    token = site.token("/keepers/add")
    site.go("POST", "/add", {"name": "Sam", "token": token})
    reply, text = site.go("POST", "/add", {"name": "Sam", "token": token})
    assert reply.status == 400 and "already exists or has a code waiting" in text
    site.ctx.endpoint = lambda: store.parse_endpoint(None)
    reply, text = site.go("POST", "/add", {"name": "Other", "token": token})
    assert reply.status == 400 and "SENDER_ENDPOINT is needed" in text


def test_remove_asks_first_then_removes(site):
    log_in(site)
    keeper, _, _ = store.add_keeper(
        "Pat <i>", site.ctx.directory, NET, "h.example.org:51820", "ssh-ed25519 AAAA",
        genkey=lambda: key(30), pubkey=lambda p: key(31), genpsk=lambda: key(32),
    )  # fmt: skip
    _, home = site.go("GET", "/")
    assert f'href="/keeper/{keeper.id}">Pat &lt;i&gt;</a>' in home and "<i>" not in home
    assert f"/remove/{keeper.id}" not in home
    _, detail = site.go("GET", f"/keeper/{keeper.id}")
    assert f'href="/remove/{keeper.id}">Remove this Keeper</a>' in detail
    _, text = site.go("GET", f"/remove/{keeper.id}")
    assert (
        "Backups to this Keeper stop" in text
        and "can&#x27;t connect again without a new code" in text
    )
    assert len(store.load(site.ctx.directory)) == 1  # a GET removes nothing
    token = site.token()
    reply, _ = site.go("POST", f"/remove/{keeper.id}", {"token": token})
    assert reply.status == 303 and store.load(site.ctx.directory) == []
    assert site.reloads
    assert site.go("GET", f"/remove/{keeper.id}")[0].status == 404


def test_web_port_is_open_off_the_tunnel_only():
    from rbs.sender import render

    text = render.render_nft(NET, [])
    assert 'iifname != "wg0" tcp dport 8080 accept' in text
    assert "8080" not in text.replace('iifname != "wg0" tcp dport 8080 accept', "")


def test_change_password_page(site):
    log_in(site)
    _, home = site.go("GET", "/")
    assert 'href="/account"' in home and "Account" in home
    assert "Change password" in site.go("GET", "/account")[1]
    token = site.token("/account")
    assert 'name="current"' in site.go("GET", "/account")[1]

    def change(current, new, again):
        return site.go(
            "POST", "/password",
            {"token": token, "current": current, "new": new, "again": again},
        )  # fmt: skip

    cases = [
        (PASSWORD, "short", "short", 400, "at least 10 characters"),
        (PASSWORD, "new password here", "other password here", 400, "not the same"),
        (PASSWORD, PASSWORD, PASSWORD, 400, "must be different"),
        ("wrong", "new password here", "new password here", 401, "current password is not right"),
    ]
    for current, new, again, status, text in cases:
        reply, page = change(current, new, again)
        assert reply.status == status and text in page
        assert PASSWORD not in page and "new password here" not in page
    reply, page = change(PASSWORD, "new password here", "new password here")
    assert reply.status == 200
    assert "Your password has been changed. Log in with the new one." in page
    assert 'name="password"' in page and not site.cookie
    assert "Log in" in site.go("GET", "/")[1]
    assert site.go("POST", "/login", {"password": PASSWORD})[0].status == 401
    assert site.go("POST", "/login", {"password": "new password here"})[0].status == 303


def test_change_password_wrong_current_locks_after_five(site):
    log_in(site)
    token = site.token("/account")
    form = {"token": token, "current": "wrong", "new": "new password here",
            "again": "new password here"}  # fmt: skip
    statuses = [site.go("POST", "/password", form)[0].status for _ in range(5)]
    assert statuses == [401, 401, 401, 401, 429]
