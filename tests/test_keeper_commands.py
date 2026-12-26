import base64
import hashlib
import json
import stat
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from rbs import state as st
from rbs.keeper import commands, folders, logexport, render, start, watch


def ed25519(byte):
    blob = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes([byte]) * 32
    return "ssh-ed25519 " + base64.b64encode(blob).decode()


def test_sender_delivers_and_rotates_commands_key(tmp_path, state, monkeypatch):
    state = replace(state, remote_screen_key=ed25519(1))
    st.save_endpoint(tmp_path, state)
    authorized = tmp_path / "authorized_keys"
    monkeypatch.setattr(render, "AUTHORIZED_KEYS", str(authorized))
    monkeypatch.setattr(watch, "handshake_time", lambda: int(folders.time.time()))
    requests = []
    reply = {"format": 1}
    conn = SimpleNamespace(
        request=lambda method, path: requests.append((method, path)),
        getresponse=lambda: SimpleNamespace(
            status=200,
            read=lambda limit: json.dumps(reply).encode(),
            getheader=lambda name, default: default,
        ),
        close=lambda: None,
    )
    monkeypatch.setattr(folders.http.client, "HTTPConnection", lambda *args, **kwargs: conn)

    def sync():
        folders.sync_sender(tmp_path, state)
        method, path = requests[-1]
        assert method == "GET"
        assert urlsplit(path).path == "/v1/sender"
        return parse_qs(urlsplit(path).query)

    key_file = tmp_path / commands.FILE
    first = ed25519(2)
    reply["commands_key"] = first
    assert sync() == {"have": [state.endpoint]}
    assert commands.load(tmp_path, state) == first
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    assert authorized.read_text() == render.render_authorized_keys(state, first)

    second = ed25519(3)
    reply["commands_key"] = second
    assert sync() == {
        "have": [state.endpoint],
        "commands": [hashlib.sha256(first.encode()).hexdigest()],
    }
    assert commands.load(tmp_path, state) == second
    assert authorized.read_text() == render.render_authorized_keys(state, second)

    for rejected in (state.remote_screen_key, second + "\n", "ssh-rsa AAAA", None):
        if rejected is None:
            del reply["commands_key"]
        else:
            reply["commands_key"] = rejected
        assert sync()["commands"] == [hashlib.sha256(second.encode()).hexdigest()]
        assert commands.load(tmp_path, state) == second
        assert authorized.read_text() == render.render_authorized_keys(state, second)


@pytest.mark.parametrize("valid", [True, False])
def test_sudoers_is_validated_before_install(tmp_path, state, monkeypatch, valid):
    sudoers = tmp_path / "sudoers"
    sudoers.write_text("previous")
    monkeypatch.setattr(render, "SUDOERS_FILE", str(sudoers))
    monkeypatch.setattr(render, "SSHD_CONFIG", str(tmp_path / "sshd_config"))
    monkeypatch.setattr(render, "AUTHORIZED_KEYS", str(tmp_path / "authorized_keys"))
    monkeypatch.setattr(start, "ensure_host_key", lambda: None)
    monkeypatch.setattr(logexport, "SWITCH_FILE", tmp_path / "log-download.json")
    calls = []

    def run_quiet(argv):
        calls.append(argv[0])
        assert argv[:2] == ["visudo", "-cf"]
        candidate = tmp_path / argv[2]
        assert candidate != sudoers
        assert candidate.read_text() == render.render_sudoers()
        assert sudoers.read_text() == "previous"
        return (0, "parsed OK") if valid else (1, "visudo rejected candidate")

    def run(argv):
        calls.append(argv[0])
        assert sudoers.read_text() == render.render_sudoers()

    monkeypatch.setattr(start.proc, "run_quiet", run_quiet)
    monkeypatch.setattr(start, "run", run)
    if valid:
        start.start_sshd(state)
        assert calls == ["visudo", "/usr/sbin/sshd"]
        assert stat.S_IMODE(sudoers.stat().st_mode) == 0o440
    else:
        with pytest.raises(st.StateError, match=r"A start-up step failed \(visudo, exit 1\)\."):
            start.start_sshd(state)
        assert calls == ["visudo"]
        assert sudoers.read_text() == "previous"
