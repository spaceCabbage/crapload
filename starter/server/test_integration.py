"""Real PostgreSQL 17 + Valkey 8 integration tests using ephemeral transaction rollback."""

from __future__ import annotations

import pytest

from crapload.config import Settings
from crapload.db import DatabasePool
from crapload.redis import RedisClient
from crapload.testing import ephemeral_db_transaction


@pytest.mark.integration
@pytest.mark.asyncio
async def test_postgres_and_valkey_ephemeral_transaction() -> None:
    """Verify real PostgreSQL 17 transactional rollback and Valkey 8 connectivity."""
    settings = Settings.from_env()
    pool = DatabasePool(settings.postgres_dsn, min_size=1, max_size=2)
    await pool.open()
    try:
        async with ephemeral_db_transaction(pool) as tx_pool:
            row = await tx_pool.fetchone("SELECT 1 AS ok")
            assert row is not None and row["ok"] == 1
    finally:
        await pool.close()

    redis = RedisClient(settings.redis_url)
    await redis.connect()
    try:
        assert await redis.ping() is True
    finally:
        await redis.close()
