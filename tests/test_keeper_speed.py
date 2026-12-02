import pytest

from rbs import state as st
from rbs.keeper import start


def test_a_failing_tc_is_said_plainly_and_does_not_stop_the_start(capsys):
    calls = []

    def runner(cmd, *, input_text=None, check=True):
        calls.append(cmd)
        if cmd[1] == "filter" and check:
            raise st.StateError("failed")
        return 1

    start.apply_speed_limit(20, runner)
    out = capsys.readouterr().out
    assert "The speed limit could not be set on this system, so backups run at full speed." in out
    assert calls[0][-6:-3] == ["tc", "qdisc", "del"]
    assert calls[0][:3] == ["sh", "-c", 'exec "$@" 2>/dev/null']  # no error text for a missing cap


def test_the_limit_is_logged(capsys):
    start.apply_speed_limit(20, lambda cmd, *, input_text=None, check=True: 0)
    assert "Incoming backups are limited to 20 Mbit/s." in capsys.readouterr().out
    start.apply_speed_limit(None, lambda cmd, *, input_text=None, check=True: 0)
    assert "Incoming backups are not speed-limited." in capsys.readouterr().out


def test_the_limit_comes_after_the_tunnel_and_before_the_backup_program(
    state, tmp_path, monkeypatch
):
    order = []

    class Stop(Exception):
        pass

    monkeypatch.delenv("RBS_PAIRING_CODE", raising=False)
    monkeypatch.setenv("MAX_TRANSFER_SPEED_MBPS", "20")
    monkeypatch.setattr(start.st, "has_state", lambda d: True)
    monkeypatch.setattr(start.st, "load", lambda d: state)
    monkeypatch.setattr(start, "prepare_folders", lambda: None)
    monkeypatch.setattr(start, "wireguard_up", lambda *a, **k: order.append("tunnel") or "kernel")
    monkeypatch.setattr(start, "apply_firewall", lambda s: order.append("firewall"))
    monkeypatch.setattr(start, "apply_speed_limit", lambda m: order.append(f"speed {m}"))

    def handshake():
        order.append("handshake")
        raise Stop

    monkeypatch.setattr(start, "wait_for_handshake", handshake)
    with pytest.raises(Stop):
        start.start(tmp_path)
    assert order == ["tunnel", "firewall", "speed 20", "handshake"]


def test_a_bad_speed_stops_before_anything_starts(state, tmp_path, monkeypatch):
    monkeypatch.delenv("RBS_PAIRING_CODE", raising=False)
    monkeypatch.setenv("MAX_TRANSFER_SPEED_MBPS", "fast")
    monkeypatch.setattr(start.st, "has_state", lambda d: True)
    monkeypatch.setattr(start, "prepare_folders", lambda: pytest.fail("started"))
    with pytest.raises(st.StateError, match="MAX_TRANSFER_SPEED_MBPS"):
        start.start(tmp_path)
