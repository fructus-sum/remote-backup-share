import pytest

from rbs import speed
from rbs import state as st
from rbs.sender import render
from rbs.sender import start as sender_start


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, None), ("", None), ("0", None), ("8", 8), (" 8 ", 8), ("10000", 10000)],
)
def test_parse_speed_is_shared(value, expected):
    assert speed.parse_speed(value) == expected


@pytest.mark.parametrize("value", ["-1", "1.5", "abc", "10001"])
def test_a_bad_speed_is_refused(value):
    with pytest.raises(st.StateError, match="MAX_TRANSFER_SPEED_MBPS must be a whole number"):
        speed.parse_speed(value)


def test_the_upload_commands_shape_the_tunnel_root():
    clear, add = render.upload_limit_commands(8)
    assert clear == ["tc", "qdisc", "del", "dev", "wg0", "root"]
    assert add[:7] == ["tc", "qdisc", "add", "dev", "wg0", "root", "tbf"]
    assert "8mbit" in add and "250000" in add
    assert render.upload_limit_commands(1)[1][add.index("burst") + 1] == "32768"
    assert render.upload_limit_commands(None) == [clear]


def test_a_failing_tc_is_said_plainly_and_the_start_goes_on(capsys):
    calls = []

    def runner(cmd, *, input_text=None, check=True):
        calls.append(cmd)
        if cmd[2] == "add" and check:
            raise st.StateError("failed")
        return 1

    sender_start.apply_upload_limit(8, runner)
    out = capsys.readouterr().out
    assert (
        "The upload limit could not be set on this system, so backups upload at full speed." in out
    )
    assert calls[0][-6:-3] == ["tc", "qdisc", "del"] and calls[-1] == calls[0]
    assert calls[0][:3] == ["sh", "-c", 'exec "$@" 2>/dev/null']  # no error text for a missing cap


def test_the_limit_is_logged(capsys):
    ok = lambda cmd, *, input_text=None, check=True: 0  # noqa: E731
    sender_start.apply_upload_limit(8, ok)
    assert "Uploads to Keepers are limited to 8 Mbit/s in total." in capsys.readouterr().out
    sender_start.apply_upload_limit(None, ok)
    assert "Uploads to Keepers are not speed-limited." in capsys.readouterr().out


def test_the_limit_is_put_back_when_the_tunnel_is_made_again(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setenv("MAX_TRANSFER_SPEED_MBPS", "8")
    monkeypatch.setattr(
        sender_start.proc.WG_SOCKET.__class__, "unlink", lambda self, missing_ok=False: None
    )
    monkeypatch.setattr(sender_start, "wireguard_up", lambda d, n, u: calls.append("up"))
    monkeypatch.setattr(sender_start, "apply_keepers", lambda d, n, reload_samba: None)
    sender_start.restart_wireguard(tmp_path, None, lambda cmd, check=True: calls.append(cmd) or 0)
    assert calls[:2] == [["ip", "link", "del", "wg0"], "up"]
    assert calls[-1][:6] == ["tc", "qdisc", "add", "dev", "wg0", "root"]


def test_a_bad_speed_stops_the_sender_before_anything_starts(monkeypatch, capsys):
    monkeypatch.setenv("MAX_TRANSFER_SPEED_MBPS", "fast")
    monkeypatch.setattr(sender_start, "settings", lambda: pytest.fail("started"))
    assert sender_start.main(["start"]) == 2
    assert "MAX_TRANSFER_SPEED_MBPS must be a whole number" in capsys.readouterr().err
