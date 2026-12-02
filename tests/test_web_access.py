"""The page structure that screen readers and keyboard users rely on."""

import re

from rbs.sender import store, web, web_status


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
    return web.home_page([keeper()], [waiting()], rows or {}, 0.0, "tok", [])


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
    for name in ("Remote screen for Alice", "Remove Alice", "See the files for Alice",
                 "Set up email for Alice", "Cancel the code for Carol"):  # fmt: skip
        assert f'aria-label="{name}"' in page


def test_error_and_success_messages_have_roles():
    assert 'role="alert"' in web.error_page("Nope")
    assert 'role="alert"' in web.login_page("Wrong")
    assert 'class="notice good" role="status"' in web.skip_page([], False, "t", [], good="Saved.")


def test_field_errors_are_tied_to_the_field():
    page = web.skip_page(["a"], False, "t", [], message="Line 2 is not allowed.")
    assert 'id="skip-error"' in page
    assert 'aria-invalid="true" aria-describedby="skip-error"' in page
    assert "aria-invalid" not in web.skip_page(["a"], False, "t", [])
    page = web.password_page("t", [], "Too short.", field="n")
    assert re.search(r'id="n"[^>]*aria-invalid="true" aria-describedby="pw-error"', page)
    assert page.count("aria-invalid") == 1
    assert "aria-invalid" not in web.password_page("t", [], "Locked.", can_try=False)


def test_skip_list_box_shows_the_default_list():
    assert 'rows="14"' in web.skip_page(["a"], False, "t", [])


def test_empty_screen_message_is_hidden():
    from rbs.sender import web_screen

    assert "#screen-msg:empty{display:none}" in web_screen.KEY_BAR_STYLE
