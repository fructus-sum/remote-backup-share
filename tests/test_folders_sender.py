import json
import os
import threading
import urllib.error
import urllib.request

import pytest

from rbs import folderlist as fl
from rbs.sender import folders, render, store, web, web_status

NET = store.Network.parse(None, None)


def make_view(tmp_path, names, files=0, links=0):
    """A fake encrypted view: the encrypted name is `E_` + the plain name."""
    enc, data = tmp_path / "enc", tmp_path / "data"
    enc.mkdir()
    data.mkdir()
    (enc / "gocryptfs.diriv").write_bytes(b"x" * 16)
    for plain in names:
        (enc / f"E_{plain}").mkdir()
        (data / plain).mkdir()
    for i in range(files):
        (enc / f"F_{i}").write_text("x")
    for i in range(links):
        os.symlink("nowhere", enc / f"L_{i}")
    return str(enc), str(data)


def decrypt(name):
    return name[2:] if name.startswith("E_") else None


def test_scan_sorts_folders_hidden_files_and_links(tmp_path):
    enc, data = make_view(tmp_path, ["images", "docs", ".git", "@eaDir", "#recycle", "lost+found"],
                          files=2, links=1)  # fmt: skip
    got = folders.scan(enc, data, decrypt, "2026-11-30")
    assert [f.name for f in got.folders] == ["docs", "images"]
    assert got.hidden == ["#recycle", ".git", "@eaDir", "lost+found"]
    assert got.files == 2  # the link is not counted and not followed
    assert got.unreadable == 0


def test_an_empty_data_folder_and_names_that_cannot_be_read(tmp_path):
    enc, data = make_view(tmp_path, [])
    assert folders.scan(enc, data, decrypt).folders == []
    (tmp_path / "enc" / "garbage").mkdir()
    assert folders.scan(enc, data, decrypt).unreadable == 1


def test_a_name_over_80_characters_is_not_a_job(tmp_path):
    enc, data = make_view(tmp_path, ["a" * 81, "ok"])
    got = folders.scan(enc, data, decrypt)
    assert [f.name for f in got.folders] == ["ok"] and got.too_long == ["a" * 81]


def test_a_rename_is_told_by_the_inode_and_a_removal_is_not(tmp_path):
    enc, data = make_view(tmp_path, ["images", "docs"])
    rec = folders.Record()
    rec.update(folders.scan(enc, data, decrypt, "d1").folders, "d1")
    assert {f.first_seen for f in rec.folders} == {"d1"}
    os.rename(os.path.join(data, "images"), os.path.join(data, "photos"))
    os.rename(tmp_path / "enc" / "E_images", tmp_path / "enc" / "E_photos")
    (tmp_path / "enc" / "E_docs").rmdir()
    os.rmdir(os.path.join(data, "docs"))
    rec.update(folders.scan(enc, data, decrypt, "d2").folders, "d2")
    gone = {g.name: g for g in rec.gone}
    assert gone["images"].renamed_to == "photos" and gone["docs"].renamed_to == ""
    assert [f.first_seen for f in rec.folders] == ["d2"]
    assert rec.names_by_job()[fl.job_id("E_images")] == "images"


def test_the_record_is_saved_and_loaded(tmp_path):
    enc, data = make_view(tmp_path, ["images"])
    f = folders.Folders(tmp_path)
    assert f.payload() is None  # nothing is offered before the first look
    f.refresh(decrypt, enc, data, "d1")
    assert f.payload() == {"format": 1, "folders": [{"enc": "E_images", "name": "images"}]}
    again = folders.load_record(tmp_path)
    assert [x.name for x in again.folders] == ["images"]
    assert folders.job_names(tmp_path) == {fl.job_id("E_images"): "images"}


@pytest.fixture
def server(tmp_path):
    enc, data = make_view(tmp_path, ["images"])
    f = folders.Folders(tmp_path)
    allowed = {"127.0.0.1"}
    srv = folders.make_server(f, lambda c: c in allowed, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}{fl.PATH}"
    yield f, allowed, url, (enc, data)
    srv.shutdown()


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def test_the_list_is_served_to_an_allowed_keeper_only(server):
    f, allowed, url, (enc, data) = server
    assert get(url)[0] == 503  # not looked yet
    f.refresh(decrypt, enc, data, "d1")
    status, body = get(url)
    assert status == 200 and body["folders"] == [{"enc": "E_images", "name": "images"}]
    allowed.clear()
    assert get(url)[0] == 403


def test_a_withheld_or_unknown_keeper_is_refused(tmp_path, monkeypatch):
    class K:
        def __init__(self, id, addr):
            self.id, self.addr = id, addr

    keepers = [K("a", "10.254.0.2"), K("b", "10.254.0.3")]
    monkeypatch.setattr(store, "load", lambda directory: keepers)
    allowed = folders.keeper_allowed(tmp_path, lambda ks: frozenset({"b"}))
    assert allowed("10.254.0.2")
    assert not allowed("10.254.0.3")  # withheld
    assert not allowed("10.254.0.9")  # not paired


def test_the_firewall_opens_the_folder_port_for_offered_keepers_only():
    ks = [
        store.Keeper("a", "A", "10.254.0.2", "k1", "p", "u", "pw", "k-a"),
        store.Keeper("b", "B", "10.254.0.3", "k2", "p", "u2", "pw", "k-b"),
    ]
    text = render.render_nft(NET, ks, None, frozenset({"b"}))
    assert "ip saddr { 10.254.0.2 } tcp dport 7481 accept" in text
    assert "10.254.0.3 }" not in text.split("tcp dport 7481")[0].splitlines()[-1]
    assert "7481" not in render.render_nft(NET, [])


# --- the web page -----------------------------------------------------------------------------


def job(jid, name, status="ok", **kw):
    return {"id": jid, "name": name, "status": status, "enabled": True, **kw}


def describe(jobs, **kw):
    status = {"email": {"confirmed": True}, "jobs": jobs, **kw}
    return web_status.describe(1_800_000_000.0, 1_800_000_000.0 - 5, status)


def test_each_folder_gets_its_own_line_and_the_worst_one_leads():
    row = describe([job("f-aaaaaaaaaa", "images"), job("f-bbbbbbbbbb", "docs", "failed")])
    assert row.text == "Last copy failed." and row.level == "bad"
    assert [(n, lvl) for n, _, lvl in row.folders] == [("images", "ok"), ("docs", "bad")]


def test_the_old_job_is_ignored_next_to_folder_jobs():
    row = describe([job("sender", "Sender", "failed"), job("f-aaaaaaaaaa", "images")])
    assert row.level == "ok" and len(row.folders) == 1


def test_the_place_holder_means_nothing_to_back_up_yet():
    row = describe([job("sender", "Waiting for folders", "switched_off", enabled=False)])
    assert row.text == "Nothing to back up yet." and row.folders == []


def test_the_folders_section_says_what_is_and_is_not_backed_up(tmp_path):
    enc, data = make_view(tmp_path, ["images", ".git"], files=1)
    f = folders.Folders(tmp_path)
    f.refresh(decrypt, enc, data, "d1")
    html = web.folders_section(*f.snapshot())
    assert "images" in html and "1 file sits directly in /data and is not backed up" in html
    assert "hidden" in html and ".git" in html
    assert "More, Settings" in html and "can see these folder names" in html


def test_folder_rows_show_status_and_known_copy_time(tmp_path):
    enc, data = make_view(tmp_path, ["images", "docs", "music"])
    f = folders.Folders(tmp_path)
    f.refresh(decrypt, enc, data, "d1")
    row = describe(
        [
            job("f-aaaaaaaaaa", "images", last_success="1970-01-01T00:00:01Z"),
            job(
                "f-bbbbbbbbbb",
                "docs",
                "blocked",
                last_success="1970-01-01T00:00:02Z",
                open_safety_stops=1,
            ),
        ]
    )
    assert row.stops == 1 and row.last_copy == 2
    page = web.folders_section(*f.snapshot(), rows=(("Keeper", row),))
    assert page.count('class="card"') == 3
    for label in ("Needs you", "Backed up", "Waiting"):
        assert label in page
    for copy in (1, 2):
        assert f"Last copy {web_status.clock(copy)}." in page


def test_an_empty_data_folder_and_a_renamed_one_are_explained(tmp_path):
    enc, data = make_view(tmp_path, [])
    f = folders.Folders(tmp_path)
    f.refresh(decrypt, enc, data, "d1")
    assert "Nothing to back up yet" in web.folders_section(*f.snapshot())
    f.record.gone.append(folders.Gone("images", "E_images", "d1", "photos"))
    row = describe([job(fl.job_id("E_images"), "images", "switched_off", enabled=False)])
    html = web.folders_section(*f.snapshot(), rows=(("Keeper", row),))
    assert "was renamed to" in html and "photos" in html and "Remove this job" in html
    assert web.folders_section(False, None, None) == ""
