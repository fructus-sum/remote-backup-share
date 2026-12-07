import sys
from types import SimpleNamespace

import pytest

from rbs.keeper import start, watch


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
        assert capsys.readouterr().out.splitlines() == [
            "keeper: Email confirmed. The backup hold was lifted and a backup cycle started."
        ]
    else:
        assert calls == (["check email"] * 2 if global_reason == start.EMAIL_FREEZE_REASON else [])
        assert capsys.readouterr().out == ""
        assert ("global" in freezes) == (global_reason is not None)
    assert ("a-job" in freezes) == (job_reason is not None)
    if job_reason is not None:
        assert freezes["a-job"].reason == job_reason
