"""Pure-stdlib Crapload CLI entrypoint (Phase 1 stub ready for Phase 5 expansion)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sys
from collections.abc import Sequence
from typing import Any

from crapload.config import ConfigError, Settings
from crapload.version import VERSION


def _run_doctor() -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    ok = True

    py_ok = sys.version_info >= (3, 13)
    if not py_ok:
        ok = False
    checks.append(
        {
            "name": "python",
            "status": "ok" if py_ok else "error",
            "detail": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "required": True,
        }
    )

    for pkg in ("psycopg", "uvicorn", "wsproto"):
        found = importlib.util.find_spec(pkg) is not None
        if not found:
            ok = False
        checks.append(
            {
                "name": f"package:{pkg}",
                "status": "ok" if found else "error",
                "detail": "installed" if found else "missing",
                "required": True,
            }
        )

    try:
        settings = Settings.from_env()
        settings.validate()
        checks.append(
            {
                "name": "settings",
                "status": "ok",
                "detail": f"env={settings.environment} debug={settings.debug}",
                "required": True,
            }
        )
    except ConfigError as exc:
        ok = False
        checks.append(
            {
                "name": "settings",
                "status": "error",
                "detail": str(exc),
                "required": True,
            }
        )

    for tool in ("git", "uv", "docker", "bun"):
        found_path = shutil.which(tool)
        checks.append(
            {
                "name": f"tool:{tool}",
                "status": "ok" if found_path else "warn",
                "detail": found_path or "not found",
                "required": False,
            }
        )

    return {
        "ok": ok,
        "version": VERSION,
        "python": sys.version.split()[0],
        "checks": checks,
    }


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="crapload",
        description="Crapload fullstack framework CLI",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"crapload {VERSION}",
    )

    subparsers = parser.add_subparsers(dest="command")
    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Check Python runtime, framework dependencies, and environment settings",
    )
    doctor_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Output machine-readable JSON report",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit code."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "doctor":
        report = _run_doctor()
        if args.as_json:
            print(json.dumps(report, indent=2))
        else:
            print(f"crapload {report['version']} (python {report['python']})")
            for check in report["checks"]:
                marker = {"ok": "[OK]", "warn": "[WARN]", "error": "[FAIL]"}[check["status"]]
                print(f"  {marker:<6} {check['name']}: {check['detail']}")
        return 0 if report["ok"] else 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
