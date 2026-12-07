import pytest

from rbs import pairing_code as pc
from rbs.keeper import endpoint, pairing, render


def test_a_used_code_is_remembered_by_its_hash_only(tmp_path):
    code = "RBS1-abcdef"
    assert not pairing.is_used(tmp_path, code)
    pairing.record_used(tmp_path, code)
    assert pairing.is_used(tmp_path, code) and pairing.is_used(tmp_path, f" {code}\n")
    assert not pairing.is_used(tmp_path, "RBS1-other")
    assert code not in (tmp_path / pairing.USED_FILE).read_text()


def test_used_code_is_refused_before_anything_else(tmp_path, capsys):
    pairing.record_used(tmp_path, "RBS1-whatever")
    assert pairing.run(tmp_path, "RBS1-whatever") == 2
    assert "already been used" in capsys.readouterr().out


def test_bad_code_is_refused_with_plain_words(tmp_path, capsys):
    assert pairing.run(tmp_path, "RBS1-AAAA") == 2
    out = capsys.readouterr().out
    assert "damaged" in out or "not right" in out
    assert list(tmp_path.iterdir()) == []


def test_older_pairing_is_copied_and_can_be_put_back(tmp_path):
    names = tmp_path / "names.key"
    names.write_text("old-names-key")
    (tmp_path / "keeper.json").write_text("OLD")
    (tmp_path / "smb.credentials").write_text("OLDCRED")
    (tmp_path / "wg").mkdir()
    (tmp_path / "wg" / "private.key").write_text("OLDKEY")
    (tmp_path / endpoint.FILE).write_text("OLD ADDRESS")
    pairing.backup_previous(tmp_path, names)
    # A new attempt writes over everything, then fails.
    (tmp_path / "keeper.json").write_text("NEW")
    (tmp_path / "wg" / "private.key").write_text("NEWKEY")
    names.write_text("new-names-key")
    pairing.restore_previous(tmp_path, names)
    assert (tmp_path / "keeper.json").read_text() == "OLD"
    assert (tmp_path / "wg" / "private.key").read_text() == "OLDKEY"
    assert (tmp_path / "smb.credentials").read_text() == "OLDCRED"
    assert names.read_text() == "old-names-key"
    assert (tmp_path / endpoint.FILE).read_text() == "OLD ADDRESS"


def test_clear_state_removes_only_the_pairing(tmp_path):
    for name in ("keeper.json", "smb.credentials", "mount-mode", pairing.USED_FILE, endpoint.FILE):
        (tmp_path / name).write_text("x")
    (tmp_path / "wg").mkdir()
    (tmp_path / "ssh").mkdir()
    pairing.clear_state(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["pairing-used", "ssh"]


def test_names_listen_follows_the_new_address():
    text = (
        "web:\n  enabled: false\nnames_endpoint:\n  enabled: true\n"
        '  listen: "10.254.0.2"\n  port: 8091\nsafety: 1\n'
    )
    new = pairing.set_names_listen(text, "10.254.0.7")
    assert 'listen: "10.254.0.7"' in new and "10.254.0.2" not in new and "port: 8091" in new
    import pytest

    from rbs.state import StateError

    with pytest.raises(StateError):
        pairing.set_names_listen("web:\n  enabled: false\n", "10.254.0.7")


def test_only_a_read_only_share_passes():
    line = "//10.254.0.1/k-ab /mnt/sources/sender cifs {},vers=3.1.1 0 0\n"
    assert pairing.share_is_read_only(line.format("ro"))
    assert not pairing.share_is_read_only(line.format("rw"))
    assert not pairing.share_is_read_only("")


def test_pairing_firewall_lets_everything_out_to_the_sender(state):
    normal = render.render_nft(state)
    during = render.render_nft(state, pairing=True)
    assert "tcp dport 445 accept" in normal and "7480" not in normal
    assert "tcp dport 445" not in during and f"ip daddr {state.sender_addr} accept" in during
    assert during.count("policy drop") == normal.count("policy drop") == 3


def test_expired_code_message_is_plain(tmp_path, capsys):
    import time

    from conftest import key

    code = pc.Code("h.example.org:51820", key(1), key(2), key(3), "10.254.0.2", "10.254.0.1",
                   "t" * 32, 100)  # fmt: skip
    assert pairing.run(tmp_path, pc.encode(code), now=lambda: time.time()) == 2
    assert "run out" in capsys.readouterr().out


def test_the_final_result_is_tried_again_only_when_the_sender_does_not_answer():
    calls = []

    def flaky(url, payload, seconds):
        calls.append(seconds)
        if len(calls) < 3:
            raise pairing.Failed(pairing.NO_ANSWER)
        return {"ok": True}

    assert pairing.post_result("http://x/pair/result", {}, flaky) == {"ok": True}
    assert len(calls) == 3

    def never(url, payload, seconds):
        calls.append(seconds)
        raise pairing.Failed(pairing.NO_ANSWER)

    calls.clear()
    with pytest.raises(pairing.Failed):
        pairing.post_result("http://x/pair/result", {}, never)
    assert len(calls) == 3

    def refused(url, payload, seconds):
        calls.append(seconds)
        raise pairing.Failed("This pairing code is not valid.")

    calls.clear()
    with pytest.raises(pairing.Failed):
        pairing.post_result("http://x/pair/result", {}, refused)
    assert len(calls) == 1


def test_repair_clears_the_learned_address_and_commands_key(tmp_path, state, monkeypatch):
    from conftest import key

    from rbs import state as st

    st.save(state, key(2), key(3), "test password", tmp_path)
    commands_file = tmp_path / "commands.json"
    commands_file.write_text(
        '{"format": 1, "key": '
        '"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIC"}'
    )
    assert pairing.commands.load(tmp_path, state)
    endpoint.save(
        tmp_path, endpoint.Addresses(next="new.example:80", last_override="other.example:80")
    )
    code = pc.Code(
        "paired.example:81",
        state.sender_pub,
        key(2),
        key(3),
        state.keeper_addr,
        state.sender_addr,
        "t" * 32,
        100,
    )
    monkeypatch.setattr(pairing.start, "NAMES_KEY", tmp_path / "names-key")
    for name in (
        "prepare_folders",
        "wireguard_up",
        "apply_firewall",
        "wireguard_configure",
        "start_sshd",
    ):
        monkeypatch.setattr(pairing.start, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(pairing.start, "wait_for_handshake", lambda seconds: True)
    monkeypatch.setattr(pairing.start, "ensure_host_key", lambda: "host key")
    monkeypatch.setattr(pairing.proc, "wg_genkey", lambda: key(4))
    monkeypatch.setattr(pairing.proc, "wg_pubkey", lambda private: key(5))
    monkeypatch.setattr(pairing.subprocess, "Popen", lambda args: None)
    reply = {
        "share": state.share,
        "smb_user": state.smb_user,
        "remote_screen_key": state.remote_screen_key,
        "preshared_key": key(6),
        "smb_password": "different test password",
    }
    monkeypatch.setattr(pairing, "post", lambda *args: reply)
    monkeypatch.setattr(pairing, "post_result", lambda *args: {"ok": True})
    attempt = pairing.Pairing(tmp_path, code, False)
    monkeypatch.setattr(attempt, "_make_names_key", lambda provisional: "names key")
    monkeypatch.setattr(attempt, "tests", lambda current: ({}, None))
    attempt.go()
    assert st.load(tmp_path).endpoint == code.endpoint
    assert not (tmp_path / endpoint.FILE).exists()
    assert not commands_file.exists()
