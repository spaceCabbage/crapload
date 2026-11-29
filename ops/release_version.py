#!/usr/bin/env python3
"""Pure-stdlib SemVer calculator and version-file synchronizer for Crapload releases."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

_SEMVER_RE = re.compile(r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_BREAKING_SUBJECT_RE = re.compile(r"^[a-z]+(\([^)]+\))?!:")
_FEAT_SUBJECT_RE = re.compile(r"^feat(\([^)]+\))?:")
_RELEASE_COMMIT_PREFIX = "chore(release):"


def parse_semver(version: str) -> tuple[int, int, int]:
    """Parse ``X.Y.Z`` (or ``vX.Y.Z``) into integer ``(major, minor, patch)``."""
    match = _SEMVER_RE.match(version.strip())
    if match is None:
        raise ValueError(f"Invalid SemVer string: {version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def detect_bump(commit_messages: list[str]) -> str:
    """Determine SemVer bump level (``major``, ``minor``, or ``patch``) from Conventional Commits."""
    bump = "patch"
    for message in commit_messages:
        text = message.strip()
        if not text:
            continue
        lines = text.splitlines()
        subject = lines[0].strip()
        body = "\n".join(lines[1:])
        if (
            _BREAKING_SUBJECT_RE.match(subject)
            or "BREAKING CHANGE:" in body
            or "BREAKING-CHANGE:" in body
        ):
            return "major"
        if _FEAT_SUBJECT_RE.match(subject):
            bump = "minor"
    return bump


def bump_version(current: str, bump: str) -> str:
    """Increment ``current`` SemVer string by ``patch``, ``minor``, or ``major``."""
    major, minor, patch = parse_semver(current)
    if bump == "major":
        return f"{major + 1}.0.0"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    if bump == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise ValueError(f"Unsupported bump level: {bump!r}")


def _update_pyproject_version(path: Path, new_version: str) -> None:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    in_project = False
    updated = False
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_project = stripped == "[project]"
        elif in_project and not updated and re.match(r'^version\s*=\s*"[^"]*"', stripped):
            newline = "\n" if line.endswith("\n") else ""
            line = (
                re.sub(
                    r'^(version\s*=\s*)"[^"]*"',
                    rf'\g<1>"{new_version}"',
                    line.rstrip("\r\n"),
                )
                + newline
            )
            updated = True
        out.append(line)
    if not updated:
        raise ValueError(f"Could not find [project] version in {path}")
    path.write_text("".join(out), encoding="utf-8")


def _update_package_json_version(path: Path, new_version: str) -> None:
    text = path.read_text(encoding="utf-8")
    new_text, count = re.subn(
        r'^(\s*"version"\s*:\s*)"[^"]*"',
        rf'\g<1>"{new_version}"',
        text,
        count=1,
        flags=re.MULTILINE,
    )
    if count != 1:
        raise ValueError(f"Could not find package.json version in {path}")
    path.write_text(new_text, encoding="utf-8")


def sync_version_files(root: Path, new_version: str) -> list[Path]:
    """Synchronize ``new_version`` across all framework, starter, and client manifests."""
    parse_semver(new_version)
    changed: list[Path] = []

    for rel in ("pyproject.toml", "starter/pyproject.toml"):
        path = root / rel
        _update_pyproject_version(path, new_version)
        changed.append(path)

    version_py = root / "packages/crapload/src/crapload/version.py"
    py_text = version_py.read_text(encoding="utf-8")
    new_py_text, count = re.subn(
        r'^(VERSION\s*=\s*)"[^"]*"',
        rf'\g<1>"{new_version}"',
        py_text,
        count=1,
        flags=re.MULTILINE,
    )
    if count != 1:
        raise ValueError(f"Could not find VERSION assignment in {version_py}")
    version_py.write_text(new_py_text, encoding="utf-8")
    changed.append(version_py)

    for rel in (
        "packages/crapload-client/package.json",
        "starter/client/package.json",
        "site/client/package.json",
    ):
        path = root / rel
        _update_package_json_version(path, new_version)
        changed.append(path)

    starter_version = root / "starter/VERSION"
    starter_version.write_text(f"{new_version}\n", encoding="utf-8")
    changed.append(starter_version)

    return changed


def _read_pyproject_version(root: Path) -> str:
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    in_project = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_project = stripped == "[project]"
        elif in_project:
            match = re.match(r'^version\s*=\s*"([^"]+)"', stripped)
            if match is not None:
                return match.group(1)
    raise ValueError("Could not read [project] version from pyproject.toml")


def _latest_git_tag(root: Path) -> str | None:
    proc = subprocess.run(
        ["git", "tag", "--list", "v*", "--sort=-v:refname"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        tag = line.strip()
        if _SEMVER_RE.match(tag):
            return tag
    return None


def _commits_since(root: Path, tag: str | None) -> list[str]:
    rev_range = f"{tag}..HEAD" if tag else "HEAD"
    proc = subprocess.run(
        ["git", "log", rev_range, "--format=%s%n%b%x1e"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    commits: list[str] = []
    for entry in proc.stdout.split("\x1e"):
        cleaned = entry.strip()
        if not cleaned:
            continue
        subject = cleaned.splitlines()[0].strip()
        if subject.startswith(_RELEASE_COMMIT_PREFIX):
            continue
        commits.append(cleaned)
    return commits


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for planning and applying Crapload SemVer releases."""
    parser = argparse.ArgumentParser(description="Compute and sync Crapload release versions.")
    parser.add_argument(
        "--bump",
        choices=("auto", "patch", "minor", "major"),
        default="auto",
        help="Explicit SemVer bump level or 'auto' from Conventional Commits.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write the computed version to all versioned files.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable release plan JSON.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path("."),
        help="Repository root directory (defaults to current working directory).",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()

    last_tag = _latest_git_tag(root)
    previous = last_tag.lstrip("v") if last_tag else _read_pyproject_version(root)
    commits = _commits_since(root, last_tag)
    should_release = bool(commits) or args.bump != "auto"
    effective_bump = detect_bump(commits) if args.bump == "auto" else args.bump
    next_version = bump_version(previous, effective_bump) if should_release else previous
    tag = f"v{next_version}"

    if args.apply and should_release:
        sync_version_files(root, next_version)

    payload = {
        "previous": previous,
        "bump": effective_bump,
        "version": next_version,
        "tag": tag,
        "commits": len(commits),
        "should_release": should_release,
    }
    if args.json:
        print(json.dumps(payload))
    else:
        status = "release" if should_release else "no-op"
        print(
            f"[{status}] {previous} -> {tag} ({effective_bump}, {len(commits)} commits since {last_tag or 'initial'})"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
