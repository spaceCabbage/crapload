"""Tests for Phase 1b ORM extensions: VectorField, SoftDeleteModel, VersionedModel."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from crapload.migrate.diff import AddIndex, CreateTable, diff_schemas
from crapload.migrate.schema import SchemaState, introspect_models
from crapload.orm import (
    ConcurrencyError,
    Field,
    SoftDeleteModel,
    ValidationError,
    VectorField,
    VersionedModel,
)


class _VectorDoc(VersionedModel, SoftDeleteModel):
    title: str = Field(max_length=120)
    embedding: list[float] = VectorField(dimensions=3, hnsw=True, distance="cosine")

    class Meta:
        table_name = "test_vector_docs"


class _FakeDB:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...] | None]] = []
        self.next_fetchone: dict[str, Any] | None = None
        self.next_fetchall: list[dict[str, Any]] = []

    async def execute(self, sql: str, params: tuple[Any, ...] | list[Any] | None = None) -> int:
        self.calls.append((sql, tuple(params) if params is not None else None))
        return 1

    async def fetchone(
        self, sql: str, params: tuple[Any, ...] | list[Any] | None = None
    ) -> dict[str, Any] | None:
        self.calls.append((sql, tuple(params) if params is not None else None))
        return self.next_fetchone

    async def fetchall(
        self, sql: str, params: tuple[Any, ...] | list[Any] | None = None
    ) -> list[dict[str, Any]]:
        self.calls.append((sql, tuple(params) if params is not None else None))
        return list(self.next_fetchall)


def test_vector_field_sql_hnsw_and_nearest() -> None:
    schema = introspect_models([_VectorDoc])
    ops = diff_schemas(SchemaState(), schema)

    create_ops = [op for op in ops if isinstance(op, CreateTable)]
    assert len(create_ops) == 1
    assert 'VECTOR(3)' in create_ops[0].to_sql()

    hnsw_ops = [op for op in ops if isinstance(op, AddIndex) and op.index.method == "hnsw"]
    assert len(hnsw_ops) == 1
    assert "USING hnsw" in hnsw_ops[0].to_sql()
    assert "vector_cosine_ops" in hnsw_ops[0].to_sql()

    qs = _VectorDoc.objects.nearest("embedding", [0.1, 0.2, 0.3], metric="cosine", limit=5)
    sql, params = qs.to_sql()
    assert '"deleted_at" IS NULL' in sql
    assert '<=> %s::vector' in sql
    assert "LIMIT %s" in sql
    assert params == ["[0.1, 0.2, 0.3]", 5]

    qs_l2 = _VectorDoc.all_objects.nearest("embedding", [1, 2, 3], metric="l2")
    sql_l2, _ = qs_l2.to_sql()
    assert '"deleted_at" IS NULL' not in sql_l2
    assert '<-> %s::vector' in sql_l2

    with pytest.raises(ValidationError):
        _VectorDoc(title="bad", embedding=[0.1, 0.2]).validate()
    with pytest.raises(ValidationError):
        _VectorDoc(title="nan", embedding=[0.1, float("nan"), 0.3]).validate()


def test_soft_delete_and_versioned_sql_and_concurrency() -> None:
    active_sql, _ = _VectorDoc.objects.to_sql()
    all_sql, _ = _VectorDoc.all_objects.to_sql()
    with_del_sql, _ = _VectorDoc.objects.with_deleted().to_sql()
    only_del_sql, _ = _VectorDoc.objects.only_deleted().to_sql()

    assert '"deleted_at" IS NULL' in active_sql
    assert '"deleted_at" IS NULL' not in all_sql
    assert '"deleted_at" IS NULL' not in with_del_sql
    assert '"deleted_at" IS NOT NULL' in only_del_sql


async def test_soft_delete_and_versioned_lifecycle() -> None:
    db = _FakeDB()
    doc = _VectorDoc(title="hello", embedding=[0.5, 0.25, 0.25])
    doc.validate()
    assert doc.embedding == [0.5, 0.25, 0.25]
    assert _VectorDoc._meta.fields["embedding"].from_db("[0.5, 0.25, 0.25]") == [0.5, 0.25, 0.25]
    assert doc.version == 1

    # Insert
    db.next_fetchone = {
        "id": doc.id,
        "title": "hello",
        "embedding": "[0.5, 0.25, 0.25]",
        "version": 1,
        "deleted_at": None,
        "created_at": doc.created_at,
        "updated_at": doc.updated_at,
    }
    await doc.save(db=db)  # type: ignore[arg-type]

    # Optimistic update succeeds
    db.next_fetchone = {
        "id": doc.id,
        "title": "updated",
        "embedding": "[0.5, 0.25, 0.25]",
        "version": 2,
        "deleted_at": None,
        "created_at": doc.created_at,
        "updated_at": doc.updated_at,
    }
    doc.title = "updated"
    await doc.save(db=db)  # type: ignore[arg-type]
    assert doc.version == 2
    assert '"version" = "version" + 1' in db.calls[-1][0]

    # Soft delete & restore
    now = datetime.now(UTC)
    db.next_fetchone = {
        "id": doc.id,
        "title": "updated",
        "embedding": "[0.5, 0.25, 0.25]",
        "version": 3,
        "deleted_at": now,
        "created_at": now,
        "updated_at": now,
    }
    await doc.soft_delete(db=db)  # type: ignore[arg-type]
    assert doc.deleted_at is not None

    db.next_fetchone = {
        "id": doc.id,
        "title": "updated",
        "embedding": "[0.5, 0.25, 0.25]",
        "version": 4,
        "deleted_at": None,
        "created_at": now,
        "updated_at": now,
    }
    await doc.restore(db=db)  # type: ignore[arg-type]
    assert doc.deleted_at is None

    # Stale version triggers ConcurrencyError
    db.next_fetchone = None
    doc.title = "stale"
    with pytest.raises(ConcurrencyError):
        await doc.save(db=db)  # type: ignore[arg-type]
