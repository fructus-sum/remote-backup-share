# ruff: noqa: F811
"""Test my kit: a kit against this Sender's current keys, with no secret shown."""

import json
import re
import threading
from types import SimpleNamespace

import pytest
from test_web import (  # noqa: F401 - fixtures
    NET,
    PASSWORD,
    Page,
    app,
    auth,
    clock,
    log_in,
)

from rbs import state as st
from rbs.sender import kitcheck, rebuild, start, store, web, web_status

KEY = "ab" * 32
OTHER = "cd" * 32
PW = "current password"
FLAGS = ["HKDF", "AESSIV", "Raw64"]


def conf(key=KEY, pw=PW, flags=FLAGS):
    return json.dumps({"FeatureFlags": flags, "Fake": [key, pw]}, indent=2)


def xray(cmd, **kw):
    """A stand-in for gocryptfs-xray: the file says which password and master key it holds."""
    path = cmd[-1]
    with open(path, encoding="utf-8") as fh:
        key, pw = json.load(fh)["Fake"]
    if kw["input"] != pw + "\n":
        return SimpleNamespace(returncode=12, stdout="")
    return SimpleNamespace(returncode=0, stdout=key + "\n")


def kit(*, password=PW, key=KEY, config="default", guide=True):
    config = conf() if config == "default" else config
    text = "Remote Backup Share recovery kit\nMade on 1 Dec 2026\n\n"
    if password is not None:
        text += f"PASSWORD\n{password}\n\n"
    if key is not None:
        text += f"MASTER KEY\n{'-'.join(key[i : i + 8] for i in range(0, 64, 8))}\n\n"
    if config is not None:
        text += f"SETTINGS FILE (gocryptfs.conf)\n{config}\n"
    if guide:
        text += "\nRESTORE INSTRUCTIONS\nStep 1.\n"
    return text


@pytest.fixture
def sender(app):
    (app / "gocryptfs.conf").write_text(conf())
    (app / "gocryptfs.pass").write_text(PW + "\n")
    return app


def run(sender, text):
    return kitcheck.check(text, sender, start.check_conf, xray)


def test_a_matching_kit(sender):
    result = run(sender, kit())
    assert result.matched and result.message() == kitcheck.GOOD
    assert not list(sender.glob(".gocryptfs*"))
    assert (sender / "gocryptfs.conf").read_text() == conf()  # nothing written


def test_a_wrong_password(sender):
    result = run(sender, kit(password="typo password"))
    assert result.failed == ["password"]
    assert "does not match this Sender" in result.message() and "password" in result.message()


def test_a_password_one_character_off_names_the_password(sender):
    result = run(sender, kit(password=PW[:-1] + "x"))
    assert not result.matched and result.failed == ["password"]  # the file is not judged


def test_a_settings_file_from_another_sender(sender):
    result = run(sender, kit(config=conf(key=OTHER)))
    assert result.failed == ["settings file"] and result.ok == ["password", "master key"]


def test_a_settings_file_of_the_wrong_kind(sender):
    result = run(sender, kit(config=conf(flags=["HKDF", "GCMIV128"])))
    assert result.failed == ["settings file"]


def test_a_wrong_master_key(sender):
    result = run(sender, kit(key=OTHER))
    assert result.failed == ["master key"]
    assert "Save a new kit from 'Recovery kit'" in result.message()


def test_a_kit_from_before_the_keys_changed_fails_every_part(sender):
    result = run(
        sender, kit(password="old password", config=conf(OTHER, "old password"), key=OTHER)
    )
    assert result.failed == ["settings file", "password", "master key"]


def test_the_master_key_line_alone(sender):
    for text in (
        kit(password=None, config=None),
        "  " + "-".join(KEY[i : i + 8] for i in range(0, 64, 8)) + "\n",
    ):
        result = run(sender, text)
        assert result.matched
        assert result.message() == (
            "The master key matches. This kit has no settings file or password, so only the "
            "master key was checked."
        )
    assert not run(sender, OTHER).matched


def test_a_kit_without_a_master_key_line(sender):
    result = run(sender, kit(key=None))
    assert result.matched and "no master key" in result.message()
    assert "so only the settings file and password were checked" in result.message()


def test_a_password_alone(sender):
    result = run(sender, kit(key=None, config=None))
    assert result.ok == ["password"] and "only the password was checked" in result.message()


def test_a_settings_file_without_its_password_cannot_be_checked(sender):
    result = run(sender, kit(password=None))
    assert result.ok == ["master key"] and result.unchecked == ["settings file"]
    assert "settings file cannot be checked without the password" in result.message()
    with pytest.raises(st.StateError, match="Nothing in that kit can be checked"):
        run(sender, kit(password=None, key=None))


@pytest.mark.parametrize("text", ["", "   ", "hello", "PASSWORD\n\nMASTER KEY\nnot a key\n"])
def test_damaged_input(sender, text):
    with pytest.raises(st.StateError, match="damaged or incomplete"):
        run(sender, text)


def test_too_big(sender):
    with pytest.raises(st.StateError, match="too big"):
        run(sender, kit() + "x" * rebuild.MAX_KIT)


def test_a_sender_that_cannot_read_its_own_keys(sender):
    (sender / "gocryptfs.pass").write_text("changed\n")
    with pytest.raises(st.StateError, match="could not read its own"):
        run(sender, kit())


# --- the page ---------------------------------------------------------------------------------


@pytest.fixture
def site(sender, clock, auth):
    ctx = web.Context(
        directory=sender, net=NET, auth=auth, monitor=web_status.Monitor(sender, now=clock),
        endpoint=lambda: store.parse_endpoint("home.example.org:51820"),
        reload=lambda: True, now=clock,
        check_kit=lambda text: kitcheck.check(text, sender, start.check_conf, xray),
    )  # fmt: skip
    server = web.make_server(ctx, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    page = Page(server, clock)
    page.ctx = ctx
    yield page
    server.shutdown()
    server.server_close()


def post(site, text, **extra):
    return site.go("POST", "/kit/check", {"token": site.token(), "kit": text, **extra})


def test_recovery_links_to_the_check(site):
    log_in(site)
    _, text = site.go("GET", "/recovery")
    assert 'href="/kit/check"' in text and "Test my kit" in text
    reply, text = site.go("GET", "/kit/check")
    assert reply.status == 200 and 'action="/kit/check"' in text


def test_a_good_kit_on_the_page(site, capsys):
    log_in(site)
    reply, text = post(site, kit())
    assert reply.status == 200 and reply.getheader("Cache-Control") == "no-store"
    assert "Your recovery kit matches this Sender. Keep it safe, away from this NAS." in text
    assert 'role="status"' in text and 'aria-invalid="true"' not in text
    assert "A recovery kit was checked: it matched." in capsys.readouterr().out


def test_a_bad_kit_on_the_page(site, capsys):
    log_in(site)
    _, text = post(site, kit(key=OTHER))
    assert "This kit does not match this Sender" in text and "Not matching: the master key." in text
    assert "A recovery kit was checked: it did not match." in capsys.readouterr().out


def test_a_damaged_kit_on_the_page(site):
    log_in(site)
    reply, text = post(site, "nonsense")
    assert reply.status == 400 and "damaged or incomplete" in text
    assert re.search(r'<textarea id="k"[^>]*aria-describedby="k-error" aria-invalid="true"', text)
    assert '<div id="k-error"><div class="ui-message ui-problem" role="alert">' in text
    reply, text = post(site, "  ")
    assert reply.status == 400 and "Choose your recovery kit" in text


def test_an_oversize_kit_and_a_huge_body(site):
    log_in(site)
    reply, text = post(site, "k" * 150_000)
    assert reply.status == 400 and "too big" in text
    reply, _ = post(site, "k" * 300_000)
    assert reply.status == 400


def test_no_secret_is_ever_in_a_reply(site, capsys):
    log_in(site)
    secrets_ = [
        PW,
        "typo password",
        "-".join(KEY[i : i + 8] for i in range(0, 64, 8)),
        KEY,
        OTHER,
        '"Fake"',
    ]
    cases = [kit(), kit(password="typo password"), kit(key=OTHER), kit(config=conf(OTHER)),
             kit(config="{ not json }"), "nonsense", KEY, kit(password=None)]  # fmt: skip
    for text in cases:
        reply, body = post(site, text)
        assert not [s for s in secrets_ if s in body], text
    assert not [s for s in secrets_ if s in capsys.readouterr().out]


def test_the_upload_is_not_kept(site, sender):
    log_in(site)
    before = sorted(p.name for p in sender.rglob("*"))
    post(site, kit())
    post(site, kit(key=OTHER))
    after = sorted(p.name for p in sender.rglob("*"))
    # only the date of the match is noted, nothing of the kit
    assert [n for n in after if n not in before] == ["kit.json"]
    assert set(json.loads((sender / "web" / "kit.json").read_text())) == {"tested", "tested_at"}


def test_needs_a_login_and_the_form_token(site):
    reply, _ = site.go("POST", "/kit/check", {"token": "x", "kit": kit()})
    assert reply.status == 403
    reply, _ = site.go("GET", "/kit/check")
    assert reply.status == 303 and reply.getheader("Location") == "/"
    log_in(site)
    reply, _ = site.go("POST", "/kit/check", {"token": "wrong", "kit": kit()})
    assert reply.status == 403


def test_checks_are_limited_per_session_but_do_not_lock_the_login(site, clock):
    log_in(site)
    for _ in range(10):
        assert post(site, kit(key=OTHER))[0].status == 200
    reply, text = post(site, kit())
    assert reply.status == 429 and "too many checks" in text
    reply, _ = site.go("GET", "/")
    assert reply.status == 200  # not logged out, not locked
    clock.t += web.CHECKS_WINDOW + 1
    assert post(site, kit())[0].status == 200
    assert site.ctx.auth.locked_until() == 0


def test_a_failed_check_is_not_a_password_try(site):
    log_in(site)
    for _ in range(10):
        post(site, kit(password="typo password"))
    assert site.ctx.auth.locked_until() == 0
