"""Pure-stdlib AST import-boundary and dependency-diet architecture linters."""

from __future__ import annotations

import ast
from pathlib import Path

BANNED_THIRD_PARTY_MODULES: frozenset[str] = frozenset(
    {
        "django",
        "pydantic",
        "starlette",
        "fastapi",
        "redis",
        "valkey",
        "loguru",
        "dotenv",
        "sqlalchemy",
        "psycopg_pool",
        "stripe",
        "openai",
        "anthropic",
        "boto3",
        "botocore",
        "requests",
        "httpx",
        "aiohttp",
        "celery",
        "jinja2",
    }
)

_FORBIDDEN_LAYER_IMPORTS: dict[str, frozenset[str]] = {
    "version": frozenset(
        {"utils", "config", "logging", "signals", "modules", "db", "redis", "orm", "http", "cbv"}
    ),
    "utils": frozenset(
        {"config", "logging", "signals", "modules", "db", "redis", "orm", "http", "cbv", "swarm"}
    ),
    "config": frozenset(
        {"logging", "signals", "modules", "db", "redis", "orm", "http", "cbv", "swarm"}
    ),
    "logging": frozenset({"db", "redis", "orm", "http", "cbv", "swarm"}),
    "signals": frozenset({"db", "redis", "orm", "http", "cbv", "swarm"}),
    "modules": frozenset({"orm", "http", "cbv", "swarm"}),
    "db": frozenset({"orm", "migrate", "rbac", "http", "cbv", "admin", "billing", "swarm"}),
    "redis": frozenset({"orm", "migrate", "rbac", "http", "cbv", "admin", "billing", "swarm"}),
    "orm": frozenset({"migrate", "rbac", "http", "cbv", "admin", "billing", "swarm"}),
    "swarm": frozenset({"orm", "migrate", "rbac", "http", "cbv", "admin", "billing"}),
}

_PRIVATE_SLICE_SUBMODULES: frozenset[str] = frozenset({"views", "routes", "admin", "models"})


def _is_type_checking_guard(node: ast.AST) -> bool:
    if isinstance(node, ast.If):
        test = node.test
        if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
            return True
        if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
            return True
    return False


def _collect_runtime_imports(tree: ast.AST, parent_is_tc: bool = False) -> list[tuple[int, str]]:
    """Collect ``(lineno, module_name)`` pairs excluding ``if TYPE_CHECKING:`` blocks."""
    found: list[tuple[int, str]] = []
    if isinstance(tree, ast.Import):
        if not parent_is_tc:
            for alias in tree.names:
                found.append((tree.lineno, alias.name))
        return found
    if isinstance(tree, ast.ImportFrom):
        if not parent_is_tc and tree.module:
            found.append((tree.lineno, tree.module))
        return found

    for child in ast.iter_child_nodes(tree):
        child_tc = parent_is_tc or _is_type_checking_guard(child)
        found.extend(_collect_runtime_imports(child, child_tc))
    return found


def check_framework_layer_boundaries(pkg_root: Path | str) -> list[str]:
    """Verify strict 3-dep discipline and core acyclic layer ordering via stdlib ``ast``."""
    root = Path(pkg_root).resolve()
    violations: list[str] = []
    if not root.is_dir():
        return [f"Framework package root does not exist: {root}"]

    for py_file in sorted(root.rglob("*.py")):
        rel = py_file.relative_to(root)
        rel_posix = rel.as_posix()
        top_layer = rel.parts[0].removesuffix(".py")

        try:
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=rel_posix)
        except SyntaxError as exc:
            violations.append(f"{rel_posix}:{exc.lineno}: syntax error ({exc.msg})")
            continue

        for lineno, mod in _collect_runtime_imports(tree):
            top_mod = mod.split(".", 1)[0]

            if top_mod in BANNED_THIRD_PARTY_MODULES:
                violations.append(
                    f"{rel_posix}:{lineno}: banned third-party import {mod!r} violates stdlib-only core"
                )

            if top_mod == "psycopg" and rel_posix != "db/pool.py":
                violations.append(
                    f"{rel_posix}:{lineno}: 'psycopg' may only be imported inside db/pool.py"
                )
            if top_mod == "uvicorn" and not (
                rel_posix in {"cli.py", "cli/__init__.py"} or rel.parts[0] == "http"
            ):
                violations.append(
                    f"{rel_posix}:{lineno}: 'uvicorn' may only be imported inside cli/http"
                )
            if top_mod == "wsproto" and rel.parts[0] != "ws":
                violations.append(
                    f"{rel_posix}:{lineno}: 'wsproto' may only be imported inside ws/"
                )

            if top_mod == "crapload":
                parts = mod.split(".")
                if len(parts) >= 2:
                    target_layer = parts[1]
                    forbidden = _FORBIDDEN_LAYER_IMPORTS.get(top_layer, frozenset())
                    if target_layer in forbidden:
                        violations.append(
                            f"{rel_posix}:{lineno}: layer {top_layer!r} must not import {mod!r}"
                        )

    return violations


def check_app_slice_boundaries(apps_root: Path | str) -> list[str]:
    """Ensure vertical-slice apps only cross-import public APIs, schemas, or ``services``."""
    root = Path(apps_root).resolve()
    violations: list[str] = []
    if not root.is_dir():
        return []

    slice_dirs = {p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("_")}
    for slice_name in sorted(slice_dirs):
        slice_dir = root / slice_name
        for py_file in sorted(slice_dir.rglob("*.py")):
            rel_posix = py_file.relative_to(root).as_posix()
            try:
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel_posix)
            except SyntaxError as exc:
                violations.append(f"{rel_posix}:{exc.lineno}: syntax error ({exc.msg})")
                continue

            for lineno, mod in _collect_runtime_imports(tree):
                parts = mod.split(".")
                target_slice: str | None = None
                submodule: str | None = None

                # Matches server.apps.<other_slice>.<submod> or apps.<other_slice>.<submod>
                for marker in ("apps",):
                    if marker in parts:
                        idx = parts.index(marker)
                        if idx + 2 < len(parts):
                            target_slice = parts[idx + 1]
                            submodule = parts[idx + 2]
                        break

                if (
                    target_slice
                    and target_slice != slice_name
                    and target_slice in slice_dirs
                    and submodule in _PRIVATE_SLICE_SUBMODULES
                ):
                    violations.append(
                        f"{rel_posix}:{lineno}: slice {slice_name!r} must not import private "
                        f"module {mod!r}; import from '{target_slice}.services' or "
                        f"'{target_slice}.schemas' instead"
                    )

    return violations


__all__ = [
    "BANNED_THIRD_PARTY_MODULES",
    "check_app_slice_boundaries",
    "check_framework_layer_boundaries",
]
