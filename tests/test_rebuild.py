# ruff: noqa: F811
"""A Sender with no keys waits for the owner's choice; rebuilding from the recovery kit."""

import json
import stat
import threading
from types import SimpleNamespace

import pytest
from test_key_identity import make
from test_web import (  # noqa: F401 - fixtures
    NET,
    PASSWORD,
    Page,
    app,
    auth,
    clock,
    log_in,
    site,
)

from rbs import state as st
from rbs.sender import keyid, rebuild, start, store, web, web_kit, web_status

KEY = "ab" * 32
CONF = json.dumps({"FeatureFlags": ["HKDF", "AESSIV", "Raw64"]}, indent=2)


def kit_text(*, password="the password", key=KEY, conf=CONF, guide=True):
    text = "Remote Backup Share recovery kit\nMade on 1 Dec 2026\n\n"
    if password is not None:
        text += f"PASSWORD\n{password}\n\n"
    if key is not None:
        grouped = "-".join(key[i : i + 8] for i in range(0, len(key), 8))
        text += f"MASTER KEY\n{grouped}\n\n"
    if conf is not None:
        text += f"SETTINGS FILE (gocryptfs.conf)\n{conf}\n"
    if guide:
        text += "\nRESTORE INSTRUCTIONS\nStep 1.\n"
    return text


def xray(key=KEY, code=0):
    def runner(cmd, **kw):
        assert cmd[:2] == ["gocryptfs-xray", "-dumpmasterkey"] and kw["input"] == "the password\n"
        return SimpleNamespace(returncode=code, stdout=key + "\n")

    return runner


def check(app, text, runner=None):
    return rebuild.check(text, app, start.check_conf, runner or xray())


# --- the kit checks ---------------------------------------------------------------------------


def test_a_good_kit_is_accepted_and_nothing_is_left_behind(app):
    config, password = check(app, kit_text())
    assert password == "the password" and json.loads(config)["FeatureFlags"]
    assert not (app / "gocryptfs.conf").exists() and not list(app.glob(".gocryptfs*"))


def test_a_kit_without_a_master_key_line_is_accepted(app):
    assert check(app, kit_text(key=None))[1] == "the password"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "hello",
        kit_text(conf=None, key=None),
        kit_text(password=None, key=None),
        kit_text(conf=None),
    ],
)
def test_a_damaged_kit_is_refused_plainly(app, text):
    with pytest.raises(st.StateError, match="damaged or incomplete"):
        check(app, text)


def test_a_settings_file_of_the_wrong_kind_is_refused(app):
    bad = json.dumps({"FeatureFlags": ["HKDF", "GCMIV128"]})
    with pytest.raises(st.StateError, match="damaged or incomplete"):
        check(app, kit_text(conf=bad))
    assert not list(app.glob(".gocryptfs*"))


def test_a_kit_with_only_the_master_key_says_so(app):
    with pytest.raises(st.StateError, match="only the master key"):
        check(app, kit_text(conf=None, password=None))


def test_a_wrong_password_is_refused(app):
    with pytest.raises(st.StateError, match="does not open"):
        check(app, kit_text(), xray(code=12))


def test_a_wrong_password_is_also_refused_with_the_exit_code_of_the_xray_tool(app):
    with pytest.raises(st.StateError, match="does not open"):
        check(app, kit_text(), xray(code=8))


def test_an_unreadable_settings_file_is_refused(app):
    with pytest.raises(st.StateError, match="damaged or incomplete"):
        check(app, kit_text(), xray(code=23))


def test_a_master_key_that_does_not_match_is_refused(app):
    with pytest.raises(st.StateError, match="does not match"):
        check(app, kit_text(key="cd" * 32))


def test_a_kit_that_is_too_large_is_refused(app):
    with pytest.raises(st.StateError, match="too big"):
        check(app, kit_text() + "x" * rebuild.MAX_KIT)


def test_saving_is_root_only_and_the_settings_file_comes_last(app):
    rebuild.save(app, CONF, "the password")
    for name in ("gocryptfs.pass", "gocryptfs.conf"):
        assert stat.S_IMODE((app / name).stat().st_mode) == 0o600
    assert (app / "gocryptfs.pass").read_text() == "the password\n"
    assert (app / "gocryptfs.conf").read_text() == CONF


# --- no keys at start, and the choice ---------------------------------------------------------


def test_keys_are_missing_only_with_neither_file(app):
    assert start.keys_missing(app)
    (app / "gocryptfs.pass").write_text("x")
    assert not start.keys_missing(app)
    (app / "gocryptfs.pass").unlink()
    (app / "gocryptfs.conf").write_text("{}")
    assert not start.keys_missing(app)


def test_health_is_not_a_failure_while_waiting(app, monkeypatch, capsys):
    monkeypatch.setenv("RBS_APPDATA", str(app))
    monkeypatch.setattr(start, "view_is_healthy", lambda: False)
    assert start.health() == 0
    assert json.loads(capsys.readouterr().out)["view"] == "waiting"
    (app / "gocryptfs.conf").write_text("{}")
    assert start.health() == 1
    assert json.loads(capsys.readouterr().out)["view"] == "down"


class Opened:
    """Stands in for the parts of a start that need a container."""

    def __init__(self, monkeypatch, app):
        self.calls = []
        monkeypatch.setattr(start, "init_view", lambda d: self.calls.append("init") or True)
        monkeypatch.setattr(keyid, "compute", lambda d: "0123456789abcdef")
        monkeypatch.setattr(keyid, "save", lambda value: self.calls.append(f"save {value}"))
        monkeypatch.setattr(
            start, "mount_view", lambda d, p=None: self.calls.append("mount") or "view"
        )
        monkeypatch.setattr(start, "apply_keepers", lambda *a, **k: self.calls.append("apply"))
        monkeypatch.setattr(start, "store_removed_shares", lambda s: set())
        monkeypatch.setattr(start.subprocess, "Popen", lambda *a, **k: "smbd")
        monkeypatch.setattr(start, "log", lambda m: None)


def test_start_fresh_makes_keys_then_opens_the_view_without_a_restart(app, monkeypatch):
    opened = Opened(monkeypatch, app)
    starter = start.Starter(app, NET)
    assert starter.waiting()
    starter.start_fresh()
    assert opened.calls == ["init", "save 0123456789abcdef", "mount", "apply"]
    assert starter.ready.is_set() and starter.view == "view" and starter.smbd == "smbd"
    assert not starter.waiting()


def test_a_rebuild_saves_the_kit_then_opens_the_view(app, monkeypatch):
    opened = Opened(monkeypatch, app)
    monkeypatch.setattr(rebuild, "check", lambda text, d, cc: (CONF, "the password"))
    starter = start.Starter(app, NET)
    starter.rebuild("kit")
    assert (app / "gocryptfs.conf").read_text() == CONF
    assert opened.calls[0] == "save 0123456789abcdef" and "mount" in opened.calls
    assert web_kit.saved_date(app)  # the owner has the kit
    assert starter.ready.is_set()


def test_a_refused_kit_saves_and_opens_nothing(app, monkeypatch):
    opened = Opened(monkeypatch, app)
    starter = start.Starter(app, NET)
    with pytest.raises(st.StateError, match="damaged"):
        starter.rebuild("rubbish")
    assert opened.calls == [] and start.keys_missing(app) and starter.waiting()


def test_only_one_choice_is_ever_taken(app, monkeypatch):
    Opened(monkeypatch, app)
    starter = start.Starter(app, NET)
    starter.start_fresh()
    with pytest.raises(st.StateError, match="already been set up"):
        starter.start_fresh()
    with pytest.raises(st.StateError, match="already been set up"):
        starter.rebuild(kit_text())


def test_a_failed_opening_ends_the_start_so_docker_tries_again(app, monkeypatch):
    Opened(monkeypatch, app)

    def broken(d, p=None):
        raise st.StateError("Could not open the encrypted view of /data.")

    monkeypatch.setattr(start, "mount_view", broken)
    starter = start.Starter(app, NET)
    with pytest.raises(st.StateError):
        starter.start_fresh()
    assert starter.failed.is_set() and not starter.ready.is_set()
    assert starter.wait(threading.Event()) == "failed"


def test_waiting_ends_on_a_stop_and_then_no_choice_is_taken(app, monkeypatch):
    Opened(monkeypatch, app)
    starter = start.Starter(app, NET)
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    assert starter.wait(stop) == "stop"
    with pytest.raises(st.StateError, match="stopping"):
        starter.start_fresh()


def test_waiting_returns_ready_after_the_choice(app, monkeypatch):
    Opened(monkeypatch, app)
    starter = start.Starter(app, NET)
    threading.Timer(0.2, starter.start_fresh).start()
    assert starter.wait(threading.Event()) == "ready"


# --- the web page -----------------------------------------------------------------------------


@pytest.fixture
def first_run(app, clock, auth):
    state = {"waiting": True, "fresh": 0, "kits": [], "error": None}

    def fresh():
        state["fresh"] += 1
        state["waiting"] = False

    def rebuild_kit(text):
        if state["error"]:
            raise st.StateError(state["error"])
        state["kits"].append(text)
        state["waiting"] = False

    ctx = web.Context(
        directory=app, net=NET, auth=auth, monitor=web_status.Monitor(app, now=clock),
        endpoint=lambda: store.parse_endpoint("home.example.org:51820"),
        reload=lambda: True, now=clock, waiting=lambda: state["waiting"],
        start_fresh=fresh, rebuild=rebuild_kit,
    )  # fmt: skip
    server = web.make_server(ctx, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    page = Page(server, clock)
    page.state, page.ctx = state, ctx
    yield page
    server.shutdown()
    server.server_close()


def test_the_page_offers_the_choice_and_no_add_a_keeper(first_run):
    log_in(first_run)
    _, text = first_run.go("GET", "/")
    assert "Is this your first time setting up Remote Backup Share?" in text
    assert "Yes, this is a new setup" in text and "No, I am replacing a lost Sender" in text
    assert "Add a Keeper" not in text and 'href="/add"' not in text


def test_other_pages_and_posts_go_back_to_the_choice(first_run):
    log_in(first_run)
    for path in ("/add", "/kit", "/remove/abcdef"):
        reply, _ = first_run.go("GET", path)
        assert reply.status == 303 and reply.getheader("Location") == "/"
    token = first_run.token()
    reply, _ = first_run.go("POST", "/add", {"name": "Joe", "token": token})
    assert reply.status == 303 and store.load(first_run.ctx.directory) == []


def test_the_choice_warns_when_keepers_are_already_paired(first_run, app):
    make(app, "Joe")
    log_in(first_run)
    _, text = first_run.go("GET", "/")
    assert "already paired" in text and "cannot be continued" in text


def test_start_fresh_from_the_page(first_run):
    log_in(first_run)
    token = first_run.token()
    reply, _ = first_run.go("POST", "/setup/fresh", {"token": token})
    assert reply.status == 303 and first_run.state["fresh"] == 1


def test_a_rebuild_from_the_page_and_the_message_after_it(first_run):
    log_in(first_run)
    token = first_run.token()
    reply, _ = first_run.go("POST", "/setup/rebuild", {"token": token, "kit": kit_text()})
    assert reply.status == 303 and reply.getheader("Location") == "/?done=rebuilt"
    assert first_run.state["kits"] == [kit_text()]
    _, text = first_run.go("GET", "/?done=rebuilt")
    assert "Add each Keeper again with a new code. Their backups continue where they left off." in (
        text
    )
    assert "Add a Keeper" in text


def test_a_refused_kit_shows_the_plain_message_on_the_rebuild_form(first_run):
    first_run.state["error"] = rebuild.WRONG_PASSWORD
    log_in(first_run)
    token = first_run.token()
    reply, text = first_run.go("POST", "/setup/rebuild", {"token": token, "kit": "x"})
    assert reply.status == 400 and rebuild.WRONG_PASSWORD in text
    assert 'action="/setup/rebuild"' in text


def test_an_empty_kit_asks_for_one(first_run):
    log_in(first_run)
    token = first_run.token()
    _, text = first_run.go("POST", "/setup/rebuild", {"token": token, "kit": "  "})
    assert "Choose your recovery kit file" in text and first_run.state["kits"] == []


def test_a_large_kit_is_read_but_a_huge_body_is_not(first_run):
    log_in(first_run)
    token = first_run.token()
    reply, _ = first_run.go("POST", "/setup/rebuild", {"token": token, "kit": "k" * 30_000})
    assert reply.status == 303
    reply, _ = first_run.go("POST", "/setup/rebuild", {"token": token, "kit": "k" * 300_000})
    assert reply.status == 400
    reply, _ = first_run.go("POST", "/password", {"token": token, "x": "k" * 5000})
    assert reply.status == 400  # other forms keep the small limit


def test_a_set_up_sender_never_shows_the_choice(site):
    log_in(site)
    _, text = site.go("GET", "/")
    assert "Add a Keeper" in text and "Is this your first time setting up" not in text
    reply, _ = site.go("POST", "/setup/fresh", {"token": site.token()})
    assert reply.status == 303  # nothing happens: the default does nothing


def test_the_command_line_refuses_to_add_a_keeper_while_waiting(app, monkeypatch, capsys):
    monkeypatch.setenv("RBS_APPDATA", str(app))
    for argv in (
        ["keeper", "invite", "Joe"],
        ["keeper", "add", "Joe", "--out", str(app / "out"), "--remote-screen-key", "x"],
    ):
        assert start.main(argv) == 2
        assert (
            "Choose how to set up this Sender first: open its web page." in capsys.readouterr().err
        )
    assert store.load(app) == [] and store.load_waiting(app) == []
    (app / "gocryptfs.pass").write_text("x")
    start.refuse_while_waiting(app)  # with keys it does not refuse
