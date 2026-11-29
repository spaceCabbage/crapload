"""Async PostgreSQL connection pool backed by ``psycopg_pool.AsyncConnectionPool``."""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from crapload.db.dialect import quote_ident
from crapload.db.profiler import current_profiler, record_query

type Params = Sequence[Any] | Mapping[str, Any] | None


class DatabasePool:
    """Async PostgreSQL connection pool built on ``psycopg_pool.AsyncConnectionPool``."""

    def __init__(
        self,
        dsn: str,
        min_size: int = 2,
        max_size: int = 10,
        *,
        timeout: float = 30.0,
        max_lifetime: float = 3600.0,
        max_idle: float = 600.0,
        reconnect_timeout: float = 300.0,
    ) -> None:
        if min_size < 0:
            raise ValueError("min_size must be >= 0")
        if max_size < 1:
            raise ValueError("max_size must be >= 1")
        if min_size > max_size:
            raise ValueError("min_size must be <= max_size")
        if timeout <= 0:
            raise ValueError("timeout must be > 0")

        self._dsn = dsn
        self._min_size = min_size
        self._max_size = max_size
        self._timeout = float(timeout)
        self._max_lifetime = float(max_lifetime)
        self._max_idle = float(max_idle)
        self._reconnect_timeout = float(reconnect_timeout)
        self._opened = False
        self._closed = False

        # Pool-scoped transaction ContextVars prevent cross-pool state collisions.
        self._tx_conn_var: ContextVar[psycopg.AsyncConnection[dict[str, Any]] | None] = ContextVar(
            f"_crapload_tx_conn_{id(self)}",
            default=None,
        )
        self._tx_depth_var: ContextVar[int] = ContextVar(
            f"_crapload_tx_depth_{id(self)}",
            default=0,
        )

        self._pool: AsyncConnectionPool[psycopg.AsyncConnection[dict[str, Any]]] = (
            AsyncConnectionPool(
                conninfo=self._dsn,
                min_size=self._min_size,
                max_size=self._max_size,
                timeout=self._timeout,
                max_lifetime=self._max_lifetime,
                max_idle=self._max_idle,
                reconnect_timeout=self._reconnect_timeout,
                check=AsyncConnectionPool.check_connection,
                open=False,
                kwargs={"autocommit": True, "row_factory": dict_row},
            )
        )

    async def _create_connection(self) -> psycopg.AsyncConnection[dict[str, Any]]:
        return await psycopg.AsyncConnection.connect(
            self._dsn,
            autocommit=True,
            row_factory=dict_row,
        )

    async def open(self) -> None:
        """Open the underlying ``AsyncConnectionPool`` and wait for ``min_size`` readiness."""
        if self._opened and not self._closed:
            return
        self._closed = False
        await self._pool.open(wait=True, timeout=self._timeout)
        self._opened = True

    async def close(self) -> None:
        """Close all pooled connections and mark the pool closed."""
        self._closed = True
        self._opened = False
        await self._pool.close()

    @asynccontextmanager
    async def acquire(
        self,
        *,
        timeout: float | None = None,
    ) -> AsyncGenerator[psycopg.AsyncConnection[dict[str, Any]]]:
        """Acquire a connection from the pool, or reuse this pool's active transaction."""
        tx_conn = self._tx_conn_var.get()
        if tx_conn is not None:
            yield tx_conn
            return

        if self._closed:
            raise RuntimeError("DatabasePool is closed")
        if not self._opened:
            await self.open()

        async with self._pool.connection(timeout=timeout) as conn:
            yield conn

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[psycopg.AsyncConnection[dict[str, Any]]]:
        """Run a block inside a database transaction, using SAVEPOINTs for nesting."""
        existing = self._tx_conn_var.get()
        if existing is not None:
            depth = self._tx_depth_var.get() + 1
            sp_name = quote_ident(f"_crapload_sp_{depth}")
            await existing.execute(f"SAVEPOINT {sp_name}")
            depth_token = self._tx_depth_var.set(depth)
            try:
                yield existing
            except BaseException:
                await existing.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                raise
            else:
                await existing.execute(f"RELEASE SAVEPOINT {sp_name}")
            finally:
                self._tx_depth_var.reset(depth_token)
            return

        async with self.acquire() as conn:
            await conn.execute("BEGIN")
            conn_token = self._tx_conn_var.set(conn)
            depth_token = self._tx_depth_var.set(1)
            try:
                yield conn
            except BaseException:
                if not conn.closed:
                    await conn.execute("ROLLBACK")
                raise
            else:
                await conn.execute("COMMIT")
            finally:
                self._tx_depth_var.reset(depth_token)
                self._tx_conn_var.reset(conn_token)

    @asynccontextmanager
    async def ephemeral_transaction(
        self,
    ) -> AsyncGenerator[psycopg.AsyncConnection[dict[str, Any]]]:
        """Run a block in an isolated transaction + savepoint and always roll back on exit."""
        existing = self._tx_conn_var.get()
        if existing is not None:
            depth = self._tx_depth_var.get() + 1
            sp_name = quote_ident(f"_crapload_ephemeral_{depth}")
            await existing.execute(f"SAVEPOINT {sp_name}")
            depth_token = self._tx_depth_var.set(depth)
            try:
                yield existing
            finally:
                try:
                    if not existing.closed:
                        await existing.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                        await existing.execute(f"RELEASE SAVEPOINT {sp_name}")
                finally:
                    self._tx_depth_var.reset(depth_token)
            return

        async with self.acquire() as conn:
            await conn.execute("BEGIN")
            sp_name = quote_ident("_crapload_ephemeral_1")
            await conn.execute(f"SAVEPOINT {sp_name}")
            conn_token = self._tx_conn_var.set(conn)
            depth_token = self._tx_depth_var.set(1)
            try:
                yield conn
            finally:
                try:
                    if not conn.closed:
                        await conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                        await conn.execute("ROLLBACK")
                finally:
                    self._tx_depth_var.reset(depth_token)
                    self._tx_conn_var.reset(conn_token)

    async def execute(self, sql: str, params: Params = None) -> int:
        """Execute a SQL statement and return the affected rowcount."""
        t0 = time.perf_counter() if current_profiler() is not None else 0.0
        async with self.acquire() as conn:
            cur = await conn.execute(sql, params)
            if t0:
                record_query(sql, (time.perf_counter() - t0) * 1000.0)
            return cur.rowcount

    async def fetchone(self, sql: str, params: Params = None) -> dict[str, Any] | None:
        """Execute a SQL query and return the first row as a dict, or None."""
        t0 = time.perf_counter() if current_profiler() is not None else 0.0
        async with self.acquire() as conn:
            cur = await conn.execute(sql, params)
            row = await cur.fetchone()
            if t0:
                record_query(sql, (time.perf_counter() - t0) * 1000.0)
            return dict(row) if row is not None else None

    async def fetchall(self, sql: str, params: Params = None) -> list[dict[str, Any]]:
        """Execute a SQL query and return all rows as a list of dicts."""
        t0 = time.perf_counter() if current_profiler() is not None else 0.0
        async with self.acquire() as conn:
            cur = await conn.execute(sql, params)
            rows = await cur.fetchall()
            if t0:
                record_query(sql, (time.perf_counter() - t0) * 1000.0)
            return [dict(row) for row in rows]

    async def ping(self) -> bool:
        """Verify database connectivity with SELECT 1."""
        try:
            row = await self.fetchone("SELECT 1 AS ok")
            return bool(row and row.get("ok") == 1)
        except Exception:
            return False

    async def listen(self, channel: str) -> AsyncGenerator[str]:
        """Subscribe to a PostgreSQL LISTEN/NOTIFY channel and yield payloads."""
        ident = quote_ident(channel)
        conn = await self._create_connection()
        try:
            await conn.execute(f"LISTEN {ident}")
            async for notify in conn.notifies():
                yield notify.payload
        finally:
            if not conn.closed:
                await conn.close()


__all__ = ["DatabasePool", "PoolTimeout"]
