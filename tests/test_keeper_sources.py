import os
import stat

import pytest

from rbs import state as st
from rbs.keeper import render, start

OK = lambda args, file: 0  # noqa: E731


def test_first_config_already_limits_the_folders(state):
    text = render.render_bc_config(state)
    assert 'allowed_sources: ["/mnt/sources"]' in text
    assert render.SOURCE_DIR.startswith(render.SOURCES_ROOT + "/")


def test_existing_file_gets_the_limit_and_keeps_its_mode(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text("version: 1\nhost:\n  container: true\njobs:\n  a: {source: /x}\n")
    os.chmod(path, 0o640)
    seen = []
    monkeypatch.setattr(start, "log", seen.append)
    assert start.ensure_allowed_sources(path, OK) is True
    text = path.read_text()
    assert "allowed_sources" in text and "/mnt/sources" in text and "source: /x" in text
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert len(seen) == 1
    assert [p.name for p in tmp_path.iterdir()] == ["config.yaml"]


def test_already_set_changes_nothing_and_says_nothing(tmp_path, state, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(render.render_bc_config(state))
    before = path.read_text()
    seen = []
    monkeypatch.setattr(start, "log", seen.append)
    assert start.ensure_allowed_sources(path, lambda *a: 1) is False
    assert path.read_text() == before and seen == []


def test_new_file_with_the_limit_is_what_the_first_config_writes(tmp_path, state):
    path = tmp_path / "config.yaml"
    path.write_text(
        render.render_bc_config(state).replace('  allowed_sources: ["/mnt/sources"]\n', "")
    )
    assert start.ensure_allowed_sources(path, OK) is True
    assert start.ensure_allowed_sources(path, OK) is False


def test_a_damaged_file_is_a_plain_error(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("host: [unclosed\n  - : :\n")
    with pytest.raises(st.StateError, match="could not be read"):
        start.ensure_allowed_sources(path, OK)
    assert path.read_text() == "host: [unclosed\n  - : :\n"


@pytest.mark.parametrize("content", ["", "- a\n- b\n", "version: 1\n"])
def test_a_file_without_a_host_section_is_a_plain_error(tmp_path, content):
    path = tmp_path / "config.yaml"
    path.write_text(content)
    with pytest.raises(st.StateError):
        start.ensure_allowed_sources(path, OK)


def test_missing_file_is_a_plain_error(tmp_path):
    with pytest.raises(st.StateError):
        start.ensure_allowed_sources(tmp_path / "nope.yaml", OK)


def test_a_change_the_checker_refuses_is_not_written(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("host:\n  container: true\n")
    with pytest.raises(st.StateError, match="did not pass"):
        start.ensure_allowed_sources(path, lambda *a: 1)
    assert path.read_text() == "host:\n  container: true\n"
    assert [p.name for p in tmp_path.iterdir()] == ["config.yaml"]


def test_first_config_has_the_remote_screen_on_with_the_backup_policy(state):
    import yaml

    data = yaml.safe_load(render.render_bc_config(state))
    assert data["remote"] == {"enabled": True, "policy": "backup"} == start.REMOTE


@pytest.mark.parametrize(
    "remote", ["", "remote:\n  enabled: false\n", "remote:\n  enabled: true\n  policy: full\n"]
)
def test_the_remote_setting_is_put_back_at_every_start(tmp_path, remote):
    import yaml

    path = tmp_path / "config.yaml"
    path.write_text('host:\n  container: true\n  allowed_sources: ["/mnt/sources"]\n' + remote)
    assert start.ensure_allowed_sources(path, OK) is True
    assert yaml.safe_load(path.read_text())["remote"] == {"enabled": True, "policy": "backup"}
    assert start.ensure_allowed_sources(path, OK) is False


def test_other_remote_settings_are_kept(tmp_path):
    import yaml

    path = tmp_path / "config.yaml"
    path.write_text(
        'host:\n  container: true\n  allowed_sources: ["/mnt/sources"]\n'
        "remote:\n  enabled: false\n  deletion_wait: 3d\n"
    )
    assert start.ensure_allowed_sources(path, OK) is True
    remote = yaml.safe_load(path.read_text())["remote"]
    assert remote == {"enabled": True, "deletion_wait": "3d", "policy": "backup"}
    assert start.ensure_allowed_sources(path, OK) is False
