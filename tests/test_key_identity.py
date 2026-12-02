import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from conftest import key
from test_pairing import Fake, invite, start_body

from rbs import state as st
from rbs.keeper import pairing as kp
from rbs.sender import keyid, pairing, render, start, store, web_status

NET = store.Network.parse(None, None)
ENDPOINT = "home.example.org:51820"
SCREEN = "ssh-ed25519 AAAA"
MASTER = "ab" * 32
HOST = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGhvc3Rob3N0aG9zdGhvc3Rob3N0aG9zdGhvc3Rob3N0"
T0 = 1_800_000_000.0
_n = iter(range(2, 200))


@pytest.fixture
def app(tmp_path):
    st.write_atomic(tmp_path / "wg" / "public.key", key(1) + "\n")
    st.write_atomic(tmp_path / "wg" / "private.key", key(9) + "\n")
    return tmp_path


def make(directory, name, key_id=""):
    n = next(_n)
    return store.add_keeper(
        name, directory, NET, ENDPOINT, SCREEN,
        genkey=lambda: key(n), pubkey=lambda private: key(n + 100),
        genpsk=lambda: key(n + 50), password=lambda: f"pw{n}",
        now=lambda: datetime(2026, 11, 28, 12, 0, tzinfo=UTC), key_id=key_id,
    )[0]  # fmt: skip


# --- the fingerprint --------------------------------------------------------------------------


def test_the_fingerprint_is_stable_differs_with_the_key_and_is_not_the_key():
    first = keyid.fingerprint(MASTER)
    assert first == keyid.fingerprint(MASTER)
    assert first != keyid.fingerprint("cd" * 32)
    assert keyid.valid(first) and len(first) == 16
    assert first not in MASTER and MASTER not in first


def test_it_is_read_with_the_recovery_kit_code_and_never_logged(tmp_path, capsys):
    (tmp_path / "gocryptfs.conf").write_text("{}")
    (tmp_path / "gocryptfs.pass").write_text("secret\n")

    class Done:
        returncode = 0
        stdout = MASTER + "\n"

    def runner(cmd, **kw):
        assert cmd[:2] == ["gocryptfs-xray", "-dumpmasterkey"] and kw["input"] == "secret\n"
        return Done()

    assert keyid.compute(tmp_path, runner) == keyid.fingerprint(MASTER)
    Done.stdout = "nope"
    with pytest.raises(st.StateError):
        keyid.compute(tmp_path, runner)
    out = capsys.readouterr()
    assert MASTER not in out.out + out.err


def test_saved_in_run_and_unknown_when_missing_or_damaged(tmp_path):
    path = tmp_path / "key-id"
    assert keyid.load(path) == ""
    keyid.save("0123456789abcdef", path)
    assert keyid.load(path) == "0123456789abcdef"
    path.write_text("junk")
    assert keyid.load(path) == ""
    assert not keyid.differs("", "0123456789abcdef") and not keyid.differs("a" * 16, "")
    assert keyid.differs("a" * 16, "b" * 16) and not keyid.differs("a" * 16, "a" * 16)


# --- the Sender -------------------------------------------------------------------------------


def test_pairing_records_the_fingerprint_and_the_reply_carries_it(app):
    ctx = pairing.Context(
        directory=app, net=NET, endpoint=ENDPOINT, reload=lambda: None, tests=lambda k: None,
        now=lambda: T0 + 10, genpsk=lambda: key(77),
        screen_key=Fake.screen_key,
        key_id=lambda: "0123456789abcdef",
    )  # fmt: skip
    text, entry = invite(app)
    reply = pairing.handle_start(ctx, start_body(text), entry.addr)
    assert reply.body["key_id"] == "0123456789abcdef"
    assert store.load(app)[0].key_id == "0123456789abcdef"


def test_old_entries_without_a_record_still_load_and_get_one_at_start(app):
    keeper = make(app, "Old")
    data = json.loads((app / "keepers.json").read_text())
    del data["keepers"][0]["key_id"]  # written by an earlier version
    (app / "keepers.json").write_text(json.dumps(data))
    assert store.load(app)[0].key_id == ""
    make(app, "Done", key_id="f" * 16)
    assert start.record_key_ids(app, "0123456789abcdef") == [keeper.name]
    ids = {k.name: k.key_id for k in store.load(app)}
    assert ids == {"Old": "0123456789abcdef", "Done": "f" * 16}
    assert start.record_key_ids(app, "1" * 16) == []


def test_the_share_is_withheld_on_a_mismatch_and_nothing_else_changes(app, tmp_path, monkeypatch):
    same = make(app, "Same", key_id="a" * 16)
    other = make(app, "Other", key_id="b" * 16)
    unknown = make(app, "Unknown")
    keys = tmp_path / "run-key-id"
    keyid.save("a" * 16, keys)
    monkeypatch.setattr(keyid, "FILE", keys)
    keepers = store.load(app)
    withheld = start.withheld_keepers(keepers)
    assert withheld == {other.id}
    smb = render.render_smb_conf(NET, keepers, withheld)
    assert f"[{same.share}]" in smb and f"[{unknown.share}]" in smb
    assert f"[{other.share}]" not in smb and other.smb_user not in smb
    nft = render.render_nft(NET, keepers, None, withheld)
    smb_line = next(line for line in nft.splitlines() if "dport 445" in line)
    assert same.addr in smb_line and unknown.addr in smb_line and other.addr not in smb_line
    # The tunnel peer and the remote-screen / names rules are unchanged.
    assert other.public_key in render.render_wg_conf(key(9), NET, keepers)
    assert f"ip daddr {{ {same.addr}, {other.addr}, {unknown.addr} }}" in nft
    assert render.render_smb_conf(NET, keepers) != smb  # without `withheld` all are shared


def test_the_home_page_row_says_what_to_do(app):
    ok = make(app, "Sam's NAS", key_id="a" * 16)
    bad = make(app, "Other", key_id="b" * 16)
    mon = web_status.Monitor(
        app, now=lambda: T0, get_handshakes=lambda: {}, get_status=lambda k: None,
        key_id=lambda: "a" * 16,
    )  # fmt: skip
    mon.refresh()
    rows, _ = mon.snapshot()
    assert rows[bad.id].text == (
        "Your encryption keys are not the ones Other's backups were made with. "
        "Restore your settings folder or rebuild from your recovery kit."
    )
    assert rows[bad.id].level == "bad"
    assert "encryption keys" not in rows[ok.id].text


# --- the Keeper -------------------------------------------------------------------------------

OLD, NEW = "a" * 16, "b" * 16
CONFIG = (
    'names_endpoint:\n  enabled: true\n  listen: "10.254.0.2"\njobs:\n  sender:\n'
    "    enabled: true\n    source: /mnt/sources/sender\n    destination: sender\n"
    "    mode: snapshot\n"
)


def test_verdicts():
    v = kp.keys_verdict
    assert v(OLD, OLD, True, False) == "ok"
    assert v("", NEW, True, False) == "ok"  # paired before: cannot tell
    assert v(OLD, NEW, False, False) == "ok"  # nothing to protect
    assert v(OLD, NEW, True, False) == "refuse"
    assert v(OLD, NEW, True, True) == "new"


def test_backups_are_found_in_the_jobs_folder(tmp_path):
    assert not kp.holds_backups(CONFIG, tmp_path)
    (tmp_path / "sender" / "snapshots").mkdir(parents=True)
    assert not kp.holds_backups(CONFIG, tmp_path)
    (tmp_path / "sender" / "snapshots" / "2026-11-29_020000").mkdir()
    assert kp.holds_backups(CONFIG, tmp_path)
    assert not kp.holds_backups("jobs: {}\n", tmp_path)
    assert kp.holds_backups("jobs: [", tmp_path)  # unreadable settings: fail safe
    assert kp.holds_backups("- not a mapping\n", tmp_path)


TWO_JOBS = (
    "jobs:\n  a:\n    destination: first\n    mode: snapshot\n"
    "  b:\n    destination: second\n    mode: snapshot\n"
    "  c:\n    destination: third\n    mode: mirror\n"
)


def test_a_missing_first_folder_does_not_hide_backups_in_the_next(tmp_path):
    assert not kp.holds_backups(TWO_JOBS, tmp_path)  # all missing
    (tmp_path / "second" / "snapshots" / "2026-11-29_020000").mkdir(parents=True)
    assert kp.holds_backups(TWO_JOBS, tmp_path)


def test_a_mirror_job_with_files_counts(tmp_path):
    (tmp_path / "first").mkdir()  # exists but empty
    assert not kp.holds_backups(TWO_JOBS, tmp_path)
    (tmp_path / "third").mkdir()
    (tmp_path / "third" / "photo.jpg").write_text("x")
    assert kp.holds_backups(TWO_JOBS, tmp_path)


def test_a_new_history_takes_out_the_folder_jobs_and_keeps_other_settings():
    from rbs import folderlist as fl

    jid = fl.job_id("abc")
    config = (
        "names_endpoint:\n  enabled: true\njobs:\n"
        f"  {jid}:\n    enabled: true\n    display_name: images\n"
        "    source: /mnt/sources/sender/abc\n    destination: abc\n    mode: snapshot\n"
        "    retention: {daily: 7, weekly: 4, monthly: 12}\n"
        "  mine:\n    enabled: true\n    display_name: Mine\n    source: /mnt/sources/x\n"
        "    destination: x\n    mode: mirror\n"
    )
    new = kp.yaml.safe_load(kp.start_new_history(config))
    assert set(new["jobs"]) == {"sender", "mine"}
    assert new["jobs"]["sender"]["enabled"] is False
    assert new["names_endpoint"] == {"enabled": True}


def test_the_fingerprint_is_kept_with_the_pairing_and_put_back_on_a_failure(tmp_path):
    names = tmp_path / "names.key"
    (tmp_path / "keeper.json").write_text("OLD")
    (tmp_path / kp.KEY_ID_FILE).write_text(OLD + "\n")
    assert kp.read_key_id(tmp_path) == OLD
    kp.backup_previous(tmp_path, names)
    (tmp_path / kp.KEY_ID_FILE).write_text(NEW + "\n")
    kp.restore_previous(tmp_path, names)
    assert kp.read_key_id(tmp_path) == OLD
    kp.clear_state(tmp_path)
    assert kp.read_key_id(tmp_path) == ""


class Attempt:
    """A Keeper pairing with its outside world swapped for a folder."""

    def __init__(self, tmp_path, monkeypatch, old, new, wanted, snapshots=True):
        from rbs.keeper import start as kstart

        self.config = tmp_path / "config.yaml"
        self.config.write_text(CONFIG)
        self.root = tmp_path / "backups"
        if snapshots:
            (self.root / "sender" / "snapshots" / "2026-11-29_020000").mkdir(parents=True)
        monkeypatch.setattr(kstart, "BC_CONFIG", self.config)
        monkeypatch.setattr(kp, "BACKUPS_ROOT", self.root)
        monkeypatch.setattr(kp.proc, "run", lambda *a, **k: 0)
        monkeypatch.setenv("RBS_START_NEW_HISTORY", "1" if wanted else "")
        state = tmp_path / "state"
        state.mkdir()
        if old:
            (state / kp.KEY_ID_FILE).write_text(old + "\n")
        self.pairing = kp.Pairing(state, SimpleNamespace(sender_addr="10.254.0.1"), False)
        self.pairing.sender_key_id = new
        self.pairing.edit = self.edit

    def edit(self, path, change, runner, expect_hash):
        """Stands in for Backup Controller's editor (same checks: file unchanged since read)."""
        import hashlib

        from rbs.keeper import folders

        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expect_hash:
            raise folders.EditRefused("The settings changed in the meantime.")
        data = kp.yaml.safe_load(raw)
        change(data)
        path.write_text(kp.yaml.safe_dump(data, sort_keys=False))


def test_a_different_key_with_backups_is_refused_and_nothing_changes(tmp_path, monkeypatch):
    a = Attempt(tmp_path, monkeypatch, OLD, NEW, wanted=False)
    ok, message = a.pairing._check_keys()
    assert not ok and message == kp.DIFFERENT_KEYS
    assert "RBS_START_NEW_HISTORY=1" in message and "recovery kit" in message
    assert a.config.read_text() == CONFIG


def test_the_same_key_or_no_backups_or_no_record_go_through(tmp_path, monkeypatch):
    for old, new, snaps in ((OLD, OLD, True), (OLD, NEW, False), ("", NEW, True)):
        sub = tmp_path / f"{bool(old)}{old == new}{snaps}"
        sub.mkdir()
        a = Attempt(sub, monkeypatch, old, new, wanted=False, snapshots=snaps)
        assert a.pairing._check_keys() == (True, "")
        assert a.config.read_text() == CONFIG


def test_a_new_history_takes_the_old_jobs_out_and_a_failure_puts_them_back(tmp_path, monkeypatch):
    a = Attempt(tmp_path, monkeypatch, OLD, NEW, wanted=True)
    assert a.pairing._check_keys() == (True, "")
    config = kp.yaml.safe_load(a.config.read_text())
    assert config["jobs"]["sender"]["enabled"] is False  # the place holder
    assert (a.root / "sender" / "snapshots" / "2026-11-29_020000").is_dir()  # untouched
    assert a.pairing.new_history_done
    a.pairing.had_previous = False
    a.pairing.undo()
    assert a.config.read_text() == CONFIG


def test_the_paired_message_mentions_removing_the_setting(tmp_path, monkeypatch, capsys):
    class Done:
        new_history_done, new_history_wanted = True, True

        def __init__(self, *a):
            pass

        def go(self):
            pass

        def stop_helpers(self):
            pass

    import time

    from conftest import key as k

    from rbs import pairing_code as pc

    code = pc.Code("h.example.org:51820", k(1), k(2), k(3), "10.254.0.2", "10.254.0.1",
                   "t" * 32, int(time.time()) + 1000)  # fmt: skip
    monkeypatch.setattr(kp, "Pairing", Done)
    assert kp.run(tmp_path, pc.encode(code)) == 0
    out = capsys.readouterr().out
    assert "RBS_START_NEW_HISTORY" in out and "start fresh" in out and "'/backups'" in out


def test_the_refusal_message_fits_what_the_sender_accepts_as_a_step():
    assert pairing._STEP.match(kp.DIFFERENT_KEYS)
    assert pairing._STEP.match(kp.NEW_FOLDER_FAILED)


def test_an_unreadable_folder_counts_as_holding_backups(tmp_path, monkeypatch):
    (tmp_path / "first").mkdir()
    real = kp.Path.iterdir

    def broken(self):
        if self.name == "first":
            raise PermissionError("no")
        return real(self)

    monkeypatch.setattr(kp.Path, "iterdir", broken)
    assert kp.holds_backups(TWO_JOBS, tmp_path)


def test_an_unreadable_snapshots_folder_counts_as_holding_backups(tmp_path, monkeypatch):
    (tmp_path / "first" / "snapshots").mkdir(parents=True)
    real = kp.Path.iterdir

    def broken(self):
        if self.name == "snapshots":
            raise PermissionError("no")
        return real(self)

    monkeypatch.setattr(kp.Path, "iterdir", broken)
    assert kp.holds_backups(TWO_JOBS, tmp_path)


def test_odd_destinations_are_skipped():
    assert kp.backup_folders("jobs:\n  a:\n    destination: 5\n  b:\n    destination: x\n") == ["x"]


def test_a_settings_change_during_the_new_history_step_stops_the_pairing(tmp_path, monkeypatch):
    a = Attempt(tmp_path, monkeypatch, OLD, NEW, wanted=True)
    real = a.edit

    def collide(path, change, runner, expect_hash):
        path.write_text(CONFIG + "# the friend saved something\n")
        real(path, change, runner, expect_hash)

    a.pairing.edit = collide
    ok, message = a.pairing._check_keys()
    assert not ok and message == kp.NEW_FOLDER_FAILED
    assert a.config.read_text() == CONFIG + "# the friend saved something\n"
    assert not a.pairing.new_history_done


def test_unreadable_settings_refuse_new_keys_without_crashing(tmp_path, monkeypatch):
    a = Attempt(tmp_path, monkeypatch, OLD, NEW, wanted=True)
    a.config.write_text("jobs: [")
    ok, message = a.pairing._check_keys()
    assert not ok and message == kp.NEW_FOLDER_FAILED
