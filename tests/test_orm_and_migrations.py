"""Unit tests for crapload.orm and crapload.migrate with an async FakeDB pool."""

from __future__ import annotations

import datetime
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from crapload.migrate import (
    AddColumn,
    AddIndex,
    AlterColumn,
    ColumnSpec,
    CreateTable,
    DropColumn,
    RenameColumn,
    SchemaState,
    TableSpec,
    applied_migrations,
    diff_schemas,
    introspect_models,
    makemigrations,
    migrate,
    migration_status,
    rollback,
)
from crapload.orm import (
    BaseModel,
    DoesNotExist,
    EmailField,
    Field,
    ForeignKey,
    JSONField,
    Model,
    ModelRegistry,
    MultipleObjectsReturned,
    Q,
    SearchVectorField,
    ValidationError,
    set_default_db,
)
from crapload.signals import post_save, pre_save
from crapload.utils.ulid import is_valid_ulid


class FakeDB:
    """In-memory async DatabasePool substitute recording SQL/params and migration state."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.tx_events: list[str] = []
        self.applied_migrations: list[str] = []
        self.fetchone_queue: list[dict[str, Any] | None] = []
        self.fetchall_queue: list[list[dict[str, Any]]] = []
        self.execute_queue: list[int] = []

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[FakeDB]:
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
            if sql.strip().upper().startswith("INSERT INTO"):
                self.applied_migrations.append(str(params[0]))
                return 1
            if sql.strip().upper().startswith("DELETE FROM"):
                mig_id = str(params[0])
                if mig_id in self.applied_migrations:
                    self.applied_migrations.remove(mig_id)
                    return 1
                return 0
            return 0
        if self.execute_queue:
            return self.execute_queue.pop(0)
        return 1

    async def fetchone(self, sql: str, params: Any = None) -> dict[str, Any] | None:
        self.calls.append(("fetchone", sql, params))
        if self.fetchone_queue:
            return self.fetchone_queue.pop(0)
        return None

    async def fetchall(self, sql: str, params: Any = None) -> list[dict[str, Any]]:
        self.calls.append(("fetchall", sql, params))
        if 'FROM "_crapload_migrations"' in sql:
            return [{"id": mid} for mid in sorted(self.applied_migrations)]
        if self.fetchall_queue:
            return self.fetchall_queue.pop(0)
        return []


@pytest.fixture(autouse=True)
def isolate_orm_and_signals() -> None:
    saved_by_name = dict(ModelRegistry._by_name)
    saved_by_qualname = dict(ModelRegistry._by_qualname)
    set_default_db(None)
    yield
    set_default_db(None)
    ModelRegistry._by_name.clear()
    ModelRegistry._by_name.update(saved_by_name)
    ModelRegistry._by_qualname.clear()
    ModelRegistry._by_qualname.update(saved_by_qualname)
    pre_save.clear()
    post_save.clear()


def test_model_registration_validation_and_ulid_pk() -> None:
    ModelRegistry.clear()

    class AbstractBase(Model):
        abstract = True
        slug: str = Field(max_length=50)

    class Author(BaseModel):
        name: str = Field(max_length=50)
        email: str = EmailField()
        role: str = Field(
            default="member",
            choices=[("member", "Member"), ("editor", "Editor")],
        )

    assert AbstractBase._meta.abstract
    assert ModelRegistry.get("AbstractBase") is None
    assert not Author._meta.abstract
    assert Author._meta.table_name == "author"
    assert ModelRegistry.get("Author") is Author
    assert ModelRegistry.all() == [Author]

    valid = Author(name="Ada", email="ada@example.com", role="editor")
    assert is_valid_ulid(valid.id)
    assert valid.pk == valid.id
    valid.validate()

    with pytest.raises(ValidationError) as exc_info:
        Author(name="x" * 51, email="not-an-email", role="superuser").validate()
    assert set(exc_info.value.errors.keys()) == {"name", "email", "role"}


async def test_model_hooks_and_pre_post_save_signals() -> None:
    events: list[str] = []

    class Account(BaseModel):
        name: str = Field(max_length=100)
        meta: dict[str, Any] = JSONField()

        async def before_save(self) -> None:
            events.append("before_save")
            self.name = self.name.strip()

        async def after_save(self) -> None:
            events.append("after_save")

    def on_pre_save(sender: Any, **kwargs: Any) -> None:
        events.append(f"pre_save:{kwargs['created']}")

    async def on_post_save(sender: Any, **kwargs: Any) -> None:
        events.append(f"post_save:{kwargs['created']}")

    pre_save.connect(on_pre_save)
    post_save.connect(on_post_save)

    db = FakeDB()
    acc = Account(name="  Acme Corp  ", meta={"tier": "pro"})
    now = datetime.datetime.now(datetime.UTC)
    db.fetchone_queue.append(
        {
            "id": acc.id,
            "created_at": now,
            "updated_at": now,
            "name": "Acme Corp",
            "meta": '{"tier": "pro"}',
        }
    )

    await acc.save(db=db)
    assert acc.name == "Acme Corp"
    assert acc.meta == {"tier": "pro"}
    assert events == ["before_save", "pre_save:True", "after_save", "post_save:True"]

    events.clear()
    db.fetchone_queue.append(
        {
            "id": acc.id,
            "created_at": now,
            "updated_at": now,
            "name": "Acme Updated",
            "meta": {"tier": "enterprise"},
        }
    )
    acc.name = "  Acme Updated  "
    await acc.save(db=db)
    assert events == ["before_save", "pre_save:False", "after_save", "post_save:False"]


def test_queryset_immutability_lookups_q_and_parameterization() -> None:
    ModelRegistry.clear()

    class Author(BaseModel):
        name: str = Field(max_length=100)

    class Item(BaseModel):
        author: Author | None = ForeignKey(Author, nullable=True)
        title: str = Field(max_length=120)
        active: bool = Field(default=True)
        rank: int = Field(default=0)
        search_vec: str | None = SearchVectorField()

    qs1 = Item.objects.filter(active=True)
    sql1_before, params1_before = qs1.to_sql()
    qs2 = qs1.filter(rank__gt=3)
    assert qs1.to_sql() == (sql1_before, params1_before)
    assert qs2.to_sql() != qs1.to_sql()

    # Complex Q expressions (&, |, ~)
    q_expr = (Q(title__iexact="Hello") | Q(title__icontains="world")) & ~Q(rank__range=(1, 5))
    sql_q, params_q = Item.objects.filter(q_expr).to_sql()
    assert "LOWER(" in sql_q
    assert "ILIKE %s ESCAPE '\\'" in sql_q
    assert "NOT (" in sql_q
    assert "BETWEEN %s AND %s" in sql_q
    assert params_q == ["Hello", "%world%", 1, 5]

    # All remaining lookups + empty IN
    sql_lookups, params_lookups = (
        Item.objects.filter(
            title__startswith="pre",
            title__endswith="suf",
            title__contains="mid",
            rank__gte=2,
            rank__lt=10,
            rank__lte=9,
            author__isnull=False,
            rank__in=[1, 2, 3],
        )
        .filter(title__in=[])
        .to_sql()
    )
    assert "LIKE %s ESCAPE '\\'" in sql_lookups
    assert "IS NOT NULL" in sql_lookups
    assert "IN (%s, %s, %s)" in sql_lookups
    assert "1 = 0" in sql_lookups
    assert params_lookups == ["pre%", "%suf", "%mid%", 2, 10, 9, 1, 2, 3]

    # select_related, only, search, and SQL injection safety
    evil_input = "'; DROP TABLE item; --"
    sql_full, params_full = (
        Item.objects.select_related("author")
        .only("title", "rank")
        .search(evil_input)
        .order_by("-rank")
        .limit(10)
        .offset(20)
        .to_sql()
    )
    assert "LEFT OUTER JOIN" in sql_full
    assert '"author___id"' in sql_full
    assert '"author___name"' in sql_full
    assert '"item"."id", "item"."title", "item"."rank"' in sql_full
    assert "websearch_to_tsquery('english', %s)" in sql_full
    assert "ts_rank(" in sql_full
    assert "LIMIT %s OFFSET %s" in sql_full
    assert evil_input not in sql_full
    assert evil_input in params_full


async def test_queryset_async_execution_with_fakedb() -> None:
    ModelRegistry.clear()

    class Writer(BaseModel):
        name: str = Field(max_length=80)

    class Article(BaseModel):
        writer: Writer = ForeignKey(Writer)
        title: str = Field(max_length=120)
        score: int = Field(default=0)

    db = FakeDB()
    set_default_db(db)

    now = datetime.datetime.now(datetime.UTC)
    row1 = {
        "id": "01ARZ3NDEKTSV4RRFFQ69G5FAV",
        "created_at": now,
        "updated_at": now,
        "writer_id": "01ARZ3NDEKTSV4RRFFQ69G5FA0",
        "title": "First",
        "score": 10,
        "writer___id": "01ARZ3NDEKTSV4RRFFQ69G5FA0",
        "writer___created_at": now,
        "writer___updated_at": now,
        "writer___name": "Grace",
    }
    row2 = {
        "id": "01ARZ3NDEKTSV4RRFFQ69G5FAW",
        "created_at": now,
        "updated_at": now,
        "writer_id": "01ARZ3NDEKTSV4RRFFQ69G5FA0",
        "title": "Second",
        "score": 20,
    }

    # all() with select_related hydration
    db.fetchall_queue.append([row1])
    items = await Article.objects.select_related("writer").all()
    assert len(items) == 1
    assert items[0].title == "First"
    assert items[0].writer is not None
    assert items[0].writer.name == "Grace"

    # first()
    db.fetchall_queue.append([row2])
    first = await Article.objects.first()
    assert first is not None and first.title == "Second"

    db.fetchall_queue.append([])
    assert await Article.objects.first() is None

    # get(), DoesNotExist, MultipleObjectsReturned
    db.fetchall_queue.append([row1])
    got = await Article.objects.get(title="First")
    assert got.id == row1["id"]

    db.fetchall_queue.append([])
    with pytest.raises(DoesNotExist):
        await Article.objects.get(title="Missing")

    db.fetchall_queue.append([row1, row2])
    with pytest.raises(MultipleObjectsReturned):
        await Article.objects.get(score__gte=10)

    # count() and paginate()
    db.fetchone_queue.append({"count": 5})
    assert await Article.objects.count() == 5

    db.fetchone_queue.append({"count": 5})
    db.fetchall_queue.append([row1, row2])
    page = await Article.objects.paginate(page=2, page_size=2)
    assert page.total == 5
    assert page.pages == 3
    assert page.has_prev is True
    assert page.has_next is True
    assert len(page.items) == 2

    # create(), save(), delete()
    db.fetchone_queue.append(row1)
    created = await Article.objects.create(writer_id=row1["writer_id"], title="First", score=10)
    assert created.id == row1["id"]

    await created.delete()
    method, del_sql, del_params = db.calls[-1]
    assert method == "execute"
    assert 'DELETE FROM "article"' in del_sql
    assert del_params == [row1["id"]]


def test_introspect_models_and_diff_schemas() -> None:
    ModelRegistry.clear()

    class Team(BaseModel):
        name: str = Field(max_length=80, unique=True)

    class Task(BaseModel):
        team: Team = ForeignKey(Team)
        title: str = Field(max_length=120)
        search_vec: str | None = SearchVectorField()

    state = introspect_models([Team, Task])
    assert set(state.tables.keys()) == {"team", "task"}
    task_tbl = state.tables["task"]
    assert any(fk.ref_table == "team" for fk in task_tbl.foreign_keys)
    gin_indexes = [idx for idx in task_tbl.indexes if idx.method == "gin"]
    assert len(gin_indexes) == 1
    assert gin_indexes[0].columns == ["search_vec"]

    # Initial diff creates team before task (topological order) + GIN index
    initial_ops = diff_schemas(SchemaState(), state)
    create_ops = [op for op in initial_ops if isinstance(op, CreateTable)]
    assert [op.table.name for op in create_ops] == ["team", "task"]
    add_idx_ops = [op for op in initial_ops if isinstance(op, AddIndex)]
    assert any("USING gin" in op.to_sql() for op in add_idx_ops)

    # AddColumn, DropColumn, AlterColumn, RenameColumn (heuristic & renamed_from)
    old_tbl = TableSpec(
        name="widget",
        columns=[
            ColumnSpec(name="id", pg_type="VARCHAR(26)", primary_key=True),
            ColumnSpec(name="old_title", pg_type="VARCHAR(100)", nullable=False),
            ColumnSpec(name="legacy", pg_type="TEXT", nullable=True),
            ColumnSpec(name="weight", pg_type="BIGINT", nullable=False, default="0"),
        ],
    )
    # Heuristic rename (old_title -> title) + drop + add of different type?
    # Note: heuristic triggers when exactly 1 dropped and 1 added remain.
    new_tbl_heuristic = TableSpec(
        name="widget",
        columns=[
            ColumnSpec(name="id", pg_type="VARCHAR(26)", primary_key=True),
            ColumnSpec(name="title", pg_type="VARCHAR(100)", nullable=False),
            ColumnSpec(name="legacy", pg_type="TEXT", nullable=True),
            ColumnSpec(name="weight", pg_type="DOUBLE PRECISION", nullable=True, default=None),
        ],
    )
    ops_h = diff_schemas(
        SchemaState({"widget": old_tbl}), SchemaState({"widget": new_tbl_heuristic})
    )
    assert any(
        isinstance(op, RenameColumn) and op.old_name == "old_title" and op.new_name == "title"
        for op in ops_h
    )
    alter_ops = [op for op in ops_h if isinstance(op, AlterColumn)]
    assert len(alter_ops) == 1
    alter_sql = alter_ops[0].to_sql()
    assert "TYPE DOUBLE PRECISION" in alter_sql
    assert "DROP NOT NULL" in alter_sql
    assert "DROP DEFAULT" in alter_sql
    assert "SET NOT NULL" in alter_ops[0].reverse_sql()

    # Explicit renamed_from alongside separate AddColumn & DropColumn
    new_tbl_explicit = TableSpec(
        name="widget",
        columns=[
            ColumnSpec(name="id", pg_type="VARCHAR(26)", primary_key=True),
            ColumnSpec(
                name="heading",
                pg_type="VARCHAR(100)",
                nullable=False,
                renamed_from="old_title",
            ),
            ColumnSpec(name="weight", pg_type="BIGINT", nullable=False, default="0"),
            ColumnSpec(name="notes", pg_type="BOOLEAN", nullable=False, default="FALSE"),
        ],
    )
    ops_e = diff_schemas(
        SchemaState({"widget": old_tbl}), SchemaState({"widget": new_tbl_explicit})
    )
    assert any(
        isinstance(op, RenameColumn) and op.old_name == "old_title" and op.new_name == "heading"
        for op in ops_e
    )
    assert any(isinstance(op, DropColumn) and op.column.name == "legacy" for op in ops_e)
    assert any(isinstance(op, AddColumn) and op.column.name == "notes" for op in ops_e)


async def test_makemigrations_migrate_rollback_and_status(tmp_path: Path) -> None:
    ModelRegistry.clear()
    mig_dir = tmp_path / "migrations"

    class NoteV1(BaseModel):
        class Meta:
            table_name = "note"

        title: str = Field(max_length=100)

    mig1 = makemigrations([NoteV1], mig_dir)
    assert mig1 is not None
    assert mig1.name == "0001_initial.py"
    mig1_text = mig1.read_text(encoding="utf-8")
    assert "UP_SQL" in mig1_text
    assert "DOWN_SQL" in mig1_text
    assert 'CREATE TABLE IF NOT EXISTS "note"' in mig1_text
    assert 'DROP TABLE IF EXISTS "note" CASCADE;' in mig1_text

    # No changes -> returns None
    assert makemigrations([NoteV1], mig_dir) is None

    class NoteV2(BaseModel):
        class Meta:
            table_name = "note"

        title: str = Field(max_length=100)
        body: str = Field(default="")

    mig2 = makemigrations([NoteV2], mig_dir, name="add body")
    assert mig2 is not None
    assert mig2.name == "0002_add_body.py"
    mig2_text = mig2.read_text(encoding="utf-8")
    assert "ADD COLUMN \"body\" TEXT NOT NULL DEFAULT '';" in mig2_text
    assert 'DROP COLUMN IF EXISTS "body";' in mig2_text

    db = FakeDB()
    pending_status = await migration_status(db, mig_dir)
    assert [entry["id"] for entry in pending_status] == ["0001_initial", "0002_add_body"]
    assert all(not entry["applied"] for entry in pending_status)

    applied = await migrate(db, mig_dir)
    assert applied == ["0001_initial", "0002_add_body"]
    assert await applied_migrations(db) == ["0001_initial", "0002_add_body"]
    assert db.tx_events == ["BEGIN", "COMMIT", "BEGIN", "COMMIT"]

    # Idempotent second migrate
    assert await migrate(db, mig_dir) == []

    # Rollback last migration
    rolled_back = await rollback(db, mig_dir, steps=1)
    assert rolled_back == ["0002_add_body"]
    assert await applied_migrations(db) == ["0001_initial"]

    after_rb_status = await migration_status(db, mig_dir)
    assert after_rb_status[0]["applied"] is True
    assert after_rb_status[1]["applied"] is False
