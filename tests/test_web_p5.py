# ruff: noqa: F811
"""Guided remote-screen and safety-stop pages."""

import re

from test_web import T0, app, auth, clock, site, status  # noqa: F401 - shared fixtures
from test_web_access import keeper
from test_web_part2 import add_keeper, site2  # noqa: F401 - shared fixture

from rbs.sender import web_p5, web_screen, web_status, web_stops


def test_email_progress_uses_the_latest_polled_status():
    k = keeper()
    url = f"/email/{k.id}"
    for current in range(1, 5):
        answer = status(confirmed=current >= 3, paused=current != 4)
        answer["email"]["configured"] = current >= 2
        row = web_status.describe(T0, T0 - 5, answer, email_done=current == 4)
        page = web_p5.email_page(k, row, True, "token", "ticket", True)
        assert '<meta http-equiv="refresh"' not in page
        marks = re.findall(r'class="vh">\((Done|Current|To do)\)</span>', page)
        assert marks == (["Done"] * (current - 1) + ["Current", "To do", "To do"])[:3]
        if current == 4:
            assert 'id="term"' not in page
        else:
            assert 'id="term"' in page and 'aria-current="step"' in page
            assert "This list updates when you reload the page" in page
            assert f'href="{url}">Open it again' in page

    row = web_status.unreachable(None, False)
    page = web_p5.email_page(k, row, True, "token", "ticket", True)
    assert 'aria-current="step"' not in page and "finished for this Keeper" not in page


def test_remote_screen_controls_stay_in_page_flow():
    k = keeper()
    pages = (
        web_p5.screen_page(k, "token", "ticket", True),
        web_p5.email_page(k, None, True, "token", "ticket", True),
    )
    for page in pages:
        row, terminal = page.split('<div class="screen-actions">', 1)[1].split(
            '</div><div id="term"', 1
        )
        assert f'href="/keeper/{k.id}">Done, back to ' in row
        assert "Click the remote screen to type. It closes after 30 minutes without typing." in row
        exit_help = "To leave the remote screen with the keyboard, press F6."
        assert exit_help in row
        assert exit_help in page.split("<summary>Keys</summary>", 1)[1].split("</details>", 1)[0]
        assert "autofocus" not in terminal.split(">", 1)[0]
        assert 'id="keybar"' in terminal

    style = web_p5.SCREEN_STYLE
    assert not re.search(r"position\s*:\s*(fixed|sticky)\b", style)
    touch_style = style.split("@media(pointer:coarse)", 1)[1]
    assert re.search(r"#keybar\s*\{\s*display:grid", touch_style)
    for unit in ("vh", "dvh"):
        assert f"height:calc(100{unit} - var(--screen-actions-height," in style


def test_remote_screen_script_leaves_focus_alone_until_f6():
    script = web_screen.SCRIPT
    onopen = script.split("ws.onopen=", 1)[1].split("ws.onmessage=", 1)[0]
    assert ".focus(" not in onopen
    assert script.count("term.focus()") == 1
    assert "if(k==='keyboard'){term.focus();}" in script
    assert re.search(
        r"term\.attachCustomKeyEventHandler\(function\(e\)\{\s*"
        r"if\(e\.type==='keydown'&&e\.key==='F6'\)\{\s*"
        r"e\.preventDefault\(\);actions\.querySelector\('a'\)\.focus\(\);return false;\}\s*"
        r"return true;",
        script,
    )


def test_key_bar_arrows_follow_the_terminals_cursor_key_mode():
    # curses turns on application cursor keys and then only knows ESC O A, not ESC [ A.
    script = web_screen.SCRIPT
    key_bytes = script.split("function keyBytes(k){", 1)[1].split("var bar=", 1)[0]
    for name in ("up", "down", "left", "right"):
        assert f"k==='{name}'" in key_bytes
        assert re.fullmatch(r"\x1b\[[ABCD]", web_screen.KEYS[name])
    assert "term.modes.applicationCursorKeysMode?keys[k].replace('[','O'):keys[k]" in key_bytes
    assert "send(keyBytes(k));" in script
    assert "send(keys[k])" not in script


def test_safety_stop_summary_and_progressive_file_list():
    k = keeper()
    k.name = "Pat <Keeper>"
    stop = web_stops.Stop(
        "s1",
        "folder",
        "2026-11-29T17:00:00Z",
        {"modified": 24, "deleted": 1, "new": 0},
        [f"line <{i}>" for i in range(25)],
        more=3,
    )
    page = web_p5.stops_page(k, [stop], "token", {"folder": "Photos"})
    assert page.count("<h1>") == 1
    assert "<h1>Pat &lt;Keeper&gt;: backups stopped to protect your files</h1>" in page
    assert "Photos · Stopped" in page
    for value, label in ((24, "changed"), (1, "deleted"), (0, "new")):
        assert f"<strong>{value}</strong> {label}" in page
    preview, more = page.split('<details class="ui-disclosure"><summary>Show all 25 files', 1)
    assert preview.count("<li>line &lt;") == 20
    assert more.count("<li>line &lt;") == 5
    assert "The Sender could not show 3 more file names." in more
    url = f"/screen/{k.id}?task=stop"
    assert f'href="{url}">Open the remote screen' in page

    screen = web_p5.screen_page(k, "token", "ticket", True, review_stop=True)
    assert "Choose Show the files." in screen and "choose Approve." in screen
    assert f'href="{url}">Open it again' in screen
    done = f'href="/keeper/{k.id}">Done, back to Pat &lt;Keeper&gt;</a>'
    assert screen.index(done) < screen.index('id="term"')
    assert "<summary>Keys</summary>" in screen
    assert screen.index('id="screen-task"') < screen.index('id="term"')
    assert screen.startswith("<!doctype html>") and '<body><a class="skip"' in screen


def test_safety_stop_link_opens_the_guided_variant(site2):
    k = add_keeper(site2)
    reply, guided = site2.go("GET", f"/screen/{k.id}?task=stop")
    assert reply.status == 200 and "choose Approve." in guided
    _, generic = site2.go("GET", f"/screen/{k.id}")
    assert "choose the folder’s name" in generic and "choose Approve." not in generic


def test_f6_is_listed_in_the_key_help_on_remote_screen_pages():
    k = keeper()
    pages = (
        web_p5.screen_page(k, "token", "ticket", True),
        web_p5.screen_page(k, "token", "ticket", True, review_stop=True),
        web_p5.email_page(k, None, True, "token", "ticket", True),
    )
    for page in pages:
        assert "<kbd>F6</kbd> Leave the remote screen with the keyboard" in page
