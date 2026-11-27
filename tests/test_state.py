import json
import stat
from dataclasses import asdict

import pytest
from conftest import key

from rbs import state as st


def test_save_and_load_round_trip(tmp_path, state):
    st.save(state, key(2), key(3), "pw", tmp_path)
    assert st.load(tmp_path) == state
    assert st.load_private_key(tmp_path) == key(2)
    assert st.load_preshared_key(tmp_path) == key(3)
    assert (tmp_path / "smb.credentials").read_text() == "username=k-ab12\npassword=pw\n"


def test_files_are_root_only(tmp_path, state):
    st.save(state, key(2), key(3), "pw", tmp_path)
    for rel in ("keeper.json", "smb.credentials", "wg/private.key", "wg/preshared.key"):
        assert stat.S_IMODE((tmp_path / rel).stat().st_mode) == 0o600
    for rel in (".", "wg"):
        assert stat.S_IMODE((tmp_path / rel).stat().st_mode) == 0o700


def test_write_leaves_no_temp_file(tmp_path):
    st.write_atomic(tmp_path / "a" / "b.txt", "x")
    assert [p.name for p in (tmp_path / "a").iterdir()] == ["b.txt"]


def test_missing_state(tmp_path):
    assert not st.has_state(tmp_path)
    with pytest.raises(st.StateError):
        st.load(tmp_path)


def test_damaged_and_wrong_version(tmp_path, state):
    (tmp_path / "keeper.json").write_text("{not json")
    with pytest.raises(st.StateError, match="damaged"):
        st.load(tmp_path)
    (tmp_path / "keeper.json").write_text(json.dumps({**asdict(state), "format": 9}))
    with pytest.raises(st.StateError, match="different version"):
        st.load(tmp_path)


@pytest.mark.parametrize(
    "change",
    [
        {"endpoint": "no-port"},
        {"endpoint": "host:99999"},
        {"sender_pub": "short"},
        {"sender_addr": "nope"},
        {"keeper_addr": "10.254.0.1"},
        {"share": "bad name"},
        {"smb_user": "a\nb"},
        {"remote_screen_key": "ssh-ed25519 AAAA\nssh-rsa BBBB"},
        {"remote_screen_key": 'ssh-ed25519 AAAA" evil'},
    ],
)
def test_invalid_values_are_refused(state, change):
    bad = type(state)(**{**asdict(state), **change})
    with pytest.raises(st.StateError):
        bad.validate()


def test_smb_credentials_must_be_one_line():
    with pytest.raises(st.StateError):
        st.render_smb_credentials("u", "a\nb")
