# ruff: noqa: F811
"""First-run choices and their existing submission handlers."""

import re
from html import escape

from test_web import app, auth, clock, log_in, site  # noqa: F401 - fixtures
from test_web_access import keeper

from rbs import state as st
from rbs.sender import store


def test_new_setup_confirms_then_opens_the_recovery_kit(site):
    calls = []
    site.ctx.waiting = lambda: not calls
    site.ctx.start_fresh = lambda: calls.append("fresh")
    store.save([keeper()], site.ctx.directory)

    reply, _ = site.go("GET", "/setup/fresh")
    assert reply.status == 303 and reply.getheader("Location") == "/"
    log_in(site)
    reply, welcome = site.go("GET", "/")
    assert reply.status == 200
    assert "<h1>Is this your first time setting up Remote Backup Share?</h1>" in welcome
    assert 'href="/setup/fresh">Yes, this is a new setup</a>' in welcome
    assert 'href="/setup/rebuild">No, I am replacing a lost Sender</a>' in welcome
    assert 'action="/setup/fresh"' not in welcome

    reply, confirm = site.go("GET", "/setup/fresh")
    assert reply.status == 200
    assert "1 Keeper is already paired with this Sender." in confirm
    assert "You can&#x27;t undo this." in confirm
    assert confirm.index("Back to setup") < confirm.index('action="/setup/fresh"')
    assert not calls

    reply, _ = site.go("POST", "/setup/fresh", {"token": "wrong"})
    assert reply.status == 403
    assert not calls
    reply, _ = site.go("POST", "/setup/fresh", {"token": site.token("/setup/fresh")})
    assert reply.status == 303 and reply.getheader("Location") == "/kit"
    assert calls == ["fresh"]
    reply, kit = site.go("GET", "/kit")
    assert reply.status == 200 and "<h1>Recovery kit</h1>" in kit


def test_rebuild_keeps_pasted_text_on_error_and_preserves_success_redirect(site):
    accepted = []
    site.ctx.waiting = lambda: not accepted
    pasted = "\n</textarea><script>Invalid & kit</script>\n"

    def rebuild(text):
        if text == pasted:
            raise st.StateError("That recovery kit is damaged or incomplete.")
        accepted.append(text)

    site.ctx.rebuild = rebuild
    log_in(site)
    reply, page = site.go("GET", "/setup/rebuild")
    assert reply.status == 200 and 'action="/setup/rebuild"' in page
    assert 'class="ui-back" href="/">← Setup</a>' in page
    token = site.token("/setup/rebuild")
    reply, page = site.go("POST", "/setup/rebuild", {"token": token, "kit": pasted})
    assert reply.status == 400
    assert 'aria-describedby="kit-error" aria-invalid="true"' in page
    assert 'id="kit-error" class="ui-problem">That recovery kit is damaged or incomplete.' in page
    assert f">\n{escape(pasted)}</textarea>" in page
    nonce = re.search(r'<script nonce="([^"]+)">', page)[1]
    assert f"'nonce-{nonce}'" in reply.getheader("Content-Security-Policy")
    assert reply.getheader("Cache-Control") == "no-store"
    assert not accepted

    reply, _ = site.go("POST", "/setup/rebuild", {"token": token, "kit": "replacement kit"})
    assert reply.status == 303 and reply.getheader("Location") == "/?done=rebuilt"
    assert accepted == ["replacement kit"]
