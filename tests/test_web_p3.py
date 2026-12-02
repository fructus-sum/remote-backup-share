# ruff: noqa: F811
"""Keeper list, detail and pairing pages through the authenticated Sender."""

import re

from conftest import key
from test_web import NET, T0, app, auth, clock, log_in, site, status  # noqa: F401

from rbs.sender import store, web_kit, web_status


def test_keeper_list_and_status(site):
    assert site.go("GET", "/keepers")[0].status == 303
    log_in(site)
    assert "You have no Keepers yet." in site.go("GET", "/keepers")[1]
    keeper, _, _ = store.add_keeper(
        "Alice",
        site.ctx.directory,
        NET,
        "h.example.org:51820",
        "ssh-ed25519 AAAA",
        genkey=lambda: key(30),
        pubkey=lambda p: key(31),
        genpsk=lambda: key(32),
    )
    path = f"/keeper/{keeper.id}"
    rows = site.ctx.monitor.rows
    rows[keeper.id] = web_status.describe(
        T0,
        T0 - 5,
        status("failed", stops=1, id="f-photos", name="Photos & videos"),
    )
    _, listing = site.go("GET", "/keepers")
    assert f'href="{path}">Alice</a>' in listing
    assert f"/remove/{keeper.id}" not in listing
    _, detail = site.go("GET", path)
    assert detail.count("<h1>") == 1
    assert re.search(r'<body><a class="skip"', detail)
    assert 'aria-current="page">Keepers</a>' in detail
    for word in (
        "Paused: a safety stop needs you.",
        "Using 5.0 GB of 100.0 GB.",
        "Photos &amp; videos",
        "Last copy failed.",
        "← Keepers",
        "Open the remote screen",
    ):
        assert word in detail
    assert f'href="/stops/{keeper.id}">Review the stop</a>' in detail
    assert f'href="/remove/{keeper.id}">Remove this Keeper</a>' in detail
    assert "Remove the password from the container settings" not in detail

    rows[keeper.id] = web_status.unreachable(None, False)
    _, detail = site.go("GET", path)
    assert (
        "Is the Keeper switched on?" in detail
        and "Is its internet working?" in detail
        and "Has the Sender's address changed?" in detail
    )
    rows[keeper.id] = web_status.Row("Waiting for you to set up email.", email_step=True)
    assert 'href="/kit">Save the recovery kit</a>' in site.go("GET", path)[1]
    web_kit.mark_saved(site.ctx.directory, site.ctx.now())
    assert f'href="/email/{keeper.id}">Set up email</a>' in site.go("GET", path)[1]
    assert site.go("GET", "/keeper/000000")[0].status == 404

    _, confirm = site.go("GET", f"/remove/{keeper.id}")
    assert confirm.index(">Keep this Keeper<") < confirm.index(">Remove this Keeper<")
    assert f'href="{path}">Keep this Keeper</a>' in confirm


def test_create_and_cancel_code_from_keepers(site):
    log_in(site)
    reply, _ = site.go("GET", "/add")
    assert reply.status == 303 and reply.getheader("Location") == "/keepers/add"
    path = "/keepers/add"
    assert "Create a code" in site.go("GET", path)[1]
    assert site.go("POST", path, {"name": "Bob"})[0].status == 403
    token = site.token(path)
    reply, code_page = site.go("POST", path, {"name": "Bob", "token": token})
    assert reply.status == 200 and "<h1>Code for Bob</h1>" in code_page
    code = re.search(r"<pre>(RBS1-[A-Za-z0-9_-]+)</pre>", code_page)[1]
    message = re.search(r"<textarea readonly>(.*?)</textarea>", code_page, re.S)[1]
    assert "Copy the message for your friend" in code_page
    assert "Show the code only" in code_page and "Code runs out" in code_page
    assert "RBS_PAIRING_CODE" in message and code in message

    reply, error = site.go("POST", path, {"name": "Bob", "token": token})
    assert reply.status == 400
    assert 'value="Bob"' in error and 'aria-describedby="name-hint name-error"' in error

    entry = store.load_waiting(site.ctx.directory)[0]
    _, listing = site.go("GET", "/keepers")
    assert code not in listing
    assert f'action="/cancel/{entry.id}"' in listing and "Cancel the code for Bob" in listing
    reply, _ = site.go("POST", f"/cancel/{entry.id}", {"token": token, "return": "keepers"})
    assert reply.status == 303 and reply.getheader("Location") == "/keepers?done=cancelled"
    assert "The code was cancelled." in site.go("GET", reply.getheader("Location"))[1]
    assert not store.load_waiting(site.ctx.directory)


def test_folder_state_and_space_are_available_while_waiting_for_email():
    row = web_status.describe(
        T0,
        T0 - 5,
        status("never_run", confirmed=False, id="f-photos", name="Photos"),
    )
    assert row.email_step
    assert row.folders == [("Photos", "No copy yet.", "wait")]
    assert "Using 5.0 GB of 100.0 GB." in row.detail
