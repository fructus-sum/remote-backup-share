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
    clears, attempts = render.upload_limit_commands(8)
    assert clears == [
        ["tc", "qdisc", "del", "dev", "wg0", "root"],
        ["tc", "qdisc", "del", "dev", "wg0", "clsact"],
    ]
    [[add], [clsact, police]] = attempts
    assert add[:7] == ["tc", "qdisc", "add", "dev", "wg0", "root", "tbf"]
    assert "8mbit" in add and "250000" in add
    assert clsact == ["tc", "qdisc", "add", "dev", "wg0", "clsact"]
    assert police[:6] == ["tc", "filter", "add", "dev", "wg0", "egress"]
    assert police[6:13] == [
        "protocol",
        "all",
        "prio",
        "1",
        "bpf",
        "bytecode",
        "1,6 0 0 4294967295,",
    ]
    assert police[-6:] == ["police", "rate", "8mbit", "burst", "250000", "drop"]
    assert render.upload_limit_commands(1)[1][0][0][add.index("burst") + 1] == "32768"
    assert render.upload_limit_commands(None) == (clears, [])


def test_a_failing_tc_is_said_plainly_and_the_start_goes_on(capsys):
    calls = []

    def runner(cmd, *, input_text=None, check=True):
        calls.append(cmd)
        if cmd[6] == "add" and check:
            raise st.StateError("failed")
        return 1

    sender_start.apply_upload_limit(8, runner)
    out = capsys.readouterr().out
    assert out.count("could not be set") == 1
    assert (
        "The upload limit could not be set on this system, so backups upload at full speed." in out
    )
    assert calls[0][:3] == ["sh", "-c", 'exec "$@" 2>/dev/null']  # no error text for a missing cap
    assert all(c[:3] == ["sh", "-c", 'exec "$@" 2>/dev/null'] for c in calls)
    assert calls[-2][-1] == "root"
    assert calls[-1][-1] == "clsact"


def test_the_second_way_is_tried_when_the_first_does_not_work(capsys):
    calls = []

    def runner(cmd, *, input_text=None, check=True):
        calls.append(cmd[4:])
        if "tbf" in cmd and check:
            raise st.StateError("failed")
        return 0

    sender_start.apply_upload_limit(8, runner)
    out = capsys.readouterr().out
    assert "Uploads to Keepers are limited to 8 Mbit/s in total." in out
    assert "could not be set" not in out
    assert calls[-2][1:3] == ["qdisc", "add"] and calls[-2][-1] == "clsact"
    assert calls[-1][1:3] == ["filter", "add"]


def test_the_first_way_that_works_is_the_only_one_used(capsys):
    calls = []
    sender_start.apply_upload_limit(
        8, lambda cmd, *, input_text=None, check=True: calls.append(cmd)
    )
    assert not any("clsact" in c and "add" in c for c in calls)
    assert any("tbf" in c for c in calls)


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
    assert calls[-1][4:10] == ["tc", "qdisc", "add", "dev", "wg0", "root"]


def test_a_bad_speed_stops_the_sender_before_anything_starts(monkeypatch, capsys):
    monkeypatch.setenv("MAX_TRANSFER_SPEED_MBPS", "fast")
    monkeypatch.setattr(sender_start, "settings", lambda: pytest.fail("started"))
    assert sender_start.main(["start"]) == 2
    assert "MAX_TRANSFER_SPEED_MBPS must be a whole number" in capsys.readouterr().err
