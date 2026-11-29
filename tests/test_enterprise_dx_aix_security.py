"""Comprehensive tests for Enterprise Security, Batteries, Gemini AI Service, DX, AIX & Starter Pages."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from crapload.admin import AdminSite, admin_router
from crapload.ai import AIChunk, AIProviderRegistry, AIResponse, AIService
from crapload.analytics import AnalyticsCollectView, AnalyticsEvent
from crapload.auth import (
    AccountLockout,
    LoginView,
    TOTPConfirmView,
    TOTPDevice,
    TOTPDisableView,
    TOTPSetupView,
    TOTPVerifyView,
    consume_recovery_code,
    generate_recovery_codes,
    generate_totp_code,
    generate_totp_secret,
    hash_recovery_code,
    verify_totp_code,
)
from crapload.cache import Cache, cached
from crapload.cbv import AllowAny, APIView, ResourceView, Schema
from crapload.cli import main as cli_main
from crapload.config import Settings
from crapload.db import QueryProfiler, assert_max_queries, detect_n1, normalize_sql
from crapload.email import render_email_template
from crapload.http import (
    CraploadApp,
    ExceptionMiddleware,
    JSONResponse,
    QueryProfilerMiddleware,
    Request,
    Response,
    Router,
)
from crapload.manifest import collect_app_manifest
from crapload.mcp_server import MCPServer
from crapload.orm import BaseModel, EncryptedField, Field, set_field_encryption_key
from crapload.rbac import User
from crapload.seo import RobotsView, SitemapEntry, SitemapView
from crapload.testing import TestClient, check_skinny_views
from crapload.utils import SignatureError, decrypt_value, encrypt_value

REPO_ROOT = Path(__file__).resolve().parent.parent


class _MemoryDB:
    """Minimal async DB double supporting create/filter/update/save for Phase 6 tests."""

    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {}

    def _rows(self, table: str) -> list[dict[str, Any]]:
        return self.tables.setdefault(table, [])

    @staticmethod
    def _parse_table(sql: str) -> str:
        tokens = sql.replace('"', "").replace("(", " ").split()
        for idx, tok in enumerate(tokens):
            up = tok.upper()
            if up in {"INTO", "FROM", "UPDATE"} and idx + 1 < len(tokens):
                return tokens[idx + 1]
        return "unknown"

    async def fetchone(self, sql: str, params: Any = None) -> dict[str, Any] | None:
        rows = await self.fetchall(sql, params)
        return rows[0] if rows else None

    async def fetchall(self, sql: str, params: Any = None) -> list[dict[str, Any]]:
        up = sql.strip().upper()
        tbl = self._parse_table(sql)
        plist = list(params or [])
        if up.startswith("INSERT INTO "):
            cols_part = sql.split("(", 1)[1].split(")", 1)[0]
            cols = [c.strip().strip('"') for c in cols_part.split(",")]
            row = dict(zip(cols, plist, strict=False))
            self._rows(tbl).append(row)
            return [dict(row)]
        if up.startswith("SELECT "):
            items = list(self._rows(tbl))
            if "WHERE " in up and plist:
                # Minimal equality / iexact matcher sufficient for test filters
                where_part = sql.split("WHERE", 1)[1].split("ORDER BY", 1)[0].split("LIMIT", 1)[0]
                if "email" in where_part.lower():
                    target = str(plist[0]).lower()
                    items = [r for r in items if str(r.get("email", "")).lower() == target]
                elif "user_id" in where_part.lower():
                    target = str(plist[0])
                    items = [r for r in items if str(r.get("user_id", "")) == target]
                elif '"id" <' in where_part.lower() or "id <" in where_part.lower():
                    target = str(plist[0])
                    items = [r for r in items if str(r.get("id", "")) < target]
                elif "id =" in where_part.lower() or '"id" =' in where_part.lower():
                    target = str(plist[0])
                    items = [r for r in items if str(r.get("id", "")) == target]
            if "ORDER BY" in up and "DESC" in up:
                items.sort(key=lambda r: str(r.get("id", "")), reverse=True)
            if "LIMIT" in up and plist and isinstance(plist[-1], int):
                items = items[: int(plist[-1])]
            return [dict(r) for r in items]
        if up.startswith("UPDATE "):
            pk_val = plist[-1] if plist else None
            set_part = sql.split("SET", 1)[1].split("WHERE", 1)[0]
            assigns = [a.split("=", 1)[0].strip().strip('"') for a in set_part.split(",")]
            updated: list[dict[str, Any]] = []
            for row in self._rows(tbl):
                if (
                    pk_val is None
                    or str(row.get("id")) == str(pk_val)
                    or str(row.get("email", "")).lower() == str(pk_val).lower()
                ):
                    for col, val in zip(assigns, plist, strict=False):
                        row[col] = val
                    updated.append(dict(row))
            return updated
        return []

    async def execute(self, sql: str, params: Any = None) -> int:
        res = await self.fetchall(sql, params)
        return len(res)


class _MemoryRedis:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    async def get(self, key: str) -> Any:
        return self.store.get(key)

    async def set(self, key: str, value: Any, *, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    async def incr(self, key: str, amount: int = 1) -> int:
        val = int(self.store.get(key, 0)) + amount
        self.store[key] = str(val)
        return val

    async def expire(self, key: str, seconds: int) -> bool:
        return True

    async def ttl(self, key: str) -> int:
        return 60 if key in self.store else -2

    async def delete(self, *keys: str) -> int:
        removed = 0
        for k in keys:
            if k in self.store:
                del self.store[k]
                removed += 1
        return removed


def test_crypto_aead_and_encrypted_field() -> None:
    secret = "0123456789abcdef0123456789abcdef"
    set_field_encryption_key(secret)
    token = encrypt_value("sk_secret_token_99", secret, salt="api_key")
    assert token.startswith("enc$v2$")
    assert "sk_secret_token_99" not in token
    assert decrypt_value(token, secret, salt="api_key") == "sk_secret_token_99"

    # Tampering fails constant-time AEAD tag verification before decryption
    tampered = token[:-2] + ("AA" if token[-2:] != "AA" else "BB")
    with pytest.raises(SignatureError):
        decrypt_value(tampered, secret, salt="api_key")

    class _VaultEntry(BaseModel):
        token_val: str = EncryptedField()

    field = _VaultEntry._meta.fields["token_val"]
    cipher = field.to_db("my-api-secret")
    assert isinstance(cipher, str) and cipher.startswith("enc$v2$")
    # Idempotent if already encrypted
    assert field.to_db(cipher) == cipher
    assert field.from_db(cipher) == "my-api-secret"


@pytest.mark.asyncio
async def test_totp_2fa_and_account_lockout() -> None:
    secret = generate_totp_secret()
    code = generate_totp_code(secret, timestamp=1_700_000_000)
    assert len(code) == 6
    assert verify_totp_code(secret, code, timestamp=1_700_000_020, window=1) is True
    assert verify_totp_code(secret, "000000", timestamp=1_700_000_000) is False

    codes = generate_recovery_codes(4)
    assert len(codes) == 4 and "-" in codes[0]
    hashes = [hash_recovery_code(c) for c in codes]
    ok, remaining = consume_recovery_code(codes[0], hashes)
    assert ok is True and len(remaining) == 3
    ok_again, _ = consume_recovery_code(codes[0], remaining)
    assert ok_again is False

    # TOTP views + AccountLockout in LoginView
    db = _MemoryDB()
    redis = _MemoryRedis()
    user = User(email="sec@example.com", is_active=True)
    user.set_password("StrongPassword!123")
    await user.save(db=db)

    settings = Settings(
        auth_max_failed_logins=3,
        auth_lockout_seconds=300,
        field_encryption_key="a" * 32,
    )
    active_user: dict[str, User | None] = {"user": user}

    async def attach_user(req: Any, call_next: Any) -> Response:
        req.user = active_user["user"]
        return await call_next(req)

    router = Router()
    router.path("/api/auth/login", LoginView.as_view(), methods=["POST"])
    router.path("/api/auth/totp/setup", TOTPSetupView.as_view(), methods=["POST"])
    router.path("/api/auth/totp/confirm", TOTPConfirmView.as_view(), methods=["POST"])
    router.path("/api/auth/totp/verify", TOTPVerifyView.as_view(), methods=["POST"])
    router.path("/api/auth/totp/disable", TOTPDisableView.as_view(), methods=["POST"])

    app = CraploadApp(
        settings=settings,
        router=router,
        db=db,  # type: ignore[arg-type]
        redis=redis,  # type: ignore[arg-type]
        middleware=[ExceptionMiddleware(), attach_user],
    )
    client = TestClient(app)

    setup_resp = await client.post("/api/auth/totp/setup", json={})
    assert setup_resp.status_code == 200
    setup_data = setup_resp.json()
    assert setup_data["otpauth_uri"].startswith("otpauth://totp/")
    live_code = generate_totp_code(setup_data["secret"])
    conf_resp = await client.post("/api/auth/totp/confirm", json={"code": live_code})
    assert conf_resp.status_code == 200 and conf_resp.json()["enabled"] is True

    # Verify stored TOTPDevice secret was encrypted at rest in DB
    stored_dev = db.tables[TOTPDevice._meta.table_name][0]
    assert str(stored_dev["secret"]).startswith("enc$v2$")

    verify_rec = await client.post(
        "/api/auth/totp/verify",
        json={"user_id": user.pk, "code": setup_data["recovery_codes"][0]},
    )
    assert verify_rec.status_code == 200 and verify_rec.json()["method"] == "recovery_code"

    dis_resp = await client.post(
        "/api/auth/totp/disable",
        json={"code": setup_data["recovery_codes"][1]},
    )
    assert dis_resp.status_code == 200 and dis_resp.json()["enabled"] is False

    # Brute-force lockout after 3 wrong logins
    active_user["user"] = None
    for _ in range(3):
        bad = await client.post(
            "/api/auth/login",
            json={"email": "sec@example.com", "password": "WrongPassword999"},
        )
        assert bad.status_code == 401
    locked_resp = await client.post(
        "/api/auth/login",
        json={"email": "sec@example.com", "password": "StrongPassword!123"},
    )
    assert locked_resp.status_code == 429
    assert "Retry-After" in locked_resp.headers

    lockout = AccountLockout(max_attempts=2, lockout_seconds=60)
    await lockout.reset("sec@example.com", redis=redis)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_cors_body_limit_and_maintenance_middlewares() -> None:
    router = Router()

    class _OkView(APIView):
        permission_classes = (AllowAny,)

        async def get(self, req: Request, **kw: Any) -> Response:
            return JSONResponse({"ok": True})

        async def post(self, req: Request, **kw: Any) -> Response:
            return JSONResponse({"len": len(await req.body())})

    router.path("/api/health", _OkView.as_view(), methods=["GET"])
    router.path("/api/items", _OkView.as_view(), methods=["GET", "POST"])

    settings = Settings(
        cors_allowed_origins=["https://app.example.com"],
        cors_allow_credentials=True,
        max_request_body_bytes=32,
        maintenance_mode=False,
    )
    app = CraploadApp(settings=settings, router=router)
    client = TestClient(app)

    # CORS preflight + allowed origin
    pre = await client.request(
        "OPTIONS",
        "/api/items",
        headers={
            "Origin": "https://app.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert pre.status_code == 204
    assert pre.headers["access-control-allow-origin"] == "https://app.example.com"
    assert pre.headers["access-control-allow-credentials"] == "true"

    # Wildcard + credentials fails closed
    bad_cors_app = CraploadApp(
        settings=Settings(cors_allowed_origins=["*"], cors_allow_credentials=True),
        router=router,
    )
    bad_cors = await TestClient(bad_cors_app).get(
        "/api/items", headers={"Origin": "https://evil.test"}
    )
    assert bad_cors.status_code == 403

    # BodySizeLimitMiddleware rejects >32 bytes
    big = await client.post("/api/items", json={"data": "x" * 100})
    assert big.status_code == 413

    # MaintenanceMiddleware returns 503 with Retry-After, keeps /api/health alive
    maint_app = CraploadApp(settings=Settings(maintenance_mode=True), router=router)
    maint_client = TestClient(maint_app)
    assert (await maint_client.get("/api/health")).status_code == 200
    blocked = await maint_client.get("/api/items")
    assert blocked.status_code == 503
    assert blocked.headers["retry-after"] == "60"


@pytest.mark.asyncio
async def test_cache_seo_email_cursor_pagination_and_analytics() -> None:
    redis = _MemoryRedis()
    cache = Cache(redis=redis)  # type: ignore[arg-type]
    calls = 0

    @cached(ttl=60, tags=("notes",), cache=cache)
    async def _load_count(x: int) -> dict[str, int]:
        nonlocal calls
        calls += 1
        return {"count": x * 2}

    assert await _load_count(5) == {"count": 10}
    assert await _load_count(5) == {"count": 10}
    assert calls == 1
    await cache.invalidate_tag("notes")
    assert await _load_count(5) == {"count": 10}
    assert calls == 2

    # Concurrent get_or_set anti-stampede check
    stampede_calls = 0

    async def _slow_loader() -> str:
        nonlocal stampede_calls
        stampede_calls += 1
        await asyncio.sleep(0.01)
        return "fresh"

    results = await asyncio.gather(
        cache.get_or_set("hot", _slow_loader),
        cache.get_or_set("hot", _slow_loader),
    )
    assert results == ["fresh", "fresh"]
    assert stampede_calls == 1

    # Styled email templates escape HTML
    subj, text, html = render_email_template(
        "welcome",
        {"name": "<script>alert(1)</script>", "url": "https://app.test/go"},
        app_name="Acme",
    )
    assert "Welcome to Acme" in subj
    assert "https://app.test/go" in text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html

    # SEO + Cursor Pagination + Analytics
    db = _MemoryDB()

    class _FeedItem(BaseModel):
        title: str = Field(max_length=120)

    for i in range(5):
        await _FeedItem.objects.create(db=db, title=f"Item {i}")

    class _FeedResource(ResourceView):
        model = _FeedItem
        permission_classes = (AllowAny,)
        pagination_mode = "cursor"
        page_size = 2

        class _Out(Schema):
            id: str
            title: str

        output_schema = _Out

        def get_queryset(self, req: Request) -> Any:
            return _FeedItem.objects.order_by("-id")

    class _DocsSitemap(SitemapView):
        entries = (SitemapEntry(loc="/", priority=1.0),)

    router = Router()
    router.path("/sitemap.xml", _DocsSitemap.as_view(), methods=["GET"])
    router.path("/robots.txt", RobotsView.as_view(), methods=["GET"])
    router.path("/api/feed", _FeedResource.as_view(), methods=["GET"])
    router.path("/api/analytics/event", AnalyticsCollectView.as_view(), methods=["POST"])
    router.include("", admin_router(site=AdminSite(), prefix="/admin"))

    superuser = User(
        id="u_admin", email="admin@acme.dev", is_superuser=True, is_staff=True, is_active=True
    )

    async def attach_super(req: Any, call_next: Any) -> Response:
        req.user = superuser
        return await call_next(req)

    app = CraploadApp(
        settings=Settings(admin_allowed_ips=["127.0.0.0/8"]),
        router=router,
        db=db,  # type: ignore[arg-type]
        middleware=[ExceptionMiddleware(), attach_super],
    )
    client = TestClient(app)

    sm = await client.get("/sitemap.xml")
    assert sm.status_code == 200 and "<urlset" in sm.text
    rb = await client.get("/robots.txt")
    assert rb.status_code == 200 and "Sitemap:" in rb.text

    page1 = (await client.get("/api/feed")).json()
    assert len(page1["items"]) == 2 and page1["has_more"] is True and page1["next_cursor"]
    page2 = (await client.get(f"/api/feed?cursor={page1['next_cursor']}")).json()
    assert len(page2["items"]) == 2

    ev_resp = await client.post(
        "/api/analytics/event", json={"event": "signup", "path": "/register"}
    )
    assert ev_resp.status_code == 201
    assert len(db.tables[AnalyticsEvent._meta.table_name]) == 1

    an_resp = await client.get("/admin/analytics", headers={"accept": "application/json"})
    assert an_resp.status_code == 200 and an_resp.json()["total_events"] >= 1


@pytest.mark.asyncio
async def test_ai_service_gemini_default_and_drop_in_provider() -> None:
    class _CustomDropInProvider:
        provider = "acme_llm"
        model = "acme-1"

        async def complete(self, messages: Any, **kwargs: Any) -> AIResponse:
            return AIResponse(
                content="custom-ok", provider="acme_llm", model="acme-1", total_tokens=7
            )

        async def complete_json(self, messages: Any, **kwargs: Any) -> Any:
            return {"ok": True}

        async def stream(self, messages: Any, **kwargs: Any) -> Any:
            yield AIChunk(delta="custom-ok")

    registry = AIProviderRegistry()
    registry.register("gemini", lambda **kw: _CustomDropInProvider())
    registry.register("acme_llm", lambda **kw: _CustomDropInProvider())

    default_settings = Settings()
    assert default_settings.ai_provider == "gemini"

    svc = AIService.from_settings(default_settings, registry=registry)
    res = await svc.complete([{"role": "user", "content": "hi"}])
    assert res.content == "custom-ok"

    # Drop-in custom provider via AI_PROVIDER
    custom_settings = Settings(ai_provider="acme_llm")
    svc2 = AIService.from_settings(custom_settings, registry=registry)
    assert (await svc2.complete_json([{"role": "user", "content": "{}"}])) == {"ok": True}


@pytest.mark.asyncio
async def test_sql_profiler_n1_and_dev_error_page() -> None:
    prof = QueryProfiler()
    for i in range(4):
        prof.add(f"SELECT * FROM notes WHERE id = '{i}'", 1.2)
    assert normalize_sql("SELECT * FROM notes WHERE id = 'abc'") == normalize_sql(
        "SELECT * FROM notes WHERE id = 'xyz'"
    )
    warnings = detect_n1(prof.queries, threshold=3)
    assert len(warnings) == 1 and warnings[0]["count"] == 4

    with (
        pytest.raises(AssertionError, match="Detected N\\+1"),
        assert_max_queries(10, fail_on_n1=True) as active,
    ):
        for _ in range(3):
            active.add("SELECT * FROM users WHERE id = '1'", 0.5)

    router = Router()

    class _BoomView(APIView):
        permission_classes = (AllowAny,)

        async def get(self, req: Request, **kw: Any) -> Response:
            raise ValueError("exploded intentionally")

    router.path("/boom", _BoomView.as_view(), methods=["GET"])

    dev_app = CraploadApp(
        settings=Settings(environment="development", debug=True),
        router=router,
        middleware=[ExceptionMiddleware(), QueryProfilerMiddleware()],
    )
    dev_client = TestClient(dev_app)

    html_err = await dev_client.get(
        "/boom",
        headers={"Accept": "text/html", "Authorization": "Bearer supersecret"},
    )
    assert html_err.status_code == 500
    assert "Copy Error for AI" in html_err.text
    assert "exploded intentionally" in html_err.text
    assert "supersecret" not in html_err.text
    assert "[REDACTED]" in html_err.text

    ai_err = await dev_client.get(
        "/boom",
        headers={"Accept": "application/json", "X-Crapload-AI-Trace": "1"},
    )
    assert ai_err.status_code == 500
    ai_json = ai_err.json()
    assert ai_json["exception_type"] == "ValueError"
    assert ai_json["traceback_frames"]

    # Production mode never leaks tracebacks or error strings
    prod_app = CraploadApp(
        settings=Settings(
            environment="production", debug=False, secret_key="z" * 40, domain="app.test"
        ),
        router=Router([router.routes[0]]),
        middleware=[ExceptionMiddleware()],
    )
    prod_err = await TestClient(prod_app).get("/boom")
    assert prod_err.status_code == 500
    assert prod_err.json() == {
        "error": "Internal server error",
        "code": "internal_server_error",
        "details": None,
    }


def test_skinny_views_manifest_mcp8_and_doctor_secrets(
    tmp_path: Path, capsys: Any, monkeypatch: Any
) -> None:
    # 1. Verify starter/server adheres strictly to skinny views
    assert check_skinny_views(REPO_ROOT / "starter" / "server") == []

    # 2. Verify starter/server exposes all 6 Vue pages & manifest sees services
    starter_dir = REPO_ROOT / "starter"
    manifest = collect_app_manifest(project_dir=starter_dir)
    assert manifest["project"]["ai_provider"] == "gemini"
    assert {
        "HomePage",
        "LoginPage",
        "RegisterPage",
        "AccountPage",
        "DashboardPage",
        "BillingPage",
    } <= set(manifest["pages"])
    assert "server/services.py" in manifest["services"]

    # 3. Verify 8 MCP tools cleanly respond
    srv = MCPServer(project_dir=REPO_ROOT)
    tool_names = {t["name"] for t in srv.list_tools()}
    assert {
        "crapload_doctor",
        "crapload_routes",
        "crapload_schema",
        "crapload_docs",
        "crapload_manifest",
        "crapload_logs",
        "crapload_migration_preview",
        "crapload_swarm_status",
    } == tool_names

    swarm_res = json.loads(srv.call_tool("crapload_swarm_status")["content"][0]["text"])
    assert "available" in swarm_res
    mig_res = json.loads(srv.call_tool("crapload_migration_preview")["content"][0]["text"])
    assert "has_changes" in mig_res

    # 4. Verify CLI worker/db/manifest help & doctor hardcoded secret check
    with pytest.raises(SystemExit) as worker_help:
        cli_main(["worker", "--help"])
    assert worker_help.value.code == 0
    capsys.readouterr()
    assert cli_main(["manifest", "--json"]) == 0
    cli_manifest = json.loads(capsys.readouterr().out)
    assert "models" in cli_manifest

    leaky = tmp_path / "server" / "bad.py"
    leaky.parent.mkdir(parents=True)
    leaky.write_text('STRIPE_KEY = "sk_live_TESTONLY000000000000"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert cli_main(["doctor", "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    checks = {c["name"]: c for c in doc["checks"]}
    assert checks["security:hardcoded_secrets"]["status"] == "error"
