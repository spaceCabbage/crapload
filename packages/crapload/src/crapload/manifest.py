"""One-call deterministic AI-native application manifest generator."""

from __future__ import annotations

import ast
import contextlib
from pathlib import Path
from typing import Any

from crapload.admin import admin_site
from crapload.config import Settings
from crapload.migrate.schema import introspect_models


def _scan_service_functions(root: Path) -> dict[str, list[dict[str, Any]]]:
    files: list[Path] = []
    server_svc = root / "server" / "services.py"
    if server_svc.is_file():
        files.append(server_svc)
    apps_dir = root / "server" / "apps"
    if apps_dir.is_dir():
        for entry in sorted(apps_dir.iterdir()):
            cand = entry / "services.py"
            if entry.is_dir() and cand.is_file():
                files.append(cand)

    services: dict[str, list[dict[str, Any]]] = {}
    for file_path in files:
        rel = file_path.relative_to(root).as_posix()
        try:
            tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=rel)
        except SyntaxError:
            continue
        items: list[dict[str, Any]] = []
        for node in tree.body:
            if isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef)
            ) and not node.name.startswith("_"):
                args = [
                    arg.arg
                    for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
                ]
                doc = (
                    (ast.get_docstring(node) or "").splitlines()[0]
                    if ast.get_docstring(node)
                    else ""
                )
                items.append(
                    {
                        "name": node.name,
                        "async": isinstance(node, ast.AsyncFunctionDef),
                        "args": args,
                        "doc": doc,
                        "line": node.lineno,
                    }
                )
        services[rel] = items
    return services


def _discover_vue_pages(root: Path) -> list[str]:
    pages_dir = root / "client" / "src" / "pages"
    if not pages_dir.is_dir():
        return []
    return sorted(
        p.relative_to(pages_dir).with_suffix("").as_posix() for p in pages_dir.rglob("*.vue")
    )


def collect_app_manifest(
    app_spec: str | None = None,
    *,
    project_dir: Path | str = ".",
) -> dict[str, Any]:
    """Assemble a concise single-call JSON map of models, routes, services, admin, and UI pages."""
    root = Path(project_dir).resolve()
    settings = Settings.from_env(base_dir=root)
    routes_list: list[dict[str, Any]] = []

    from crapload.cli import CLIError, _discover_app

    with contextlib.suppress(CLIError):
        app, discovered_settings = _discover_app(app_spec, project_dir=root)
        settings = discovered_settings
        routes_list = app.router.list_routes()

    schema = introspect_models().to_dict()
    admin_models = [
        {
            "slug": ma.slug,
            "model": ma.model.__name__,
            "list_display": list(ma.list_display),
            "search_fields": list(ma.search_fields),
        }
        for ma in admin_site.registered_models()
    ]

    return {
        "project": {
            "name": settings.project_name,
            "version": settings.version,
            "environment": settings.environment,
            "ai_provider": settings.ai_provider,
            "deploy_target": settings.deploy_target,
            "enabled_modules": list(settings.enabled_modules),
        },
        "models": schema.get("tables", {}),
        "routes": routes_list,
        "services": _scan_service_functions(root),
        "admin_models": admin_models,
        "pages": _discover_vue_pages(root),
    }


__all__ = ["collect_app_manifest"]
