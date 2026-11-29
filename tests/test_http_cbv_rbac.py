"""Integration & unit tests for HTTP, Router, Middleware, CBVs, RBAC, OpenAPI, and Metrics."""

from __future__ import annotations

from dataclasses import dataclass

from crapload.cbv import (
    ActionView,
    AllowAny,
    APIView,
    BulkExportImportMixin,
    EmailStr,
    HasGroup,
    HasPermission,
    IsAuthenticated,
    IsStaff,
    IsSuperuser,
    ResourceView,
    Schema,
    ScopedRateThrottle,
    generate_openapi_spec,
    parse_rate,
)
from crapload.config import Settings
from crapload.http import (
    CraploadApp,
    HTMLResponse,
    JSONResponse,
    Router,
    include,
    path,
)
from crapload.rbac import Group, Permission, User
from crapload.testing import TestClient
from crapload.utils.crypto import sign_value
from crapload.utils.ulid import generate_ulid


class _ItemSchema(Schema):
    name: str
    qty: int = 1
    email: EmailStr | None = None


@dataclass
class _ItemObj:
    id: str
    name: str
    qty: int


class _PublicEchoView(APIView):
    permission_classes = (AllowAny,)

    async def get(self, request):
        return {"ok": True, "nonce": request.state.get("csp_nonce")}

    async def post(self, request):
        """Create an echo payload."""
        data = await request.json()
        return JSONResponse({"echo": data}, status_code=201)


class _StrictSecretView(APIView):
    async def get(self, request):
        return {"user": request.user.email if request.user else None}


class _AdminEditView(APIView):
    permission_classes = (
        IsAuthenticated & (IsSuperuser | (HasGroup("editors") & HasPermission("items.edit"))),
    )

    async def get(self, request):
        return {"access": "granted"}


class _BurstThrottle(ScopedRateThrottle):
    rate = "2/m"


class _ThrottledView(APIView):
    permission_classes = (AllowAny,)
    throttle_classes = (_BurstThrottle,)

    async def get(self, request):
        return {"pong": True}


class _ItemActionView(ActionView):
    permission_classes = (AllowAny,)
    input_schema = _ItemSchema

    async def action(self, request, payload):
        return {"created": payload.to_dict(), "ip": request.client_ip(1)}


class _ExportableView(BulkExportImportMixin):
    pass


def _attach_user(app: CraploadApp, user: User | None) -> None:
    async def inject_user(request, call_next):
        if request.headers.get("x-test-user") and user is not None:
            request.user = user
        return await call_next(request)

    app.middleware.insert(0, inject_user)


async def test_router_and_health_and_security_headers() -> None:
    sub = Router()
    sub.add(path("/echo/", _PublicEchoView.as_view(), name="echo"))

    root = Router()
    root.add(include("/api/v1", sub, namespace="v1"))
    root.add(path("/page", lambda req: HTMLResponse("<h1>Hi</h1>"), name="page"))

    assert root.reverse("v1:echo") == "/api/v1/echo/"
    routes = root.list_routes()
    assert any(r["path"] == "/api/v1/echo/" for r in routes)

    settings = Settings(environment="development", allowed_hosts=["localhost", "testserver"])
    app = CraploadApp(settings=settings, router=root)

    async with TestClient(app) as client:
        ping = await client.get("/api/ping")
        assert ping.status_code == 200
        assert ping.json()["status"] == "ok"

        health = await client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["checks"]["disk"]["status"] in {"ok", "warning"}

        page = await client.get("/page")
        assert page.status_code == 200
        assert page.headers.get("x-content-type-options") == "nosniff"
        assert page.headers.get("x-frame-options") == "DENY"
        assert "nonce-" in (page.headers.get("content-security-policy") or "")
        assert client.csrf_token is not None

        echo = await client.get("/api/v1/echo/")
        assert echo.status_code == 200
        assert echo.json()["ok"] is True

        missing = await client.get("/does-not-exist")
        assert missing.status_code == 404

        wrong_method = await client.delete(
            "/api/v1/echo/",
            headers={"X-CSRF-Token": client.csrf_token or ""},
        )
        assert wrong_method.status_code == 405
        assert "GET" in (wrong_method.headers.get("allow") or "")

        bad_host = await client.get("/api/v1/echo/", headers={"Host": "evil.example.com"})
        assert bad_host.status_code == 400


async def test_csrf_idempotency_throttling_and_action_cbv() -> None:
    router = Router()
    router.add(path("/items/action", _ItemActionView.as_view(), name="item-action"))
    router.add(path("/limited", _ThrottledView.as_view(), name="limited"))

    settings = Settings(environment="development", allowed_hosts=["localhost"])
    app = CraploadApp(settings=settings, router=router)

    async with TestClient(app) as client:
        # Missing CSRF token on cookie mutation -> 403
        token = sign_value("csrf", settings.secret_key, salt="csrf")
        client.set_cookie("csrftoken", token)
        res_no_csrf = await client.post("/items/action", json={"name": "Widget"})
        assert res_no_csrf.status_code == 403

        # Cross-site Sec-Fetch-Site -> 403 even with token
        res_cross = await client.post(
            "/items/action",
            json={"name": "Widget"},
            headers={"X-CSRF-Token": token, "Sec-Fetch-Site": "cross-site"},
        )
        assert res_cross.status_code == 403

        # Bearer token bypasses CSRF, and Idempotency-Key replays & detects conflict
        res1 = await client.post(
            "/items/action",
            json={"name": "Widget", "qty": 3, "email": "dev@example.com"},
            headers={
                "Authorization": "Bearer pat_test",
                "Idempotency-Key": "idem-1",
                "X-Forwarded-For": "203.0.113.5",
            },
        )
        assert res1.status_code == 200
        assert res1.json()["created"]["qty"] == 3
        assert res1.json()["ip"] == "203.0.113.5"

        res2 = await client.post(
            "/items/action",
            json={"name": "Widget", "qty": 3, "email": "dev@example.com"},
            headers={
                "Authorization": "Bearer pat_test",
                "Idempotency-Key": "idem-1",
                "X-Forwarded-For": "203.0.113.5",
            },
        )
        assert res2.status_code == 200
        assert res2.headers.get("x-idempotent-replayed") == "true"

        res_conflict = await client.post(
            "/items/action",
            json={"name": "Different", "qty": 3},
            headers={
                "Authorization": "Bearer pat_test",
                "Idempotency-Key": "idem-1",
                "X-Forwarded-For": "203.0.113.5",
            },
        )
        assert res_conflict.status_code == 409

        # Validation error -> 422
        res_bad = await client.post(
            "/items/action",
            json={"name": "Bad", "email": "not-an-email"},
            headers={"Authorization": "Bearer pat_test"},
        )
        assert res_bad.status_code == 422

        # Throttling -> 2 allowed, 3rd returns 429 with Retry-After
        assert (await client.get("/limited")).status_code == 200
        assert (await client.get("/limited")).status_code == 200
        throttled = await client.get("/limited")
        assert throttled.status_code == 429
        assert throttled.headers.get("retry-after") is not None


async def test_rbac_permissions_and_secure_defaults_in_production() -> None:
    user = User(email="editor@example.com", first_name="Ada", last_name="Lovelace", is_staff=True)
    user.set_password("super-secret-pass-123")
    assert user.check_password("super-secret-pass-123")
    assert not user.check_password("wrong")
    assert user.full_name == "Ada Lovelace"
    user._group_cache = {"editors"}
    user._perm_cache = {"items.edit"}

    perm = Permission(codename="items.edit", name="Edit items")
    grp = Group(name="editors")
    assert perm.codename == "items.edit" and grp.name == "editors"

    router = Router()
    router.add(path("/secret", _StrictSecretView.as_view(), name="secret"))
    router.add(path("/admin-edit", _AdminEditView.as_view(), name="admin-edit"))

    prod_settings = Settings(
        environment="production",
        debug=False,
        domain="app.example.com",
        secret_key="x" * 64,
        allowed_hosts=["app.example.com"],
        metrics_token="metrics-secret-token",
        admin_allowed_ips=["100.64.0.0/10"],
    )
    app = CraploadApp(settings=prod_settings, router=router)
    _attach_user(app, user)

    async with TestClient(app, base_url="https://app.example.com") as client:
        # Unauthenticated CBV defaults to IsAuthenticated -> 401
        assert (await client.get("/secret")).status_code == 401
        assert (await client.get("/secret", headers={"x-test-user": "1"})).status_code == 200

        # Composable RBAC permission passes
        assert (await client.get("/admin-edit", headers={"x-test-user": "1"})).status_code == 200

        # OpenAPI & docs fail-closed (404) in production unless opted in
        assert (await client.get("/api/openapi.json")).status_code == 404
        assert (await client.get("/api/docs")).status_code == 404

        # /metrics fails closed (401/403) in production without token, staff, or allowed CIDR
        assert (await client.get("/metrics")).status_code in {401, 403}
        ok_metrics = await client.get(
            "/metrics",
            headers={"Authorization": "Bearer metrics-secret-token"},
        )
        assert ok_metrics.status_code == 200
        assert "http_requests_total" in ok_metrics.text


async def test_openapi_export_import_and_parse_rate() -> None:
    assert parse_rate("5/m") == (5, 60)
    assert parse_rate("100/hour") == (100, 3600)

    class _ItemResource(ResourceView):
        permission_classes = (AllowAny,)
        input_schema = _ItemSchema
        output_schema = _ItemSchema

        async def list(self, request):
            return []

    router = Router()
    router.add(path("/api/items/<ulid:id>", _ItemResource.as_view(), name="item-detail"))
    settings = Settings(environment="development", allowed_hosts=["localhost"])
    app = CraploadApp(settings=settings, router=router)

    spec = generate_openapi_spec(app, title="TestAPI", version="1.0.0")
    assert spec["openapi"] == "3.1.0"
    assert "/api/items/{id}" in spec["paths"]

    async with TestClient(app) as client:
        oa = await client.get("/api/openapi.json")
        assert oa.status_code == 200
        assert oa.json()["info"]["title"] == "crapload API"
        docs = await client.get("/api/docs")
        assert docs.status_code == 200
        assert "crapload API" in docs.text

    # Streaming CSV / JSONL export + bulk import validation
    helper = _ExportableView()
    items = [
        _ItemObj(id=generate_ulid(), name="Alpha", qty=2),
        _ItemObj(id=generate_ulid(), name="Beta", qty=5),
    ]
    csv_resp = helper.export_csv(items, fields=["name", "qty"])
    csv_chunks = [bytes(chunk) async for chunk in csv_resp.body_iterator]  # noqa: RUF100
    assert "name,qty" in b"".join(csv_chunks).decode("utf-8")
    jsonl_resp = helper.export_jsonl(items, fields=["name", "qty"])
    jsonl_chunks = [bytes(chunk) async for chunk in jsonl_resp.body_iterator]  # noqa: RUF100
    assert '"Alpha"' in b"".join(jsonl_chunks).decode("utf-8")

    raw_csv = b"name,qty,email\nGood,4,ok@example.com\nBad,2,bad-email\n"
    valid, errors = helper.parse_import_payload(raw_csv, fmt="csv", schema=_ItemSchema)
    assert len(valid) == 1
    assert valid[0].name == "Good"
    assert len(errors) == 1
    assert errors[0]["row"] == 2
    assert isinstance(IsStaff(), IsStaff)
