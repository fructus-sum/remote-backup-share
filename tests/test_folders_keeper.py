import hashlib
import json

import pytest
import yaml

from rbs import folderlist as fl
from rbs import state as st
from rbs.keeper import folders, render

OLD_CONFIG = {
    "version": 1,
    "host": {"display_name": "Keeper"},
    "jobs": {
        "sender": {
            "enabled": True,
            "display_name": "Sender",
            "source": "/mnt/sources/sender",
            "destination": "sender",
            "mode": "snapshot",
            "retention": {"daily": 7, "weekly": 4, "monthly": 12},
        }
    },
}
IMAGES = fl.Item("encimages", "images")
DOCS = fl.Item("encdocs", "docs")


def listing(*names):
    return lambda: list(names) + ["gocryptfs.diriv"]


def good(*items):
    return fl.payload(items)


# --- the checks -------------------------------------------------------------------------------


def test_a_good_list_passes():
    got = fl.check_list(good(IMAGES, DOCS), listing("encimages", "encdocs"))
    assert {i.name for i in got} == {"images", "docs"}


@pytest.mark.parametrize(
    "data",
    [
        None,
        {"format": 2, "folders": []},
        {"format": 1, "folders": "x"},
        {"format": 1, "folders": [5]},
        {"format": 1, "folders": [{"enc": "..", "name": "a"}]},
        {"format": 1, "folders": [{"enc": "a/b", "name": "a"}]},
        {"format": 1, "folders": [{"enc": "../etc", "name": "a"}]},
        {"format": 1, "folders": [{"enc": "encimages", "name": ""}]},
        {"format": 1, "folders": [{"enc": "encimages", "name": "x" * 81}]},
        {"format": 1, "folders": [{"enc": "encimages", "name": "a\nb"}]},
        {"format": 1, "folders": [{"enc": "encimages", "name": "a"}] * 2},
        {
            "format": 1,
            "folders": [{"enc": "encimages", "name": "a"}, {"enc": "encdocs", "name": "a"}],
        },
    ],
)
def test_a_bad_list_is_refused_whole(data):
    with pytest.raises(fl.ListError):
        fl.check_list(data, listing("encimages", "encdocs"))


def test_too_big_or_too_many_is_refused():
    with pytest.raises(fl.ListError):
        fl.check_list(good(IMAGES), listing("encimages"), fl.MAX_BYTES + 1)
    many = {"format": 1, "folders": [{"enc": f"e{i}", "name": f"n{i}"} for i in range(201)]}
    with pytest.raises(fl.ListError):
        fl.check_list(many, lambda: [f"e{i}" for i in range(201)])


def test_long_names_must_be_in_the_listing_too():
    enc = "gocryptfs.longname.AbC_-1"
    item = fl.Item(enc, "long")
    assert fl.check_list(good(item), listing(enc))
    with pytest.raises(fl.MissingFolders):
        fl.check_list(good(item), listing())


def test_job_ids_fit_backup_controllers_rules():
    import re

    jid = fl.job_id("anything=_-")
    assert jid.startswith("f-") and re.match(r"^[a-z0-9][a-z0-9_-]*$", jid) and len(jid) == 12
    assert fl.job_id("a") != fl.job_id("b")


def test_hidden_names():
    for name in (".git", "@eaDir", "#recycle", "lost+found"):
        assert fl.hidden(name)
    assert not fl.hidden("images")


# --- the settings -----------------------------------------------------------------------------


def fake_edit(path, change, runner, expect_hash):
    """Stands in for Backup Controller's editor: refuses when the file is not the one read."""
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expect_hash:
        raise folders.EditRefused("The settings changed in the meantime. Nothing was changed.")
    data = yaml.safe_load(raw)
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def run_apply(tmp_path, config, items, edit=fake_edit):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    calls = []
    notes = folders.apply(tmp_path, items, path, lambda *a, **k: calls.append(a) or 0, edit)
    return yaml.safe_load(path.read_text()), notes, path


def test_a_new_folder_gets_a_job_with_the_default_rules_and_the_old_job_goes(tmp_path):
    config, notes, _ = run_apply(tmp_path, OLD_CONFIG, [IMAGES])
    jid = fl.job_id("encimages")
    assert set(config["jobs"]) == {jid}
    job = config["jobs"][jid]
    assert job["display_name"] == "images"
    assert job["source"] == "/mnt/sources/sender/encimages"
    assert job["destination"] == "encimages"
    assert job["mode"] == "snapshot"
    assert job["retention"] == {"daily": 7, "weekly": 4, "monthly": 12}
    assert any("old single" in n for n in notes)
    assert config["host"] == {"display_name": "Keeper"}


def test_nothing_is_written_when_nothing_changed(tmp_path):
    config, _, path = run_apply(tmp_path, OLD_CONFIG, [IMAGES])
    before = path.stat().st_mtime_ns
    text = path.read_text()
    again = folders.apply(tmp_path, [IMAGES], path, lambda *a, **k: 0, fake_edit)
    assert again == [] and path.read_text() == text and path.stat().st_mtime_ns == before


def test_rules_changed_on_the_screen_are_kept(tmp_path):
    config, _, path = run_apply(tmp_path, OLD_CONFIG, [IMAGES])
    jid = fl.job_id("encimages")
    config["jobs"][jid]["retention"] = {"daily": 1, "weekly": 0, "monthly": 0}
    config["jobs"][jid]["mode"] = "snapshot"
    config["jobs"][jid]["exclude"] = ["*.iso"]
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    folders.apply(tmp_path, [IMAGES, DOCS], path, lambda *a, **k: 0, fake_edit)
    after = yaml.safe_load(path.read_text())
    assert after["jobs"][jid] == config["jobs"][jid]
    assert fl.job_id("encdocs") in after["jobs"]


def test_a_job_the_owner_removed_is_not_added_again(tmp_path):
    config, _, path = run_apply(tmp_path, OLD_CONFIG, [IMAGES, DOCS])
    del config["jobs"][fl.job_id("encimages")]
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    folders.apply(tmp_path, [IMAGES, DOCS], path, lambda *a, **k: 0, fake_edit)
    assert set(yaml.safe_load(path.read_text())["jobs"]) == {fl.job_id("encdocs")}


def test_a_display_name_the_owner_changed_is_not_reverted(tmp_path):
    config, _, path = run_apply(tmp_path, OLD_CONFIG, [IMAGES])
    jid = fl.job_id("encimages")
    config["jobs"][jid]["display_name"] = "Holiday photos"
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    folders.apply(tmp_path, [fl.Item("encimages", "pictures")], path, lambda *a, **k: 0, fake_edit)
    assert yaml.safe_load(path.read_text())["jobs"][jid]["display_name"] == "Holiday photos"


def test_a_display_name_that_is_still_ours_follows_the_folder_name(tmp_path):
    _, _, path = run_apply(tmp_path, OLD_CONFIG, [IMAGES])
    folders.apply(tmp_path, [fl.Item("encimages", "pictures")], path, lambda *a, **k: 0, fake_edit)
    jid = fl.job_id("encimages")
    assert yaml.safe_load(path.read_text())["jobs"][jid]["display_name"] == "pictures"


def test_folder_jobs_are_never_removed(tmp_path):
    _, _, path = run_apply(tmp_path, OLD_CONFIG, [IMAGES, DOCS])
    folders.apply(tmp_path, [DOCS], path, lambda *a, **k: 0, fake_edit)
    assert fl.job_id("encimages") in yaml.safe_load(path.read_text())["jobs"]


def test_an_empty_list_keeps_the_old_job_and_a_fresh_keeper_gets_the_place_holder(tmp_path):
    config, notes, _ = run_apply(tmp_path, OLD_CONFIG, [])
    assert set(config["jobs"]) == {"sender"} and config["jobs"]["sender"]["enabled"] is True
    fresh = {"version": 1, "jobs": {"sender": folders.placeholder()}}
    config, _, _ = run_apply(tmp_path, fresh, [])
    assert config["jobs"]["sender"]["enabled"] is False
    config, _, _ = run_apply(tmp_path, {"version": 1, "jobs": {}}, [])
    assert "sender" in config["jobs"]
    config, _, _ = run_apply(tmp_path, fresh, [IMAGES])
    assert "sender" not in config["jobs"]


def test_a_refusal_by_backup_controller_leaves_the_settings_alone(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(OLD_CONFIG))
    before = path.read_text()

    def refuse(path, change, runner, expect_hash):
        raise folders.EditRefused("not valid")

    with pytest.raises(fl.ListError):
        folders.apply(tmp_path, [IMAGES], path, lambda *a, **k: 0, refuse)
    assert path.read_text() == before
    assert not (tmp_path / folders.APPLIED).exists()


def test_a_change_made_during_a_round_is_kept_and_the_next_round_applies(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(OLD_CONFIG, sort_keys=False))

    def collide(path, change, runner, expect_hash):
        # the friend saves a setting between our read and our write
        data = yaml.safe_load(path.read_text())
        data["host"] = {"display_name": "Friend's choice"}
        path.write_text(yaml.safe_dump(data, sort_keys=False))
        fake_edit(path, change, runner, expect_hash)

    with pytest.raises(fl.ListError):
        folders.apply(tmp_path, [IMAGES], path, lambda *a, **k: 0, collide)
    kept = yaml.safe_load(path.read_text())
    assert kept["host"] == {"display_name": "Friend's choice"} and "sender" in kept["jobs"]
    assert not (tmp_path / folders.APPLIED).exists()  # nothing recorded: it is tried again
    notes = folders.apply(tmp_path, [IMAGES], path, lambda *a, **k: 0, fake_edit)
    done = yaml.safe_load(path.read_text())
    assert any("added" in n for n in notes) and fl.job_id("encimages") in done["jobs"]
    assert done["host"] == {"display_name": "Friend's choice"}


def test_the_first_config_has_the_place_holder_and_is_valid_yaml(state):
    config = yaml.safe_load(render.render_bc_config(state))
    assert config["jobs"]["sender"]["enabled"] is False


# --- one round --------------------------------------------------------------------------------


def make_state(state, tmp_path):
    return state


def test_sync_applies_a_good_list_and_ignores_a_bad_one(tmp_path, state, capsys):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(OLD_CONFIG))
    ok = folders.sync(
        tmp_path, state, path,
        ask=lambda s: (good(IMAGES), 100), listing=listing("encimages"),
        run_cmd=lambda *a, **k: 0, edit=fake_edit,
    )  # fmt: skip
    assert ok and fl.job_id("encimages") in yaml.safe_load(path.read_text())["jobs"]
    before = path.read_text()
    ok = folders.sync(
        tmp_path, state, path,
        ask=lambda s: ({"format": 1, "folders": [{"enc": "..", "name": "x"}]}, 50),
        listing=listing("encimages"), run_cmd=lambda *a, **k: 0, edit=fake_edit,
    )  # fmt: skip
    assert not ok and path.read_text() == before
    assert "not allowed" in capsys.readouterr().out


def test_sync_uses_the_pairing_seed_only_before_a_list_was_applied(tmp_path, state):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(OLD_CONFIG))
    (tmp_path / folders.SEED).write_text(json.dumps(good(IMAGES)))

    def down(s):
        raise OSError("no route")

    args = {"listing": listing("encimages"), "run_cmd": lambda *a, **k: 0, "edit": fake_edit}
    assert folders.sync(tmp_path, state, path, ask=down, **args)
    assert fl.job_id("encimages") in yaml.safe_load(path.read_text())["jobs"]
    other = tmp_path / "other"
    other.mkdir()
    (other / folders.APPLIED).write_text("{}")
    (other / folders.SEED).write_text(json.dumps(good(IMAGES)))
    path2 = other / "config.yaml"
    path2.write_text(yaml.safe_dump(OLD_CONFIG))
    assert not folders.sync(other, state, path2, ask=down, **args)


def test_the_applied_record_survives_a_bad_file(tmp_path):
    (tmp_path / folders.APPLIED).write_text("not json")
    assert folders.load_applied(tmp_path) == {}
    st.write_atomic(
        tmp_path / folders.APPLIED, json.dumps({"jobs": {"f-1": {"enc": "a", "name": "b"}}})
    )
    assert folders.load_applied(tmp_path) == {"f-1": {"enc": "a", "name": "b"}}


def test_a_stale_share_is_mounted_again_and_a_good_one_is_left_alone(tmp_path, state, monkeypatch):
    from rbs.keeper import start

    calls = []
    monkeypatch.setattr(start, "mount_share", lambda *a, **k: calls.append("mount") or True)
    run_cmd = lambda cmd, **k: calls.append(cmd[0]) or 0  # noqa: E731
    assert not folders.heal_share(tmp_path, state, lambda: False, run_cmd) and calls == []
    assert folders.heal_share(tmp_path, state, lambda: True, run_cmd)
    assert calls == ["umount", "mount"]


def test_only_a_stale_handle_counts_as_stale(tmp_path, monkeypatch):
    import errno

    def stale(path):
        raise OSError(errno.ESTALE, "stale")

    def gone(path):
        raise OSError(errno.EIO, "io")

    monkeypatch.setattr(folders.os, "listdir", stale)
    assert folders.share_is_stale()
    monkeypatch.setattr(folders.os, "listdir", gone)
    assert not folders.share_is_stale()


# --- a folder the share does not show yet -----------------------------------------------------


def test_a_folder_missing_from_the_share_is_named_not_refused_as_a_bad_list():
    with pytest.raises(fl.MissingFolders) as caught:
        fl.check_list(good(IMAGES, DOCS), listing("encimages"))
    assert caught.value.names == ["docs"]


def test_sync_opens_the_share_again_when_a_listed_folder_is_missing(tmp_path, state):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(OLD_CONFIG))
    shown = ["gocryptfs.diriv"]
    calls = []

    def reopen():
        calls.append("reopen")
        shown.append("encimages")  # the new mount sees the folder
        return True

    ok = folders.sync(
        tmp_path, state, path, ask=lambda s: (good(IMAGES), 50), listing=lambda: shown,
        run_cmd=lambda *a, **k: 0, edit=fake_edit, reopen=reopen,
    )  # fmt: skip
    assert ok and calls == ["reopen"]
    assert fl.job_id("encimages") in yaml.safe_load(path.read_text())["jobs"]


def test_a_folder_that_stays_missing_is_said_once_with_its_name(tmp_path, state, capsys):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(OLD_CONFIG))
    folders._REPORTED[0] = ""
    args = {
        "ask": lambda s: (good(IMAGES), 50), "listing": listing(),
        "run_cmd": lambda *a, **k: 0, "edit": fake_edit, "reopen": lambda: False,
    }  # fmt: skip
    for _ in range(3):
        assert not folders.sync(tmp_path, state, path, **args)
    out = capsys.readouterr().out
    assert out.count("'images'") == 1 and "does not show it yet" in out
    assert folders.sync(tmp_path, state, path, **{**args, "listing": listing("encimages")})
    assert folders._REPORTED[0] == ""


class LockHeld(RuntimeError):
    pass


def fake_lock(busy):
    from contextlib import contextmanager

    @contextmanager
    def held():
        if busy:
            raise LockHeld()
        yield

    return lambda: (held, LockHeld)


def test_the_share_is_opened_again_at_most_once_in_the_back_off_time(tmp_path, state, monkeypatch):
    from rbs.keeper import start

    mounts = []
    monkeypatch.setattr(start, "mount_share", lambda *a, **k: mounts.append(1) or True)
    now = [0.0]
    reopen = folders.Reopener(
        tmp_path, state, gap=100, clock=lambda: now[0], run_cmd=lambda *a, **k: 0,
        lock=fake_lock(False),
    )  # fmt: skip
    assert reopen() and not reopen()
    now[0] = 99
    assert not reopen()
    now[0] = 101
    assert reopen() and len(mounts) == 2


def test_the_share_is_not_opened_again_while_a_backup_runs(tmp_path, state, monkeypatch):
    from rbs.keeper import start

    calls = []
    monkeypatch.setattr(start, "mount_share", lambda *a, **k: calls.append("mount") or True)
    run_cmd = lambda cmd, **k: calls.append(cmd[0]) or 0  # noqa: E731
    busy = folders.Reopener(tmp_path, state, run_cmd=run_cmd, lock=fake_lock(True))
    assert not busy() and calls == [] and busy.last is None
    free = folders.Reopener(tmp_path, state, run_cmd=run_cmd, lock=fake_lock(False))
    assert free() and calls == ["umount", "mount"]
    none = folders.Reopener(tmp_path, state, run_cmd=run_cmd, lock=lambda: None)
    assert not none() and calls == ["umount", "mount"]
