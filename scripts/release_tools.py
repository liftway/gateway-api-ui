#!/usr/bin/env python3
"""Release helpers used by the release workflow and the pre-merge guard (stdlib only).

    release_tools.py version              print the chart version (checks it equals appVersion)
    release_tools.py tags                 print the image tags for the version, one per line
    release_tools.py notes [--out FILE]   print the CHANGELOG section of the version
    release_tools.py guard --base FILE    pre-merge checks, only when the PR changes `version`

Exit status is non-zero with a message on stderr when a check fails.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHART = "charts/gateway-api-ui/Chart.yaml"
CHANGELOG = "CHANGELOG.md"
IMAGE = "ghcr.io/liftway/gateway-api-ui"
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


class ReleaseError(Exception):
    pass


def read_chart_versions(text: str) -> tuple[str, str]:
    """(version, appVersion) from the text of a Chart.yaml (top-level keys only)."""
    def field(name: str) -> str:
        m = re.search(rf'^{name}:\s*["\']?([^"\'\s#]+)["\']?\s*(?:#.*)?$', text, re.MULTILINE)
        if not m:
            raise ReleaseError(f"Chart.yaml has no `{name}`")
        return m.group(1)
    return field("version"), field("appVersion")


def chart_version(text: str) -> str:
    version, app_version = read_chart_versions(text)
    if version != app_version:
        raise ReleaseError(f"Chart.yaml version ({version}) and appVersion ({app_version}) must be equal")
    if not SEMVER.match(version):
        raise ReleaseError(f"version {version!r} is not MAJOR.MINOR.PATCH")
    return version


def image_tags(version: str) -> list[str]:
    major, minor, _ = version.split(".")
    return [version, f"{major}.{minor}", "latest"]


def changelog_notes(text: str, version: str) -> str:
    """Body of the `## <version> - YYYY-MM-DD` section (without the heading)."""
    heading = re.compile(rf"^## {re.escape(version)} - \d{{4}}-\d{{2}}-\d{{2}}[ \t]*$", re.MULTILINE)
    m = heading.search(text)
    if not m:
        raise ReleaseError(
            f"CHANGELOG.md has no section `## {version} - YYYY-MM-DD`. Add the dated heading "
            "(and notes) before releasing.")
    rest = text[m.end():]
    nxt = re.search(r"^## ", rest, re.MULTILINE)
    body = (rest[: nxt.start()] if nxt else rest).strip()
    if not body:
        raise ReleaseError(f"the CHANGELOG.md section for {version} is empty")
    return body + "\n"


def image_references(text: str) -> list[str]:
    return re.findall(rf"{re.escape(IMAGE)}:(\d+\.\d+\.\d+)", text)


def git_tag_exists(tag: str, remote: str = "origin") -> bool:
    """True if `refs/tags/<tag>` exists on the remote (read-only network call)."""
    proc = subprocess.run(  # noqa: S603
        ["git", "ls-remote", "--exit-code", "--tags", remote, f"refs/tags/{tag}"],  # noqa: S607
        capture_output=True, text=True, cwd=ROOT)
    if proc.returncode == 0:
        return True
    if proc.returncode == 2:  # no matching ref
        return False
    raise ReleaseError(f"cannot query tags on {remote}: {proc.stderr.strip()}")


def guard(root: Path, base_chart: str | None, tag_exists: Callable[[str], bool]) -> list[str]:
    """Pre-merge checks. Returns the list of problems (empty when fine or nothing to do)."""
    chart_text = (root / CHART).read_text()
    version, app_version = read_chart_versions(chart_text)
    if base_chart is not None and read_chart_versions(base_chart)[0] == version:
        return []  # the pull request does not change the version: nothing to release
    problems: list[str] = []
    if version != app_version:
        problems.append(f"version ({version}) and appVersion ({app_version}) must be equal")
    if not SEMVER.match(version):
        problems.append(f"version {version!r} is not MAJOR.MINOR.PATCH")
    try:
        changelog_notes((root / CHANGELOG).read_text(), version)
    except ReleaseError as exc:
        problems.append(str(exc))
    for rel in ("deploy/deployment.yaml", "README.md"):
        refs = image_references((root / rel).read_text())
        if not refs:
            problems.append(f"{rel} has no {IMAGE}:<version> reference")
        problems += [f"{rel} references {IMAGE}:{r}, expected {version}" for r in sorted(set(refs)) if r != version]
    if tag_exists(f"v{version}"):
        problems.append(f"the tag v{version} already exists: this version was already released; bump the version")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("version")
    sub.add_parser("tags")
    n = sub.add_parser("notes")
    n.add_argument("--out", type=Path)
    g = sub.add_parser("guard")
    g.add_argument("--base", type=Path, help="Chart.yaml of the base branch")
    args = ap.parse_args(argv)
    try:
        if args.cmd in ("version", "tags", "notes"):
            version = chart_version((args.root / CHART).read_text())
            if args.cmd == "version":
                print(version)
            elif args.cmd == "tags":
                print("\n".join(image_tags(version)))
            else:
                notes = changelog_notes((args.root / CHANGELOG).read_text(), version)
                if args.out:
                    args.out.write_text(notes)
                else:
                    sys.stdout.write(notes)
        else:
            base = args.base.read_text() if args.base else None
            problems = guard(args.root, base, git_tag_exists)
            if problems:
                for p in problems:
                    print(f"::error::{p}", file=sys.stderr)
                return 1
            print("release guard: ok")
    except ReleaseError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
