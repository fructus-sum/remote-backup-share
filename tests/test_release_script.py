"""scripts/release.sh: every refusal, and the dry run. Runs in a throw-away clone with its own
origin, so this repository's tags are never touched."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.org",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.org",
}


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, env=ENV, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def clone(tmp_path):
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    work = tmp_path / "work"
    git(tmp_path, "init", "-q", "-b", "main", str(work))
    shutil.copytree(ROOT / "scripts", work / "scripts")
    (work / "pyproject.toml").write_text('[project]\nname = "rbs"\nversion = "1.2.3"\n')
    (work / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [1.2.3]\n\n### Added\n- Something.\n\n## [1.2.2]\n\n- Older.\n"
    )
    git(work, "add", "-A")
    git(work, "commit", "-qm", "first")
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-q", "origin", "main")
    return work


def release(work, *args, stdin=""):
    return subprocess.run(
        ["bash", "scripts/release.sh", *args],
        cwd=work,
        env=ENV,
        input=stdin,
        capture_output=True,
        text=True,
    )


def refused(result, text):
    assert result.returncode == 1
    assert "Refusing to release" in result.stderr and text in result.stderr


def test_dry_run_prints_every_command_and_changes_nothing(clone):
    r = release(clone, "1.2.3", "--dry-run")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "check-all.sh" in out and "Type yes to publish 1.2.3" in out
    assert "git tag -a v1.2.3" in out and "git push origin v1.2.3" in out
    assert "gh release create v1.2.3" in out
    for arch in ("amd64", "arm64"):
        assert f"rbs-keeper:1.2.3-{arch}" in out and f"rbs-sender:1.2.3-{arch}" in out
    assert "rbs-keeper:1.2 " in out and "rbs-sender:1.2 " in out
    assert ":latest" in out and "docker logout" in out
    assert git(clone, "tag").strip() == ""  # no tag made, and no older tag was needed


def test_skip_checks_is_loud(clone):
    r = release(clone, "1.2.3", "--dry-run", "--skip-checks")
    assert r.returncode == 0 and "NOT being run" in r.stderr and "check-all" not in r.stdout


def test_answering_anything_but_yes_publishes_nothing(clone):
    r = release(clone, "1.2.3", "--skip-checks", stdin="no\n")
    assert r.returncode == 1 and "Nothing was published" in r.stdout
    assert git(clone, "tag").strip() == ""


def test_bad_version_and_usage(clone):
    refused(release(clone, "1.2"), "not a version")
    assert release(clone).returncode == 2
    assert release(clone, "1.2.3", "--nope").returncode == 2


def test_refuses_a_dirty_tree(clone):
    (clone / "x.txt").write_text("x")
    refused(release(clone, "1.2.3", "--dry-run"), "changes")


def test_refuses_off_main(clone):
    git(clone, "checkout", "-q", "-b", "other")
    refused(release(clone, "1.2.3", "--dry-run"), "not main")


def test_refuses_when_not_equal_to_origin(clone):
    (clone / "x.txt").write_text("x")
    git(clone, "add", "-A")
    git(clone, "commit", "-qm", "second")
    refused(release(clone, "1.2.3", "--dry-run"), "origin/main")


def test_refuses_a_different_pyproject_version(clone):
    refused(release(clone, "1.2.4", "--dry-run"), "pyproject.toml says version '1.2.3'")


def test_refuses_without_a_changelog_section(clone):
    (clone / "CHANGELOG.md").write_text("# Changelog\n\n## [1.2.2]\n\n- Older.\n")
    git(clone, "commit", "-qam", "log")
    git(clone, "push", "-q", "origin", "main")
    refused(release(clone, "1.2.3", "--dry-run"), "no section for 1.2.3")


def test_refuses_an_existing_tag(clone):
    git(clone, "tag", "v1.2.3")
    refused(release(clone, "1.2.3", "--dry-run"), "already exists")
