import multiprocessing
import os
import stat

import pytest

from rbs import logs
from rbs.keeper import savedlog


def test_lines_are_printed_then_saved_when_switched_on(tmp_path, capsys):
    logs.log("keeper", "off")  # nothing saved before it is switched on
    savedlog.enable(tmp_path / "logs")
    try:
        logs.log("keeper", "Hello.")
    finally:
        savedlog.disable()
    logs.log("keeper", "after")
    assert "keeper: Hello." in capsys.readouterr().out
    saved = (tmp_path / "logs" / "keeper.log").read_text()
    assert saved.endswith(" keeper: Hello.\n") and "off" not in saved and "after" not in saved
    assert stat.S_IMODE((tmp_path / "logs").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "logs" / "keeper.log").stat().st_mode) == 0o600
    assert logs.SAVERS == []


def test_a_folder_name_cannot_forge_a_line_and_a_line_is_cut(tmp_path):
    savedlog.write(tmp_path, "t keeper: Folder 'a\nt keeper: fake\r\u2028x' ok")
    savedlog.write(tmp_path, "z" * 20000)
    lines = (tmp_path / "keeper.log").read_bytes().split(b"\n")
    assert lines[0] == b"t keeper: Folder 'a t keeper: fake  x' ok"
    assert len(lines[1]) == savedlog.MAX_LINE and lines[2] == b""


def test_a_pairing_code_is_never_saved(tmp_path, monkeypatch):
    monkeypatch.setenv("RBS_PAIRING_CODE", "RBS1-secretsecretsecretsecret")
    savedlog.write(tmp_path, "failed with RBS1-secretsecretsecretsecret here")
    assert b"secretsecret" not in (tmp_path / "keeper.log").read_bytes()


def test_rotation_keeps_five_older_files(tmp_path, monkeypatch):
    monkeypatch.setattr(savedlog, "MAX_FILE", 100)
    for number in range(40):
        savedlog.write(tmp_path, f"line {number:02d} " + "x" * 20)
    names = sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("keeper.log"))
    assert names == ["keeper.log", "keeper.log.1", "keeper.log.2", "keeper.log.3",
                     "keeper.log.4", "keeper.log.5", "keeper.log.lock"]  # fmt: skip
    text = savedlog.read_all(tmp_path)
    assert text.endswith("line 39 " + "x" * 20 + "\n")
    numbers = [int(line.split()[1]) for line in text.splitlines()]
    assert numbers == sorted(numbers) and len(numbers) >= 15


def _write_many(folder, tag):
    savedlog.MAX_FILE = 2000
    for number in range(150):
        savedlog.write(folder, f"{tag} {number:03d}")


def test_five_processes_rotating_at_once_lose_no_whole_line(tmp_path):
    ctx = multiprocessing.get_context("fork")
    procs = [ctx.Process(target=_write_many, args=(tmp_path, f"p{n}")) for n in range(5)]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(60)
        assert proc.exitcode == 0
    text = savedlog.read_all(tmp_path)
    lines = text.splitlines()
    assert lines and all(len(line.split()) == 2 for line in lines)  # no torn or mixed line
    for tag in ("p0", "p1", "p2", "p3", "p4"):  # the newest of each survives, in order
        mine = [int(line.split()[1]) for line in lines if line.startswith(tag)]
        assert mine == sorted(mine) and mine[-1] == 149
    files = [
        p for p in tmp_path.iterdir() if p.name.startswith("keeper.log.") and p.suffix != ".lock"
    ]
    assert len(files) <= savedlog.KEEP


def test_a_failing_write_never_raises_from_the_saver(tmp_path, monkeypatch, capsys):
    savedlog.enable(tmp_path / "logs")
    try:

        def full(*args, **kwargs):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(savedlog.os, "write", full)
        logs.log("keeper", "still printed")
        monkeypatch.undo()
        savedlog.save_line("bad \ud800 characters")  # cannot be encoded: swallowed too
    finally:
        savedlog.disable()
    assert "still printed" in capsys.readouterr().out


def test_a_linked_logs_folder_is_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "logs").symlink_to(real)
    with pytest.raises(OSError):
        savedlog.write(tmp_path / "logs", "x")
    with pytest.raises(OSError):
        savedlog.read_all(tmp_path / "logs")
    assert list(real.iterdir()) == []


def test_a_linked_or_multiply_linked_file_is_not_followed(tmp_path):
    target = tmp_path / "elsewhere"
    target.write_text("keep")
    folder = tmp_path / "logs"
    folder.mkdir()
    (folder / "keeper.log").symlink_to(target)
    savedlog.write(folder, "x")  # the link is moved aside, never written through
    assert target.read_text() == "keep"
    assert savedlog.read_all(folder) == "x\n"
    (folder / "keeper.log").unlink()
    os.link(target, folder / "keeper.log")
    savedlog.write(folder, "x")
    assert target.read_text() == "keep"
    assert savedlog.read_all(folder) == ""


def test_a_busy_lock_skips_the_saved_copy(tmp_path, monkeypatch):
    import fcntl

    monkeypatch.setattr(savedlog, "LOCK_SECONDS", 0.05)
    tmp_path.chmod(0o700)
    holder = os.open(tmp_path / savedlog.LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        savedlog.write(tmp_path, "skipped")
    finally:
        os.close(holder)
    assert not (tmp_path / "keeper.log").exists()
