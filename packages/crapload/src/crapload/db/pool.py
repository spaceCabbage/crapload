"""Pure-stdlib asyncio connection pool over psycopg.AsyncConnection."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

import psycopg
from psycopg.rows import dict_row

from crapload.db.dialect import quote_ident
from crapload.db.profiler import current_profiler, record_query

type Params = Sequence[Any] | Mapping[str, Any] | None

_active_tx_conn: ContextVar[psycopg.AsyncConnection[dict[str, Any]] | None] = ContextVar(
    "_crapload_active_tx_conn",
    default=None,
)
_active_tx_depth: ContextVar[int] = ContextVar(
    "_crapload_active_tx_depth",
    default=0,
)


class DatabasePool:
    """Async PostgreSQL connection pool built on asyncio.Queue and psycopg.AsyncConnection."""

    def __init__(self, dsn: str, min_size: int = 2, max_size: int = 10) -> None:
        if min_size < 0:
            raise ValueError("min_size must be >= 0")
        if max_size < 1:
            raise ValueError("max_size must be >= 1")
        if min_size > max_size:
            raise ValueError("min_size must be <= max_size")

        self._dsn = dsn
        self._min_size = min_size
        self._max_size = max_size
        self._queue: asyncio.Queue[psycopg.AsyncConnection[dict[str, Any]]] = asyncio.Queue(
            maxsize=max_size
        )
        self._semaphore = asyncio.Semaphore(max_size)
        self._opened = False
        self._closed = False

    async def _create_connection(self) -> psycopg.AsyncConnection[dict[str, Any]]:
        return await psycopg.AsyncConnection.connect(
            self._dsn,
            autocommit=True,
            row_factory=dict_row,
        )

    async def open(self) -> None:
        """Pre-warm the pool with min_size connections."""
        if self._opened and not self._closed:
            return
        self._closed = False
        while self._queue.qsize() < self._min_size:
            conn = await self._create_connection()
            self._queue.put_nowait(conn)
        self._opened = True

    async def close(self) -> None:
        """Close all idle pooled connections and mark the pool closed."""
        self._closed = True
        self._opened = False
        while not self._queue.empty():
            try:
                conn = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if not conn.closed:
                await conn.close()

    @asynccontextmanager
    async def acquire(self) -> AsyncGenerator[psycopg.AsyncConnection[dict[str, Any]]]:
        """Acquire a connection from the pool, or reuse the active transaction connection."""
        tx_conn = _active_tx_conn.get()
        if tx_conn is not None:
            yield tx_conn
            return

        if self._closed:
            raise RuntimeError("DatabasePool is closed")

        await self._semaphore.acquire()
        conn: psycopg.AsyncConnection[dict[str, Any]] | None = None
        try:
            while not self._queue.empty():
                try:
                    candidate = self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if candidate.closed or candidate.broken:
                    if not candidate.closed:
                        await candidate.close()
                    continue
                conn = candidate
                break

            if conn is None:
                conn = await self._create_connection()

            yield conn
        finally:
            try:
                if conn is not None:
                    if self._closed or conn.closed or conn.broken:
                        if not conn.closed:
                            await conn.close()
                    else:
                        try:
                            self._queue.put_nowait(conn)
                        except asyncio.QueueFull:
                            await conn.close()
            finally:
                self._semaphore.release()

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[psycopg.AsyncConnection[dict[str, Any]]]:
        """Run a block inside a database transaction, using SAVEPOINTs for nesting."""
        existing = _active_tx_conn.get()
        if existing is not None:
            depth = _active_tx_depth.get() + 1
            sp_name = quote_ident(f"_crapload_sp_{depth}")
            await existing.execute(f"SAVEPOINT {sp_name}")
            depth_token = _active_tx_depth.set(depth)
            try:
                yield existing
            except BaseException:
                await existing.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                raise
            else:
                await existing.execute(f"RELEASE SAVEPOINT {sp_name}")
            finally:
                _active_tx_depth.reset(depth_token)
            return

        async with self.acquire() as conn:
            await conn.execute("BEGIN")
            conn_token = _active_tx_conn.set(conn)
            depth_token = _active_tx_depth.set(1)
            try:
                yield conn
            except BaseException:
                if not conn.closed:
                    await conn.execute("ROLLBACK")
                raise
            else:
                await conn.execute("COMMIT")
            finally:
                _active_tx_depth.reset(depth_token)
                _active_tx_conn.reset(conn_token)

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


__all__ = ["DatabasePool"]
