import pytest

from rbs.keeper import render, start
from rbs.state import StateError


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, "none"), ("", "none"), ("  ", "none"), ("20", "20GB"), (" 500 ", "500GB")],
)
def test_limit(value, expected):
    assert render.parse_limit(value) == expected


@pytest.mark.parametrize("value", ["0", "-5", "1.5", "20GB", "abc", "２０"])
def test_bad_limit(value):
    with pytest.raises(StateError, match="whole number"):
        render.parse_limit(value)


def test_fstab_line(state):
    assert render.render_fstab(state) == (
        "//10.254.0.1/k-ab12 /mnt/sources/sender cifs ro,vers=3.1.1,"
        "credentials=/var/lib/rbs/smb.credentials,"
        "uid=backup-controller,gid=backup-controller,noperm,nohandlecache 0 0\n"
    )


def test_fstab_line_is_soft_and_does_not_cache_listings(state):
    options = render.render_fstab(state).split()[3].split(",")
    assert "nohandlecache" in options
    assert "hard" not in options


def test_fstab_line_with_posix(state):
    line = render.render_fstab(state, posix=True)
    assert " ro,posix,vers=3.1.1," in line


def test_wg_conf(state):
    text = render.render_wg_conf(state, "PRIV", "PSK")
    assert "PrivateKey = PRIV" in text
    assert "PresharedKey = PSK" in text
    assert "AllowedIPs = 10.254.0.1/32" in text
    assert "PersistentKeepalive = 25" in text
    assert "Endpoint" not in text


def test_nft_only_sender_on_the_tunnel(state):
    text = render.render_nft(state)
    assert 'iifname "wg0" ip saddr 10.254.0.1 tcp dport { 22, 8091 } accept' in text
    assert 'oifname "wg0" ip daddr 10.254.0.1 tcp dport 445 accept' in text
    assert text.count("policy drop") == 3
    assert 'oifname != "wg0" accept' in text


SCREEN_CMD = (
    "dtach -A /run/rbs-screen/screen.sock -E -z -r ctrl_l "
    "sudo -n /usr/local/bin/backupctl tui --remote"
)


def test_ssh_files(state):
    cfg = render.render_sshd_config(state)
    assert "ListenAddress 10.254.0.2" in cfg
    for line in (
        "PasswordAuthentication no",
        "KbdInteractiveAuthentication no",
        "PermitRootLogin no",
        "AllowUsers rbs-remote",
        "DisableForwarding yes",
        "PermitUserEnvironment no",
    ):
        assert line in cfg.splitlines()
    assert render.render_authorized_keys(state) == (
        f'command="{SCREEN_CMD}",restrict,pty {state.remote_screen_key}\n'
    )
    commands_key = "ssh-ed25519 AAAA"
    assert render.render_authorized_keys(state, commands_key).encode() == (
        f'command="{SCREEN_CMD}",restrict,pty '.encode()
        + state.remote_screen_key.encode()
        + b'\ncommand="sudo -n /usr/local/bin/rbs-keeper remote-command"'
        + b",restrict ssh-ed25519 AAAA\n"
    )
    assert render.render_sudoers().encode() == (
        b"rbs-remote ALL=(root) NOPASSWD: /usr/local/bin/backupctl tui --remote\n"
        b"rbs-remote ALL=(root) NOPASSWD: /usr/local/bin/rbs-keeper remote-command\n"
    )


def test_bc_config(state):
    text = render.render_bc_config(state, "Europe/Berlin")
    for line in (
        "  container: true",
        "  warning_free_percent: 10",
        "  critical_free_percent: 5",
        '  timezone: "Europe/Berlin"',
        '  time: "02:00"',
        "    source: /mnt/sources/sender",
        '  listen: "10.254.0.2"',
        "  port: 8091",
        "    retention: {daily: 7, weekly: 4, monthly: 12}",
    ):
        assert line in text.splitlines()
    assert "web:\n  enabled: false" in text
    assert "enabled: false\n    to: configured-during-install" in text


def test_no_state_no_code(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("RBS_PAIRING_CODE", raising=False)
    assert start.start(tmp_path) == 2
    assert "This Keeper is not paired yet." in capsys.readouterr().out


def test_code_set_but_not_a_code(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RBS_PAIRING_CODE", "RBS1-x")
    assert start.start(tmp_path) == 2
    assert "not right" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, None), ("", None), ("0", None), ("20", 20), (" 20 ", 20), ("10000", 10000)],
)
def test_speed(value, expected):
    assert render.parse_speed(value) == expected


@pytest.mark.parametrize("value", ["-1", "1.5", "abc", "10001", "２０"])
def test_bad_speed(value):
    with pytest.raises(StateError, match="MAX_TRANSFER_SPEED_MBPS must be a whole number"):
        render.parse_speed(value)


def test_speed_commands_and_burst():
    clears, attempts = render.speed_limit_commands(20)
    assert clears == [["tc", "qdisc", "del", "dev", "wg0", "ingress"]]
    (qdisc, matchall), (qdisc2, bpf) = attempts
    assert qdisc == qdisc2 and qdisc[-1] == "ingress" and "wg0" in qdisc
    assert matchall[-6:] == ["police", "rate", "20mbit", "burst", "625000", "drop"]
    assert "matchall" in matchall
    assert bpf[-6:] == matchall[-6:]
    assert bpf[-10:-7] == ["bpf", "bytecode", "1,6 0 0 4294967295,"]
    assert render.speed_limit_commands(1)[1][0][1][-2] == "32768"
    assert render.speed_limit_commands(None) == (clears, [])


def test_the_remote_screen_runs_inside_dtach_with_the_same_narrow_sudo_rule():
    command = render.forced_command()
    assert command.startswith("dtach -A /run/rbs-screen/screen.sock -E -z -r ctrl_l ")
    assert command.endswith(" sudo -n /usr/local/bin/backupctl tui --remote")
    assert "tui --remote\n" in render.render_sudoers()
    assert "dtach" not in render.render_sudoers()
