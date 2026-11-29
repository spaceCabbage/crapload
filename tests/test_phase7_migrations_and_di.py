"""Phase 7 verification: Django-worthy DAG migrations, linter, drift detection, and Typed Auto-DI."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import pytest

from crapload.cbv import AllowAny, APIView, Schema, generate_openapi_spec
from crapload.config import Settings
from crapload.di import CircularDependencyError, Depends, Provide
from crapload.http import CraploadApp, JSONResponse, Router, path
from crapload.inertia import PageView
from crapload.jobs import JobQueue, TaskRegistry
from crapload.live import LiveActor, LiveSocket, LiveView
from crapload.migrate import (
    AddColumn,
    AddConstraint,
    AddForeignKey,
    AddIndex,
    AlterColumn,
    CheckConstraint,
    ColumnSpec,
    DropColumn,
    ForeignKeySpec,
    IndexSpec,
    IrreversibleMigrationError,
    MigrationConflictError,
    MigrationGraph,
    RenameTable,
    RunPython,
    RunSQL,
    SchemaState,
    SeparateDatabaseAndState,
    TableSpec,
    UniqueConstraint,
    applied_migrations,
    detect_schema_drift,
    inspect_live_schema,
    lint_operations,
    makemigrations,
    migrate,
    showmigrations,
    sqlmigrate,
)
from crapload.orm import BaseModel, Field, ModelRegistry
from crapload.rbac import User
from crapload.testing import TestClient
from crapload.utils.crypto import sign_value
from crapload.workspaces import Workspace


class FakeMigDB:
    """In-memory async DB double recording transactions, SQL, and applied migrations."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.tx_events: list[str] = []
        self.applied_migrations: list[str] = []
        self.catalog_columns: list[dict[str, Any]] = []
        self.catalog_indexes: list[dict[str, Any]] = []
        self.catalog_fks: list[dict[str, Any]] = []

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[FakeMigDB]:
        self.tx_events.append("BEGIN")
        try:
            yield self
        except BaseException:
            self.tx_events.append("ROLLBACK")
            raise
        else:
            self.tx_events.append("COMMIT")

    async def execute(self, sql: str, params: Any = None) -> int:
        self.calls.append(("execute", sql, params))
        if '"_crapload_migrations"' in sql:
            upper = sql.strip().upper()
            if upper.startswith("INSERT INTO"):
                self.applied_migrations.append(str(params[0]))
                return 1
            if upper.startswith("DELETE FROM"):
                mid = str(params[0])
                if mid in self.applied_migrations:
                    self.applied_migrations.remove(mid)
                return 1
            return 0
        return 1

    async def fetchone(self, sql: str, params: Any = None) -> dict[str, Any] | None:
        self.calls.append(("fetchone", sql, params))
        return None

    async def fetchall(self, sql: str, params: Any = None) -> list[dict[str, Any]]:
        self.calls.append(("fetchall", sql, params))
        if 'FROM "_crapload_migrations"' in sql:
            return [{"id": mid} for mid in sorted(self.applied_migrations)]
        if "FROM information_schema.columns" in sql:
            return list(self.catalog_columns)
        if "FROM pg_indexes" in sql:
            return list(self.catalog_indexes)
        if "CONSTRAINT_TYPE = 'FOREIGN KEY'" in sql.upper():
            return list(self.catalog_fks)
        return []


def _write_mig(
    mig_dir: Path,
    filename: str,
    *,
    deps: list[str],
    ops_code: str,
    atomic: bool = True,
    replaces: list[str] | None = None,
) -> Path:
    replaces_line = f"REPLACES = {replaces!r}\n" if replaces else ""
    body = (
        "from __future__ import annotations\n"
        "from crapload.migrate import (\n"
        "    ColumnSpec, ForeignKeySpec, IndexSpec, TableSpec, ops,\n"
        ")\n\n"
        f"DEPENDENCIES = {deps!r}\n"
        f"{replaces_line}"
        f"ATOMIC = {atomic!r}\n\n"
        f"OPERATIONS = {ops_code}\n"
    )
    out = mig_dir / filename
    out.write_text(body, encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# Phase 7A: Django-Worthy DAG Migrations, Operations, Linter & Drift
# ---------------------------------------------------------------------------


async def test_migration_dag_branching_conflict_merge_and_targets(tmp_path: Path) -> None:
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()

    _write_mig(
        mig_dir,
        "0001_initial.py",
        deps=[],
        ops_code="[ops.CreateTable(TableSpec(name='items', columns=[ColumnSpec('id', 'VARCHAR(26)', primary_key=True)]))]",
    )
    _write_mig(
        mig_dir,
        "0002_branch_a.py",
        deps=["0001_initial"],
        ops_code="[ops.AddColumn('items', ColumnSpec('tag', 'TEXT', nullable=True))]",
    )
    _write_mig(
        mig_dir,
        "0002_branch_b.py",
        deps=["0001_initial"],
        ops_code="[ops.AddColumn('items', ColumnSpec('score', 'INTEGER', nullable=False, default='0'))]",
    )

    db = FakeMigDB()
    with pytest.raises(MigrationConflictError):
        await migrate(db, mig_dir)

    # Merge branches automatically via makemigrations(..., merge=True)
    merge_path = makemigrations(None, mig_dir, merge=True)
    assert merge_path is not None and merge_path.name == "0003_merge.py"

    graph = MigrationGraph.from_dir(mig_dir)
    planned = await migrate(db, mig_dir, plan=True)
    assert planned[0] == "0001_initial"
    assert set(planned[1:3]) == {"0002_branch_a", "0002_branch_b"}
    assert planned[-1] == "0003_merge"

    # Replayed ProjectState reflects merged branches
    state = graph.build_project_state()
    assert [c.name for c in state.tables["items"].columns] == ["id", "tag", "score"]

    # Fake apply 0001_initial without running DDL, then migrate rest
    faked = await migrate(db, mig_dir, target="0001_initial", fake=True)
    assert faked == ["0001_initial"]
    assert not any('CREATE TABLE IF NOT EXISTS "items"' in call[1] for call in db.calls)

    applied = await migrate(db, mig_dir)
    assert applied == ["0002_branch_a", "0002_branch_b", "0003_merge"]

    # Rollback to target='0001_initial' undoes merge + both branches, leaving 0001
    undone_to = await migrate(db, mig_dir, target="0001_initial")
    assert set(undone_to) == {"0003_merge", "0002_branch_a", "0002_branch_b"}
    assert await applied_migrations(db) == ["0001_initial"]

    # Rollback to target='zero'
    undone_zero = await migrate(db, mig_dir, target="zero")
    assert undone_zero == ["0001_initial"]
    assert await applied_migrations(db) == []


async def test_runpython_runsql_separate_state_constraints_and_concurrently(tmp_path: Path) -> None:
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    events: list[str] = []

    async def backfill_fwd(db: Any, state: SchemaState) -> None:
        events.append(f"fwd:{'orders' in state.tables}")
        await db.execute("UPDATE orders SET status = 'ready'")

    def backfill_rev(db: Any, state: SchemaState) -> None:
        events.append("rev")

    # Programmatic Migration files + direct ops tests
    _write_mig(
        mig_dir,
        "0001_orders.py",
        deps=[],
        ops_code="[ops.CreateTable(TableSpec(name='orders', columns=[ColumnSpec('id', 'VARCHAR(26)', primary_key=True), ColumnSpec('status', 'TEXT', nullable=True)]))]",
    )
    _write_mig(
        mig_dir,
        "0002_idx_concurrent.py",
        deps=["0001_orders"],
        atomic=False,
        ops_code="[ops.AddIndex('orders', IndexSpec('idx_orders_status', ['status']), concurrently=True)]",
    )

    db = FakeMigDB()
    await migrate(db, mig_dir)

    # First migration ran inside tx, second (CONCURRENTLY, ATOMIC=False) did NOT begin a tx!
    assert db.tx_events == ["BEGIN", "COMMIT"]
    assert any(
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS "idx_orders_status"' in c[1] for c in db.calls
    )

    # Showmigrations & sqlmigrate inspect cleanly
    status = await showmigrations(db, mig_dir)
    assert [s["id"] for s in status] == ["0001_orders", "0002_idx_concurrent"]
    assert all(s["applied"] for s in status)
    fwd_sql = sqlmigrate(mig_dir, "0002_idx_concurrent")
    rev_sql = sqlmigrate(mig_dir, "0002", reverse=True)
    assert "CREATE INDEX CONCURRENTLY" in fwd_sql
    assert "DROP INDEX CONCURRENTLY IF EXISTS" in rev_sql

    # RunPython, RunSQL, SeparateDatabaseAndState, RenameTable, Constraints
    state = SchemaState({"orders": TableSpec("orders", [ColumnSpec("id", "VARCHAR(26)", True)])})
    rp = RunPython(backfill_fwd, backfill_rev)
    await rp.apply_forwards(db, state)
    await rp.apply_backwards(db, state)
    assert events == ["fwd:True", "rev"]

    irrev = RunPython(lambda _db: None)
    with pytest.raises(IrreversibleMigrationError):
        await irrev.apply_backwards(db, state)

    rsql = RunSQL(
        "UPDATE orders SET status = 'v2';",
        reverse_sql="UPDATE orders SET status = 'v1';",
        state_operations=[
            AddColumn("orders", ColumnSpec("v2_flag", "BOOLEAN", False, default="TRUE"))
        ],
    )
    await rsql.apply_forwards(db, state)
    assert any(c.name == "v2_flag" for c in state.tables["orders"].columns)

    sep = SeparateDatabaseAndState(
        database_operations=[],
        state_operations=[RenameTable("orders", "customer_orders")],
    )
    calls_before = len(db.calls)
    await sep.apply_forwards(db, state)
    assert len(db.calls) == calls_before
    assert "customer_orders" in state.tables and "orders" not in state.tables

    chk = AddConstraint("customer_orders", CheckConstraint("chk_pos", "total >= 0"))
    uq_part = AddConstraint(
        "customer_orders",
        UniqueConstraint("uq_active_slug", ["slug"], condition="deleted_at IS NULL"),
    )
    assert 'ADD CONSTRAINT "chk_pos" CHECK (total >= 0)' in chk.to_sql()
    assert "WHERE deleted_at IS NULL" in uq_part.to_sql()
    assert 'DROP INDEX IF EXISTS "uq_active_slug"' in uq_part.reverse_sql()


async def test_migration_linter_drift_squash_empty_and_check(tmp_path: Path) -> None:
    warnings = lint_operations(
        [
            AddColumn("users", ColumnSpec("bio", "TEXT", nullable=False, default=None)),
            AddIndex("users", IndexSpec("idx_bio", ["bio"]), concurrently=False),
            DropColumn("users", ColumnSpec("old", "TEXT")),
            AlterColumn(
                "users",
                ColumnSpec("name", "VARCHAR(120)"),
                ColumnSpec("name", "VARCHAR(60)"),
            ),
            AddForeignKey(
                "posts",
                ForeignKeySpec("fk_posts_user", "user_id", "users", "id"),
            ),
        ]
    )
    codes = {w.code for w in warnings}
    assert {
        "NOT_NULL_NO_DEFAULT",
        "NON_CONCURRENT_INDEX",
        "DESTRUCTIVE_DROP",
        "TYPE_CHANGE_REWRITE",
        "FK_LOCK",
    }.issubset(codes)

    # Drift detection against live catalog double
    db = FakeMigDB()
    db.catalog_columns = [
        {
            "table_name": "accounts",
            "column_name": "id",
            "udt_name": "varchar",
            "data_type": "character varying",
            "character_maximum_length": 26,
            "is_nullable": "NO",
            "column_default": None,
            "is_pk": True,
        }
    ]
    actual = await inspect_live_schema(db)
    expected = SchemaState(
        {
            "accounts": TableSpec(
                name="accounts",
                columns=[
                    ColumnSpec("id", "VARCHAR(26)", nullable=False, primary_key=True),
                    ColumnSpec("tier", "TEXT", nullable=False, default="'free'"),
                ],
            )
        }
    )
    drift_ops = detect_schema_drift(expected, actual)
    assert any(isinstance(op, AddColumn) and op.column.name == "tier" for op in drift_ops)

    # Squash optimization + REPLACES execution + makemigrations --empty/--check
    mig_dir = tmp_path / "squash_migs"
    ModelRegistry.clear()

    class SquashItem(BaseModel):
        class Meta:
            table_name = "squash_item"

        name: str = Field(max_length=80)

    empty_path = makemigrations([SquashItem], mig_dir, empty=True, name="blank_prep")
    assert empty_path is not None and empty_path.name == "0001_blank_prep.py"

    with pytest.raises(MigrationConflictError):
        makemigrations([SquashItem], mig_dir, check=True)

    mig_init = makemigrations([SquashItem], mig_dir, name="create_item")
    assert mig_init is not None

    _write_mig(
        mig_dir,
        "0003_add_temp.py",
        deps=[mig_init.stem],
        ops_code="[ops.AddColumn('squash_item', ColumnSpec('temp_col', 'TEXT', nullable=True))]",
    )
    _write_mig(
        mig_dir,
        "0004_drop_temp.py",
        deps=["0003_add_temp"],
        ops_code="[ops.DropColumn('squash_item', ColumnSpec('temp_col', 'TEXT', nullable=True))]",
    )

    graph = MigrationGraph.from_dir(mig_dir)
    squashed = graph.squash_migrations(mig_dir, "0001_blank_prep", "0004_drop_temp")
    squashed_text = squashed.read_text(encoding="utf-8")
    assert "REPLACES" in squashed_text
    assert "temp_col" not in squashed_text

    # On a clean DB, migrate uses the single squashed migration skipping 0001..0004
    fresh_db = FakeMigDB()
    applied = await migrate(fresh_db, mig_dir)
    assert applied == [squashed.stem]


# ---------------------------------------------------------------------------
# Phase 7B: Typed Auto Dependency Injection
# ---------------------------------------------------------------------------


async def test_di_depends_scopes_yield_teardown_and_cycles() -> None:
    events: list[str] = []
    counters = {"app": 0, "req": 0, "trans": 0}

    def app_dep() -> Iterator[int]:
        counters["app"] += 1
        events.append("app:enter")
        yield counters["app"]
        events.append("app:exit")

    async def req_dep() -> AsyncGenerator[int]:
        counters["req"] += 1
        events.append("req:enter")
        try:
            yield counters["req"]
        finally:
            events.append("req:exit")

    def trans_dep() -> int:
        counters["trans"] += 1
        return counters["trans"]

    class LeafRepo:
        def __init__(self, settings: Settings) -> None:
            self.settings = settings

    class OrderService:
        def __init__(self, repo: LeafRepo) -> None:
            self.repo = repo

    async def di_handler(
        a1: Annotated[int, Depends(app_dep, scope="app")],
        a2: Annotated[int, Depends(app_dep, scope="app")],
        svc: Annotated[OrderService, Provide()],
        r1: int = Depends(req_dep, scope="request"),
        r2: int = Depends(req_dep, scope="request"),
        t1: int = Depends(trans_dep, scope="transient"),
        t2: int = Depends(trans_dep, scope="transient"),
    ) -> dict[str, Any]:
        return {
            "app": [a1, a2],
            "req": [r1, r2],
            "trans": [t1, t2],
            "env": svc.repo.settings.environment,
        }

    async def failing_handler(
        r: int = Depends(req_dep, scope="request"),
    ) -> JSONResponse:
        raise RuntimeError(f"boom {r}")

    router = Router(
        [
            path("/di/test", di_handler, methods=["GET"]),
            path("/di/fail", failing_handler, methods=["GET"]),
        ]
    )
    settings = Settings(environment="development", debug=True, secret_key="z" * 40)
    app = CraploadApp(settings=settings, router=router, auto_connect=False)

    async with TestClient(app) as client:
        res1 = await client.get("/di/test")
        assert res1.status_code == 200
        assert res1.json() == {
            "app": [1, 1],
            "req": [1, 1],
            "trans": [1, 2],
            "env": "development",
        }
        # Same app_dep across second request, new req_dep, new transient deps
        res2 = await client.get("/di/test")
        assert res2.status_code == 200
        assert res2.json()["app"] == [1, 1]
        assert res2.json()["req"] == [2, 2]
        assert res2.json()["trans"] == [3, 4]

        # Teardown runs even on unhandled handler exception
        res_fail = await client.get("/di/fail")
        assert res_fail.status_code == 500
        assert events.count("req:enter") == 3
        assert events.count("req:exit") == 3

    # App scope teardown happened during TestClient __aexit__ -> shutdown()
    assert events.count("app:enter") == 1
    assert events.count("app:exit") == 1

    # Cycle detection
    class CycA:
        def __init__(self, b: CycB) -> None:
            self.b = b

    class CycB:
        def __init__(self, a: CycA) -> None:
            self.a = a

    app.di.register(CycA)
    app.di.register(CycB)
    with pytest.raises(CircularDependencyError):
        await app.di.resolve(CycA)


async def test_di_schema_user_workspace_scalars_openapi_and_overrides() -> None:
    class CreateWidgetIn(Schema):
        name: str
        count: int = 1

    class WidgetSearchQuery(Schema):
        q: str
        limit: int = 10

    class MailerPort:
        def send(self, msg: str) -> str:
            return f"real:{msg}"

    class WidgetView(APIView):
        permission_classes = (AllowAny,)

        async def post(
            self,
            request: Any,
            payload: CreateWidgetIn,
            mailer: MailerPort,
            user: User | None = None,
            workspace: Workspace | None = None,
        ) -> dict[str, Any]:
            return {
                "name": payload.name,
                "count": payload.count,
                "mail": mailer.send(payload.name),
                "user": user.email if user else None,
                "ws": workspace.name if workspace else None,
            }

    async def required_auth_route(
        user: User, widget_id: int, verbose: bool = False
    ) -> dict[str, Any]:
        return {"user": user.email, "widget_id": widget_id, "verbose": verbose}

    async def workspace_required_route(workspace: Workspace) -> dict[str, Any]:
        return {"workspace": workspace.name}

    async def search_route(query: WidgetSearchQuery) -> dict[str, Any]:
        return {"q": query.q, "limit": query.limit}

    router = Router(
        [
            path("/widgets", WidgetView.as_view(), name="widgets:create", methods=["POST"]),
            path("/widgets/<int:widget_id>", required_auth_route, methods=["GET"]),
            path("/ws-only", workspace_required_route, methods=["GET"]),
            path("/search", search_route, methods=["GET"]),
        ]
    )
    settings = Settings(environment="development", debug=True, secret_key="k" * 40)
    app = CraploadApp(settings=settings, router=router, auto_connect=False)
    app.di.register(MailerPort)

    # OpenAPI infers Schema body even without input_schema on WidgetView
    spec = generate_openapi_spec(app, title="DI API")
    assert "requestBody" in spec["paths"]["/widgets"]["post"]
    assert "#/components/schemas/CreateWidgetIn" in str(
        spec["paths"]["/widgets"]["post"]["requestBody"]
    )

    async with TestClient(app, auto_csrf=True) as client:
        page = await client.get("/search?q=bolt&limit=5")
        assert page.status_code == 200
        assert page.json() == {"q": "bolt", "limit": 5}

        csrf = sign_value("widget-csrf", settings.secret_key, salt="csrf")
        client.set_cookie("csrftoken", csrf)
        csrf_hdrs = {"X-CSRF-Token": csrf, "Sec-Fetch-Site": "same-origin"}

        # Invalid Schema body -> 422
        bad = await client.post("/widgets", json={"count": "bad"}, headers=csrf_hdrs)
        assert bad.status_code == 422

        # Missing User -> 401
        unauth = await client.get("/widgets/42")
        assert unauth.status_code == 401

        # Override MailerPort cleanly in TestClient
        class FakeMailer(MailerPort):
            def send(self, msg: str) -> str:
                return f"fake:{msg}"

        with client.override(MailerPort, FakeMailer):
            ok = await client.post(
                "/widgets",
                json={"name": "gear", "count": 3},
                headers=csrf_hdrs,
            )
            assert ok.status_code == 200
            assert ok.json() == {
                "name": "gear",
                "count": 3,
                "mail": "fake:gear",
                "user": None,
                "ws": None,
            }

        # Restored back to real MailerPort after with-block
        restored = await client.post(
            "/widgets",
            json={"name": "gear"},
            headers=csrf_hdrs,
        )
        assert restored.status_code == 200
        assert restored.json()["mail"] == "real:gear"

        # Test authenticated User without Workspace -> 403 on workspace_required_route
        async def _inject_user_only(request: Any, call_next: Any) -> Any:
            request.user = User(id="01USER00000000000000000001", email="ada@example.com")
            return await call_next(request)

        app.middleware.append(_inject_user_only)
        res_auth = await client.get("/widgets/7?verbose=true")
        assert res_auth.status_code == 200
        assert res_auth.json() == {"user": "ada@example.com", "widget_id": 7, "verbose": True}

        no_ws = await client.get("/ws-only")
        assert no_ws.status_code == 403

        # Now inject Workspace too
        async def _inject_ws(request: Any, call_next: Any) -> Any:
            request.state["workspace"] = Workspace(id="01WS0000000000000000000001", name="Acme")
            return await call_next(request)

        app.middleware.append(_inject_ws)
        with_ws = await client.get("/ws-only")
        assert with_ws.status_code == 200
        assert with_ws.json() == {"workspace": "Acme"}


async def test_di_pageview_liveview_and_background_tasks() -> None:
    class GreetingService:
        def __init__(self, settings: Settings) -> None:
            self.env = settings.environment

        def greet(self, who: str) -> str:
            return f"Hi {who} ({self.env})"

    class GreetPage(PageView):
        component = "GreetPage"
        permission_classes = (AllowAny,)

        async def get_props(self, request: Any, greeter: GreetingService) -> dict[str, Any]:
            return {"greeting": greeter.greet("World")}

    class TickerLiveView(LiveView):
        component = "TickerLive"
        mode = "vue"
        permission_classes = (AllowAny,)

        def mount(
            self, socket: LiveSocket, params: dict[str, Any], greeter: GreetingService
        ) -> None:
            socket.assign(greeting=greeter.greet("Live"))

        def handle_event(
            self,
            event: str,
            payload: dict[str, Any],
            socket: LiveSocket,
            greeter: GreetingService,
        ) -> None:
            if event == "ping":
                socket.assign(greeting=greeter.greet(str(payload.get("name", "Guest"))))

        def props(self, assigns: dict[str, Any]) -> dict[str, Any]:
            return {"greeting": assigns.get("greeting", "")}

    settings = Settings(environment="development", debug=True, secret_key="m" * 40)
    router = Router([path("/greet", GreetPage.as_view(), methods=["GET"])])
    app = CraploadApp(settings=settings, router=router, auto_connect=False)
    app.di.register(GreetingService)

    # 1. PageView DI
    async with TestClient(app) as client:
        nav = await client.get("/greet", headers={"X-Crapload-Nav": "1"})
        assert nav.status_code == 200
        assert nav.json()["props"] == {"greeting": "Hi World (development)"}

    # 2. LiveActor DI
    class _FakeWS:
        def __init__(self) -> None:
            self.scope: dict[str, Any] = {"type": "websocket", "path": "/ws", "headers": ()}
            self.user = None
            self.session = None
            self.frames: list[dict[str, Any]] = []

        async def send_json(self, data: dict[str, Any]) -> None:
            self.frames.append(data)

    ws = _FakeWS()
    actor = LiveActor(TickerLiveView, ws, app=app)
    assert await actor.start({}) is True
    assert ws.frames[0]["props"] == {"greeting": "Hi Live (development)"}
    await actor.send_event("ping", {"name": "Nora"})
    assert ws.frames[-1]["type"] == "live:props"
    await actor.stop()

    # 3. @task DI via TaskDefinition.invoke(..., di=app.di)
    registry = TaskRegistry()

    async def send_welcome(user_email: str, greeter: GreetingService) -> str:
        return greeter.greet(user_email)

    tdef = registry.register(send_welcome, name="phase7.welcome")
    jq = JobQueue(registry=registry, di=app.di, app=app)
    out = await tdef.invoke({"user_email": "sam@example.com"}, di=jq.di, app=jq.app)
    assert out == "Hi sam@example.com (development)"
