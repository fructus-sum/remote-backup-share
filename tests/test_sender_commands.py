# ruff: noqa: F811
"""Sender command delivery, hostile SSH replies and authenticated web forms."""

import hashlib
import io
import json
import re
import sys
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from conftest import key
from test_web import NET, PASSWORD, app, auth, clock  # noqa: F401 - fixtures

from rbs.sender import (
    commands,
    folders,
    pairing,
    store,
    web,
    web_commands,
    web_kit,
    web_status,
    web_stops,
)

STOP = "f-a1b2c3d4e5-20261207T101300Z"


def keeper_at(directory, n=20):
    k, _, _ = store.add_keeper(
        "Alice", directory, NET, "home.example.org:51820", "ssh-ed25519 AAAA",
        genkey=lambda: key(n), pubkey=lambda _: key(n + 1), genpsk=lambda: key(n + 2),
        ssh_host_key="ssh-ed25519 AAAB",
    )  # fmt: skip
    return k


def ad_hoc_handler(module, monkeypatch, *args):
    monkeypatch.setattr(
        module, "ThreadingHTTPServer", lambda addr, handler: SimpleNamespace(handler=handler)
    )
    cls = module.make_server(*args).handler
    handler = cls.__new__(cls)
    replies = []
    handler._send = lambda status, body, **kwargs: replies.append((status, body))
    return handler, replies


def test_key_delivery_acknowledgement_and_removal(app, monkeypatch):
    tmp_path = app
    keeper = keeper_at(tmp_path)
    blocked = set()
    service = folders.Folders(tmp_path, endpoint="home.example.org:51820")
    allowed = folders.keeper_allowed(tmp_path, lambda _: blocked)
    handler, replies = ad_hoc_handler(folders, monkeypatch, service, allowed, keeper.addr)

    def poll(query):
        handler.path = "/v1/sender?" + urlencode(query)
        handler.client_address = (keeper.addr, 0)
        handler.do_GET()
        return replies[-1]

    assert not commands.ready(tmp_path, keeper)
    status, reply = poll({"have": "home.example.org:51820"})
    public = reply["commands_key"]
    private = store.commands_key_path(keeper.id, tmp_path)
    assert status == 200 and reply["endpoint"] == "home.example.org:51820"
    assert private.is_file() and len(public.split(" ")) == 2
    assert public.startswith("ssh-ed25519 ") and public != keeper.remote_screen_key
    digest = hashlib.sha256(public.encode()).hexdigest()
    assert not commands.ready(tmp_path, keeper)
    poll({"commands": digest.upper()})
    assert not commands.ready(tmp_path, keeper)
    assert poll({"commands": digest})[1]["commands_key"] == public
    assert store.commands_hash_path(keeper.id, tmp_path).read_bytes() == digest.encode()
    assert commands.ready(tmp_path, keeper)
    assert poll({"commands": ""})[1]["commands_key"] == public
    assert not commands.ready(tmp_path, keeper)
    poll({"commands": digest})
    blocked.add(keeper.id)
    assert poll({"commands": digest}) == (403, {"error": "Not allowed."})
    with store.locked(tmp_path):
        pairing.rollback_keeper(tmp_path, keeper.id)
    assert not list(private.parent.iterdir())
    assert poll({"commands": digest})[0] == 403
    repaired = keeper_at(tmp_path, n=30)
    assert not commands.ready(tmp_path, repaired)
    assert commands.offer(tmp_path, repaired.id, repaired.addr, digest) != public
    assert not commands.ready(tmp_path, repaired)


def line(**fields):
    return json.dumps({"format": 1, **fields}).encode() + b"\n"


@pytest.mark.parametrize(
    "reply",
    [
        b"{}",
        b"{}\n{}\n",
        b"[]\n",
        b"\xff\n",
        line(format=True, result="sent"),
        line(result=["sent"]),
        line(result="arbitrary"),
        line(result="sent", junk="a" * 4096),
    ],
)
def test_invalid_answers(reply):
    assert commands.parse_answer(reply) == commands.Answer()


@pytest.mark.parametrize("tries", [False, 1.0, "1", -1, 11, [], {}])
def test_bad_optional_fields_are_discarded(tries):
    assert commands.parse_answer(
        line(result="wrong_code", message="secret", tries_left=tries, to="unmasked@example.org")
    ) == commands.Answer("wrong_code")


@pytest.mark.parametrize("jobs", [False, 1.0, "1", -1, [], {}])
def test_bad_jobs_counts_are_discarded(jobs):
    assert commands.parse_answer(line(result="started", jobs=jobs)) == commands.Answer("started")


def test_zero_jobs_is_kept():
    assert commands.parse_answer(line(result="started", jobs=0)) == commands.Answer(
        "started", jobs=0
    )


def test_runner_uses_only_stdin_and_a_pinned_key(app, monkeypatch, capsys):
    tmp_path = app
    k = keeper_at(tmp_path)
    public = commands.offer(tmp_path, k.id, k.addr, "")
    commands.offer(tmp_path, k.id, k.addr, hashlib.sha256(public.encode()).hexdigest())
    mail_password = "test-mail-password"
    code = "12345678"
    calls = []

    def exchange(argv, payload):
        assert argv[:4] == ["ssh", "-T", "-F", "/dev/null"]
        assert "-tt" not in argv and "StrictHostKeyChecking=yes" in argv
        assert "BatchMode=yes" in argv and "IdentitiesOnly=yes" in argv
        assert mail_password not in " ".join(argv) and code not in " ".join(argv)
        assert argv[5] == str(store.commands_key_path(k.id, tmp_path))
        known = next(
            option.split("=", 1)[1] for option in argv if option.startswith("UserKnownHostsFile=")
        )
        assert Path(known).read_text() == f"{k.addr} {k.ssh_host_key}\n"
        request = json.loads(payload)
        calls.append(request["action"])
        if request["action"] == "email-save":
            assert request["password"] == mail_password
            return commands.parse_answer(line(result="code_sent", to=f"a***@{mail_password}.org"))
        if request["action"] == "email-confirm":
            assert request["code"] == code
            raise OSError(f"secret: {code}")
        return commands.Answer("code_sent", to="a***@example.org")

    monkeypatch.setattr(commands, "_exchange", exchange)
    runner = commands.Runner(tmp_path)
    assert runner.run(k, "email-save", {"password": mail_password}) == commands.Answer("code_sent")
    assert runner.run(k, "email-confirm", {"code": code}) == commands.Answer()
    assert runner.run(k, "stop-approve", {"stop": "../bad"}).result == "refused"
    assert runner.run(k, "stop-approve", {"stop": STOP}).result == "code_sent"
    assert runner.run(k, "email-confirm-send", {}).result == "cooldown"
    text = capsys.readouterr().out + repr(vars(runner))
    assert "its email settings. A code was sent to the Keeper's email address." in text
    assert mail_password not in text and code not in text
    assert calls == ["email-save", "email-confirm", "stop-approve"]


@pytest.mark.parametrize(
    ("script", "result"),
    [
        (
            'import sys; sys.stdin.read(); print(\'{"format":1,"result":"refused"}\'); sys.exit(1)',
            "refused",
        ),
        ("print('x' * 100000)", "unreadable"),
        ("import time; time.sleep(60)", "unreadable"),
    ],
)
def test_exchange_returns_on_refusal_overflow_or_timeout(monkeypatch, script, result):
    monkeypatch.setattr(commands, "TIMEOUT", 0.3)
    assert commands._exchange([sys.executable, "-c", script], b"{}\n").result == result


def test_exchange_accepts_exact_limit_and_rejects_trailing_output():
    data = line(result="sent")
    data = data[:-1].ljust(commands.LIMIT - 1) + b"\n"
    for extra, word in ((b"", "sent"), (b"x", "unreadable")):
        script = f"import sys; sys.stdout.buffer.write({(data + extra)!r})"
        assert commands._exchange([sys.executable, "-c", script], b"{}\n").result == word


@pytest.mark.parametrize(
    ("result", "message", "link"),
    [
        ("expired", "That code has run out of time.", ""),
        ("stop_changed", "More files changed while you were looking.", ""),
        ("not_open", "This stop has already been dealt with.", "/keeper/123abc"),
        ("no_email", "No email address is set up", "/email/123abc"),
        ("not_confirmed", "The email address has not been confirmed yet.", "/email/123abc"),
        ("too_many", "Too many wrong codes.", ""),
        ("refused", "The Keeper could not do this.", ""),
        ("unreadable", "The Keeper could not do this.", ""),
    ],
)
def test_stop_feedback_messages(result, message, link):
    k = SimpleNamespace(id="123abc", name="Alice")
    feedback = web_commands.stop_message(k, commands.Answer(result), "Docs")
    assert 'role="alert"' in feedback and message in feedback
    if link:
        assert f'href="{link}"' in feedback


@pytest.mark.parametrize(
    ("action", "result", "message"),
    [
        ("test", "refused", "The mail server said no."),
        ("save", "refused", "The Keeper could not use these details."),
        ("save", "unreadable", "The Keeper gave an answer the Sender does not understand."),
        ("confirm", "wrong_code", "You have 2 tries left."),
        ("save-confirm", "expired", "That code has run out of time."),
        ("confirm", "too_many", "Too many wrong codes."),
        ("test", "too_many", "Too many test emails in the last hour"),
    ],
)
def test_email_feedback_messages(action, result, message):
    k = SimpleNamespace(id="123abc", name="Alice")
    view = web_commands.EmailView(action, commands.Answer(result, tries_left=2))
    page = web_commands.email_page(k, "csrf", 2, view)
    assert 'role="alert"' in page and message in page


def test_grouped_and_legacy_names_share_the_decryption_budget(monkeypatch):
    monkeypatch.setattr(web_stops, "MAX_NAMES", 4)
    docs = {
        "stops": [
            {
                "id": STOP,
                "job": "docs",
                "paths": ["old-list"],
                "names": {"deleted": ["d"], "modified": ["c", "bad/../path"], "new": ["n", "n2"]},
                "names_total": {"deleted": 7, "modified": 2, "new": 2},
                "names_cut": True,
            },
            {"id": "old", "paths": ["old-list"]},
            {"id": "spot", "paths": ["spot-file"], "counts": {"mismatched": 1}, "names": None},
        ]
    }
    grouped, old, spot = web_stops.clean(docs, lambda path: path, {"docs": "parent"})
    assert grouped.groups == {
        "deleted": ["parent/d"],
        "modified": ["parent/c", web_stops.UNREADABLE],
        "new": ["parent/n"],
    }
    assert grouped.totals == {"deleted": 7, "modified": 2, "new": 2}
    assert grouped.cut and grouped.more == 1
    assert old.groups is None and old.more == 1 and not old.spot_check
    assert spot.groups is None and spot.more == 1 and spot.spot_check


@pytest.fixture
def command_page(app, auth, monkeypatch):
    k = keeper_at(app)
    ctx = web.Context(
        app,
        NET,
        auth,
        web_status.Monitor(app),
        lambda: "home.example.org:51820",
        lambda: True,
        assets={},
    )
    handler, replies = ad_hoc_handler(web, monkeypatch, ctx)
    login = auth.attempt(PASSWORD)
    session = auth.session(login.token)
    monkeypatch.setattr(commands, "ready", lambda directory, keeper: True)
    web_kit.mark_saved(app, 1)

    def request(method, path, values=None, *, signed_in=True, origin=None):
        handler.path = path
        handler.headers = {"Host": "owner.example.org"}
        if signed_in:
            handler.headers["Cookie"] = f"{web.COOKIE}={login.token}"
        if origin:
            handler.headers["Origin"] = origin
        if values is not None:
            data = urlencode(values).encode()
            handler.rfile = io.BytesIO(data)
            handler.headers["Content-Type"] = "application/x-www-form-urlencoded"
            handler.headers["Content-Length"] = str(len(data))
        handler._handle(method)
        return replies[-1]

    return ctx, k, session.csrf, request


@pytest.mark.parametrize(
    ("page", "action"),
    [
        ("stops", "send"),
        ("stops", "approve"),
        ("run-missed", ""),
        ("space", "set"),
        ("space", "confirm"),
        *[("email", action) for action in ("save", "test", "send", "confirm", "save-confirm")],
    ],
)
def test_commands_require_origin_session_and_csrf(command_page, page, action, monkeypatch):
    ctx, k, token, request = command_page
    path = f"/{page}/{k.id}"
    monkeypatch.setattr(ctx.command_runner, "run", lambda *args: pytest.fail("command ran"))
    fields = {"action": action, "token": token}
    assert request("POST", path, fields, signed_in=False)[0] == 403
    assert request("POST", path, fields, origin="https://elsewhere.example.org")[0] == 403
    assert request("POST", path, {"action": action})[0] == 403
    assert request("POST", path, {**fields, "token": "wrong"})[0] == 403
    assert not ctx.command_runner.active


@pytest.mark.parametrize(
    ("reply", "kind", "message"),
    [
        (
            line(result="started", jobs=1),
            "success",
            "Started backing up 1 missed folder. The Keeper starts within about a minute.",
        ),
        (
            line(result="started", jobs=2),
            "success",
            "Started backing up 2 missed folders. The Keeper starts within about a minute.",
        ),
        (
            line(result="started"),
            "success",
            "Started backing up the missed folders. The Keeper starts within about a minute.",
        ),
        (
            line(result="started", jobs="2"),
            "success",
            "Started backing up the missed folders. The Keeper starts within about a minute.",
        ),
        (
            line(result="nothing_to_do"),
            "success",
            "There are no missed backups to run. Everything is up to date.",
        ),
        (
            line(result="busy"),
            "attention",
            "A backup is running now. Try again when it has finished.",
        ),
        (
            line(result="paused"),
            "attention",
            "Backups are paused on this Keeper, so nothing was started.",
        ),
        (
            line(result="refused", message="Unknown action"),
            "problem",
            "This Keeper can't do this yet. Ask its owner to update it.",
        ),
        (b"", "problem", "Can't reach this Keeper yet."),
        (None, "problem", "Can't reach this Keeper yet."),
    ],
)
def test_run_missed_web_flow(command_page, monkeypatch, reply, kind, message):
    _, k, token, request = command_page
    action_path = f"/run-missed/{k.id}"
    calls = []
    logs = []

    def exchange(argv, payload):
        calls.append(json.loads(payload))
        if reply is None:
            raise OSError("Connection lost")
        return commands.parse_answer(reply)

    monkeypatch.setattr(commands, "_exchange", exchange)
    monkeypatch.setattr(pairing, "log", logs.append)
    status, page = request("GET", f"/keeper/{k.id}")
    assert status == 200 and "Run missed backups" in page
    assert f'method="post" action="{action_path}"' in page
    assert request("GET", action_path)[0] == 404
    assert not calls and not logs

    status, page = request("POST", action_path, {"token": token})
    assert status == 200 and "Run missed backups" in page
    assert f'class="ui-message ui-{kind}"' in page and message in unescape(page)
    assert "Unknown action" not in page
    assert calls == [{"action": "run-missed"}]
    assert len(logs) == 1
    assert logs[0].startswith(f"Keeper {k.name}: asked to run the missed backups:")
    if reply == line(result="started", jobs=2):
        assert logs == [f"Keeper {k.name}: asked to run the missed backups: started 2."]


@pytest.mark.parametrize(("ready", "unreachable"), [(False, False), (True, True)])
def test_run_missed_button_hidden(command_page, monkeypatch, ready, unreachable):
    ctx, k, _, request = command_page
    monkeypatch.setattr(commands, "ready", lambda directory, keeper: ready)
    row = web_status.Row("Backup status", unreachable=unreachable)
    monkeypatch.setattr(ctx.monitor, "snapshot", lambda: ({k.id: row}, 0))
    status, page = request("GET", f"/keeper/{k.id}")
    assert status == 200 and "Run missed backups" not in page


def test_stop_web_flow(command_page, monkeypatch):
    ctx, k, token, request = command_page
    ctx.stops = lambda _: web_stops.clean(
        {
            "stops": [
                {
                    "id": STOP,
                    "job": "docs",
                    "names": {"deleted": ["a"]},
                    "names_total": {"deleted": 2},
                }
            ]
        },
        lambda path: path,
    )
    path = f"/stops/{k.id}"
    _, page = request("GET", path)
    assert "Deleted (2)" in page and "showing 1 of 2" in page and "Email me a code" in page
    assert "does not say which" not in page
    replies = iter(
        [
            commands.Answer("code_sent", to="<***@example.org"),
            commands.Answer("wrong_code", 4),
            commands.Answer("approved"),
        ]
    )

    def run(keeper, action, fields):
        assert keeper == k and action == "stop-approve" and fields["stop"] == STOP
        if "code" in fields:
            assert fields["code"] == "12345678"
        return next(replies)

    monkeypatch.setattr(ctx.command_runner, "run", run)
    fields = {"token": token, "stop": STOP}
    _, sent = request("POST", path, {**fields, "action": "send"})
    assert "&lt;***@example.org." in sent and 'autocomplete="one-time-code"' in sent
    _, wrong = request("POST", path, {**fields, "action": "approve", "code": "1234 5678"})
    assert "You have 4 tries left." in wrong and 'aria-invalid="true"' in wrong
    assert "1234 5678" not in wrong and "12345678" not in wrong
    _, approved = request("POST", path, {**fields, "action": "approve", "code": "1234 5678"})
    assert "Approved. Backups for docs will carry on." in approved
    assert "This Keeper has no safety stops waiting." in approved


def test_email_web_flow(command_page, monkeypatch, capsys):
    ctx, k, token, request = command_page
    path = f"/email/{k.id}"
    form = {
        "token": token,
        "action": "save",
        "password": "unrefillable-mail-password",
        "web_password": PASSWORD,
        "server": "mail.example.org",
        "port": "465",
        "user": "sender@example.org",
        "security": "ssl",
        "to": "owner@example.org",
    }
    calls = []
    answers = {
        "email-save": commands.Answer("code_sent", to="o***@example.org"),
        "email-save-confirm": commands.Answer("saved"),
        "email-test": commands.Answer("sent"),
        "email-confirm-send": commands.Answer("code_sent", to="n***@example.org"),
        "email-confirm": commands.Answer("confirmed"),
    }
    monkeypatch.setattr(
        ctx.command_runner,
        "run",
        lambda keeper, action, fields: calls.append((action, fields)) or answers[action],
    )
    _, page = request("GET", path)
    assert "Keeper machine keeps the mail password" in page
    assert "Send a test email" not in page and 'value="none"' not in page
    assert request("POST", path, {**form, "web_password": "wrong"})[0] == 401
    assert request("POST", path, {**form, "security": "none"})[0] == 400
    assert not calls
    _, saved = request("POST", path, form)
    assert "o***@example.org" in saved and "confirm the change" in saved
    assert form["password"] not in saved and PASSWORD not in saved
    assert "mail.example.org" in saved
    assert re.search(r'name="password"[^>]* value=""', saved)
    assert re.search(r'name="web_password"[^>]* value=""', saved)
    assert calls[0] == (
        "email-save",
        {
            key: value
            for key, value in form.items()
            if key not in {"token", "action", "web_password", "port"}
        }
        | {"port": 465, "from": form["user"]},
    )
    for action, text in [
        ("save-confirm", "Saved. Send a test email"),
        ("test", "Test email sent."),
        ("send", "n***@example.org"),
        ("confirm", "Backups start by themselves once the address is confirmed"),
    ]:
        _, page = request("POST", path, {"token": token, "action": action, "code": "1234 5678"})
        assert text in page and "12345678" not in page
    assert calls[1][1] == calls[-1][1] == {"code": "12345678"}
    logs = capsys.readouterr().out
    assert form["password"] not in logs and PASSWORD not in logs and "12345678" not in logs


def _space_row(**changes):
    values = {"space_warning": 10, "space_critical": 5, **changes}
    return web_status.Row("Backing up normally.", **values)


def test_space_section_shows_levels(command_page, monkeypatch):
    ctx, k, _, request = command_page
    row = _space_row()
    monkeypatch.setattr(ctx.monitor, "snapshot", lambda: ({k.id: row}, 0))
    _, page = request("GET", f"/keeper/{k.id}")
    assert "Free space warnings" in page and f'href="/space/{k.id}"' in page
    assert "Warns when less than 10% of the space is left. Keeps 5% free." in page
    row = _space_row(space_limited=True)
    monkeypatch.setattr(ctx.monitor, "snapshot", lambda: ({k.id: row}, 0))
    _, page = request("GET", f"/keeper/{k.id}")
    assert "Warns when less than 10% of its size limit is left." in page
    row = _space_row(space_warning=None, space_critical=None)
    monkeypatch.setattr(ctx.monitor, "snapshot", lambda: ({k.id: row}, 0))
    _, page = request("GET", f"/keeper/{k.id}")
    assert "Free space warnings" in page and "Warns when" not in page
    _, form = request("GET", f"/space/{k.id}")
    assert re.search(r'name="warning"[^>]*value="10"', form)
    assert re.search(r'name="critical"[^>]*value="5"', form)


@pytest.mark.parametrize(
    ("warning", "critical", "text"),
    [
        ("abc", "5", "Enter a whole number"),
        ("10", "5.5", "Enter a whole number"),
        ("10", "0", "Keep at least 1% free."),
        ("100", "5", "Warn at less than 100%."),
        ("5", "10", "can't be more than the warning level"),
    ],
)
def test_space_levels_checked_before_sending(command_page, monkeypatch, warning, critical, text):
    ctx, k, token, request = command_page
    monkeypatch.setattr(ctx.command_runner, "run", lambda *args: pytest.fail("command ran"))
    status, page = request(
        "POST",
        f"/space/{k.id}",
        {"token": token, "action": "set", "warning": warning, "critical": critical},
    )
    assert status == 400 and text in unescape(page) and "Nothing was sent." in page


def test_space_levels_flow(command_page, monkeypatch):
    ctx, k, token, request = command_page
    path = f"/space/{k.id}"
    sent = []
    logs = []
    replies = iter(
        [
            line(result="code_sent", to="o***@example.org"),
            line(result="wrong_code", tries_left=4),
            line(result="saved"),
        ]
    )

    def exchange(argv, payload):
        sent.append(json.loads(payload))
        return commands.parse_answer(next(replies))

    monkeypatch.setattr(commands, "_exchange", exchange)
    monkeypatch.setattr(pairing, "log", logs.append)
    _, page = request(
        "POST", path, {"token": token, "action": "set", "warning": "12", "critical": "6"}
    )
    assert 'autocomplete="one-time-code"' in page and "We sent a code" in page
    _, page = request("POST", path, {"token": token, "action": "confirm", "code": "1234 5678"})
    assert "You have 4 tries left." in page and "12345678" not in page
    _, page = request("POST", path, {"token": token, "action": "confirm", "code": "1234 5678"})
    assert "Saved. The new levels apply from this Keeper's next backup." in unescape(page)
    assert sent == [
        {"warning": 12, "critical": 6, "action": "space-levels-set"},
        {"code": "12345678", "action": "space-levels-confirm"},
        {"code": "12345678", "action": "space-levels-confirm"},
    ]
    assert len(logs) == 3 and not any("12345678" in entry for entry in logs)
    assert any("free-space levels" in entry for entry in logs)


def test_space_levels_refused_and_bad_code(command_page, monkeypatch):
    ctx, k, token, request = command_page
    path = f"/space/{k.id}"
    monkeypatch.setattr(commands, "_exchange", lambda argv, payload: commands.Answer("refused"))
    _, page = request(
        "POST", path, {"token": token, "action": "set", "warning": "10", "critical": "5"}
    )
    assert "do this yet. Ask its owner to update it." in page
    _, page = request("POST", path, {"token": token, "action": "confirm", "code": "12345678"})
    assert "This Keeper can&#x27;t do this yet." in page or "can't do this yet" in unescape(page)
    monkeypatch.setattr(ctx.command_runner, "run", lambda *args: pytest.fail("command ran"))
    _, page = request("POST", path, {"token": token, "action": "confirm", "code": "12"})
    assert "Enter the eight numbers from the email." in page
