"""Phase 5 E2E tests: Architecture boundaries, Ops scripts, CLI/Scaffold/Factories, Starter template, and Official Site."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from crapload.cli import main as cli_main
from crapload.config import Settings
from crapload.docker import DockerRunner
from crapload.mcp_server import MCPServer
from crapload.orm import BaseModel, Field
from crapload.testing import (
    BANNED_THIRD_PARTY_MODULES,
    ModelFactory,
    Seeder,
    SeederRegistry,
    Sequence,
    TestClient,
    check_app_slice_boundaries,
    check_framework_layer_boundaries,
    ephemeral_db_transaction,
    fake_email,
    fake_slug,
    fake_timestamp,
    fake_ulid,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_site_app(settings: Settings | None = None) -> Any:
    site_dir = str((REPO_ROOT / "site").resolve())
    saved_modules = {
        name: mod
        for name, mod in list(sys.modules.items())
        if name == "server" or name.startswith("server.")
    }
    for name in saved_modules:
        sys.modules.pop(name, None)

    inserted = False
    if site_dir not in sys.path:
        sys.path.insert(0, site_dir)
        inserted = True
    try:
        mod = importlib.import_module("server.app")
        return mod.create_site_app(settings=settings) if settings is not None else mod.app
    finally:
        for name in list(sys.modules.keys()):
            if name == "server" or name.startswith("server."):
                sys.modules.pop(name, None)
        sys.modules.update(saved_modules)
        if inserted and site_dir in sys.path:
            sys.path.remove(site_dir)


def test_ops_scripts_executable_and_valid_bash() -> None:
    scripts = [
        REPO_ROOT / "ops" / "provision.sh",
        REPO_ROOT / "ops" / "deploy.sh",
        REPO_ROOT / "ops" / "backup.sh",
        REPO_ROOT / "ops" / "install.sh",
    ]
    for script in scripts:
        assert script.is_file(), f"Missing {script}"
        assert os.access(script, os.X_OK), f"Script must be executable: {script}"
        res = subprocess.run(
            ["bash", "-n", str(script)], capture_output=True, text=True, check=False
        )
        assert res.returncode == 0, f"bash -n failed for {script}: {res.stderr}"

    sh_res = subprocess.run(
        ["sh", "-n", str(REPO_ROOT / "ops" / "install.sh")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert sh_res.returncode == 0, sh_res.stderr

    provision_txt = (REPO_ROOT / "ops" / "provision.sh").read_text(encoding="utf-8")
    assert "DOCKER-USER" in provision_txt
    assert "ufw default deny incoming" in provision_txt


def test_architecture_layer_and_slice_boundaries(tmp_path: Path) -> None:
    pkg_root = REPO_ROOT / "packages" / "crapload" / "src" / "crapload"
    violations = check_framework_layer_boundaries(pkg_root)
    assert violations == []
    assert "pydantic" in BANNED_THIRD_PARTY_MODULES

    apps_dir = tmp_path / "server" / "apps"
    (apps_dir / "billing").mkdir(parents=True)
    (apps_dir / "projects").mkdir(parents=True)
    (apps_dir / "billing" / "services.py").write_text(
        "def charge() -> bool:\n    return True\n",
        encoding="utf-8",
    )
    (apps_dir / "billing" / "views.py").write_text(
        "def secret_view() -> None:\n    pass\n",
        encoding="utf-8",
    )
    # Allowed cross-slice import via .services
    (apps_dir / "projects" / "services.py").write_text(
        "from server.apps.billing.services import charge\n",
        encoding="utf-8",
    )
    assert check_app_slice_boundaries(apps_dir) == []

    # Forbidden cross-slice import into private .views
    (apps_dir / "projects" / "bad.py").write_text(
        "from server.apps.billing.views import secret_view\n",
        encoding="utf-8",
    )
    slice_violations = check_app_slice_boundaries(apps_dir)
    assert len(slice_violations) == 1
    assert "billing.services" in slice_violations[0]


def test_cli_doctor_new_startapp_scaffold_routes_schema_and_docker_env(
    tmp_path: Path, capsys: Any, monkeypatch: Any
) -> None:
    # 1. Version & doctor --json in repo root
    monkeypatch.chdir(REPO_ROOT)
    assert cli_main(["version"]) == 0
    ver_out = capsys.readouterr().out
    assert "crapload" in ver_out

    assert cli_main(["doctor", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True
    names = {c["name"]: c for c in doc["checks"]}
    assert names["architecture:framework"]["status"] == "ok"
    assert names["compose:ports"]["status"] == "ok"

    # 2. Scaffold fullstack project + slice + resource with services.py
    assert cli_main(["new", "acme-portal", "--dir", str(tmp_path), "--no-git"]) == 0
    capsys.readouterr()
    project_dir = tmp_path / "acme-portal"
    assert (project_dir / "server" / "app.py").is_file()
    assert (project_dir / "AGENTS.md").is_file()
    assert (project_dir / "AGENTS.md").stat().st_size < 24_000

    monkeypatch.chdir(project_dir)
    assert cli_main(["startapp", "billing_ops"]) == 0
    capsys.readouterr()
    assert (project_dir / "server" / "apps" / "billing_ops" / "services.py").is_file()

    assert cli_main(["scaffold", "invoice", "title:str", "amount_cents:int", "--soft-delete"]) == 0
    capsys.readouterr()
    inv_dir = project_dir / "server" / "apps" / "invoice"
    assert (inv_dir / "models.py").is_file()
    assert (inv_dir / "services.py").is_file()
    assert (inv_dir / "views.py").is_file()
    assert "services" in (inv_dir / "views.py").read_text(encoding="utf-8")
    assert (project_dir / "client" / "src" / "pages" / "InvoicePage.vue").is_file()

    assert cli_main(["routes", "--json"]) == 0
    routes_data = json.loads(capsys.readouterr().out)
    patterns = {r["path"] for r in routes_data["routes"]}
    assert "/api/invoices/" in patterns

    assert cli_main(["schema", "--json"]) == 0
    schema_data = json.loads(capsys.readouterr().out)
    assert "orm" in schema_data and "openapi" in schema_data

    assert "git+https://github.com/spaceCabbage/crapload.git" in (
        project_dir / "pyproject.toml"
    ).read_text(encoding="utf-8") or 'git = "https://github.com/spaceCabbage/crapload.git"' in (
        project_dir / "pyproject.toml"
    ).read_text(encoding="utf-8")
    assert (project_dir / ".agents" / "plugins" / "crapload-app" / "mcp_config.json").is_file()
    assert (project_dir / ".agents" / "permissions.example.json").is_file()
    assert (project_dir / ".claude" / "settings.json").is_file()

    # Check DockerRunner env overrides
    (project_dir / ".env").write_text(
        "\n".join(
            [
                "BIND_IP=100.79.129.73",
                "SERVER_PORT=9100",
                "CLIENT_PORT=9173",
                "SSR_PORT=9174",
                "POSTGRES_HOST_PORT=15432",
                "REDIS_HOST_PORT=16379",
                "CADDY_HTTP_PORT=8080",
                "CADDY_HTTPS_PORT=8443",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    runner = DockerRunner(project_dir=project_dir)
    env = runner.build_env()
    assert env["BIND_IP"] == "100.79.129.73"
    assert env["SERVER_PORT"] == "9100"
    assert env["CLIENT_PORT"] == "9173"
    assert env["SSR_PORT"] == "9174"
    assert env["POSTGRES_HOST_PORT"] == "15432"
    assert env["REDIS_HOST_PORT"] == "16379"
    assert env["CADDY_HTTP_PORT"] == "8080"
    assert env["CADDY_HTTPS_PORT"] == "8443"


@pytest.mark.asyncio
async def test_factories_seeders_and_ephemeral_tx() -> None:
    class _Widget(BaseModel):
        slug: str = Field(max_length=120)
        owner_email: str = Field(max_length=254)
        code: str = Field(max_length=40)

    class _WidgetFactory(ModelFactory[_Widget]):
        model = _Widget
        slug = Sequence(lambda n: fake_slug(n, prefix="widget"))
        owner_email = Sequence(fake_email)
        code = Sequence(lambda n: f"W-{n:03d}")

    w1 = _WidgetFactory.build()
    w2 = _WidgetFactory.build()
    assert w1.code == "W-001"
    assert w2.code == "W-002"
    assert "@" in w1.owner_email
    assert len(fake_ulid()) == 26
    assert fake_timestamp() is not None

    reg = SeederRegistry()
    ran: list[str] = []

    class _DemoSeeder(Seeder):
        name = "demo"

        async def run(self, db: Any = None) -> None:
            ran.append("seeded")

    reg.register(_DemoSeeder())
    assert await reg.run_all() == ["demo"]
    assert ran == ["seeded"]

    tx_events: list[str] = []

    class _FakeConn:
        async def execute(self, sql: str, *args: Any) -> None:
            tx_events.append(sql.lower())

        async def rollback(self) -> None:
            tx_events.append("rollback")

    class _CtxPool:
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def acquire(self) -> Any:
            yield _FakeConn()

        @asynccontextmanager
        async def transaction(self) -> Any:
            tx_events.append("begin")
            yield _FakeConn()
            tx_events.append("commit_or_end")

    async with ephemeral_db_transaction(_CtxPool()):
        tx_events.append("inside")
    assert "begin" in tx_events and "inside" in tx_events


@pytest.mark.asyncio
async def test_starter_template_security_ci_and_app() -> None:
    starter = REPO_ROOT / "starter"
    assert (starter / ".env.example").is_file()
    assert (starter / "AGENTS.md").stat().st_size < 24_000
    assert (starter / "server" / "services.py").is_file()
    assert (starter / "server" / "test_integration.py").is_file()

    compose_txt = (starter / "docker-compose.yml").read_text(encoding="utf-8")
    compose_dev_txt = (starter / "docker-compose.dev.yml").read_text(encoding="utf-8")
    assert "valkey/valkey:8.0-alpine" in compose_txt
    assert "127.0.0.1:${POSTGRES_HOST_PORT:-5432}:5432" in compose_dev_txt
    assert "127.0.0.1:${REDIS_HOST_PORT:-6379}:6379" in compose_dev_txt
    assert "0.0.0.0:5432" not in compose_txt + compose_dev_txt
    assert "0.0.0.0:6379" not in compose_txt + compose_dev_txt
    assert "cap_drop:" in compose_txt

    ci_txt = (starter / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "ty check server" in ci_txt
    assert "pgvector/pgvector:pg17" in ci_txt
    assert "valkey/valkey:8.0-alpine" in ci_txt
    assert (starter / ".github" / "workflows" / "deploy.yml").is_file()

    repo_str = str(REPO_ROOT.resolve())
    if repo_str not in sys.path:
        sys.path.insert(0, repo_str)
    from starter.server.app import create_app

    app = create_app()
    async with TestClient(app) as client:
        assert (await client.get("/")).status_code == 200
        assert (await client.get("/api/ping")).status_code == 200
        assert (await client.get("/api/health")).status_code in {200, 503}
        assert (await client.get("/api/projects")).status_code == 401
        assert (await client.get("/admin")).status_code in {302, 401, 403}


@pytest.mark.asyncio
async def test_official_site_routes_docs_llmstxt_and_demo() -> None:
    dev_app = _load_site_app(Settings(environment="development", debug=True))
    async with TestClient(dev_app) as client:
        # 1. Homepage HTML + SEO/JSON-LD + Accept: text/markdown negotiation
        home_html = await client.get("/")
        assert home_html.status_code == 200
        assert "ages well" in home_html.text.lower()
        assert "application/ld+json" in home_html.text
        assert "sync_stripe_data_to_db" in home_html.text

        home_md = await client.get("/", headers={"accept": "text/markdown"})
        assert home_md.status_code == 200
        assert "text/markdown" in home_md.headers.get("content-type", "")
        assert "3 Python runtime dependencies" in home_md.text

        # 2. Docs hub + TOC + raw .md + Accept: text/markdown
        docs_idx = await client.get("/docs")
        assert docs_idx.status_code == 200
        arch_html = await client.get("/docs/architecture")
        assert arch_html.status_code == 200
        assert "Architecture" in arch_html.text
        arch_raw = await client.get("/docs/architecture.md")
        assert arch_raw.status_code == 200
        assert "text/markdown" in arch_raw.headers.get("content-type", "")
        arch_neg = await client.get("/docs/architecture", headers={"accept": "text/markdown"})
        assert arch_neg.status_code == 200
        assert "text/markdown" in arch_neg.headers.get("content-type", "")

        # 3. AI-Agent endpoints + /install.sh + SEO
        llms = await client.get("/llms.txt")
        assert llms.status_code == 200
        assert "/docs/architecture.md" in llms.text
        llms_full = await client.get("/llms-full.txt")
        assert llms_full.status_code == 200
        assert len(llms_full.text) > 5000

        install_res = await client.get("/install.sh")
        assert install_res.status_code == 200
        expected_sh = (REPO_ROOT / "ops" / "install.sh").read_text(encoding="utf-8")
        assert install_res.text == expected_sh
        assert (
            install_res.headers.get("x-content-sha256")
            == hashlib.sha256(expected_sh.encode("utf-8")).hexdigest()
        )

        sitemap = await client.get("/sitemap.xml")
        assert sitemap.status_code == 200
        assert "/docs/architecture" in sitemap.text
        assert (await client.get("/robots.txt")).status_code == 200
        fav = await client.get("/favicon.ico")
        assert fav.status_code == 200 and "image/svg+xml" in fav.headers.get("content-type", "")

        # 4. Interactive demo counter + health + dev endpoints
        c_get = await client.get("/api/demo/counter")
        assert c_get.status_code == 200
        start_val = c_get.json()["count"]
        c_post = await client.post("/api/demo/counter", json={"action": "increment"})
        assert c_post.status_code == 200
        assert c_post.json()["count"] == start_val + 1

        assert (await client.get("/api/ping")).status_code == 200
        assert (await client.get("/api/health")).status_code in {200, 503}
        assert (await client.get("/api/openapi.json")).status_code == 200
        assert (await client.get("/dev/showcase")).status_code == 200
        assert (await client.get("/dev/mailbox")).status_code == 200
        assert (await client.get("/admin")).status_code == 401

    # Dev endpoints disabled in production
    prod_app = _load_site_app(
        Settings(
            environment="production",
            debug=False,
            domain="crapload.dev",
            secret_key="prod-secret-at-least-32-characters-long",
        )
    )
    async with TestClient(prod_app) as prod_client:
        assert (
            await prod_client.get("/dev/showcase", headers={"host": "crapload.dev"})
        ).status_code == 404


def test_mcp_server_and_repo_agents_setup() -> None:
    mcp = MCPServer(project_dir=REPO_ROOT)

    init_resp = mcp.handle_message(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    )
    assert init_resp is not None and init_resp["result"]["serverInfo"]["name"] == "crapload"

    tools_resp = mcp.handle_message(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    )
    assert tools_resp is not None
    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert {"crapload_doctor", "crapload_routes", "crapload_schema", "crapload_docs"} <= tool_names

    docs_call = mcp.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "crapload_docs", "arguments": {"slug": "architecture"}},
        }
    )
    assert docs_call is not None and docs_call["result"]["isError"] is False
    parsed_doc = json.loads(docs_call["result"]["content"][0]["text"])
    assert "markdown" in parsed_doc

    res_list = mcp.handle_message(
        {"jsonrpc": "2.0", "id": 4, "method": "resources/list", "params": {}}
    )
    assert res_list is not None
    assert any(r["uri"] == "crapload://docs/architecture" for r in res_list["result"]["resources"])

    # Verify workspace skills and plugin MCP configs exist in both repo and starter
    expected_skills = (
        "crapload-feature-slice",
        "crapload-stripe-billing",
        "crapload-liveview-ssr",
        "crapload-ops-security",
        "crapload-framework-dev",
    )
    for skill_name in expected_skills:
        skill_md = (REPO_ROOT / ".agents" / "skills" / skill_name / "SKILL.md").read_text(
            encoding="utf-8"
        )
        assert skill_md.startswith("---\nname: ") and "description:" in skill_md

    dev_mcp = json.loads(
        (REPO_ROOT / ".agents" / "plugins" / "crapload-dev" / "mcp_config.json").read_text(
            encoding="utf-8"
        )
    )
    assert dev_mcp["mcpServers"]["crapload"]["args"][-1] == "mcp"

    starter_mcp = json.loads(
        (
            REPO_ROOT / "starter" / ".agents" / "plugins" / "crapload-app" / "mcp_config.json"
        ).read_text(encoding="utf-8")
    )
    assert starter_mcp["mcpServers"]["crapload"]["args"][-1] == "mcp"
    for starter_skill in expected_skills[:4]:
        assert (REPO_ROOT / "starter" / ".agents" / "skills" / starter_skill / "SKILL.md").is_file()
