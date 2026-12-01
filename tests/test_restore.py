"""`rbs-sender restore`: the kit forms, their order, the checks before starting, the copy and
the plain messages. gocryptfs is replaced by a fake that fills the "opened" folder."""

import os
import signal
import subprocess
from pathlib import Path

import pytest

from rbs.sender import restore as rs
from rbs.sender import start

REAL_SYMLINK = os.symlink
KEY = "0123456789abcdef" * 4
GROUPED = "-".join(KEY[i : i + 8] for i in range(0, 64, 8))
CONF_TEXT = '{"Version": 2, "FeatureFlags": ["AESSIV"]}\n'


def kit_text(password="pw one", key=GROUPED, conf=CONF_TEXT):
    return (
        "Remote Backup Share recovery kit\nMade on 29 Nov 2026\n\n"
        "WHAT TO DO IF THIS NAS IS LOST\n1. Ask your friend.\n\n"
        f"PASSWORD\n{password}\n\nMASTER KEY\n{key}\n\nSETTINGS FILE (gocryptfs.conf)\n{conf}"
    )


@pytest.fixture(autouse=True)
def _signals():
    old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)}
    yield
    for s, h in old.items():
        signal.signal(s, h)


# --- reading the kit ---------------------------------------------------------------------------


def test_kit_file_as_downloaded(tmp_path):
    (tmp_path / "recovery-kit.txt").write_text(kit_text())
    kit = rs.read_kit(tmp_path)
    assert kit.password_route.password == "pw one"
    assert kit.password_route.config_text == CONF_TEXT
    assert kit.master_key == KEY


def test_conf_and_password_files(tmp_path):
    (tmp_path / "gocryptfs.conf").write_text(CONF_TEXT)
    (tmp_path / "password.txt").write_text("secret\r\n")
    kit = rs.read_kit(tmp_path)
    assert kit.password_route.password == "secret"
    assert kit.password_route.config_path == tmp_path / "gocryptfs.conf"
    assert kit.master_key is None


def test_master_key_file_alone(tmp_path):
    (tmp_path / "masterkey.txt").write_text(GROUPED.upper() + "\n")
    kit = rs.read_kit(tmp_path)
    assert kit.password_route is None
    assert kit.master_key == KEY


def test_order_kit_file_first_then_files_then_key(tmp_path):
    (tmp_path / "recovery-kit.txt").write_text(kit_text(password="from kit file"))
    (tmp_path / "gocryptfs.conf").write_text(CONF_TEXT)
    (tmp_path / "password.txt").write_text("from files\n")
    (tmp_path / "masterkey.txt").write_text("ff" * 32)
    kit = rs.read_kit(tmp_path)
    assert kit.password_route.password == "from kit file"
    assert kit.master_key == KEY


def test_damaged_kit_file_falls_back_to_the_next_form(tmp_path):
    (tmp_path / "recovery-kit.txt").write_text(
        "PASSWORD\nx\n\nSETTINGS FILE (gocryptfs.conf)\n{broken"
    )
    (tmp_path / "gocryptfs.conf").write_text(CONF_TEXT)
    (tmp_path / "password.txt").write_text("from files\n")
    assert rs.read_kit(tmp_path).password_route.password == "from files"


def test_kit_file_without_password_keeps_the_master_key(tmp_path):
    (tmp_path / "recovery-kit.txt").write_text(
        kit_text(password="").replace("PASSWORD\n\n", "PASSWORD\n")
    )
    kit = rs.read_kit(tmp_path)
    assert kit.password_route is None
    assert kit.master_key == KEY


def test_damaged_kit_message(tmp_path):
    (tmp_path / "recovery-kit.txt").write_text("this is not a kit\n")
    with pytest.raises(rs.RestoreError, match="looks damaged"):
        rs.read_kit(tmp_path)


def test_no_kit_message(tmp_path):
    with pytest.raises(rs.RestoreError, match="no recovery kit"):
        rs.read_kit(tmp_path)


def test_bad_master_key_is_ignored(tmp_path):
    (tmp_path / "masterkey.txt").write_text("1234-5678\n")
    with pytest.raises(rs.RestoreError, match="damaged"):
        rs.read_kit(tmp_path)


# --- checks before starting --------------------------------------------------------------------


def test_missing_fuse_device_says_what_to_add(tmp_path):
    with pytest.raises(rs.RestoreError, match="--device /dev/fuse"):
        rs.check_fuse(tmp_path / "nope")


def test_missing_sys_admin_says_what_to_add(tmp_path):
    device = tmp_path / "fuse"
    device.write_text("")
    status = tmp_path / "status"
    status.write_text("CapEff:\t0000000000000000\n")
    with pytest.raises(rs.RestoreError, match="--cap-add SYS_ADMIN"):
        rs.check_fuse(device, status)
    status.write_text("CapEff:\t00000000a82425fb\n")  # bit 21 set
    rs.check_fuse(device, status)


def test_restored_folder_must_be_empty(tmp_path):
    (tmp_path / "old.txt").write_text("x")
    with pytest.raises(rs.RestoreError) as exc:
        rs.check_restored(tmp_path)
    assert str(exc.value) == (
        "The restored folder is not empty. Use an empty folder, so nothing is written over."
    )
    assert (tmp_path / "old.txt").read_text() == "x"


def test_restored_folder_missing(tmp_path):
    with pytest.raises(rs.RestoreError, match="no restored folder"):
        rs.check_restored(tmp_path / "gone")


def test_locked_is_the_dated_folder_or_holds_exactly_one(tmp_path, capsys):
    (tmp_path / "abc").write_text("x")
    assert rs.find_cipher(tmp_path) == tmp_path
    inner = tmp_path / "wrap"
    (inner / "2026-11-27_020000").mkdir(parents=True)
    assert rs.find_cipher(inner) == inner / "2026-11-27_020000"
    assert "one dated folder" in capsys.readouterr().out
    (inner / "2026-11-28_020000").mkdir()
    assert rs.find_cipher(inner) == inner


def test_nothing_in_locked(tmp_path):
    with pytest.raises(rs.RestoreError, match="nothing in the locked folder"):
        rs.find_cipher(tmp_path)


# --- the whole run with a fake gocryptfs -------------------------------------------------------


class Fake:
    """Stands in for gocryptfs and fusermount. `opens` says which secrets open the folder."""

    def __init__(self, opens, files=None, hide=0):
        self.opens = opens
        self.files = (
            files if files is not None else {"a b.txt": b"hello", "dir/é.bin": b"\x00" * 10}
        )
        self.hide = hide
        self.calls = []
        self.mounted = False

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs.get("input")))
        if cmd[0].startswith("fusermount"):
            self.mounted = False
            return subprocess.CompletedProcess(cmd, 0, "", "")
        secret = (kwargs.get("input") or "").strip()
        if secret not in self.opens:
            code = 12 if "-config" in cmd else 0
            return subprocess.CompletedProcess(cmd, code, "", "Password incorrect.")
        view = Path(cmd[-1])
        for name, data in list(self.files.items())[: len(self.files) - self.hide]:
            path = view / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if self.files:
            REAL_SYMLINK("a b.txt", view / "link")
        self.mounted = True
        return subprocess.CompletedProcess(cmd, 0, "", "")


def setup(tmp_path, names=5):
    locked = tmp_path / "locked"
    locked.mkdir()
    for i in range(names):
        (locked / f"enc{i}").write_text("x")
    (locked / "gocryptfs.diriv").write_text("d")
    (locked / "gocryptfs.conf").write_text("{}")
    kit = tmp_path / "kit"
    kit.mkdir()
    restored = tmp_path / "restored"
    restored.mkdir()
    fuse = tmp_path / "fuse"
    fuse.write_text("")
    return locked, kit, restored, fuse


def run(tmp_path, fake, locked, kit, restored, fuse):
    return rs.restore(
        locked, kit, restored, runner=fake, fuse_device=fuse, status_file=tmp_path / "nostatus"
    )


def test_good_run_copies_checks_and_never_shows_secrets_on_the_command_line(tmp_path, capsys):
    locked, kit, restored, fuse = setup(tmp_path, names=4)  # 4 names: a b.txt, dir, dir/é.bin, link
    (kit / "recovery-kit.txt").write_text(kit_text())
    fake = Fake(opens={"pw one"})
    assert run(tmp_path, fake, locked, kit, restored, fuse) == 0
    out = capsys.readouterr().out
    assert "Restore finished: 2 files, 15 bytes, checked." in out
    assert (restored / "a b.txt").read_bytes() == b"hello"
    assert os.readlink(restored / "link") == "a b.txt"
    for cmd, _ in fake.calls:
        assert "pw one" not in " ".join(cmd) and KEY not in " ".join(cmd)
    mount_cmd = fake.calls[0][0]
    assert "-ro" in mount_cmd and str(locked) in mount_cmd


def test_password_fails_then_master_key_works(tmp_path, capsys):
    locked, kit, restored, fuse = setup(tmp_path, names=4)
    (kit / "recovery-kit.txt").write_text(kit_text(password="wrong"))
    fake = Fake(opens={KEY})
    assert run(tmp_path, fake, locked, kit, restored, fuse) == 0
    out = capsys.readouterr().out
    assert "The password did not work" in out and "The master key worked." in out
    mount_cmd = [c for c, _ in fake.calls if c[0] == "gocryptfs"][-1]
    assert "-aessiv" in mount_cmd and "-masterkey=stdin" in mount_cmd


def test_wrong_password_and_no_master_key_is_refused_and_writes_nothing(tmp_path, capsys):
    locked, kit, restored, fuse = setup(tmp_path)
    (kit / "gocryptfs.conf").write_text(CONF_TEXT)
    (kit / "password.txt").write_text("wrong\n")
    assert run(tmp_path, Fake(opens={"right"}), locked, kit, restored, fuse) == 1
    err = capsys.readouterr().err
    assert "does not match this backup copy" in err and "no master key" in err
    assert list(restored.iterdir()) == []


def test_names_that_cannot_be_unlocked_are_counted_and_exit_is_one(tmp_path, capsys):
    locked, kit, restored, fuse = setup(tmp_path, names=6)  # 6 locked names, 4 open
    (kit / "recovery-kit.txt").write_text(kit_text())
    assert run(tmp_path, Fake(opens={"pw one"}), locked, kit, restored, fuse) == 1
    err = capsys.readouterr().err
    assert "2 name(s) could not be unlocked" in err and "older dated folder" in err
    assert (restored / "a b.txt").exists()


def test_nothing_opens_the_names_means_the_kit_does_not_match(tmp_path, capsys):
    locked, kit, restored, fuse = setup(tmp_path)
    (kit / "recovery-kit.txt").write_text(kit_text())
    fake = Fake(opens={"pw one", KEY}, files={})
    assert run(tmp_path, fake, locked, kit, restored, fuse) == 1
    assert "does not match" in capsys.readouterr().err


def test_not_empty_restored_stops_before_opening(tmp_path, capsys):
    locked, kit, restored, fuse = setup(tmp_path)
    (kit / "recovery-kit.txt").write_text(kit_text())
    (restored / "keep").write_text("1")
    fake = Fake(opens={"pw one"})
    assert run(tmp_path, fake, locked, kit, restored, fuse) == 1
    assert fake.calls == [] and (restored / "keep").read_text() == "1"
    assert "not empty" in capsys.readouterr().err


def test_disk_full_is_explained(tmp_path, monkeypatch, capsys):
    locked, kit, restored, fuse = setup(tmp_path, names=4)
    (kit / "recovery-kit.txt").write_text(kit_text())

    def full(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(rs.os, "symlink", full)
    monkeypatch.setattr(rs, "_copy_meta", lambda *a, **k: None)
    fake = Fake(opens={"pw one"})
    assert run(tmp_path, fake, locked, kit, restored, fuse) == 1
    assert "ran out of space" in capsys.readouterr().err
    assert not fake.mounted


def test_ctrl_c_closes_the_folder(tmp_path, monkeypatch, capsys):
    locked, kit, restored, fuse = setup(tmp_path, names=4)
    (kit / "recovery-kit.txt").write_text(kit_text())
    fake = Fake(opens={"pw one"})

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(rs, "copy_all", interrupted)
    assert run(tmp_path, fake, locked, kit, restored, fuse) == 130
    assert fake.calls[-1][0][0].startswith("fusermount")
    assert "closed again" in capsys.readouterr().err


def test_verify_finds_a_changed_copy(tmp_path):
    view = tmp_path / "v"
    view.mkdir()
    (view / "f").write_bytes(b"abc")
    out = tmp_path / "o"
    out.mkdir()
    _, record = rs.copy_all(view, out)
    assert rs.verify(out, record) == []
    (out / "f").write_bytes(b"abd")
    assert rs.verify(out, record) == ["f"]


def test_copy_keeps_dates_links_and_permissions(tmp_path):
    view = tmp_path / "v"
    (view / "d").mkdir(parents=True)
    f = view / "d" / "f"
    f.write_bytes(b"x")
    f.chmod(0o640)
    os.utime(f, (1_000_000_000, 1_000_000_000))
    os.utime(view / "d", (1_100_000_000, 1_100_000_000))
    (view / "l").symlink_to("d/f")
    out = tmp_path / "o"
    out.mkdir()
    rs.copy_all(view, out)
    assert int((out / "d" / "f").stat().st_mtime) == 1_000_000_000
    assert (out / "d" / "f").stat().st_mode & 0o777 == 0o640
    assert int((out / "d").stat().st_mtime) == 1_100_000_000
    assert os.readlink(out / "l") == "d/f"


def test_size_wording():
    assert rs.human(15) == "15 bytes"
    assert rs.human(1_500_000) == "1.50 MB"
    assert rs.human(2_500_000_000) == "2.50 GB"


def test_command_line_runs_restore_without_any_sender_state(monkeypatch):
    seen = []
    monkeypatch.setattr(rs, "restore", lambda **kw: seen.append(1) or 0)
    assert start.main(["restore"]) == 0 and seen == [1]


def test_a_folder_name_for_the_restored_files_must_be_one_plain_name(tmp_path):
    restored = tmp_path / "restored"
    restored.mkdir()
    assert rs.target_folder(restored, None) == restored
    assert rs.target_folder(restored, "images") == restored / "images"
    for bad in ("..", ".", "a/b", "", "x" * 81, "a\nb"):
        with pytest.raises(rs.RestoreError):
            rs.target_folder(restored, bad)
    (restored / "images").mkdir()
    with pytest.raises(rs.RestoreError):
        rs.target_folder(restored, "images")
