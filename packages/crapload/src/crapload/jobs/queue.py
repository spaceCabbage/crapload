"""Persistent PostgreSQL SKIP LOCKED job queue, task registry, retries, and DLQ."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import os
import socket
import traceback
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, overload

from crapload.db.dialect import quote_ident
from crapload.db.pool import DatabasePool
from crapload.di import compile_callable, resolve_and_call
from crapload.http.metrics import MetricsRegistry, default_registry
from crapload.jobs.models import DeadLetterJob, JobRecord
from crapload.logging import get_logger
from crapload.orm.fields import utc_now
from crapload.orm.queryset import get_default_db

if TYPE_CHECKING:
    pass

_logger = get_logger("jobs")

type TaskHandler = Callable[..., Any]


def build_claim_sql(table_name: str | None = None) -> str:
    """Build the atomic PostgreSQL ``FOR UPDATE SKIP LOCKED`` job claim SQL."""
    tbl = quote_ident(table_name or JobRecord._meta.table_name)
    return (
        f"WITH next_job AS (\n"
        f'    SELECT "id"\n'
        f"    FROM {tbl}\n"
        f"    WHERE \"status\" = 'pending'\n"
        f'      AND "queue" = %s\n'
        f'      AND "run_at" <= %s\n'
        f'    ORDER BY "run_at" ASC, "created_at" ASC\n'
        f"    FOR UPDATE SKIP LOCKED\n"
        f"    LIMIT 1\n"
        f")\n"
        f"UPDATE {tbl}\n"
        f"SET \"status\" = 'running',\n"
        f'    "locked_at" = %s,\n'
        f'    "locked_by" = %s,\n'
        f'    "attempts" = "attempts" + 1,\n'
        f'    "updated_at" = %s\n'
        f"FROM next_job\n"
        f'WHERE {tbl}."id" = next_job."id"\n'
        f"RETURNING {tbl}.*"
    )


class TaskDefinition:
    """Registered background task wrapping an async or sync Python callable."""

    def __init__(
        self,
        fn: TaskHandler,
        *,
        name: str,
        queue: str = "default",
        max_attempts: int = 3,
        registry: TaskRegistry | None = None,
    ) -> None:
        self.fn = fn
        self.name = name
        self.queue = queue
        self.max_attempts = max(1, int(max_attempts))
        self.registry = registry
        self.__name__ = getattr(fn, "__name__", name)
        self.__qualname__ = getattr(fn, "__qualname__", name)
        self.__doc__ = getattr(fn, "__doc__", None)
        try:
            self._param_names = frozenset(inspect.signature(fn).parameters.keys())
        except (TypeError, ValueError):
            self._param_names = frozenset()

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.fn(*args, **kwargs)

    async def invoke(
        self,
        payload: dict[str, Any] | None = None,
        *,
        di: Any = None,
        app: Any = None,
    ) -> Any:
        """Execute the task handler with a persisted JSON payload and optional DI injection."""
        data = dict(payload or {})
        if "__args__" in data or "__kwargs__" in data:
            args = list(data.get("__args__", ()))
            kwargs = dict(data.get("__kwargs__", {}))
            result = self.fn(*args, **kwargs)
        else:
            compiled = compile_callable(
                self.fn,
                known_types=getattr(di, "_known_types_by_name", None),
            )
            if any(p.name not in data for p in compiled.params):
                return await resolve_and_call(
                    self.fn,
                    container=di,
                    app=app,
                    extra_kwargs=data,
                )
            result = self.fn(**data)
        if inspect.isawaitable(result):
            return await result
        return result

    async def enqueue(
        self,
        payload: dict[str, Any] | None = None,
        *,
        queue: str | None = None,
        max_attempts: int | None = None,
        run_at: datetime | None = None,
        db: DatabasePool | None = None,
        job_queue: JobQueue | None = None,
    ) -> JobRecord:
        """Persist a new ``JobRecord`` for this task."""
        jq = job_queue or JobQueue(registry=self.registry or default_task_registry)
        return await jq.enqueue(
            self.name,
            payload=dict(payload or {}),
            queue=queue or self.queue,
            max_attempts=self.max_attempts if max_attempts is None else max_attempts,
            run_at=run_at,
            db=db,
        )

    async def delay(self, *args: Any, **kwargs: Any) -> JobRecord:
        """Enqueue this task with positional and/or keyword arguments."""
        db = kwargs.pop("db", None) if "db" not in self._param_names else None
        run_at = kwargs.pop("run_at", None) if "run_at" not in self._param_names else None
        queue = kwargs.pop("queue", None) if "queue" not in self._param_names else None
        max_attempts = (
            kwargs.pop("max_attempts", None) if "max_attempts" not in self._param_names else None
        )
        job_queue = kwargs.pop("job_queue", None) if "job_queue" not in self._param_names else None

        if args:
            payload: dict[str, Any] = {"__args__": list(args), "__kwargs__": dict(kwargs)}
        else:
            payload = dict(kwargs)

        return await self.enqueue(
            payload,
            queue=queue,
            max_attempts=max_attempts,
            run_at=run_at,
            db=db,
            job_queue=job_queue,
        )


class TaskRegistry:
    """Registry mapping task names to ``TaskDefinition`` handlers."""

    def __init__(self) -> None:
        self._tasks: dict[str, TaskDefinition] = {}

    def register(
        self,
        fn: TaskHandler,
        *,
        name: str | None = None,
        queue: str = "default",
        max_attempts: int = 3,
    ) -> TaskDefinition:
        """Register a task callable and return its ``TaskDefinition``."""
        task_name = name or f"{fn.__module__}.{fn.__qualname__}"
        definition = TaskDefinition(
            fn,
            name=task_name,
            queue=queue,
            max_attempts=max_attempts,
            registry=self,
        )
        self._tasks[task_name] = definition
        return definition

    def get(self, name: str) -> TaskDefinition | None:
        """Look up a registered task by name."""
        return self._tasks.get(name)

    def all(self) -> dict[str, TaskDefinition]:
        """Return a shallow copy of all registered tasks."""
        return dict(self._tasks)

    def clear(self) -> None:
        """Remove all registered tasks."""
        self._tasks.clear()


default_task_registry = TaskRegistry()


@overload
def task(fn: TaskHandler) -> TaskDefinition: ...


@overload
def task(
    name: str | None = None,
    *,
    queue: str = "default",
    max_attempts: int = 3,
    registry: TaskRegistry | None = None,
) -> Callable[[TaskHandler], TaskDefinition]: ...


def task(
    name: str | TaskHandler | None = None,
    *,
    queue: str = "default",
    max_attempts: int = 3,
    registry: TaskRegistry | None = None,
) -> TaskDefinition | Callable[[TaskHandler], TaskDefinition]:
    """Decorator registering an async or sync background task in ``TaskRegistry``."""
    target_registry = registry or default_task_registry
    if callable(name):
        return target_registry.register(name, queue=queue, max_attempts=max_attempts)

    explicit_name = name

    def decorator(fn: TaskHandler) -> TaskDefinition:
        return target_registry.register(
            fn,
            name=explicit_name,
            queue=queue,
            max_attempts=max_attempts,
        )

    return decorator


class JobQueue:
    """PostgreSQL-backed persistent job queue with retries, DLQ, and metrics."""

    def __init__(
        self,
        registry: TaskRegistry | None = None,
        *,
        worker_id: str | None = None,
        metrics: MetricsRegistry | None = None,
        di: Any = None,
        app: Any = None,
    ) -> None:
        self.registry = registry or default_task_registry
        self.worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}"
        self.metrics = metrics or default_registry
        self.di = di
        self.app = app

    def claim_sql(self) -> str:
        """Return the Postgres ``FOR UPDATE SKIP LOCKED`` atomic claim SQL."""
        return build_claim_sql(JobRecord._meta.table_name)

    async def refresh_queue_depth(self, db: DatabasePool | None = None) -> int:
        """Query pending job count and update ``jobs_queue_depth`` gauge."""
        pool = db or get_default_db()
        try:
            depth = await JobRecord.objects.filter(status="pending").count(db=pool)
        except Exception:
            return 0
        self.metrics.set_gauge("jobs_queue_depth", float(depth))
        return depth

    async def enqueue(
        self,
        task_name: str,
        payload: dict[str, Any] | None = None,
        *,
        queue: str = "default",
        max_attempts: int = 3,
        run_at: datetime | None = None,
        db: DatabasePool | None = None,
    ) -> JobRecord:
        """Create and persist a pending ``JobRecord`` and update queue depth metrics."""
        pool = db or get_default_db()
        job = await JobRecord.objects.create(
            db=pool,
            task_name=task_name,
            queue=queue,
            payload=dict(payload or {}),
            status="pending",
            attempts=0,
            max_attempts=max(1, int(max_attempts)),
            run_at=run_at or utc_now(),
            locked_at=None,
            locked_by="",
            last_error="",
        )
        await self.refresh_queue_depth(pool)
        return job

    async def _claim_fallback(
        self,
        pool: DatabasePool,
        queue: str,
        current_time: datetime,
    ) -> JobRecord | None:
        """Fallback claim using ``QuerySet``/``execute`` for non-Postgres test doubles."""
        candidate = (
            await JobRecord.objects.filter(
                status="pending",
                queue=queue,
                run_at__lte=current_time,
            )
            .order_by("run_at", "created_at")
            .first(db=pool)
        )
        if candidate is None:
            return None

        tbl = quote_ident(JobRecord._meta.table_name)
        new_attempts = int(candidate.attempts or 0) + 1
        updated = await pool.execute(
            f'UPDATE {tbl} SET "status" = %s, "locked_at" = %s, "locked_by" = %s, '
            f'"attempts" = %s, "updated_at" = %s WHERE "id" = %s AND "status" = %s',
            [
                "running",
                current_time,
                self.worker_id,
                new_attempts,
                current_time,
                candidate.pk,
                "pending",
            ],
        )
        if not updated:
            return None

        candidate.status = "running"
        candidate.locked_at = current_time
        candidate.locked_by = self.worker_id
        candidate.attempts = new_attempts
        candidate.updated_at = current_time
        return candidate

    async def claim_next(
        self,
        queue: str = "default",
        db: DatabasePool | None = None,
        *,
        now: datetime | None = None,
    ) -> JobRecord | None:
        """Atomically claim the next due pending job using ``FOR UPDATE SKIP LOCKED``."""
        pool = db or get_default_db()
        current_time = now or utc_now()
        sql = self.claim_sql()
        params = [queue, current_time, current_time, self.worker_id, current_time]

        row: dict[str, Any] | None = None
        used_fallback = False
        try:
            row = await pool.fetchone(sql, params)
        except (NotImplementedError, ValueError, SyntaxError):
            used_fallback = True
            return await self._claim_fallback(pool, queue, current_time)

        if row is not None:
            return JobRecord._from_row(row)

        if not used_fallback and not isinstance(pool, DatabasePool):
            return await self._claim_fallback(pool, queue, current_time)
        return None

    async def process_one(
        self,
        queue: str = "default",
        db: DatabasePool | None = None,
        *,
        now: datetime | None = None,
    ) -> JobRecord | None:
        """Claim and execute at most one due job, applying retry backoff or DLQ on failure."""
        pool = db or get_default_db()
        current_time = now or utc_now()
        job = await self.claim_next(queue=queue, db=pool, now=current_time)
        if job is None:
            await self.refresh_queue_depth(pool)
            return None

        definition = self.registry.get(job.task_name)
        try:
            if definition is None:
                raise LookupError(f"Unknown background task {job.task_name!r}")
            await definition.invoke(job.payload, di=self.di, app=self.app)
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            tb_text = traceback.format_exc()
            job.last_error = err_msg
            job.locked_at = None
            job.locked_by = ""

            if job.attempts < job.max_attempts:
                backoff_seconds = (2**job.attempts) * 5
                job.status = "pending"
                job.run_at = current_time + timedelta(seconds=backoff_seconds)
                await job.save(db=pool, force_update=True)
                _logger.warning(
                    "Background job failed; scheduled retry",
                    extra={
                        "job_id": job.pk,
                        "task_name": job.task_name,
                        "attempt": job.attempts,
                        "retry_in_seconds": backoff_seconds,
                    },
                )
            else:
                job.status = "failed"
                await job.save(db=pool, force_update=True)
                await DeadLetterJob.objects.create(
                    db=pool,
                    original_job_id=str(job.pk),
                    task_name=job.task_name,
                    queue=job.queue,
                    payload=dict(job.payload or {}),
                    error=err_msg,
                    traceback=tb_text,
                    failed_at=current_time,
                )
                _logger.error(
                    "Background job exhausted retries; moved to dead-letter queue",
                    extra={"job_id": job.pk, "task_name": job.task_name, "attempts": job.attempts},
                )
        else:
            job.status = "completed"
            job.locked_at = None
            job.locked_by = ""
            await job.save(db=pool, force_update=True)

        await self.refresh_queue_depth(pool)
        return job

    async def retry_dead_letter(
        self,
        dlq_id: str,
        db: DatabasePool | None = None,
        *,
        run_at: datetime | None = None,
    ) -> JobRecord:
        """Re-enqueue a ``DeadLetterJob`` as a fresh pending ``JobRecord`` and remove the DLQ entry."""
        pool = db or get_default_db()
        dlq = await DeadLetterJob.objects.get(db=pool, id=dlq_id)
        definition = self.registry.get(dlq.task_name)
        max_attempts = definition.max_attempts if definition is not None else 3

        job = await self.enqueue(
            dlq.task_name,
            payload=dict(dlq.payload or {}),
            queue=dlq.queue or "default",
            max_attempts=max_attempts,
            run_at=run_at or utc_now(),
            db=pool,
        )
        await dlq.delete(db=pool)
        await self.refresh_queue_depth(pool)
        return job

    async def run_worker(
        self,
        queues: Sequence[str] = ("default",),
        *,
        db: DatabasePool | None = None,
        poll_interval: float = 1.0,
        max_jobs: int | None = None,
        stop_event: asyncio.Event | None = None,
    ) -> int:
        """Poll queues and process jobs until ``stop_event`` is set or ``max_jobs`` reached."""
        pool = db or get_default_db()
        processed = 0
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            if max_jobs is not None and processed >= max_jobs:
                break

            did_work = False
            for queue_name in queues:
                job = await self.process_one(queue=queue_name, db=pool)
                if job is not None:
                    processed += 1
                    did_work = True
                    if max_jobs is not None and processed >= max_jobs:
                        break

            if not did_work:
                if stop_event is not None:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop_event.wait(), timeout=poll_interval)
                else:
                    await asyncio.sleep(poll_interval)

        return processed


__all__ = [
    "JobQueue",
    "TaskDefinition",
    "TaskRegistry",
    "build_claim_sql",
    "default_task_registry",
    "task",
]
