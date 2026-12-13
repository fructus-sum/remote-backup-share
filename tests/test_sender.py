import base64
import json
import os
import stat
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import key

from rbs import state as st
from rbs.sender import render, start, store

NET = store.Network.parse(None, None)
ENDPOINT = "home.example.org:51820"
SCREEN = "ssh-ed25519 " + base64.b64encode(b"x" * 40).decode()
_n = iter(range(2, 200))


def make(directory, name, addr=None):
    """Add a Keeper with fake key makers (no WireGuard programs needed)."""
    n = next(_n)
    return store.add_keeper(
        name,
        directory,
        NET,
        ENDPOINT,
        SCREEN,
        genkey=lambda: key(n),
        pubkey=lambda private: key(n + 100),
        genpsk=lambda: key(n + 50),
        password=lambda: f"pw{n}",
        now=lambda: datetime(2026, 11, 28, 12, 0, tzinfo=UTC),
    )


@pytest.fixture
def app(tmp_path):
    st.write_atomic(tmp_path / "wg" / "public.key", key(1) + "\n")
    st.write_atomic(tmp_path / "wg" / "private.key", key(9) + "\n")
    return tmp_path


def test_network_defaults_and_errors():
    assert NET.sender_addr == "10.254.0.1"
    assert NET.sender_cidr == "10.254.0.1/24"
    assert NET.port == 51820
    assert store.Network.parse("10.99.0.0/16", "5000").sender_cidr == "10.99.0.1/16"
    for bad in ("100.64.0.0/24", "10.0.0.5/24", "nonsense", "10.0.0.0/31"):
        with pytest.raises(st.StateError):
            store.Network.parse(bad, None)
    for bad in ("0", "70000", "abc"):
        with pytest.raises(st.StateError):
            store.Network.parse(None, bad)


def test_endpoint():
    assert store.parse_endpoint(ENDPOINT) == ENDPOINT
    for bad in (None, "", "home", "home:0", "home:99999", "bad host:1"):
        with pytest.raises(st.StateError, match="SENDER_ENDPOINT"):
            store.parse_endpoint(bad)


def test_addresses_start_at_2_and_reuse_freed_ones():
    assert store.next_address(NET, []) == "10.254.0.2"
    assert store.next_address(NET, ["10.254.0.2", "10.254.0.4"]) == "10.254.0.3"
    full = [f"10.254.0.{n}" for n in range(2, 255)]
    with pytest.raises(st.StateError, match="no free tunnel address"):
        store.next_address(NET, full)


def test_add_keeper_stores_what_is_needed_and_no_private_key(app):
    keeper, private, password = make(app, "Sam")
    assert keeper.addr == "10.254.0.2"
    assert keeper.share == keeper.smb_user == f"k-{keeper.id}"
    assert keeper.created == "2026-11-28T12:00:00Z"
    assert password == keeper.smb_password
    raw = (app / "keepers.json").read_text()
    assert private not in raw
    assert [k.id for k in store.load(app)] == [keeper.id]
    assert stat.S_IMODE((app / "keepers.json").stat().st_mode) == 0o600


def test_second_keeper_gets_next_address_and_names_must_differ(app):
    a, _, _ = make(app, "A")
    b, _, _ = make(app, "B")
    assert (a.addr, b.addr) == ("10.254.0.2", "10.254.0.3")
    assert a.id != b.id
    with pytest.raises(st.StateError, match="already exists"):
        make(app, "A")
    assert len(store.load(app)) == 2


def test_bad_screen_key_changes_nothing(app):
    with pytest.raises(st.StateError, match="remote-screen"):
        store.add_keeper(
            "A",
            app,
            NET,
            ENDPOINT,
            "not a key",
            genkey=lambda: key(5),
            pubkey=lambda private: key(6),
            genpsk=lambda: key(7),
        )
    assert store.load(app) == []


def test_add_without_a_set_up_sender_is_a_plain_error(tmp_path):
    with pytest.raises(st.StateError, match="not been set up"):
        store.add_keeper("A", tmp_path, NET, ENDPOINT, SCREEN)


def test_remove_by_id_or_name(app):
    a, _, _ = make(app, "A")
    b, _, _ = make(app, "B")
    assert store.remove_keeper("A", app).id == a.id
    assert [k.id for k in store.load(app)] == [b.id]
    with pytest.raises(st.StateError, match="no Keeper"):
        store.remove_keeper("A", app)
    assert store.remove_keeper(b.id, app).id == b.id
    assert store.load(app) == []
    c, _, _ = make(app, "C")
    assert c.addr == "10.254.0.2"  # the freed address is reused


def test_bundle_has_the_keepers_state_layout(app, tmp_path_factory):
    keeper, private, password = make(app, "A")
    out = tmp_path_factory.mktemp("out") / "a.tar"
    store.write_bundle(out, keeper, private, password, key(1), NET, ENDPOINT)
    dest = tmp_path_factory.mktemp("rbs")
    with tarfile.open(out) as tar:
        names = sorted(tar.getnames())
        tar.extractall(dest, filter="data")
    assert names == ["keeper.json", "smb.credentials", "wg", "wg/preshared.key", "wg/private.key"]
    state = st.load(dest)  # the Keeper's own loader accepts it
    assert (state.keeper_addr, state.sender_addr, state.share) == (
        "10.254.0.2",
        "10.254.0.1",
        keeper.share,
    )
    assert state.endpoint == ENDPOINT
    assert st.load_private_key(dest) == private
    assert st.load_preshared_key(dest) == keeper.preshared_key
    assert (
        dest / "smb.credentials"
    ).read_text() == f"username={keeper.smb_user}\npassword={password}\n"
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert [p.name for p in out.parent.iterdir()] == ["a.tar"]


def test_wg_conf_lists_each_keeper_with_no_endpoint(app):
    a, _, _ = make(app, "A")
    conf = render.render_wg_conf(key(9), NET, [a])
    assert f"PrivateKey = {key(9)}" in conf
    assert "ListenPort = 51820" in conf
    assert f"AllowedIPs = {a.addr}/32" in conf
    assert "Endpoint" not in conf
    assert render.render_wg_conf(key(9), NET, []).count("[Peer]") == 0


def test_smb_conf_global_rules(app):
    conf = render.render_smb_conf(NET, [])
    for line in (
        "interfaces = 10.254.0.1/24",
        "bind interfaces only = yes",
        "server min protocol = SMB3",
        "map to guest = never",
        "idmap config * : backend = tdb",
        "idmap config * : range = 60001-65000",
        "load printers = no",
        "ea support = no",
    ):
        assert line in conf
    assert "[homes]" not in conf and "[printers]" not in conf
    assert "guest ok = yes" not in conf


def test_smb_conf_one_read_only_share_per_keeper(app):
    a, _, _ = make(app, "A")
    b, _, _ = make(app, "B")
    conf = render.render_smb_conf(NET, [a, b])
    for k in (a, b):
        section = conf.split(f"[{k.share}]")[1].split("\n[")[0]
        assert "path = /enc" in section
        assert "read only = yes" in section
        assert f"valid users = {k.smb_user}" in section
        assert f"hosts allow = {k.addr}\n" in section
        assert "hosts deny = ALL" in section
    assert conf.count("path = /enc") == 2


def test_nft_has_no_forwarding_and_only_paired_addresses(app):
    a, _, _ = make(app, "A")
    b, _, _ = make(app, "B")
    text = render.render_nft(NET, [a, b])
    assert "ip saddr { 10.254.0.2, 10.254.0.3 } tcp dport 445 accept" in text
    assert "tcp dport { 22, 8091 } accept" in text
    forward = text.split("chain forward")[1].split("chain output")[0]
    assert "policy drop" in forward and "accept" not in forward
    assert text.count("policy drop") == 3
    assert 'iifname != "wg0" udp dport 51820 accept' in text


def test_nft_with_no_keepers_opens_nothing_on_the_tunnel():
    text = render.render_nft(NET, [])
    assert "tcp dport 445" not in text
    assert "{  }" not in text and "{ }" not in text


def fake_gocryptfs(flags, code=0):
    def runner(cmd, **kwargs):
        conf = cmd[cmd.index("-config") + 1]
        with open(conf, "w") as fh:
            json.dump({"FeatureFlags": flags}, fh)

        class Result:
            returncode = code

        return Result()

    return runner


def test_first_start_makes_password_and_config_once(app):
    assert start.init_view(app, fake_gocryptfs(["HKDF", "AESSIV", "Raw64"])) is True
    assert len(base64.b64decode((app / "gocryptfs.pass").read_text())) >= 32
    assert stat.S_IMODE((app / "gocryptfs.pass").stat().st_mode) == 0o600
    assert stat.S_IMODE((app / "gocryptfs.conf").stat().st_mode) == 0o600
    before = (app / "gocryptfs.conf").read_text(), (app / "gocryptfs.pass").read_text()

    def must_not_run(*a, **k):
        raise AssertionError("never initialise again")

    assert start.init_view(app, must_not_run) is False
    assert before == ((app / "gocryptfs.conf").read_text(), (app / "gocryptfs.pass").read_text())
    assert not [p for p in app.iterdir() if p.name.startswith(".gocryptfs")]


def test_existing_config_without_password_is_an_error_and_nothing_is_made(app):
    (app / "gocryptfs.conf").write_text(json.dumps({"FeatureFlags": ["AESSIV"]}))

    def must_not_run(*a, **k):
        raise AssertionError("never initialise again")

    with pytest.raises(st.StateError, match="password file is missing"):
        start.init_view(app, must_not_run)
    assert not (app / "gocryptfs.pass").exists()


def test_config_that_is_not_aes_siv_is_refused(app):
    with pytest.raises(st.StateError, match="not the expected kind"):
        start.init_view(app, fake_gocryptfs(["HKDF", "GCMIV128"]))
    assert not (app / "gocryptfs.conf").exists()


def test_failed_init_leaves_no_config(app):
    with pytest.raises(st.StateError, match="Could not set up"):
        start.init_view(app, fake_gocryptfs(["AESSIV"], code=1))
    assert not (app / "gocryptfs.conf").exists()


def test_samba_users_are_made_and_extra_ones_removed(app, monkeypatch):
    a, _, _ = make(app, "A")
    calls = []

    def runner(cmd, *, input_text=None, check=True):
        calls.append((cmd, input_text))
        return 1 if cmd[0] == "id" else 0

    monkeypatch.setattr(start, "samba_users", lambda: ["k-gone", a.smb_user])
    start.sync_samba_users([a], runner)
    cmds = [c for c, _ in calls]
    assert ["smbpasswd", "-x", "k-gone"] in cmds
    assert ["userdel", "k-gone"] in cmds
    assert ["smbpasswd", "-x", a.smb_user] not in cmds
    assert ["useradd", "--no-create-home", "--shell", "/usr/sbin/nologin", a.smb_user] in cmds
    assert (["smbpasswd", "-a", "-s", a.smb_user], f"{a.smb_password}\n{a.smb_password}\n") in calls


class FakeChild:
    """A stand-in for a running program: ends on its own at `dies_at` polls, or when stopped."""

    def __init__(self, dies_at=None):
        self.polls = 0
        self.dies_at = dies_at
        self.stopped = False
        self.killed = False

    def poll(self):
        self.polls += 1
        if self.stopped or (self.dies_at is not None and self.polls >= self.dies_at):
            return 1
        return None

    def terminate(self):
        self.stopped = True

    def kill(self):
        self.killed = True
        self.stopped = True

    def wait(self, timeout=None):
        return 1


def test_supervise_stops_samba_and_the_view_when_the_view_dies():
    view, smbd, calls = FakeChild(dies_at=2), FakeChild(), []
    code = start.supervise(view, smbd, unmount=lambda cmd, check=True: calls.append(cmd))
    assert code == 1
    assert smbd.stopped
    assert ["fusermount3", "-u", "/enc"] in calls


def test_supervise_stops_the_view_when_samba_dies():
    view, smbd = FakeChild(), FakeChild(dies_at=2)
    code = start.supervise(view, smbd, unmount=lambda cmd, check=True: 0)
    assert code == 1
    assert view.stopped


def test_supervise_exits_cleanly_when_asked_to_stop():
    import threading

    view, smbd, stop = FakeChild(), FakeChild(), threading.Event()
    stop.set()
    code = start.supervise(view, smbd, stop=stop, unmount=lambda cmd, check=True: 0)
    assert code == 0
    assert view.stopped and smbd.stopped


def test_stopping_samba_also_ends_the_processes_it_started(monkeypatch):
    import subprocess

    # A stand-in for Samba: its own session, with a child that ignores the first signal.
    child = subprocess.Popen(
        ["sh", "-c", "(trap '' TERM; sleep 60) & wait"], start_new_session=True
    )
    for _ in range(50):
        if len(start.group_members(child.pid)) >= 3:
            break
        time.sleep(0.1)
    assert len(start.group_members(child.pid)) >= 2
    start.stop_samba(child, 1)
    assert start.group_members(child.pid) == []


def test_links_are_counted_only_in_exported_folders_and_never_followed(tmp_path):
    folder = tmp_path / "a"
    folder.mkdir()
    (folder / "nested").mkdir()
    (folder / "nested" / "rel").symlink_to("f")
    (folder / "dirlink").symlink_to("nested")
    (folder / "broken").symlink_to("nothing")
    (tmp_path / "abs").symlink_to("/etc/hostname")
    (tmp_path / "hidden").mkdir()
    (tmp_path / "hidden" / "link").symlink_to("f")
    decrypt = lambda path: path.replace("hidden", ".hidden")  # noqa: E731
    assert start.scan_links(str(tmp_path), str(tmp_path), decrypt) == (
        3,
        ["a/broken", "a/dirlink", "a/nested/rel"],
    )


def test_link_scan_skips_unreadable_subfolder(tmp_path, monkeypatch):
    folder = tmp_path / "exported"
    folder.mkdir()
    for name in ("first", "unreadable", "last"):
        subfolder = folder / name
        subfolder.mkdir()
        (subfolder / "link").symlink_to("target")
    scandir = os.scandir

    def scan(path):
        if Path(path) == folder / "unreadable":
            raise PermissionError(path)
        return scandir(path)

    monkeypatch.setattr(os, "scandir", scan)
    assert start.scan_links(str(tmp_path), str(tmp_path), lambda path: path) == (
        2,
        ["exported/first/link", "exported/last/link"],
    )


def test_links_are_reported_only_when_a_keeper_cannot_keep_them(app, tmp_path, monkeypatch):
    make(app, "A")
    data = tmp_path / "data"
    view = tmp_path / "view"
    (data / "mail").mkdir(parents=True)
    (data / "mail" / "skipped").symlink_to("x")
    (view / "mail").mkdir(parents=True)
    (view / "mail" / "active").symlink_to("x")
    monkeypatch.setattr(start, "LINKS_FILE", tmp_path / "links.json")
    monkeypatch.setattr(start, "view_is_healthy", lambda: True)
    monkeypatch.setattr(start.web_stops.Decryptor, "decrypt", lambda self, path: path)
    assert start.check_links(app, str(view), str(data)) == 1
    assert start.link_report() == (1, ["mail/active"])
    (view / "mail" / "active").unlink()
    assert start.check_links(app, str(view), str(data)) == 0
    assert start.link_report() == (0, [])
    (view / "mail" / "active").symlink_to("x")
    keepers = store.load(app)
    keepers[0].posix = True
    store.save(keepers, app)
    assert start.check_links(app, str(view), str(data)) == 0
    keepers[0].posix = False
    store.save(keepers, app)
    assert start.check_links(app, str(view), str(data)) == 1
    assert start.link_report() == (1, ["mail/active"])


def test_link_count_logs_only_on_first_report_and_changes(app, tmp_path, monkeypatch):
    make(app, "A")
    messages = []
    missed = 1
    monkeypatch.setattr(start, "LINKS_FILE", tmp_path / "links.json")
    monkeypatch.setattr(start, "view_is_healthy", lambda: True)
    monkeypatch.setattr(start, "scan_links", lambda *args: (missed, []))
    monkeypatch.setattr(start, "log", messages.append)

    for _ in range(3):
        assert start.check_links(app, str(tmp_path)) == 1
    assert messages == ["1 links are not backed up"]
    missed = 2
    assert start.check_links(app, str(tmp_path)) == 2
    missed = 0
    assert start.check_links(app, str(tmp_path)) == 0
    assert start.check_links(app, str(tmp_path)) == 0
    assert messages == [
        "1 links are not backed up",
        "2 links are not backed up",
        "All links are backed up now.",
    ]


def test_health_prints_the_links_value(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(start, "LINKS_FILE", tmp_path / "links.json")
    monkeypatch.setattr(start, "view_is_healthy", lambda: True)
    (tmp_path / "links.json").write_text('{"links_not_backed_up": 3}')
    assert start.health() == 0
    assert json.loads(capsys.readouterr().out) == {"view": "ok", "links_not_backed_up": 3}


def test_wg_conf_reaches_out_to_keepers_seen_before(app):
    a, _, _ = make(app, "A")
    conf = render.render_wg_conf(key(9), NET, [a], {a.public_key: "192.0.2.7:40000"})
    assert "Endpoint = 192.0.2.7:40000" in conf
    assert "PersistentKeepalive = 25" in conf


def test_endpoints_are_saved_only_when_valid_and_changed(tmp_path):
    class Run:
        stdout = "KEY1\t10.0.0.5:4000\nKEY2\t(none)\nKEY3\tbad value\n"

    runner = lambda *a, **k: Run()  # noqa: E731
    assert start.remember_endpoints(tmp_path, runner)
    assert start.load_endpoints(tmp_path) == {"KEY1": "10.0.0.5:4000"}
    assert not start.remember_endpoints(tmp_path, runner)
