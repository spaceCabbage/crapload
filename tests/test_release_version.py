"""Tests for pure-stdlib SemVer release calculator and version file synchronizer."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "ops" / "release_version.py"
_SPEC = importlib.util.spec_from_file_location("release_version", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = importlib.util.module_from_spec(_SPEC)
sys.modules["release_version"] = _MODULE
_SPEC.loader.exec_module(_MODULE)

bump_version = _MODULE.bump_version
detect_bump = _MODULE.detect_bump
parse_semver = _MODULE.parse_semver
sync_version_files = _MODULE.sync_version_files


def test_parse_and_bump_semver() -> None:
    assert parse_semver("0.1.0") == (0, 1, 0)
    assert parse_semver("v1.2.3") == (1, 2, 3)
    with pytest.raises(ValueError):
        parse_semver("0.1.0-alpha")

    assert bump_version("0.1.0", "patch") == "0.1.1"
    assert bump_version("0.1.9", "minor") == "0.2.0"
    assert bump_version("0.2.5", "major") == "1.0.0"
    with pytest.raises(ValueError):
        bump_version("0.1.0", "invalid")


def test_detect_bump_from_conventional_commits() -> None:
    assert detect_bump(["fix(orm): quote table alias", "docs(repo): update readme"]) == "patch"
    assert detect_bump(["fix(http): header case", "feat(di): add Depends scopes"]) == "minor"
    assert detect_bump(["feat(core)!: drop legacy sync API", "fix(ws): reconnect"]) == "major"
    assert (
        detect_bump(
            [
                "refactor(orm): simplify queryset\n\nBREAKING CHANGE: requires Python 3.13+",
                "feat(ai): stream chunks",
            ]
        )
        == "major"
    )
    assert detect_bump(["chore(ci): tidy workflow\n\nBREAKING-CHANGE: removed old flag"]) == "major"


def test_sync_version_files_updates_only_project_versions(tmp_path: Path) -> None:
    (tmp_path / "packages/crapload/src/crapload").mkdir(parents=True)
    (tmp_path / "packages/crapload-client").mkdir(parents=True)
    (tmp_path / "starter/client").mkdir(parents=True)
    (tmp_path / "site/client").mkdir(parents=True)

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "crapload"\nversion = "0.1.0"\ndependencies = ["wsproto==1.3.2"]\n',
        encoding="utf-8",
    )
    (tmp_path / "starter/pyproject.toml").write_text(
        '[project]\nname = "crapload-starter"\nversion = "0.1.0"\n'
        'dependencies = [\n  "crapload>=0.1.0",\n]\n',
        encoding="utf-8",
    )
    (tmp_path / "packages/crapload/src/crapload/version.py").write_text(
        '"""Version."""\n\nVERSION = "0.1.0"\n',
        encoding="utf-8",
    )
    for rel in (
        "packages/crapload-client/package.json",
        "starter/client/package.json",
        "site/client/package.json",
    ):
        (tmp_path / rel).write_text(
            json.dumps({"name": rel, "version": "0.1.0"}, indent=2) + "\n",
            encoding="utf-8",
        )
    (tmp_path / "starter/VERSION").write_text("0.1.0\n", encoding="utf-8")

    changed = sync_version_files(tmp_path, "0.2.0")
    assert len(changed) == 7

    assert 'version = "0.2.0"' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    starter_toml = (tmp_path / "starter/pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "0.2.0"' in starter_toml
    assert '"crapload>=0.1.0"' in starter_toml

    assert 'VERSION = "0.2.0"' in (
        tmp_path / "packages/crapload/src/crapload/version.py"
    ).read_text(encoding="utf-8")
    for rel in (
        "packages/crapload-client/package.json",
        "starter/client/package.json",
        "site/client/package.json",
    ):
        assert json.loads((tmp_path / rel).read_text(encoding="utf-8"))["version"] == "0.2.0"
    assert (tmp_path / "starter/VERSION").read_text(encoding="utf-8") == "0.2.0\n"
