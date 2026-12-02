# ruff: noqa: F811
"""Shared navigation, messages and presentation for the Sender's web pages."""

import re

from test_web import app, auth, clock, log_in, site  # noqa: F401 - fixtures
from test_web_access import keeper

from rbs.sender import web, web_ui

LINKS = [
    ("/", "Home"),
    ("/#keepers", "Keepers"),
    ("/skip", "Your files"),
    ("/kit", "Recovery"),
    ("/password", "Account"),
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
    home = web.home_page([], [], {}, 0, "token", [])
    assert '<section id="keepers"' in home
    for page, current in (
        (home, "Home"),
        (web.setup_page("token", [], 0, "nonce"), "Home"),
        (web.skip_page([], False, "token", []), "Your files"),
        (web.kit_ask_page("token", []), "Recovery"),
        (web.kit_check_page("token", [], "nonce"), "Recovery"),
        (web.password_page("token", []), "Account"),
        (web.add_page("token", []), "Keepers"),
        (web.guide_page(None, "token", []), "Recovery"),
    ):
        assert_menu(page, current)
        assert re.search(r'<body><a class="skip" href="#main">[^<]+</a>', page)
        assert page.index('<header class="top">') < page.index('<main id="main">')
        assert page.endswith("<button>Log out</button></form></div></body></html>")


def test_menu_on_keeper_pages():
    k = keeper()
    for page in (
        web.code_page(k.name, "code", "token", [], "nonce"),
        web.remove_page(k, "token", []),
        web.screen_page(k, "token", [], "", False),
        web.stops_page(k, None, "token", []),
        web.email_page(k, None, False, "token", [], "", False),
    ):
        assert_menu(page, "Keepers")


def test_logged_out_pages_show_the_product_header_only():
    for page in (web.login_page(), web.guide_page(None)):
        assert '<header class="top">' in page
        assert '<a class="brand" href="/">Remote Backup Share</a>' in page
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


def test_notices_share_one_area_in_their_original_order():
    page = web.skip_page(
        [], True, "token", ["Settings notice"], message="Problem", good="Saved",
        waiting_for=["Keeper"],
    )  # fmt: skip
    messages = re.search(r'</h1><div class="messages">(.*?)</div><p>Files with these names', page)
    assert messages is not None
    content = messages[1]
    expected = ["Settings notice", "Problem", "Saved", "Waiting to apply", "Waiting for the backup"]
    assert [content.index(message) for message in expected] == sorted(
        content.index(message) for message in expected
    )
    assert page.count('class="messages"') == 1
    assert page.count('class="notice') == content.count('class="notice')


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
