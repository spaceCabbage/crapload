"""Pure-stdlib Crapload CLI entrypoint."""

from __future__ import annotations

import argparse
import asyncio
import code
import contextlib
import getpass
import importlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from crapload.cbv.openapi import generate_openapi_spec
from crapload.config import ConfigError, Settings
from crapload.db.pool import DatabasePool
from crapload.docker import DockerError, DockerRunner
from crapload.migrate.diff import diff_schemas
from crapload.migrate.graph import MigrationConflictError, MigrationGraph
from crapload.migrate.runner import (
    check_schema_drift,
    makemigrations,
    migrate,
    rollback,
    showmigrations,
    sqlmigrate,
)
from crapload.migrate.schema import introspect_models, load_snapshot
from crapload.orm.models import ModelRegistry
from crapload.orm.queryset import set_default_db
from crapload.rbac.models import User
from crapload.scaffold import (
    ScaffoldError,
    parse_field_specs,
    scaffold_app,
    scaffold_project,
    scaffold_resource,
    upgrade_client_package,
)
from crapload.testing.architecture import (
    check_app_slice_boundaries,
    check_framework_layer_boundaries,
    check_skinny_views,
)
from crapload.testing.factories import Seeder, default_seeder_registry
from crapload.version import VERSION
from crapload.wire.codegen import generate_backend_ts

_PORT_LEAK_RE = re.compile(
    r"""^\s*-\s*["']?(?:0\.0\.0\.0:)?(?:\d+:)?(?:5432|6379)(?::(?:5432|6379))?["']?\s*$"""
)
_EXPLICIT_ZERO_PORT_RE = re.compile(r"0\.0\.0\.0:(?:5432|6379)\b")
_SECRET_LEAK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Stripe live secret key", re.compile(r"\bsk_live_[A-Za-z0-9]{12,}")),
    ("GitHub token", re.compile(r"\b(?:ghp|github_pat)_[A-Za-z0-9_]{16,}")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
)


class CLIError(RuntimeError):
    """Raised on user-facing CLI errors."""


def _ensure_cwd_on_syspath(project_dir: Path) -> None:
    resolved = str(project_dir.resolve())
    if resolved in sys.path:
        sys.path.remove(resolved)
    sys.path.insert(0, resolved)

    existing_server = sys.modules.get("server")
    if existing_server is not None:
        server_file = getattr(existing_server, "__file__", None)
        server_paths = [str(p) for p in getattr(existing_server, "__path__", [])]
        expected_dir = str((project_dir / "server").resolve())
        belongs_here = (
            server_file is not None and str(Path(server_file).resolve()).startswith(expected_dir)
        ) or any(str(Path(p).resolve()).startswith(expected_dir) for p in server_paths)
        if not belongs_here:
            for mod_name in list(sys.modules):
                if mod_name == "server" or mod_name.startswith("server."):
                    sys.modules.pop(mod_name, None)


def _import_object(target: str) -> Any:
    if ":" in target:
        mod_name, attr_name = target.split(":", 1)
    else:
        mod_name, attr_name = target, "app"
    module = importlib.import_module(mod_name)
    obj = getattr(module, attr_name, None)
    if callable(obj) and not hasattr(obj, "router"):
        obj = obj()
    return obj


def _discover_app(
    app_spec: str | None = None,
    *,
    project_dir: Path | str = ".",
) -> tuple[Any, Settings]:
    root = Path(project_dir).resolve()
    _ensure_cwd_on_syspath(root)
    settings = Settings.from_env(base_dir=root)

    candidates: list[str] = []
    if app_spec:
        candidates.append(app_spec)
    elif os.environ.get("CRAPLOAD_APP"):
        candidates.append(os.environ["CRAPLOAD_APP"])
    else:
        candidates.extend(["server.app:app", "app:app"])

    # Eagerly import server.models and server.apps.* models if present so ModelRegistry is populated.
    if (root / "server" / "models.py").is_file():
        with contextlib.suppress(Exception):
            importlib.import_module("server.models")
    apps_dir = root / "server" / "apps"
    if apps_dir.is_dir():
        for entry in sorted(apps_dir.iterdir()):
            if entry.is_dir() and (entry / "models.py").is_file():
                with contextlib.suppress(Exception):
                    importlib.import_module(f"server.apps.{entry.name}.models")

    last_exc: Exception | None = None
    for spec in candidates:
        mod_name = spec.split(":", 1)[0]
        try:
            if importlib.util.find_spec(mod_name) is None:
                continue
            app = _import_object(spec)
            if app is not None:
                return app, getattr(app, "settings", settings)
        except Exception as exc:
            last_exc = exc
            if app_spec:
                break

    if last_exc is not None:
        raise CLIError(f"Failed importing application ({candidates[0]}): {last_exc}") from last_exc
    raise CLIError(
        "Could not locate a Crapload application. Run inside a project directory or pass --app module:attr."
    )


def _check_compose_port_leaks(project_dir: Path) -> dict[str, Any]:
    checked_files: list[str] = []
    leaks: list[str] = []
    for name in (
        "docker-stack.yml",
        "docker-stack.dev.yml",
        "docker-compose.yml",
        "docker-compose.yaml",
        "compose.yml",
        "compose.yaml",
    ):
        compose_path = project_dir / name
        if not compose_path.is_file():
            continue
        checked_files.append(name)
        for idx, line in enumerate(compose_path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if _EXPLICIT_ZERO_PORT_RE.search(stripped) or _PORT_LEAK_RE.match(stripped):
                leaks.append(f"{name}:{idx}: {stripped}")
    if leaks:
        return {
            "name": "compose:ports",
            "status": "error",
            "detail": f"Unsafe DB/Redis port binding(s): {'; '.join(leaks)}",
            "required": True,
        }
    if checked_files:
        return {
            "name": "compose:ports",
            "status": "ok",
            "detail": f"{', '.join(checked_files)} bind DB/Redis privately",
            "required": True,
        }
    return {
        "name": "compose:ports",
        "status": "ok",
        "detail": "no compose or stack file in cwd",
        "required": False,
    }


def _check_agent_files(project_dir: Path) -> dict[str, Any]:
    oversized: list[str] = []
    checked = 0
    for rel in (
        "AGENTS.md",
        "packages/crapload/src/crapload/templates/AGENTS.md.tmpl",
    ):
        path = project_dir / rel
        if path.is_file():
            checked += 1
            size = path.stat().st_size
            if size >= 24000:
                oversized.append(f"{rel}={size}B")
    if oversized:
        return {
            "name": "agents:size",
            "status": "error",
            "detail": f"Exceeds 24000-byte limit: {', '.join(oversized)}",
            "required": True,
        }
    return {
        "name": "agents:size",
        "status": "ok",
        "detail": f"{checked} file(s) under 24KB" if checked else "none present",
        "required": False,
    }


def _check_git_hooks(project_dir: Path) -> dict[str, Any]:
    git_dir = project_dir / ".git"
    if not git_dir.exists():
        return {
            "name": "git:hooks",
            "status": "warn",
            "detail": "not a git repository",
            "required": False,
        }
    git_bin = shutil.which("git")
    if not git_bin:
        return {
            "name": "git:hooks",
            "status": "warn",
            "detail": "git binary not found",
            "required": False,
        }
    res = subprocess.run(
        [git_bin, "config", "--get", "core.hooksPath"],
        cwd=project_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    hooks_path = res.stdout.strip()
    if hooks_path:
        return {
            "name": "git:hooks",
            "status": "ok",
            "detail": f"core.hooksPath={hooks_path}",
            "required": False,
        }
    return {
        "name": "git:hooks",
        "status": "warn",
        "detail": "core.hooksPath not configured (run `git config core.hooksPath .githooks`)",
        "required": False,
    }


def _run_doctor(project_dir: Path | str = ".") -> dict[str, Any]:
    root = Path(project_dir).resolve()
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

    for pkg in ("psycopg", "psycopg_pool", "uvicorn", "wsproto", "cryptography", "httpx"):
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

    settings: Settings | None = None
    try:
        settings = Settings.from_env(base_dir=root)
        settings.validate()
        weak_secret = (
            settings.secret_key == "crapload-insecure-dev-key-change-me"
            or len(settings.secret_key.strip()) < 32
        )
        checks.append(
            {
                "name": "settings",
                "status": "ok",
                "detail": f"env={settings.environment} debug={settings.debug}",
                "required": True,
            }
        )
        checks.append(
            {
                "name": "secret_key",
                "status": "warn" if weak_secret else "ok",
                "detail": (
                    "dev/short key (ok in development only)"
                    if weak_secret
                    else "strong (>=32 chars)"
                ),
                "required": False,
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

    if settings is not None:
        estimated_conns = (
            max(1, settings.server_replicas)
            * max(1, settings.uvicorn_workers)
            * max(1, settings.database_pool_max)
        )
        checks.append(
            {
                "name": "swarm:db_pool_budget",
                "status": "warn" if estimated_conns > 80 else "ok",
                "detail": (
                    f"{estimated_conns} max DB connections ({settings.server_replicas}x"
                    f"{settings.uvicorn_workers}x{settings.database_pool_max}); "
                    + (
                        "exceeds 80 — lower DATABASE_POOL_MAX or add PgBouncer"
                        if estimated_conns > 80
                        else "within safe Postgres budget"
                    )
                ),
                "required": False,
            }
        )
        needs_shared_media = settings.server_replicas > 1 and (
            settings.media_backend.strip().lower() != "s3" or not settings.s3_bucket.strip()
        )
        checks.append(
            {
                "name": "swarm:media_storage",
                "status": "warn" if needs_shared_media else "ok",
                "detail": (
                    f"SERVER_REPLICAS={settings.server_replicas} without S3/R2 "
                    "(set MEDIA_BACKEND=s3 and S3_BUCKET for multi-node media)"
                    if needs_shared_media
                    else "single-replica local or S3/R2 shared media ready"
                ),
                "required": False,
            }
        )

    stack_present = (root / "docker-stack.yml").is_file() or (root / "docker-stack.yaml").is_file()
    checks.append(
        {
            "name": "swarm:stack_file",
            "status": "ok",
            "detail": "docker-stack.yml present" if stack_present else "not present in cwd",
            "required": False,
        }
    )

    compose_check = _check_compose_port_leaks(root)
    if compose_check["status"] == "error":
        ok = False
    checks.append(compose_check)

    agent_check = _check_agent_files(root)
    if agent_check["status"] == "error":
        ok = False
    checks.append(agent_check)

    pkg_dir = Path(__file__).resolve().parent
    fw_violations = check_framework_layer_boundaries(pkg_dir)
    if fw_violations:
        ok = False
    checks.append(
        {
            "name": "architecture:framework",
            "status": "error" if fw_violations else "ok",
            "detail": (
                f"{len(fw_violations)} boundary violation(s): {fw_violations[0]}"
                if fw_violations
                else "6-dep budget and core acyclic layers clean"
            ),
            "required": True,
        }
    )

    apps_dir = root / "server" / "apps"
    slice_violations = check_app_slice_boundaries(apps_dir) if apps_dir.is_dir() else []
    if slice_violations:
        ok = False
    checks.append(
        {
            "name": "architecture:slices",
            "status": "error" if slice_violations else "ok",
            "detail": (
                f"{len(slice_violations)} cross-slice violation(s): {slice_violations[0]}"
                if slice_violations
                else "vertical slices clean"
            ),
            "required": False,
        }
    )

    server_dir = root / "server"
    skinny_violations = check_skinny_views(server_dir) if server_dir.is_dir() else []
    checks.append(
        {
            "name": "architecture:skinny_views",
            "status": "warn" if skinny_violations else "ok",
            "detail": (
                f"{len(skinny_violations)} fat-view mutation(s): {skinny_violations[0]}"
                if skinny_violations
                else "views delegate cleanly to services"
            ),
            "required": False,
        }
    )

    secret_leaks: list[str] = []
    scan_root = server_dir if server_dir.is_dir() else None
    if scan_root is not None:
        for py_file in sorted(scan_root.rglob("*.py")):
            if py_file.name.startswith("test_"):
                continue
            rel_py = py_file.relative_to(root).as_posix()
            text = py_file.read_text(encoding="utf-8", errors="ignore")
            for label, pat in _SECRET_LEAK_PATTERNS:
                if pat.search(text):
                    secret_leaks.append(f"{rel_py} ({label})")
    if secret_leaks:
        ok = False
    checks.append(
        {
            "name": "security:hardcoded_secrets",
            "status": "error" if secret_leaks else "ok",
            "detail": (
                f"Detected hardcoded credential(s): {'; '.join(secret_leaks)}"
                if secret_leaks
                else "no hardcoded secrets found in server/"
            ),
            "required": True,
        }
    )

    stack_file = root / "docker-stack.yml"
    stack_issues: list[str] = []
    if stack_file.is_file():
        stack_txt = stack_file.read_text(encoding="utf-8")
        if "  server:" in stack_txt:
            srv_block = stack_txt.split("  server:", 1)[1].split("\n  worker:", 1)[0]
            if "cap_drop:" not in srv_block or "ALL" not in srv_block:
                stack_issues.append("server missing cap_drop: [ALL]")
            if "user:" not in srv_block:
                stack_issues.append("server missing non-root user")
            if "/var/run/docker.sock" in srv_block:
                stack_issues.append("server must never mount /var/run/docker.sock")
    checks.append(
        {
            "name": "security:stack_hardening",
            "status": "warn" if stack_issues else "ok",
            "detail": (
                "; ".join(stack_issues)
                if stack_issues
                else (
                    "server non-root, cap_drop=ALL, socket-free"
                    if stack_file.is_file()
                    else "no docker-stack.yml in cwd"
                )
            ),
            "required": False,
        }
    )

    checks.append(_check_git_hooks(root))

    for tool in ("git", "uv", "docker", "bun", "ruff"):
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


def _find_ops_script(name: str, project_dir: Path) -> Path:
    candidates = [
        project_dir / "ops" / name,
        Path(__file__).resolve().parent / "templates" / "ops" / name,
        Path(__file__).resolve().parents[4] / "ops" / name,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise CLIError(f"Ops script not found: ops/{name}")


def _exec_ops_script(script_name: str, extra_args: Sequence[str], project_dir: Path) -> int:
    script = _find_ops_script(script_name, project_dir)
    env = dict(os.environ)
    env.setdefault("APP_ROOT", str(project_dir))
    proc = subprocess.run(["bash", str(script), *extra_args], cwd=project_dir, env=env, check=False)
    return proc.returncode


def _resolve_migrations_dir(app_name: str | None, project_dir: Path) -> Path:
    if app_name:
        return project_dir / "server" / "apps" / app_name / "migrations"
    if (project_dir / "server" / "migrations").is_dir() or (project_dir / "server").is_dir():
        return project_dir / "server" / "migrations"
    return project_dir / "migrations"


def _cmd_dev(args: argparse.Namespace) -> int:
    root = Path.cwd().resolve()
    settings = Settings.from_env(base_dir=root)
    app_target = args.app or os.environ.get("CRAPLOAD_APP") or "server.app:app"
    _ensure_cwd_on_syspath(root)

    uvicorn_bin = shutil.which("uvicorn")
    python_cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        app_target,
        "--host",
        args.host or settings.server_host,
        "--port",
        str(args.port or settings.server_port),
        "--reload",
    ]
    if uvicorn_bin and not args.port and not args.host:
        python_cmd = [
            uvicorn_bin,
            app_target,
            "--host",
            settings.server_host,
            "--port",
            str(settings.server_port),
            "--reload",
        ]

    client_proc: subprocess.Popen[bytes] | None = None
    client_dir = root / "client"
    if (
        not args.no_client
        and (client_dir / "package.json").is_file()
        and (client_dir / "node_modules").is_dir()
    ):
        runner = shutil.which("bun") or shutil.which("npm")
        if runner:
            cmd = [runner, "run", "dev"]
            env = dict(os.environ)
            env["CLIENT_HOST"] = settings.client_host
            env["CLIENT_PORT"] = str(settings.client_port)
            env["SERVER_HOST"] = settings.server_host
            env["SERVER_PORT"] = str(settings.server_port)
            client_proc = subprocess.Popen(cmd, cwd=client_dir, env=env)

    try:
        server_proc = subprocess.run(python_cmd, cwd=root, check=False)
        return server_proc.returncode
    except KeyboardInterrupt:
        return 0
    finally:
        if client_proc is not None and client_proc.poll() is None:
            client_proc.terminate()
            try:
                client_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                client_proc.kill()


def _cmd_migrations(args: argparse.Namespace) -> int:
    root = Path.cwd().resolve()
    with contextlib.suppress(CLIError):
        _discover_app(args.app, project_dir=root)
    mig_dir = _resolve_migrations_dir(args.app_name, root)
    snap_file = mig_dir / "snapshot.json"
    if args.dry_run:
        old_state = load_snapshot(snap_file)
        new_state = introspect_models()
        ops = diff_schemas(old_state, new_state)
        if not ops:
            print("No schema changes detected.")
            return 0
        for op in ops:
            print(op.to_sql())
        return 0

    try:
        created = makemigrations(
            None,
            mig_dir,
            name=args.name,
            empty=getattr(args, "empty", False),
            check=getattr(args, "check", False),
            merge=getattr(args, "merge", False),
        )
    except MigrationConflictError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if created is None:
        print("No schema changes detected.")
    else:
        print(f"Created migration: {created}")
    return 0


async def _run_migrate(
    settings: Settings,
    mig_dir: Path,
    *,
    target: str | None = None,
    fake: bool = False,
    fake_initial: bool = False,
    plan: bool = False,
    lock_timeout_ms: int = 5000,
) -> list[str]:
    pool = DatabasePool(settings.postgres_dsn, min_size=1, max_size=2)
    await pool.open()
    try:
        return await migrate(
            pool,
            mig_dir,
            target=target,
            fake=fake,
            fake_initial=fake_initial,
            plan=plan,
            lock_timeout_ms=lock_timeout_ms,
        )
    finally:
        await pool.close()


async def _run_showmigrations(settings: Settings, mig_dir: Path) -> list[dict[str, Any]]:
    pool = DatabasePool(settings.postgres_dsn, min_size=1, max_size=2)
    await pool.open()
    try:
        return await showmigrations(pool, mig_dir)
    finally:
        await pool.close()


async def _run_drift(settings: Settings, mig_dir: Path) -> list[Any]:
    pool = DatabasePool(settings.postgres_dsn, min_size=1, max_size=2)
    await pool.open()
    try:
        return await check_schema_drift(pool, mig_dir)
    finally:
        await pool.close()


async def _run_rollback(settings: Settings, mig_dir: Path, steps: int) -> list[str]:
    pool = DatabasePool(settings.postgres_dsn, min_size=1, max_size=2)
    await pool.open()
    try:
        return await rollback(pool, mig_dir, steps=steps)
    finally:
        await pool.close()


async def _create_superuser(settings: Settings, email: str, password: str) -> User:
    pool = DatabasePool(settings.postgres_dsn, min_size=1, max_size=2)
    await pool.open()
    set_default_db(pool)
    try:
        existing = await User.objects.filter(email=email).first(db=pool)
        if existing is not None:
            existing.is_active = True
            existing.is_staff = True
            existing.is_superuser = True
            existing.set_password(password)
            await existing.save(db=pool)
            return existing
        user = User(email=email, is_active=True, is_staff=True, is_superuser=True)
        user.set_password(password)
        await user.save(db=pool)
        return user
    finally:
        set_default_db(None)
        await pool.close()


async def _run_seeds(settings: Settings, module_names: Sequence[str]) -> list[str]:
    root = Path.cwd().resolve()
    _ensure_cwd_on_syspath(root)
    targets = list(module_names) if module_names else ["server.seeds"]
    for mod_name in targets:
        if importlib.util.find_spec(mod_name) is None:
            if module_names:
                raise CLIError(f"Seed module not found: {mod_name}")
            continue
        mod = importlib.import_module(mod_name)
        for attr in vars(mod).values():
            if (
                isinstance(attr, type) and issubclass(attr, Seeder) and attr is not Seeder
            ) or isinstance(attr, Seeder):
                default_seeder_registry.register(attr)

    pool = DatabasePool(settings.postgres_dsn, min_size=1, max_size=2)
    await pool.open()
    set_default_db(pool)
    try:
        return await default_seeder_registry.run_all(db=pool)
    finally:
        set_default_db(None)
        await pool.close()


def _cmd_format(args: argparse.Namespace) -> int:
    root = Path.cwd().resolve()
    targets = [p for p in ("packages", "server", "tests") if (root / p).exists()]
    if not targets:
        targets = ["."]

    ruff_bin = shutil.which("ruff") or "ruff"
    if args.check:
        res1 = subprocess.run([ruff_bin, "format", "--check", *targets], cwd=root, check=False)
        res2 = subprocess.run([ruff_bin, "check", *targets], cwd=root, check=False)
        rc = res1.returncode or res2.returncode
    else:
        res1 = subprocess.run([ruff_bin, "format", *targets], cwd=root, check=False)
        res2 = subprocess.run([ruff_bin, "check", "--fix", *targets], cwd=root, check=False)
        rc = res1.returncode or res2.returncode

    for fe_dir in (root / "packages" / "crapload-client", root / "client"):
        prettier = fe_dir / "node_modules" / ".bin" / "prettier"
        if prettier.is_file() and (fe_dir / "src").is_dir():
            flag = "--check" if args.check else "--write"
            fe_res = subprocess.run([str(prettier), flag, "src/"], cwd=fe_dir, check=False)
            rc = rc or fe_res.returncode

    return rc


def _collect_routes_data(
    app_spec: str | None = None,
    *,
    project_dir: Path | str = ".",
) -> dict[str, Any]:
    app, _ = _discover_app(app_spec, project_dir=project_dir)
    return {"routes": app.router.list_routes()}


def _cmd_routes(args: argparse.Namespace) -> int:
    data = _collect_routes_data(args.app)
    routes = data["routes"]
    if args.as_json:
        print(json.dumps(data, indent=2))
        return 0
    for r in routes:
        methods = ",".join(r["methods"])
        name = r["name"] or "-"
        print(f"{methods:<18} {r['path']:<36} {name:<24} {r['handler']}")
    return 0


def _collect_schema_data(
    app_spec: str | None = None,
    *,
    project_dir: Path | str = ".",
) -> dict[str, Any]:
    root = Path(project_dir).resolve()
    app = None
    with contextlib.suppress(CLIError):
        app, _ = _discover_app(app_spec, project_dir=root)
    orm_schema = introspect_models().to_dict()
    openapi_spec = generate_openapi_spec(app) if app is not None else None
    return {
        "orm": orm_schema,
        "openapi": openapi_spec,
    }


def _cmd_schema(args: argparse.Namespace) -> int:
    root = Path.cwd().resolve()
    payload = _collect_schema_data(args.app, project_dir=root)
    orm_schema = payload["orm"]
    if args.as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"Tables ({len(orm_schema['tables'])}):")
        for tbl_name, tbl in orm_schema["tables"].items():
            cols = ", ".join(c["name"] for c in tbl["columns"])
            print(f"  - {tbl_name}: {cols}")
    return 0


def _cmd_generate(args: argparse.Namespace) -> int:
    root = Path.cwd().resolve()

    def _run_once() -> Path:
        app, _ = _discover_app(args.app, project_dir=root)
        ts_code = generate_backend_ts(app)
        out_path = (
            Path(args.out) if args.out else (root / "client" / "src" / "generated" / "backend.ts")
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(ts_code, encoding="utf-8")
        print(f"Generated {out_path}")
        return out_path

    _run_once()
    if not getattr(args, "watch", False):
        return 0

    def _snapshot_mtimes() -> dict[Path, int]:
        src_dir = root / "server"
        if not src_dir.is_dir():
            return {}
        return {
            p: p.stat().st_mtime_ns for p in src_dir.rglob("*.py") if "__pycache__" not in p.parts
        }

    print("Watching server/**/*.py for @backend codegen changes (Ctrl+C to stop)...")
    last_mtimes = _snapshot_mtimes()
    try:
        while True:
            time.sleep(1.0)
            current_mtimes = _snapshot_mtimes()
            if current_mtimes != last_mtimes:
                last_mtimes = current_mtimes
                try:
                    _run_once()
                except Exception as exc:
                    print(f"[generate:watch] Skipped regeneration: {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        return 0


async def _run_worker_loop(args: argparse.Namespace, settings: Settings) -> None:
    from crapload.jobs import JobQueue, default_cron_scheduler, default_task_registry
    from crapload.redis import RedisClient

    pool = DatabasePool(settings.postgres_dsn, min_size=1, max_size=4)
    await pool.open()
    set_default_db(pool)

    redis: RedisClient | None = None
    if settings.redis_host:
        candidate = RedisClient(settings.redis_url)
        try:
            if await candidate.ping():
                redis = candidate
            else:
                await candidate.close()
        except Exception:
            await candidate.close()

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    jq = JobQueue(registry=default_task_registry)

    async def _cron_loop() -> None:
        while not stop_event.is_set():
            try:
                await default_cron_scheduler.run_due(queue=jq, db=pool, redis=redis)
            except Exception as exc:
                print(f"[worker:cron] Tick skipped: {exc}", file=sys.stderr)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=30.0)

    async def _queue_loop() -> None:
        while not stop_event.is_set():
            try:
                await jq.process_once(queue=args.queue, db=pool)
            except Exception as exc:
                print(f"[worker] Waiting for jobs table/DB: {exc}", file=sys.stderr)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    stop_event.wait(), timeout=max(0.2, float(args.poll_interval))
                )

    tasks = [asyncio.create_task(_queue_loop())]
    if args.cron:
        tasks.append(asyncio.create_task(_cron_loop()))
    print(
        f"Crapload worker ready (queue={args.queue}, cron={args.cron}, redis={redis is not None})"
    )
    try:
        await asyncio.gather(*tasks)
    finally:
        if redis is not None:
            await redis.close()
        await pool.close()
        set_default_db(None)


def _cmd_worker(args: argparse.Namespace) -> int:
    root = Path.cwd().resolve()
    _ensure_cwd_on_syspath(root)
    settings = Settings.from_env(base_dir=root)
    with contextlib.suppress(CLIError):
        _, settings = _discover_app(None, project_dir=root)
    asyncio.run(_run_worker_loop(args, settings))
    return 0


def _cmd_db(args: argparse.Namespace) -> int:
    root = Path.cwd().resolve()
    settings = Settings.from_env(base_dir=root)
    action = args.db_action

    if action == "shell":
        psql = shutil.which("psql")
        if psql:
            return subprocess.run([psql, settings.postgres_dsn], check=False).returncode
        docker = shutil.which("docker")
        if docker:
            return subprocess.run(
                [
                    docker,
                    "compose",
                    "exec",
                    "postgres",
                    "psql",
                    "-U",
                    settings.postgres_user,
                    "-d",
                    settings.postgres_db,
                ],
                cwd=root,
                check=False,
            ).returncode
        raise CLIError("Neither 'psql' nor 'docker' is installed to open a DB shell.")

    if action == "dump":
        pg_dump = shutil.which("pg_dump")
        if not pg_dump:
            raise CLIError("'pg_dump' is not installed on host PATH.")
        cmd = [pg_dump, settings.postgres_dsn]
        if args.out:
            out_path = Path(args.out)
            out_path.write_bytes(subprocess.run(cmd, capture_output=True, check=True).stdout)
            print(f"Wrote SQL dump to {out_path}")
            return 0
        return subprocess.run(cmd, check=False).returncode

    if action == "reset":
        if settings.environment in {"staging", "production"}:
            raise CLIError(f"Refusing 'crapload db reset' in {settings.environment} environment.")
        psql = shutil.which("psql")
        if not psql:
            raise CLIError("'psql' is required on PATH for 'crapload db reset'.")
        res = subprocess.run(
            [
                psql,
                settings.postgres_dsn,
                "-c",
                "DROP SCHEMA public CASCADE; CREATE SCHEMA public;",
            ],
            check=False,
        )
        if res.returncode != 0:
            return res.returncode
        mig_dir = _resolve_migrations_dir(None, root)
        if mig_dir.is_dir():
            asyncio.run(_run_migrate(settings, mig_dir))
        print("Development database reset complete.")
        return 0

    raise CLIError(f"Unknown db subcommand: {action!r}")


async def _toggle_maintenance(settings: Settings, action: str) -> int:
    from crapload.redis import RedisClient

    if not settings.redis_host:
        raise CLIError("REDIS_HOST must be configured to toggle dynamic maintenance mode.")
    client = RedisClient(settings.redis_url)
    try:
        if action == "on":
            await client.set("crapload:maintenance", "1")
            print("Maintenance mode ENABLED (crapload:maintenance=1)")
        elif action == "off":
            await client.delete("crapload:maintenance")
            print("Maintenance mode DISABLED")
        else:
            raw = await client.get("crapload:maintenance")
            val = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw or "")
            enabled = settings.maintenance_mode or val.strip().lower() in {"1", "true", "on", "yes"}
            print(f"maintenance={'on' if enabled else 'off'}")
        return 0
    finally:
        await client.close()


def _cmd_manifest(args: argparse.Namespace) -> int:
    from crapload.manifest import collect_app_manifest

    payload = collect_app_manifest(args.app, project_dir=Path.cwd().resolve())
    print(json.dumps(payload, indent=2, default=str))
    return 0


async def _pull_bugs_async(
    settings: Settings,
    *,
    limit: int,
    status: str,
    output_dir: Path,
) -> list[Path]:
    from crapload.bugs import export_bugs_for_ai, list_bug_reports

    pool = DatabasePool(settings.postgres_dsn, min_size=1, max_size=2)
    await pool.open()
    try:
        bugs = await list_bug_reports(status=status, limit=limit, db=pool)
        return export_bugs_for_ai(bugs, output_dir, data_dir=settings.data_dir)
    finally:
        await pool.close()


def _cmd_pull_bugs(args: argparse.Namespace) -> int:
    root = Path.cwd().resolve()
    settings = Settings.from_env(base_dir=root)
    output_dir = Path(args.output) if args.output else (settings.data_dir / "bugs_export")
    exported = asyncio.run(
        _pull_bugs_async(
            settings,
            limit=args.limit,
            status=args.status or "",
            output_dir=output_dir,
        )
    )
    if not exported:
        print("No bug reports found.")
        return 0
    for bug_dir in exported:
        print(f"Exported bug report: {bug_dir}")
    return 0


def _cmd_shell(args: argparse.Namespace) -> int:
    root = Path.cwd().resolve()
    settings = Settings.from_env(base_dir=root)
    banner_app: Any = None
    with contextlib.suppress(CLIError):
        banner_app, settings = _discover_app(args.app, project_dir=root)
    ns: dict[str, Any] = {
        "settings": settings,
        "app": banner_app,
        "DatabasePool": DatabasePool,
        "ModelRegistry": ModelRegistry,
        "models": {m.__name__: m for m in ModelRegistry.all()},
    }
    code.interact(
        banner=f"Crapload {VERSION} shell (env={settings.environment})",
        local=ns,
    )
    return 0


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

    # version
    subparsers.add_parser("version", help="Print the installed Crapload version")

    # new
    p_new = subparsers.add_parser("new", help="Create a new Crapload project")
    p_new.add_argument("name", help="Project directory and package name")
    p_new.add_argument("--dir", dest="target_dir", default=None, help="Parent directory")
    p_new.add_argument("--repo", default=None, help="Git URL for crapload dependency")
    p_new.add_argument(
        "--client-release",
        default=None,
        help="Pin @crapload/client to a GitHub Release tag tarball instead of vendoring",
    )
    p_new.add_argument(
        "--pypi",
        action="store_true",
        help="Use PyPI package instead of GitHub [tool.uv.sources]",
    )
    p_new.add_argument("--no-git", action="store_true", help="Skip git init")

    # upgrade-client
    p_upg_client = subparsers.add_parser(
        "upgrade-client",
        help="Refresh vendored @crapload/client or pin a GitHub Release tarball",
    )
    p_upg_client.add_argument("--dir", dest="project_dir", default=".", help="App project root")
    p_upg_client.add_argument(
        "--release",
        default=None,
        help="Pin @crapload/client to a GitHub Release tag tarball (e.g. v0.2.0)",
    )
    p_upg_client.add_argument("--repo", default=None, help="GitHub repository URL")

    # startapp
    p_app = subparsers.add_parser("startapp", help="Create a vertical-slice app module")
    p_app.add_argument("name", help="App slice name (snake_case)")

    # scaffold
    p_scaf = subparsers.add_parser("scaffold", help="Scaffold a fullstack resource")
    p_scaf.add_argument("resource", help="Resource name (e.g. item, blog_post)")
    p_scaf.add_argument("fields", nargs="*", help="Field specs in name:type format")
    p_scaf.add_argument("--soft-delete", action="store_true", help="Inherit SoftDeleteModel")

    # dev
    p_dev = subparsers.add_parser("dev", help="Run development ASGI + Vite servers")
    p_dev.add_argument("--app", default=None, help="ASGI app import path (module:attr)")
    p_dev.add_argument("--host", default=None, help="Override SERVER_HOST")
    p_dev.add_argument("--port", type=int, default=None, help="Override SERVER_PORT")
    p_dev.add_argument("--no-client", action="store_true", help="Skip starting Vite dev server")

    # docker compose commands
    p_up = subparsers.add_parser("up", help="Start Docker Compose services")
    p_up.add_argument("--ts", action="store_true", help="Bind services to Tailscale IP")
    p_up.add_argument("--env", default=None, help="Target environment")
    p_up.add_argument("--build", action="store_true", help="Rebuild images")
    p_up.add_argument("--no-detach", action="store_true", help="Run in foreground")

    p_down = subparsers.add_parser("down", help="Stop Docker Compose services")
    p_down.add_argument("--env", default=None, help="Target environment")

    p_restart = subparsers.add_parser("restart", help="Restart Docker Compose services")
    p_restart.add_argument("--env", default=None, help="Target environment")

    p_logs = subparsers.add_parser("logs", help="View Docker Compose logs")
    p_logs.add_argument("--tail", type=int, default=100, help="Lines to tail")
    p_logs.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON lines")
    p_logs.add_argument("-f", "--follow", action="store_true", help="Follow log output")
    p_logs.add_argument("--env", default=None, help="Target environment")

    p_status = subparsers.add_parser("status", help="Show Docker Compose status and ports")
    p_status.add_argument("--env", default=None, help="Target environment")
    p_status.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    # migrations / makemigrations / migrate / showmigrations / sqlmigrate / squashmigrations / rollback
    for mig_cmd in ("migrations", "makemigrations"):
        p_migs = subparsers.add_parser(mig_cmd, help="Generate schema migrations")
        p_migs.add_argument("--app", dest="app_name", default=None, help="App slice name")
        p_migs.add_argument("--name", default=None, help="Migration slug name")
        p_migs.add_argument("--dry-run", action="store_true", help="Print SQL without writing file")
        p_migs.add_argument("--check", action="store_true", help="Exit 1 if pending changes exist")
        p_migs.add_argument("--empty", action="store_true", help="Create empty migration stub")
        p_migs.add_argument(
            "--merge", action="store_true", help="Merge divergent migration branches"
        )

    p_mig = subparsers.add_parser("migrate", help="Apply pending database migrations")
    p_mig.add_argument(
        "target", nargs="?", default=None, help="Optional target migration ID or 'zero'"
    )
    p_mig.add_argument("--app", dest="app_name", default=None, help="App slice name")
    p_mig.add_argument("--fake", action="store_true", help="Mark migrations applied without SQL")
    p_mig.add_argument("--fake-initial", action="store_true", help="Fake initial if tables exist")
    p_mig.add_argument("--plan", action="store_true", help="Show ordered migration plan only")
    p_mig.add_argument("--drift", action="store_true", help="Detect live PostgreSQL schema drift")
    p_mig.add_argument("--lock-timeout", type=int, default=5000, help="Lock timeout in ms")

    p_showmig = subparsers.add_parser("showmigrations", help="Show applied/pending migrations")
    p_showmig.add_argument("--app", dest="app_name", default=None, help="App slice name")
    p_showmig.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    p_sqlmig = subparsers.add_parser("sqlmigrate", help="Print SQL for a single migration")
    p_sqlmig.add_argument("migration_id", help="Migration ID or prefix")
    p_sqlmig.add_argument("--app", dest="app_name", default=None, help="App slice name")
    p_sqlmig.add_argument("--reverse", action="store_true", help="Print reverse DOWN SQL")

    p_squash = subparsers.add_parser("squashmigrations", help="Squash a range of migrations")
    p_squash.add_argument("start_id", help="First migration ID in range")
    p_squash.add_argument("end_id", help="Last migration ID in range")
    p_squash.add_argument("--app", dest="app_name", default=None, help="App slice name")
    p_squash.add_argument("--name", default=None, help="Squashed migration name")

    p_rb = subparsers.add_parser("rollback", help="Roll back applied database migrations")
    p_rb.add_argument("steps", nargs="?", type=int, default=1, help="Number of migrations to undo")
    p_rb.add_argument("--app", dest="app_name", default=None, help="App slice name")

    p_su = subparsers.add_parser("superuser", help="Create or promote a superuser")
    p_su.add_argument("--email", default=None, help="Superuser email")
    p_su.add_argument("--password", default=None, help="Superuser password")

    p_seed = subparsers.add_parser("seed", help="Run registered database seeders")
    p_seed.add_argument("--module", action="append", default=[], help="Seeder module path")

    # shell / generate / format / routes / schema / doctor
    p_shell = subparsers.add_parser("shell", help="Launch interactive Crapload REPL")
    p_shell.add_argument("--app", default=None, help="ASGI app import path")

    p_gen = subparsers.add_parser("generate", help="Generate @backend TypeScript client")
    p_gen.add_argument("--app", default=None, help="ASGI app import path")
    p_gen.add_argument("--out", default=None, help="Output TypeScript file path")
    p_gen.add_argument("--watch", action="store_true", help="Watch server/**/*.py for changes")

    p_fmt = subparsers.add_parser("format", help="Format Python and frontend sources")
    p_fmt.add_argument("--check", action="store_true", help="Check formatting without modifying")

    p_routes = subparsers.add_parser("routes", help="List registered HTTP/WS routes")
    p_routes.add_argument("--app", default=None, help="ASGI app import path")
    p_routes.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON")

    p_schema = subparsers.add_parser("schema", help="Inspect ORM & OpenAPI schemas")
    p_schema.add_argument("--app", default=None, help="ASGI app import path")
    p_schema.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON")

    p_doc = subparsers.add_parser("doctor", help="Run runtime, security, and tooling checks")
    p_doc.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report")

    p_mcp = subparsers.add_parser("mcp", help="Run stdio Model Context Protocol (MCP) server")
    p_mcp.add_argument(
        "--project-dir",
        default=".",
        help="Project root directory (defaults to current working directory)",
    )

    p_agent = subparsers.add_parser(
        "swarm-agent",
        help="Run read-only allowlisted Docker Swarm telemetry agent sidecar",
    )
    p_agent.add_argument("--host", default="0.0.0.0", help="Bind host address")
    p_agent.add_argument("--port", type=int, default=9099, help="Listen port")
    p_agent.add_argument(
        "--socket",
        default="/var/run/docker.sock",
        help="Path to Docker Engine Unix socket",
    )

    p_worker = subparsers.add_parser(
        "worker", help="Run persistent PostgreSQL SKIP LOCKED job worker"
    )
    p_worker.add_argument("--queue", default="default", help="Job queue name")
    p_worker.add_argument(
        "--cron", action="store_true", help="Also schedule due CronScheduler jobs"
    )
    p_worker.add_argument(
        "--poll-interval", type=float, default=1.0, help="Queue poll interval (seconds)"
    )

    p_db = subparsers.add_parser("db", help="Database utilities (shell, dump, reset)")
    p_db.add_argument("db_action", choices=("shell", "dump", "reset"), help="DB action")
    p_db.add_argument("--out", default=None, help="Output file path for 'dump'")

    p_maint = subparsers.add_parser("maintenance", help="Toggle or check dynamic maintenance mode")
    p_maint.add_argument("action", choices=("on", "off", "status"), nargs="?", default="status")

    p_man = subparsers.add_parser("manifest", help="Emit single-call AI application manifest JSON")
    p_man.add_argument("--app", default=None, help="ASGI app import path")
    p_man.add_argument(
        "--json", action="store_true", dest="as_json", help="Emit JSON (always JSON)"
    )

    p_bugs = subparsers.add_parser(
        "pull-bugs", help="Export captured bug reports, screenshots, and logs for AI triage"
    )
    p_bugs.add_argument("--limit", type=int, default=20, help="Maximum bug reports to export")
    p_bugs.add_argument("--status", default="", help="Filter by bug status (open/triaged/resolved)")
    p_bugs.add_argument("--output", default=None, help="Target export directory")

    # ops script wrappers
    for ops_cmd in ("provision", "deploy", "backup", "restore", "swarm"):
        subparsers.add_parser(ops_cmd, help=f"Delegate to ops/{ops_cmd}.sh")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit code."""
    parser = build_parser()
    raw_argv = list(argv) if argv is not None else sys.argv[1:]

    if raw_argv and raw_argv[0] in {"provision", "deploy", "backup", "restore", "swarm"}:
        cmd_name = raw_argv[0]
        extra = raw_argv[1:]
        project_dir = Path.cwd().resolve()
        try:
            if cmd_name in {"backup", "restore"}:
                return _exec_ops_script("backup.sh", [cmd_name, *extra], project_dir)
            return _exec_ops_script(f"{cmd_name}.sh", extra, project_dir)
        except CLIError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1

    args = parser.parse_args(raw_argv)

    try:
        if args.command == "version":
            print(f"crapload {VERSION}")
            return 0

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

        if args.command == "new":
            created = scaffold_project(
                args.name,
                target_dir=args.target_dir,
                with_git=not args.no_git,
                repo_url=args.repo,
                from_git=not args.pypi,
                client_release=args.client_release,
            )
            print(f"Created project: {created}")
            return 0

        if args.command == "upgrade-client":
            res = upgrade_client_package(
                args.project_dir,
                release=args.release,
                repo_url=args.repo,
            )
            print(f"Updated @crapload/client ({res['mode']}): {res['spec']}")
            return 0

        if args.command == "startapp":
            created = scaffold_app(args.name)
            print(f"Created app slice: {created}")
            return 0

        if args.command == "scaffold":
            fields = parse_field_specs(args.fields)
            outputs = scaffold_resource(
                args.resource,
                fields,
                soft_delete=args.soft_delete,
            )
            for label, path in outputs.items():
                print(f"  {label:<8} {path}")
            return 0

        if args.command == "dev":
            return _cmd_dev(args)

        if args.command in {"up", "down", "restart", "logs", "status"}:
            runner = DockerRunner()
            if args.command == "up":
                runner.up(env=args.env, ts=args.ts, detach=not args.no_detach, build=args.build)
                return 0
            if args.command == "down":
                runner.down(env=args.env)
                return 0
            if args.command == "restart":
                runner.restart(env=args.env)
                return 0
            if args.command == "logs":
                out = runner.logs(
                    tail=args.tail,
                    follow=args.follow,
                    as_json=args.as_json,
                    env=args.env,
                )
                if args.as_json:
                    print(json.dumps(out, indent=2))
                elif isinstance(out, str) and out:
                    print(out, end="" if out.endswith("\n") else "\n")
                return 0
            if args.command == "status":
                st = runner.status(env=args.env)
                if args.as_json:
                    print(json.dumps(st, indent=2))
                else:
                    print(f"env={st['environment']} bind={st['bind_ip']} ports={st['ports']}")
                    for svc in st["services"]:
                        print(f"  {svc}")
                return 0

        if args.command in {"migrations", "makemigrations"}:
            args.app = None
            return _cmd_migrations(args)

        if args.command == "migrate":
            root = Path.cwd().resolve()
            settings = Settings.from_env(base_dir=root)
            mig_dir = _resolve_migrations_dir(args.app_name, root)
            if args.drift:
                drift_ops = asyncio.run(_run_drift(settings, mig_dir))
                if not drift_ops:
                    print("No schema drift detected.")
                    return 0
                for op in drift_ops:
                    print(op.to_sql())
                return 1
            applied = asyncio.run(
                _run_migrate(
                    settings,
                    mig_dir,
                    target=args.target,
                    fake=args.fake,
                    fake_initial=args.fake_initial,
                    plan=args.plan,
                    lock_timeout_ms=args.lock_timeout,
                )
            )
            verb = "Planned" if args.plan else "Applied"
            print(f"{verb} {len(applied)} migration(s): {', '.join(applied) or 'none'}")
            return 0

        if args.command == "showmigrations":
            root = Path.cwd().resolve()
            settings = Settings.from_env(base_dir=root)
            mig_dir = _resolve_migrations_dir(args.app_name, root)
            entries = asyncio.run(_run_showmigrations(settings, mig_dir))
            if args.as_json:
                print(json.dumps(entries, indent=2))
            else:
                for entry in entries:
                    mark = "[X]" if entry["applied"] else "[ ]"
                    print(f" {mark} {entry['id']}")
            return 0

        if args.command == "sqlmigrate":
            root = Path.cwd().resolve()
            mig_dir = _resolve_migrations_dir(args.app_name, root)
            print(sqlmigrate(mig_dir, args.migration_id, reverse=args.reverse))
            return 0

        if args.command == "squashmigrations":
            root = Path.cwd().resolve()
            mig_dir = _resolve_migrations_dir(args.app_name, root)
            graph = MigrationGraph.from_dir(mig_dir)
            squashed = graph.squash_migrations(mig_dir, args.start_id, args.end_id, name=args.name)
            print(f"Created squashed migration: {squashed}")
            return 0

        if args.command == "rollback":
            root = Path.cwd().resolve()
            settings = Settings.from_env(base_dir=root)
            mig_dir = _resolve_migrations_dir(args.app_name, root)
            undone = asyncio.run(_run_rollback(settings, mig_dir, steps=args.steps))
            print(f"Rolled back {len(undone)} migration(s): {', '.join(undone) or 'none'}")
            return 0

        if args.command == "superuser":
            settings = Settings.from_env(base_dir=Path.cwd().resolve())
            email = args.email or input("Email: ").strip()
            password = args.password or getpass.getpass("Password: ")
            user = asyncio.run(_create_superuser(settings, email, password))
            print(f"Superuser ready: {user.email} (id={user.pk})")
            return 0

        if args.command == "seed":
            settings = Settings.from_env(base_dir=Path.cwd().resolve())
            executed = asyncio.run(_run_seeds(settings, args.module))
            print(f"Ran {len(executed)} seeder(s): {', '.join(executed) or 'none'}")
            return 0

        if args.command == "shell":
            return _cmd_shell(args)

        if args.command == "generate":
            return _cmd_generate(args)

        if args.command == "format":
            return _cmd_format(args)

        if args.command == "routes":
            return _cmd_routes(args)

        if args.command == "schema":
            return _cmd_schema(args)

        if args.command == "mcp":
            from crapload.mcp_server import MCPServer

            return MCPServer(project_dir=args.project_dir).serve_stdio()

        if args.command == "swarm-agent":
            from crapload.swarm import serve_swarm_agent

            settings = Settings.from_env(base_dir=Path.cwd().resolve())
            asyncio.run(
                serve_swarm_agent(
                    host=args.host,
                    port=args.port,
                    token=settings.swarm_agent_token,
                    docker_socket=args.socket,
                )
            )
            return 0

        if args.command == "worker":
            return _cmd_worker(args)

        if args.command == "db":
            return _cmd_db(args)

        if args.command == "maintenance":
            settings = Settings.from_env(base_dir=Path.cwd().resolve())
            return asyncio.run(_toggle_maintenance(settings, args.action))

        if args.command == "manifest":
            return _cmd_manifest(args)

        if args.command == "pull-bugs":
            return _cmd_pull_bugs(args)

    except (CLIError, ScaffoldError, DockerError, ConfigError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
