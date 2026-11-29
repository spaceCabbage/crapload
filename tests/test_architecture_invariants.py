"""Architecture & core invariant guardrails protecting Crapload from regressions."""

from __future__ import annotations

import os
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest

from crapload.ai import AIService
from crapload.bugs import export_bugs_for_ai
from crapload.cbv import AllowAny
from crapload.cli import main as cli_main
from crapload.config import ConfigError, Settings
from crapload.http import CraploadApp, Router
from crapload.inertia import PageView
from crapload.mcp_server import MCPServer
from crapload.orm import (
    Field,
    TenantAwareModel,
    is_multi_tenancy_enabled,
    set_multi_tenancy_enabled,
    tenant_context,
)
from crapload.testing import TestClient
from crapload.testing.architecture import (
    check_app_slice_boundaries,
    check_framework_layer_boundaries,
    check_skinny_views,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class _InMemDB:
    """Minimal self-contained async DB double supporting workspace_id/id/status filters."""

    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {}

    @staticmethod
    def _table(sql: str) -> str:
        tokens = sql.replace('"', "").replace("(", " ").split()
        for i, t in enumerate(tokens):
            if t.upper() in {"INTO", "FROM", "UPDATE"} and i + 1 < len(tokens):
                return tokens[i + 1]
        return "unknown"

    async def fetchone(self, sql: str, params: Any = None) -> dict[str, Any] | None:
        rows = await self.fetchall(sql, params)
        return rows[0] if rows else None

    async def fetchall(self, sql: str, params: Any = None) -> list[dict[str, Any]]:
        up = sql.strip().upper()
        tbl = self._table(sql)
        plist = list(params or [])
        bucket = self.tables.setdefault(tbl, [])
        if up.startswith("INSERT INTO "):
            cols = [c.strip().strip('"') for c in sql.split("(", 1)[1].split(")", 1)[0].split(",")]
            row = dict(zip(cols, plist, strict=False))
            bucket.append(row)
            return [dict(row)]
        if up.startswith("SELECT "):
            items = list(bucket)
            if "WHERE " in up and plist:
                where_part = (
                    sql.split("WHERE", 1)[1].split("ORDER BY", 1)[0].split("LIMIT", 1)[0].lower()
                )
                if "workspace_id" in where_part:
                    items = [r for r in items if str(r.get("workspace_id", "")) == str(plist[0])]
                elif "id =" in where_part or '"id" =' in where_part:
                    items = [r for r in items if str(r.get("id", "")) == str(plist[0])]
                elif "status" in where_part:
                    items = [r for r in items if str(r.get("status", "")) == str(plist[0])]
            return [dict(r) for r in items]
        if up.startswith("UPDATE "):
            pk_val = plist[-1] if plist else None
            set_part = sql.split("SET", 1)[1].split("WHERE", 1)[0]
            assigns = [a.split("=", 1)[0].strip().strip('"') for a in set_part.split(",")]
            updated: list[dict[str, Any]] = []
            for row in bucket:
                if pk_val is None or str(row.get("id")) == str(pk_val):
                    for col, val in zip(assigns, plist, strict=False):
                        row[col] = val
                    updated.append(dict(row))
            return updated
        return []

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def execute(self, sql: str, params: Any = None) -> None:
        await self.fetchall(sql, params)


def test_core_architecture_dependency_diet_and_layer_invariants() -> None:
    """Lock down 6 runtime deps, acyclic framework layers, skinny views, and file limits."""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = pyproject["project"]["dependencies"]
    dep_names = {re.split(r"[=<>!~\\[]", d, maxsplit=1)[0].strip().lower() for d in deps}
    assert dep_names == {"psycopg", "psycopg-pool", "uvicorn", "wsproto", "cryptography", "httpx"}
    assert len(deps) == 6
    assert all("==" in d for d in deps), f"All runtime deps must be exact-pinned: {deps}"

    pkg_root = REPO_ROOT / "packages" / "crapload" / "src" / "crapload"
    assert check_framework_layer_boundaries(pkg_root) == []
    assert check_skinny_views(pkg_root / "bugs") == []
    assert check_skinny_views(REPO_ROOT / "starter" / "server") == []

    # Never regress AGENTS.md size limit or commit personal MagicDNS hostnames
    assert (REPO_ROOT / "AGENTS.md").stat().st_size < 24_000
    tmpl = pkg_root / "templates" / "AGENTS.md.tmpl"
    assert tmpl.stat().st_size < 24_000

    for rel in (
        "starter/.env.example",
        "starter/Caddyfile",
        "starter/Makefile",
        "packages/crapload/src/crapload/scaffold.py",
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "seahorse-acoustic" not in text
        assert "chmod 777" not in text

    for rel in (
        "starter/docker-compose.yml",
        "starter/docker-compose.dev.yml",
        "starter/docker-stack.dev.yml",
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "seahorse-acoustic" not in text
        assert "0.0.0.0:5432" not in text
        assert "0.0.0.0:6379" not in text


def test_settings_version_file_and_production_guards(tmp_path: Path) -> None:
    """Verify root VERSION discovery and fail-closed staging/production validation."""
    (tmp_path / "VERSION").write_text("2.4.1\n", encoding="utf-8")
    (tmp_path / ".env").write_text(
        "MULTI_TENANCY_ENABLED=false\nTS_SERVE_HOST=demo.tailnet.ts.net\n",
        encoding="utf-8",
    )

    s = Settings.from_env(base_dir=tmp_path)
    assert s.app_version == "2.4.1"
    assert s.multi_tenancy_enabled is False
    assert "demo.tailnet.ts.net" in s.allowed_hosts
    assert "https://demo.tailnet.ts.net" in s.trusted_origins

    prod_s = Settings(
        environment="production",
        domain="app.example.com",
        secret_key="x" * 40,
        ts_serve_host="demo.tailnet.ts.net",
    )
    assert "demo.tailnet.ts.net" not in prod_s.allowed_hosts

    with pytest.raises(ConfigError):
        Settings(environment="production", domain="localhost", secret_key="x" * 40).validate()
    with pytest.raises(ConfigError):
        Settings(environment="staging", domain="app.example.com", secret_key="short").validate()


@pytest.mark.asyncio
async def test_opt_out_fail_closed_tenant_aware_model() -> None:
    """Verify TenantAwareModel fails closed without context, scopes with context, and opts out."""

    class _TenantItem(TenantAwareModel):
        table_name = "test_tenant_items"
        name: str = Field(max_length=80, python_type=str)

    # Multi-tenancy ON without tenant_context -> fails closed with NO_ACTIVE_TENANT_SENTINEL
    set_multi_tenancy_enabled(True)
    assert is_multi_tenancy_enabled() is True
    sql_no_tenant, params_no_tenant = _TenantItem.objects.to_sql()
    assert "workspace_id" in sql_no_tenant and list(params_no_tenant) == [
        "__crapload_no_active_tenant__",
    ]

    # Explicit escape hatch .all_objects never adds the sentinel filter
    sql_all, params_all = _TenantItem.all_objects.to_sql()
    assert "__crapload_no_active_tenant__" not in sql_all and list(params_all) == []

    # Inside tenant_context -> scoped strictly to active tenant + auto-populated on save
    db = _InMemDB()
    with tenant_context("ws_alpha"):
        a = _TenantItem(name="Alpha Note")
        await a.save(db=db)  # type: ignore[arg-type]
        assert a.workspace_id == "ws_alpha"
        alpha_rows = await _TenantItem.objects.all(db=db)  # type: ignore[arg-type]
        assert len(alpha_rows) == 1

    with tenant_context("ws_beta"):
        assert await _TenantItem.objects.all(db=db) == []  # type: ignore[arg-type]

    # Opt-out via MULTI_TENANCY_ENABLED=false -> returns all rows unscoped
    set_multi_tenancy_enabled(False)
    try:
        unscoped = await _TenantItem.objects.all(db=db)  # type: ignore[arg-type]
        assert len(unscoped) == 1 and unscoped[0].name == "Alpha Note"
    finally:
        set_multi_tenancy_enabled(True)


@pytest.mark.asyncio
async def test_pageview_dev_vite_injection_and_bugs_lifecycle(tmp_path: Path) -> None:
    """Verify PageView injects Vite HMR tags in debug dev and crapload.bugs end-to-end."""
    from crapload.bugs import BugReport, bugs_router

    class _DemoPage(PageView):
        component = "HomePage"
        permission_classes = (AllowAny,)

        async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
            return {"ok": True}

    db = _InMemDB()
    router = Router()
    router.path("/", _DemoPage.as_view(), name="home", methods=["GET"])
    router.include("", bugs_router("/api/bugs"))

    app = CraploadApp(
        settings=Settings(
            environment="development",
            debug=True,
            _data_dir=tmp_path,
            _logs_dir=tmp_path / "logs",
        ),
        router=router,
        db=db,  # type: ignore[arg-type]
    )
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "logs" / "app.log").write_text(
        "INFO ok request\nAuthorization: Bearer supersecret123\n",
        encoding="utf-8",
    )

    async with TestClient(app) as client:
        page = await client.get("/")
        assert page.status_code == 200
        assert "/@vite/client" in page.text
        assert "/src/main.ts" in page.text
        csrf = page.cookies["csrftoken"].value

        created = await client.post(
            "/api/bugs",
            headers={"X-CSRF-Token": csrf, "Sec-Fetch-Site": "same-origin"},
            json={
                "title": "Save button misaligned on mobile",
                "description": "Occurs on 375px viewport",
                "severity": "high",
                "page_url": "https://example.test/dashboard",
                "console_errors": [{"message": "TypeError: x is undefined"}],
                "network_errors": [{"url": "/api/save", "status": 500}],
            },
        )
        assert created.status_code == 201
        bug_json = created.json()
        assert "[REDACTED]" in bug_json["server_logs"]
        assert "supersecret123" not in bug_json["server_logs"]

        listed = await client.get("/api/bugs")
        assert listed.status_code == 200 and len(listed.json()["items"]) == 1

        patched = await client.patch(
            f"/api/bugs/{bug_json['id']}",
            headers={"X-CSRF-Token": csrf, "Sec-Fetch-Site": "same-origin"},
            json={"status": "triaged"},
        )
        assert patched.status_code == 200 and patched.json()["status"] == "triaged"

    bugs = await BugReport.objects.all(db=db)  # type: ignore[arg-type]
    exported = export_bugs_for_ai(bugs, tmp_path / "export", data_dir=tmp_path)
    assert len(exported) == 1
    assert (exported[0] / "report.md").is_file()
    assert (exported[0] / "report.json").is_file()


@pytest.mark.asyncio
async def test_scaffold_new_includes_13_pages_guardrails_and_starter_routes(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Verify `crapload new` emits all 14 Vue pages, services.py, VERSION, and starter works."""
    assert cli_main(["new", "enterprise-demo", "--dir", str(tmp_path), "--no-git"]) == 0
    proj = tmp_path / "enterprise-demo"
    assert (proj / "VERSION").is_file()
    assert (proj / "docker-compose.dev.yml").is_file()
    assert (proj / "server" / "services.py").is_file()
    assert (proj / "tests" / "test_architecture_guardrails.py").is_file()
    assert check_skinny_views(proj / "server") == []
    assert check_app_slice_boundaries(proj / "server" / "apps") == []

    pages_dir = proj / "client" / "src" / "pages"
    expected_pages = {
        "HomePage.vue",
        "FeaturesPage.vue",
        "LoginPage.vue",
        "RegisterPage.vue",
        "ResetPasswordPage.vue",
        "InvitePage.vue",
        "AccountPage.vue",
        "DashboardPage.vue",
        "BillingPage.vue",
        "SettingsPage.vue",
        "UsersPage.vue",
        "BugsPage.vue",
        "PrivacyPage.vue",
        "NotFoundPage.vue",
    }
    assert expected_pages <= {p.name for p in pages_dir.glob("*.vue")}

    # Verify ops/backup.sh is valid bash with verify default archive handling
    res = subprocess.run(
        ["bash", "-n", str(REPO_ROOT / "ops" / "backup.sh")],
        check=False,
    )
    assert res.returncode == 0

    # Verify Gemini AI default works with zero runtime dependencies
    ai = AIService.from_settings(Settings())
    assert getattr(ai.client, "provider", "") == "gemini"

    # Verify all 13 starter SSR routes + AI demo endpoint respond 200
    monkeypatch.syspath_prepend(str(REPO_ROOT / "starter"))
    for mod in list(os.sys.modules):
        if mod == "server" or mod.startswith("server."):
            os.sys.modules.pop(mod, None)
    from server.app import create_app as starter_create_app

    starter_settings = Settings(
        base_dir=REPO_ROOT / "starter",
        _data_dir=tmp_path / "starter_data",
        _logs_dir=tmp_path / "starter_logs",
    )
    starter_app = starter_create_app(settings=starter_settings)
    async with TestClient(starter_app) as client:
        csrf = ""
        for route in (
            "/",
            "/features",
            "/login",
            "/register",
            "/reset-password",
            "/invite",
            "/account",
            "/dashboard",
            "/billing",
            "/settings",
            "/users",
            "/bugs",
            "/privacy",
            "/sitemap.xml",
            "/robots.txt",
        ):
            r = await client.get(route)
            assert r.status_code == 200, f"Starter route {route} failed with {r.status_code}"
            morsel = r.cookies.get("csrftoken")
            if morsel is not None:
                csrf = morsel.value

        # Unauthenticated /api/ai/assist must fail closed (401)
        ai_unauth = await client.post(
            "/api/ai/assist",
            headers={"X-CSRF-Token": csrf, "Sec-Fetch-Site": "same-origin"},
            json={"prompt": "Hello Crapload"},
        )
        assert ai_unauth.status_code == 401

        # Authenticated /api/ai/assist returns demo_mode=True in development without API key
        from crapload.rbac import User

        demo_user = User(id="01TESTUSER0000000000000001", email="demo@example.com", is_active=True)

        async def _attach_demo_user(request: Any, call_next: Any) -> Any:
            request.user = demo_user
            return await call_next(request)

        starter_app.middleware.insert(-2, _attach_demo_user)
        ai_res = await client.post(
            "/api/ai/assist",
            headers={"X-CSRF-Token": csrf, "Sec-Fetch-Site": "same-origin"},
            json={"prompt": "Hello Crapload"},
        )
        assert ai_res.status_code == 200 and ai_res.json()["demo_mode"] is True

    # Verify Playwright + Crapload MCP configured in repo, starter, and newly scaffolded project
    for cfg_path in (
        REPO_ROOT / ".agents" / "plugins" / "crapload-dev" / "mcp_config.json",
        REPO_ROOT / "starter" / ".agents" / "plugins" / "crapload-app" / "mcp_config.json",
        proj / ".agents" / "plugins" / "crapload-app" / "mcp_config.json",
    ):
        assert cfg_path.is_file(), f"Missing MCP config: {cfg_path}"
        raw_cfg = cfg_path.read_text(encoding="utf-8")
        assert '"crapload"' in raw_cfg and '"playwright"' in raw_cfg
        assert "/home/" not in raw_cfg


def test_env_inline_comments_and_mcp_logs_redaction(tmp_path: Path, monkeypatch: Any) -> None:
    """Verify inline '#' comments in Docker env vars parse cleanly and MCP logs redact secrets."""
    import json

    monkeypatch.setenv("NUM_PROXIES", "2   # cloudflare")
    monkeypatch.setenv("DEBUG", "false # prod")
    s = Settings.from_env(base_dir=tmp_path)
    assert s.num_proxies == 2 and s.debug is False

    # Confirm starter/.env.example has zero inline comments on value lines
    for line in (REPO_ROOT / "starter" / ".env.example").read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            assert "#" not in stripped, f"Inline comment found in starter/.env.example: {line!r}"

    # Verify crapload_logs MCP tool reads local logs and strips secrets
    log_dir = tmp_path / "data" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "app.log").write_text(
        "INFO ok\nAuthorization: Bearer topsecret999\nCookie: csrftoken=xyz\n",
        encoding="utf-8",
    )
    srv = MCPServer(project_dir=tmp_path)
    res = srv.call_tool("crapload_logs", {"source": "files", "lines": 10})
    body = json.loads(res["content"][0]["text"])
    text_dump = json.dumps(body)
    assert "topsecret999" not in text_dump and "[REDACTED]" in text_dump


def test_preapproved_command_whitelists_present_and_safe(tmp_path: Path) -> None:
    """Verify repo, starter, and scaffolded apps ship safe command whitelists with explicit denies."""
    import json

    proj = tmp_path / "perm-app"
    assert cli_main(["new", "perm-app", "--dir", str(tmp_path), "--no-git"]) == 0

    for root_dir in (REPO_ROOT, REPO_ROOT / "starter", proj):
        claude_cfg = root_dir / ".claude" / "settings.json"
        agy_cfg = root_dir / ".agents" / "permissions.example.json"
        assert claude_cfg.is_file(), f"Missing {claude_cfg}"
        assert agy_cfg.is_file(), f"Missing {agy_cfg}"

        for cfg_file, expected_allow, expected_deny in (
            (
                claude_cfg,
                ("Bash(make check)", "Bash(uv run pytest:*)", "Bash(uv run crapload doctor:*)"),
                (
                    "Bash(rm -rf:*)",
                    "Bash(sudo:*)",
                    "Bash(make purge:*)",
                    "Bash(git push --force:*)",
                ),
            ),
            (
                agy_cfg,
                (
                    "command(make check)",
                    "command(uv run pytest)",
                    "command(uv run crapload doctor)",
                ),
                (
                    "command(rm -rf)",
                    "command(sudo)",
                    "command(make purge)",
                    "command(git push --force)",
                ),
            ),
        ):
            raw = cfg_file.read_text(encoding="utf-8")
            assert "/home/" not in raw
            assert "seahorse-acoustic" not in raw
            parsed = json.loads(raw)
            perms = parsed["permissions"]
            allow = perms["allow"]
            deny = perms["deny"]
            assert len(allow) >= 10 and len(deny) >= 4
            for item in expected_allow:
                assert item in allow, f"{item!r} missing from allow in {cfg_file}"
            for item in expected_deny:
                assert item in deny, f"{item!r} missing from deny in {cfg_file}"
                assert item not in allow, f"Dangerous item {item!r} in allow of {cfg_file}"
