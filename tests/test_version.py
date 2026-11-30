"""The one version source (pyproject.toml), what the programs print and the page footer."""

import tomllib
from pathlib import Path

from rbs import version
from rbs.keeper import start as keeper_start
from rbs.sender import start as sender_start
from rbs.sender import web

ROOT = Path(__file__).resolve().parent.parent


def test_version_comes_from_pyproject():
    want = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert version.get_version() == want
    assert version.banner() == f"Remote Backup Share {want}"


def test_unknown_when_not_installed(monkeypatch):
    def missing(_name):
        raise version.PackageNotFoundError

    monkeypatch.setattr(version, "_version", missing)
    assert version.get_version() == "unknown"


def test_version_flags(capsys):
    assert keeper_start.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == version.banner()
    try:
        sender_start.main(["--version"])
    except SystemExit as exc:
        assert exc.code == 0
    assert capsys.readouterr().out.strip() == version.banner()


def test_footer_on_login_page_and_other_pages():
    assert f"<footer>{version.banner()}</footer>" in web.login_page()
    assert f"<footer>{version.banner()}</footer>" in web.layout("Title", "<p>x</p>")
