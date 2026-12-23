# ruff: noqa: F811
"""Shared navigation, messages and presentation for the Sender's web pages."""

import re
import subprocess
import sys
from pathlib import Path

from test_web import app, auth, clock, log_in, site  # noqa: F401 - fixtures
from test_web_access import keeper

from rbs.sender import web, web_p3, web_p4, web_p5, web_p6, web_ui

LINKS = [
    ("/", "Home"),
    ("/keepers", "Keepers"),
    ("/files", "Your files"),
    ("/recovery", "Recovery"),
    ("/notifications", "Notifications"),
    ("/account", "Account"),
]


def assert_menu(page, current):
    wide = re.search(r'<nav class="nav-wide" aria-label="Main">(.*?)</nav>', page)[1]
    compact = re.search(r'<nav class="nav-compact" aria-label="Main">(.*?)</nav>', page)[1]
    link = r'<a href="([^"]+)" class="btn"( aria-current="page")?>([^<]+)</a>'
    wide_links = re.findall(link, wide)
    selected = [(href, label) for href, label in LINKS if label == current]
    assert [(href, label) for href, _, label in wide_links] == LINKS
    assert [(href, label) for href, marker, label in wide_links if marker] == selected

    compact_menu = re.fullmatch(
        r'(.*?)<details class="more"><summary class="btn">(More|Menu)</summary>'
        r"<ul>(.*?)</ul></details>",
        compact,
    )
    assert compact_menu is not None
    current_link, summary, items = compact_menu.groups()
    compact_links = re.findall(link, current_link)
    assert [(href, label) for href, marker, label in compact_links if marker] == selected
    assert len(compact_links) == len(selected)
    assert summary == ("More" if selected else "Menu")
    assert re.findall(f"<li>{link}</li>", items) == [
        (href, "", label) for href, label in LINKS if label != current
    ]
    assert page.count('aria-current="page"') == 2 * len(selected)


def test_menu_without_current_page():
    assert_menu(web.error_page("Problem", "token"), None)


def test_menu_on_logged_in_pages():
    home = web.home_page([], [], {}, 0, "token")
    assert '<section id="keepers"' in home
    for page, current in (
        (home, "Home"),
        (web_p4.setup_page("token", 0), "Home"),
        (web_p4.fresh_page("token", 0), "Home"),
        (web_p4.rebuild_page("token", "nonce"), "Home"),
        (web_p6.skip_page([], "token"), "Your files"),
        (web_p6.kit_ask_page("token"), "Recovery"),
        (web_p6.kit_check_page("token", "nonce"), "Recovery"),
        (web_p6.account_page("token"), "Account"),
        (web_p3.add_page("token"), "Keepers"),
        (web_p6.guide_page(None, "token"), "Recovery"),
    ):
        assert_menu(page, current)
        assert re.search(r'<body><a class="skip" href="#main">[^<]+</a>', page)
        assert page.index('<header class="top">') < page.index('<main id="main">')
        assert page.endswith("<button>Log out</button></form></div></body></html>")


def test_menu_on_keeper_pages():
    k = keeper()
    for page in (
        web_p3.keepers_page([k], [], {}, "token", ""),
        web_p3.keeper_page(k, None, "token", kit_saved=False),
        web_p3.code_page(k.name, "code", 0, "token", "nonce"),
        web_p3.remove_page(k, "token"),
        web_p5.screen_page(k, "token", "", False),
        web_p5.stops_page(k, None, "token"),
        web_p5.email_page(k, None, False, "token", "", False),
    ):
        assert_menu(page, "Keepers")


def test_logged_out_pages_show_the_product_header_only():
    for page in (web.login_page(), web_p6.guide_page(None)):
        assert '<header class="top">' in page
        assert (
            '<a class="brand" href="/">'
            '<img class="brand-logo" src="/logo.png" alt="" width="36" height="36">'
            "Remote Backup Share</a>" in page
        )
        assert "<nav" not in page
        assert "Log out" not in page


def test_logout_redirect_announces_success(site):
    log_in(site)
    reply, _ = site.go("POST", "/logout", {"token": site.token()})
    assert reply.status == 303
    reply, page = site.go("GET", reply.getheader("Location"))
    assert reply.status == 200
    assert page.count('<div class="notice good" role="status">You are logged out.</div>') == 1
    assert '<div class="messages">' in page
    assert "<nav" not in page and "Log out" not in page
    assert "You are logged out." not in site.go("GET", "/")[1]


def test_skip_feedback_has_one_message_area():
    page = web_p6.skip_page([], "token", error="Problem")
    messages = re.search(r'</h1><div class="messages">(.*?)</div><p>', page)
    assert messages is not None
    assert "Check the list below." in messages[1]
    assert 'id="skip-error"' in page and "Problem" in page
    assert page.count('class="messages"') == 1
    assert page.count('role="alert"') == 1


def test_shared_css_uses_only_the_light_scheme():
    assert "color-scheme:light" in web_ui.CSS
    assert "prefers-color-scheme" not in web_ui.CSS
    assert "light-dark(" not in web_ui.CSS


def test_menu_css_switches_at_36rem():
    assert ".nav-wide{display:flex}" in web_ui.CSS
    assert ".nav-compact{display:none}" in web_ui.CSS
    assert re.search(
        r"@media\(max-width:35\.99rem\)\s*\{\s*"
        r"\.nav-wide\{display:none\}\s*\.nav-compact\{display:flex\}\s*\}",
        web_ui.CSS,
    )


def test_helpers_escape_plain_text_and_attributes():
    unsafe = '<img src=x title="\'&">'
    escaped = "&lt;img src=x title=&quot;&#x27;&amp;&quot;&gt;"
    examples = (
        (
            web_ui.page(
                unsafe, unsafe, csrf=unsafe, back=(unsafe, unsafe), messages=(unsafe,), head=unsafe
            ),
            8,
        ),
        (web_ui.message("info", unsafe, action=(unsafe, unsafe)), 3),
        (web_ui.status_line(unsafe, "ok"), 1),
        (web_ui.badge("ok", unsafe), 1),
        (web_ui.todo(unsafe, unsafe, unsafe), 3),
        (web_ui.row(unsafe, unsafe, badge=unsafe, actions=(unsafe,), href=unsafe), 5),
        (web_ui.button(unsafe, unsafe, aria_label=unsafe), 3),
        (
            web_ui.button(
                unsafe, form={"action": unsafe, "csrf": unsafe, "hidden": {unsafe: unsafe}}
            ),
            5,
        ),
        (web_ui.button_row(unsafe, unsafe), 2),
        (web_ui.confirm(unsafe, unsafe, unsafe, unsafe), 4),
        (
            web_ui.field(
                unsafe, unsafe, value=unsafe, hint=unsafe, error=unsafe, autocomplete=unsafe
            ),
            12,
        ),
        (web_ui.steps([unsafe], 1), 1),
        (web_ui.disclosure(unsafe, unsafe), 2),
        (web_ui.copy_box(unsafe, unsafe, nonce=unsafe), 4),
        (web_ui.keyhelp([(unsafe, unsafe)]), 2),
        (web_ui.section(unsafe, unsafe, id=unsafe), 3),
        (web_ui.empty(unsafe, unsafe), 2),
    )
    for rendered, count in examples:
        assert unsafe not in rendered
        assert rendered.count(escaped) == count


def test_helpers_preserve_composed_markup_and_block_script_urls():
    button = web_ui.button("Review", "java\tscript:alert(1)")
    message = web_ui.message("attention", "Alice needs you.", action=("Review", "/review"))
    page = web_ui.page("Keepers", web_ui.empty("No Keepers yet.", button), messages=(message,))
    assert '<a class="btn default" href="#">Review</a>' in page
    assert message in page


def test_helper_roles_and_accessible_names():
    assert 'role="status"' in web_ui.message("success", "Saved.")
    assert 'role="alert"' in web_ui.message("problem", "Could not save.")
    assert "role=" not in web_ui.message("info", "Copying.")
    assert "role=" not in web_ui.message("attention", "Review the stop.")
    assert 'aria-hidden="true"' in web_ui.status_line("Saved.", "success")
    assert 'aria-label="Remove Alice"' in web_ui.button("Remove", aria_label="Remove Alice")
    field = web_ui.field("Name", "keeper", hint="Use a name", error="Name is taken")
    assert '<label for="keeper">Name</label>' in field
    assert 'id="keeper" name="keeper"' in field
    assert 'aria-describedby="keeper-hint keeper-error" aria-invalid="true"' in field
    assert 'id="keeper-hint"' in field and 'id="keeper-error"' in field
    assert "aria-invalid=" not in web_ui.field("Name", "keeper", hint="Use a name")
    assert (
        web_ui.steps(["Set up email", "Confirm the address"], 2).count('aria-current="step"') == 1
    )


def test_page_order_and_confirm_order():
    page = web_ui.page(
        "Alice", "Copied today.", csrf="token", nav="Keepers", back=("Keepers", "/keepers")
    )
    assert '<body><a class="skip" href="#main">' in page
    parts = [
        "<header",
        '<main id="main">',
        "← Keepers",
        "<h1>",
        'class="messages"',
        "Copied today.",
        "<footer>",
        "</main>",
        "Log out",
    ]
    positions = [page.index(part) for part in parts]
    assert positions == sorted(positions)

    confirm = web_ui.confirm(
        "Remove Alice?", "Backups will stop.", web_ui.button("Remove"), web_ui.button("Keep")
    )
    assert confirm.index("Backups will stop.") < confirm.index("Remove Alice?")
    assert confirm.index(">Keep<") < confirm.index(">Remove<")


def test_refresh_pause_round_trip():
    active = web_ui.page("Home", "", refresh=60, url="/?folder=photos&filter=#keepers")
    assert '<meta http-equiv="refresh" content="60">' in active
    assert 'href="/?folder=photos&amp;filter=&amp;pause=1#keepers">Pause updates</a>' in active

    paused = web_ui.page("Home", "", refresh=60, url="/?folder=photos&pause=1&filter=#keepers")
    assert 'http-equiv="refresh"' not in paused
    assert 'href="/?folder=photos&amp;filter=#keepers">Updates paused. Turn them back on' in paused

    automatic = web_ui.page("Home", "", refresh=60)
    assert '<meta http-equiv="refresh" content="60">' in automatic
    assert "Pause updates" not in automatic


def test_gallery_script(tmp_path):
    root = Path(__file__).resolve().parents[1]
    output = tmp_path / "nested" / "gallery.html"
    subprocess.run([sys.executable, "scripts/ui-gallery.py", str(output)], cwd=root, check=True)
    gallery = output.read_text(encoding="utf-8")
    headings = (
        "Header",
        "Messages",
        "Status lines",
        "Badges",
        "To-do items",
        "Rows",
        "Buttons",
        "Confirm block",
        "Fields",
        "Steps",
        "Disclosures",
        "Copy boxes",
        "Key help",
        "Empty state",
        "Back link",
        "Refresh and pause link",
    )
    for heading in headings:
        assert f"<h2>{heading}</h2>" in gallery
    for label in ("Message for Carol", "Recovery instructions"):
        assert f'aria-label="Copy: {label}">Copy</button>' in gallery
    assert 'This page updates itself every minute. <a href="#refresh-paused">Pause updates</a>' in (
        gallery
    )
    assert 'Updates paused. <a href="#refresh-active">Turn them back on</a>' in gallery
    assert "<iframe" not in gallery
    assert "Use at least 10 characters." in gallery
    for state in ("Done", "Current", "To do"):
        assert f'<span class="vh">({state})</span>' in gallery
    assert "<script" not in gallery


def test_the_header_logo_gives_way_on_narrow_signed_in_screens():
    # Signed in, a narrow phone has room for the name and "Log out" only, so the logo goes.
    assert "@media(max-width:24rem){.signed-in .brand-logo{display:none}}" in web_ui.CSS
