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
        "stripe",
        "openai",
        "anthropic",
        "boto3",
        "botocore",
        "requests",
        "aiohttp",
        "celery",
        "jinja2",
    }
)

_FORBIDDEN_LAYER_IMPORTS: dict[str, frozenset[str]] = {
    "version": frozenset(
        {
            "utils",
            "config",
            "logging",
            "signals",
            "modules",
            "db",
            "redis",
            "orm",
            "http",
            "cbv",
            "di",
        }
    ),
    "utils": frozenset(
        {
            "config",
            "logging",
            "signals",
            "modules",
            "db",
            "redis",
            "orm",
            "http",
            "cbv",
            "di",
            "swarm",
            "cache",
            "seo",
            "analytics",
            "manifest",
        }
    ),
    "config": frozenset(
        {
            "logging",
            "signals",
            "modules",
            "db",
            "redis",
            "orm",
            "http",
            "cbv",
            "di",
            "swarm",
            "cache",
            "seo",
            "analytics",
            "manifest",
        }
    ),
    "logging": frozenset(
        {"db", "redis", "orm", "http", "cbv", "di", "swarm", "cache", "seo", "analytics"}
    ),
    "signals": frozenset(
        {"db", "redis", "orm", "http", "cbv", "di", "swarm", "cache", "seo", "analytics"}
    ),
    "modules": frozenset({"orm", "http", "cbv", "di", "swarm", "cache", "seo", "analytics"}),
    "db": frozenset(
        {
            "orm",
            "migrate",
            "rbac",
            "http",
            "cbv",
            "di",
            "admin",
            "billing",
            "swarm",
            "cache",
            "seo",
            "analytics",
        }
    ),
    "redis": frozenset(
        {
            "orm",
            "migrate",
            "rbac",
            "http",
            "cbv",
            "di",
            "admin",
            "billing",
            "swarm",
            "cache",
            "seo",
            "analytics",
        }
    ),
    "orm": frozenset(
        {
            "migrate",
            "rbac",
            "http",
            "cbv",
            "di",
            "admin",
            "billing",
            "swarm",
            "cache",
            "seo",
            "bugs",
        }
    ),
    "swarm": frozenset({"orm", "migrate", "rbac", "http", "cbv", "admin", "billing", "bugs"}),
    "cache": frozenset({"orm", "migrate", "rbac", "http", "cbv", "admin", "billing", "bugs"}),
    "seo": frozenset({"admin", "billing", "bugs"}),
    "bugs": frozenset({"admin", "billing", "swarm"}),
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
    """Verify strict 6-dep discipline and core acyclic layer ordering via stdlib ``ast``."""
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

            if top_mod in {"psycopg", "psycopg_pool"} and rel_posix != "db/pool.py":
                violations.append(
                    f"{rel_posix}:{lineno}: '{top_mod}' may only be imported inside db/pool.py"
                )
            if top_mod == "cryptography" and rel_posix not in {
                "utils/crypto.py",
                "auth/passkeys.py",
                "pwa/push.py",
            }:
                violations.append(
                    f"{rel_posix}:{lineno}: 'cryptography' may only be imported inside utils/crypto.py, auth/passkeys.py, or pwa/push.py"
                )
            if top_mod == "httpx" and top_layer in {
                "version",
                "utils",
                "config",
                "logging",
                "signals",
                "modules",
                "db",
                "redis",
                "orm",
                "migrate",
            }:
                violations.append(
                    f"{rel_posix}:{lineno}: 'httpx' must not be imported in core layer {top_layer!r}"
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


_DIRECT_WRITE_CALLS = frozenset({"create", "update", "delete", "execute", "fetchone", "fetchall"})


def check_skinny_views(server_root: Path | str) -> list[str]:
    """Flag direct ORM writes or raw DB SQL calls inside ``views.py`` (use ``services.py``)."""
    root = Path(server_root).resolve()
    if not root.is_dir():
        return []
    violations: list[str] = []
    for view_file in sorted(root.rglob("views.py")):
        rel_posix = view_file.relative_to(root).as_posix()
        try:
            tree = ast.parse(view_file.read_text(encoding="utf-8"), filename=rel_posix)
        except SyntaxError as exc:
            violations.append(f"{rel_posix}:{exc.lineno}: syntax error ({exc.msg})")
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in _DIRECT_WRITE_CALLS:
                # Match *.objects.<create|update|delete>(...) or <db|pool>.<execute|...>(...)
                owner = func.value
                is_objects_write = isinstance(owner, ast.Attribute) and owner.attr == "objects"
                is_raw_db = isinstance(owner, ast.Name) and owner.id in {"db", "pool"}
                if is_objects_write or is_raw_db:
                    violations.append(
                        f"{rel_posix}:{node.lineno}: direct data mutation '{func.attr}()' in "
                        "views.py; move business logic into services.py"
                    )
    return violations


__all__ = [
    "BANNED_THIRD_PARTY_MODULES",
    "check_app_slice_boundaries",
    "check_framework_layer_boundaries",
    "check_skinny_views",
]
