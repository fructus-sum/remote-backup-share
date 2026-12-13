import re
import sys
from types import SimpleNamespace

import pytest

from rbs import state as st
from rbs.keeper import start, watch


@pytest.mark.parametrize("returncode", [0, 1])
def test_email_hold_captures_freeze_output(monkeypatch, capsys, returncode):
    def run(cmd, *, capture_output, text, check):
        assert cmd == ["backupctl", "freeze", "--reason", start.EMAIL_FREEZE_REASON]
        assert capture_output and text and not check
        return SimpleNamespace(
            returncode=returncode,
            stdout="To start backups again: sudo backupctl resume --all\n",
            stderr="Freeze failed\nMore details\n" if returncode else "",
        )

    monkeypatch.setattr(start.proc.subprocess, "run", run)
    if returncode:
        with pytest.raises(st.StateError, match=r"A start-up step failed \(backupctl, exit 1\)\."):
            start.hold_until_email_confirmed(lambda: False, lambda: False)
        expected = "keeper: Backups could not be put on hold: Freeze failed\n"
    else:
        assert start.hold_until_email_confirmed(lambda: False, lambda: False)
        expected = f"keeper: Backups are on hold: {start.EMAIL_FREEZE_REASON}.\n"
    captured = capsys.readouterr()
    assert re.sub(r"(?m)^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ", "", captured.out) == expected
    assert captured.err == ""


@pytest.mark.parametrize(
    ("confirmed", "global_reason", "job_reason", "lifted"),
    [
        (True, start.EMAIL_FREEZE_REASON, "Owner paused this job", True),
        (True, "Owner paused all jobs", None, False),
        (True, start.EMAIL_FREEZE_REASON + ".", None, False),
        (True, None, start.EMAIL_FREEZE_REASON, False),
        (False, start.EMAIL_FREEZE_REASON, None, False),
    ],
)
def test_watch_lifts_only_its_global_email_hold(
    monkeypatch, capsys, confirmed, global_reason, job_reason, lifted
):
    freezes = {}
    if global_reason is not None:
        freezes["global"] = SimpleNamespace(reason=global_reason)
    if job_reason is not None:
        freezes["a-job"] = SimpleNamespace(reason=job_reason)
    calls = []

    def clear(scope):
        calls.append(("clear", scope))
        return freezes.pop(scope, None) is not None

    monkeypatch.setattr(start, "email_confirmed", lambda: calls.append("check email") or confirmed)
    monkeypatch.setitem(
        sys.modules,
        "backup_controller.core.freeze",
        SimpleNamespace(global_freeze=lambda: freezes.get("global"), clear_freeze=clear),
    )
    monkeypatch.setitem(
        sys.modules,
        "backup_controller.core.events",
        SimpleNamespace(emit=lambda event, **fields: calls.append((event, fields))),
    )

    def launch(argv, **kwargs):
        calls.append(("launch", argv, kwargs))
        return SimpleNamespace(wait=lambda: calls.append("wait"))

    def thread(*, target, daemon):
        assert daemon
        return SimpleNamespace(start=target)

    monkeypatch.setattr(watch.subprocess, "Popen", launch)
    monkeypatch.setattr(watch.threading, "Thread", thread)

    watch.lift_email_hold()
    watch.lift_email_hold()

    if lifted:
        assert calls == [
            "check email",
            ("clear", "global"),
            ("freeze_cleared", {"scope": "global"}),
            ("launch", [watch.render.BACKUPCTL, "run"], {"stdin": watch.subprocess.DEVNULL}),
            "wait",
        ]
        assert "global" not in freezes
        lines = capsys.readouterr().out.splitlines()
        assert len(lines) == 1 and lines[0].endswith(
            " keeper: Email confirmed. The backup hold was lifted and a backup cycle started."
        )
    else:
        assert calls == (["check email"] * 2 if global_reason == start.EMAIL_FREEZE_REASON else [])
        assert capsys.readouterr().out == ""
        assert ("global" in freezes) == (global_reason is not None)
    assert ("a-job" in freezes) == (job_reason is not None)
    if job_reason is not None:
        assert freezes["a-job"].reason == job_reason
