"""The page structure that screen readers and keyboard users rely on."""

import re

from rbs.sender import store, web, web_p4, web_p6, web_status


def keeper(name: str = "Alice") -> store.Keeper:
    return store.Keeper(
        id="k1", name=name, addr="10.0.0.2", public_key="", preshared_key="", smb_user="u",
        smb_password="p", share="s",
    )  # fmt: skip


def waiting(name: str = "Carol") -> store.Waiting:
    return store.Waiting(
        id="w1", name=name, token_hash="", bootstrap_pub="", bootstrap_psk="", addr="",
        state="waiting", expires=1.0,
    )  # fmt: skip


def home(rows=None) -> str:
    return web.home_page([keeper()], [waiting()], rows or {}, 0.0, "tok")


def test_one_h1_and_no_repeated_heading():
    page = home()
    assert page.count("<h1>") == 1
    assert "<h2>Your Keepers</h2>" not in page


def test_skip_link_is_first_and_log_out_comes_after_the_content():
    page = home()
    assert page.index('href="#main"') < page.index("<main")
    assert 'id="main"' in page
    assert page.index("<main") < page.index("</main>") < page.index("Log out")
    assert re.search(r"<body><a class=\"skip\" href=\"#main\">Skip to the content</a>", page)


def test_repeated_buttons_name_their_keeper():
    row = web_status.Row("Paused", level="warn", stops=1, email_step=True)
    page = home({"k1": row})
    for name in ("Review the stop for Alice", "Cancel the code for Carol"):
        assert f'aria-label="{name}"' in page
    assert "Set up email for Alice" in page
    assert 'href="/screen/k1"' not in page
    assert 'href="/remove/k1"' not in page
    assert 'aria-label="Remote screen for Alice"' in home()


def test_home_orders_tasks_and_keeps_actions_in_the_right_section():
    page = web.home_page(
        [keeper()],
        [waiting()],
        {"k1": web_status.Row("Paused.", stops=2, email_step=True)},
        1,
        "tok",
        kit_saved=False,
        password_saved=True,
    )
    ordered = (
        "5 things need you.",
        "Last checked",
        "Save your recovery kit",
        "Review the stop",
        "Set up email for Alice",
        "Your password is saved.",
        '<section id="keepers"',
    )
    assert [page.index(text) for text in ordered] == sorted(page.index(text) for text in ordered)
    assert page.count('href="/stops/k1"') == 2
    keepers = page.split('<section id="keepers">', 1)[1]
    assert 'href="/keeper/k1">Alice</a>' in keepers
    assert 'href="/keepers/add">Add a Keeper</a>' in keepers
    assert ">Cancel the code</button>" in keepers
    assert 'action="/cancel/w1"><input type="hidden" name="token" value="tok">' in keepers


def test_home_summary_distinguishes_unreachable_from_failed_copies():
    assert "Backups are not running: 1 Keeper cannot be reached." in home(
        {"k1": web_status.unreachable(None, False)}
    )
    assert "1 thing needs you." in home({"k1": web_status.Row("Last copy failed.", level="bad")})
    assert "Everything is backed up. Last copy" in home(
        {"k1": web_status.Row("Backing up normally.", last_copy=1)}
    )


def test_error_and_success_messages_have_roles():
    assert 'role="alert"' in web.error_page("Nope")
    assert 'role="alert"' in web.login_page("Wrong")
    assert 'role="status"' in web_p6.skip_page([], "t", done="saved")


def test_rebuild_error_is_tied_to_the_field():
    page = web_p4.rebuild_page("t", "nonce", error="That kit is incomplete.")
    assert re.search(
        r'<textarea id="kit"[^>]*aria-describedby="kit-error" aria-invalid="true"', page
    )
    assert 'id="kit-error" class="ui-problem">That kit is incomplete.' in page
    assert 'role="alert"' in page


def test_skip_error_is_tied_to_the_field():
    page = web_p6.skip_page(["a"], "t", error="Line 2 is not allowed.")
    assert 'id="skip-error"' in page
    assert re.search(r'id="skip"[^>]*aria-describedby="skip-error"[^>]*aria-invalid="true"', page)
    assert "aria-invalid" not in web_p6.skip_page(["a"], "t")
    assert 'role="alert"' in page


def test_password_change_error_is_tied_to_the_field():
    page = web_p6.account_page("t", "Too short.", field="n")
    assert re.search(r'id="n"[^>]*aria-invalid="true" aria-describedby="pw-error"', page)
    assert '<div id="pw-error"><div class="ui-message ui-problem" role="alert">' in page
    assert page.count("aria-invalid") == 1
    assert "aria-invalid" not in web_p6.account_page("t", "Locked.", can_try=False)


def test_home_pause_link_is_first_after_the_heading():
    assert re.search(r'<h1>Home</h1><a [^>]+href="/\?pause=1">Pause updates</a>', home())


def test_skip_list_box_shows_the_default_list():
    assert 'rows="14"' in web_p6.skip_page(["a"], "t")


def test_empty_screen_message_is_hidden():
    from rbs.sender import web_p5

    assert "#screen-msg:empty{display:none}" in web_p5.SCREEN_STYLE
