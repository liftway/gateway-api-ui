import shutil
import subprocess
from pathlib import Path

import pytest
import release_tools as rt

ROOT = Path(__file__).resolve().parent.parent
CHART = 'name: x\nversion: {v}\nappVersion: "{a}"\n'
CHANGELOG = """# Changelog

## Unreleased

- later

## 2.1.0 - 2026-12-08

Notes for 2.1.

### Added

- a

## 2.0.0 - 2026-12-01

Old notes.

## v1.1.0

legacy heading
"""


def repo(tmp_path, version="2.1.0", app="2.1.0", changelog=CHANGELOG, deploy=None, readme=None):
    (tmp_path / "charts/gateway-api-ui").mkdir(parents=True)
    (tmp_path / "deploy").mkdir()
    (tmp_path / rt.CHART).write_text(CHART.format(v=version, a=app))
    (tmp_path / "CHANGELOG.md").write_text(changelog)
    img = f"{rt.IMAGE}:{version}"
    (tmp_path / "deploy/deployment.yaml").write_text(deploy if deploy is not None else f"image: {img}  # c\n")
    (tmp_path / "README.md").write_text(readme if readme is not None else f"docker run {img}\n")
    return tmp_path


def test_versions_of_the_real_chart():
    v, a = rt.read_chart_versions((ROOT / rt.CHART).read_text())
    assert v == a
    assert rt.chart_version((ROOT / rt.CHART).read_text()) == v


@pytest.mark.parametrize("text,err", [
    (CHART.format(v="2.1.0", a="2.2.0"), "must be equal"),
    (CHART.format(v="2.1", a="2.1"), "MAJOR.MINOR.PATCH"),
    (CHART.format(v="2.1.0-rc1", a="2.1.0-rc1"), "MAJOR.MINOR.PATCH"),
    ("name: x\n", "no `version`"),
])
def test_chart_version_errors(text, err):
    with pytest.raises(rt.ReleaseError, match=err):
        rt.chart_version(text)


def test_chart_parsing_ignores_nested_and_commented_keys():
    text = 'version: 1.2.3  # bump\nappVersion: "1.2.3"\ndependencies:\n  - version: 9.9.9\n'
    assert rt.read_chart_versions(text) == ("1.2.3", "1.2.3")


def test_image_tags():
    assert rt.image_tags("2.1.0") == ["2.1.0", "2.1", "latest"]
    assert rt.image_tags("10.20.30") == ["10.20.30", "10.20", "latest"]


def test_changelog_notes_extracts_only_that_section():
    n = rt.changelog_notes(CHANGELOG, "2.1.0")
    assert n.startswith("Notes for 2.1.") and "### Added" in n and "Old notes" not in n and n.endswith("\n")
    assert rt.changelog_notes(CHANGELOG, "2.0.0") == "Old notes.\n"


@pytest.mark.parametrize("version", ["2.2.0", "2.1", "1.1.0"])
def test_changelog_requires_a_dated_heading(version):
    with pytest.raises(rt.ReleaseError, match="no section"):
        rt.changelog_notes(CHANGELOG, version)


def test_changelog_rejects_undated_or_empty_sections():
    with pytest.raises(rt.ReleaseError, match="no section"):
        rt.changelog_notes("## 2.1.0\n\ntext\n", "2.1.0")
    with pytest.raises(rt.ReleaseError, match="empty"):
        rt.changelog_notes("## 2.1.0 - 2026-01-01\n\n## 2.0.0 - 2025-01-01\n\nx\n", "2.1.0")
    assert rt.changelog_notes("## 2.1.0 - 2026-01-01\nlast section\n", "2.1.0") == "last section\n"


def test_real_changelog_has_notes_for_the_current_and_previous_release():
    text = (ROOT / "CHANGELOG.md").read_text()
    for v in ("2.1.0", "2.0.0"):
        assert rt.changelog_notes(text, v).strip()


def never(_):
    return False


def test_guard_ok(tmp_path):
    assert rt.guard(repo(tmp_path), CHART.format(v="2.0.0", a="2.0.0"), never) == []


def test_guard_skips_when_version_unchanged(tmp_path):
    r = repo(tmp_path, changelog="# nothing\n")
    assert rt.guard(r, CHART.format(v="2.1.0", a="2.1.0"), lambda t: True) == []


@pytest.mark.parametrize("kwargs,fragment", [
    ({"app": "2.0.0"}, "must be equal"),
    ({"changelog": "## 2.1.0\n\nundated\n"}, "no section"),
    ({"deploy": f"image: {rt.IMAGE}:2.0.0\n"}, "deploy/deployment.yaml references"),
    ({"readme": f"docker run {rt.IMAGE}:2.0.0\n"}, "README.md references"),
    ({"readme": "no example\n"}, "README.md has no"),
    ({"version": "2.1", "app": "2.1"}, "MAJOR.MINOR.PATCH"),
])
def test_guard_problems(tmp_path, kwargs, fragment):
    problems = rt.guard(repo(tmp_path, **kwargs), CHART.format(v="2.0.0", a="2.0.0"), never)
    assert any(fragment in p for p in problems), problems


def test_guard_fails_when_the_tag_exists(tmp_path):
    seen = []
    problems = rt.guard(repo(tmp_path), None, lambda t: seen.append(t) or True)
    assert seen == ["v2.1.0"] and any("already exists" in p for p in problems)


def test_guard_reports_every_problem_at_once(tmp_path):
    problems = rt.guard(repo(tmp_path, app="2.0.0", changelog="x\n", readme="x\n"), None, lambda t: True)
    assert len(problems) >= 4


def test_guard_passes_for_the_real_repository_when_tag_absent():
    assert rt.guard(ROOT, None, never) == []


def run(*args, cwd=ROOT):
    return subprocess.run(["python3", str(ROOT / "scripts/release_tools.py"), *args],  # noqa: S603, S607
                          capture_output=True, text=True, cwd=cwd)


def test_cli(tmp_path):
    r = repo(tmp_path)
    ok = run("--root", str(r), "version")
    assert ok.returncode == 0 and ok.stdout == "2.1.0\n"
    assert run("--root", str(r), "tags").stdout.split() == ["2.1.0", "2.1", "latest"]
    out = tmp_path / "notes.md"
    assert run("--root", str(r), "notes", "--out", str(out)).returncode == 0 and "Notes for 2.1." in out.read_text()
    (r / "CHANGELOG.md").write_text("nothing\n")
    bad = run("--root", str(r), "notes")
    assert bad.returncode == 1 and bad.stderr.startswith("::error::CHANGELOG.md has no section")


@pytest.mark.skipif(shutil.which("git") is None, reason="git missing")
def test_git_tag_exists_against_a_local_remote(tmp_path):
    def git(*a, cwd):
        subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)  # noqa: S603, S607
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    git("init", "--bare", str(remote), cwd=tmp_path)
    git("init", str(work), cwd=tmp_path)
    git("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
        "commit", "--allow-empty", "-m", "x", cwd=work)
    git("remote", "add", "origin", str(remote), cwd=work)
    git("-c", "tag.gpgsign=false", "tag", "v1.0.0", cwd=work)
    git("push", "origin", "v1.0.0", cwd=work)
    old = rt.ROOT
    rt.ROOT = work
    try:
        assert rt.git_tag_exists("v1.0.0") is True
        assert rt.git_tag_exists("v9.9.9") is False
        with pytest.raises(rt.ReleaseError):
            rt.git_tag_exists("v1.0.0", remote="nowhere")
    finally:
        rt.ROOT = old
