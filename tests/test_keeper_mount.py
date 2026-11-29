from rbs.keeper import start


def fake_mount(fstab, works):
    """A `mount` that succeeds only when the fstab line has (or has not) the posix option."""

    def runner(cmd, *, input_text=None, check=True):
        assert cmd[0] == "mount"
        return 0 if ("posix" in fstab.read_text()) in works else 32

    return runner


def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(start, "FSTAB", tmp_path / "fstab")
    monkeypatch.setattr(start.time, "sleep", lambda _: None)
    return tmp_path / "fstab"


def test_share_mounts_without_links_by_default(state, tmp_path, monkeypatch):
    fstab = setup(monkeypatch, tmp_path)
    monkeypatch.delenv(start.POSIX_ENV, raising=False)
    assert start.mount_share(state, tmp_path, fake_mount(fstab, {False}))
    assert "posix" not in fstab.read_text()
    assert (tmp_path / "mount-mode").read_text() == "no-posix\n"


def test_share_mounts_with_links_when_asked_and_the_kernel_can(state, tmp_path, monkeypatch):
    fstab = setup(monkeypatch, tmp_path)
    assert start.mount_share(state, tmp_path, fake_mount(fstab, {True, False}), posix=True)
    assert ",posix," in fstab.read_text()
    assert (tmp_path / "mount-mode").read_text() == "posix\n"


def test_share_falls_back_when_the_kernel_cannot_and_says_so(state, tmp_path, monkeypatch):
    fstab = setup(monkeypatch, tmp_path)
    assert start.mount_share(state, tmp_path, fake_mount(fstab, {False}), posix=True)
    assert "posix" not in fstab.read_text()
    assert (tmp_path / "mount-mode").read_text() == "no-posix\n"


def test_unreachable_sender_writes_no_mode(state, tmp_path, monkeypatch):
    fstab = setup(monkeypatch, tmp_path)
    assert not start.mount_share(state, tmp_path, fake_mount(fstab, set()), posix=True)
    assert ",posix," in fstab.read_text()
    assert not (tmp_path / "mount-mode").exists()
