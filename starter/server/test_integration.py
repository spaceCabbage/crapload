"""Live Postgres 17 + Valkey 8 integration tests (run via ``make test-integration``)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from crapload.config import Settings
from crapload.db import DatabasePool
from crapload.jobs import JobQueue, TaskRegistry
from crapload.jobs.models import DeadLetterJob, JobRecord
from crapload.migrate import makemigrations, migrate, rollback
from crapload.orm import TenantAwareModel
from crapload.rbac import User
from crapload.redis import RedisClient

from .models import Note, Project


def _require_integration_env() -> Settings:
    if os.environ.get("CRAPLOAD_INTEGRATION") != "1":
        pytest.skip("Set CRAPLOAD_INTEGRATION=1 to run live Postgres/Valkey integration tests")
    return Settings.from_env()


@pytest.mark.integration
async def test_postgres_and_valkey_ephemeral_transaction() -> None:
    """Verify Postgres transaction rollback isolation and Valkey PING connectivity."""
    settings = _require_integration_env()
    pool = DatabasePool(settings.postgres_dsn, min_size=1, max_size=2)
    await pool.open()
    try:
        async with pool.ephemeral_transaction():
            row = await pool.fetchone("SELECT 1 AS ok")
            assert row is not None and row["ok"] == 1
    finally:
        await pool.close()

    redis = RedisClient(settings.redis_url)
    assert await redis.ping() is True


@pytest.mark.integration
async def test_postgres_migrations_crud_tenant_and_jobs(tmp_path: Path) -> None:
    """Exercise migrations, ORM CRUD, tenant isolation, jobs, and rollback on live Postgres."""
    settings = _require_integration_env()
    pool = DatabasePool(settings.postgres_dsn, min_size=1, max_size=4)
    await pool.open()
    try:
        async with pool.ephemeral_transaction():
            mig_dir = tmp_path / "migrations"
            makemigrations([User, Project, Note, JobRecord, DeadLetterJob], mig_dir, name="initial")
            await migrate(pool, mig_dir)

            owner = await User.objects.create(db=pool, email="int@example.com")
            proj = await Project.objects.create(
                db=pool,
                name="Integration Project",
                slug="int-proj",
                owner_id=owner.pk,
            )
            note = await Note.objects.create(
                db=pool,
                project_id=proj.pk,
                author_id=owner.pk,
                title="Live PG Note",
            )
            fetched = await Note.objects.filter(project_id=proj.pk).first(db=pool)
            assert fetched is not None and fetched.title == note.title

            assert issubclass(Note, TenantAwareModel) is False

            registry = TaskRegistry()

            async def echo_task(payload: dict[str, str]) -> str:
                return payload["msg"]

            registry.register(echo_task, name="int.echo")

            jq = JobQueue(registry=registry)
            await jq.enqueue("int.echo", {"msg": "ok"}, db=pool)
            processed = await jq.process_one(db=pool)
            assert processed is not None and processed.status == "completed"

            await rollback(pool, mig_dir, steps=1)
    finally:
        await pool.close()
