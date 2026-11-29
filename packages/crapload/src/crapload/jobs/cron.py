"""Pure-Python 5-field cron expression parser and scheduler."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from crapload.jobs.queue import JobQueue, default_task_registry
from crapload.logging import get_logger
from crapload.orm.fields import utc_now

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.jobs.models import JobRecord
    from crapload.redis import RedisClient

_logger = get_logger("jobs.cron")

_SHORTCUTS: dict[str, str] = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}


def _parse_cron_field(
    expr: str, min_val: int, max_val: int, *, is_dow: bool = False
) -> frozenset[int]:
    """Parse a single 5-field cron segment supporting ``*``, ``*/N``, ``a-b``, ``a-b/N``, ``a,b``."""
    raw = expr.strip()
    if not raw:
        raise ValueError("Empty cron field")

    values: set[int] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            raise ValueError(f"Empty list item in cron field {expr!r}")

        if "/" in token:
            range_part, step_part = token.split("/", 1)
            try:
                step = int(step_part)
            except ValueError as exc:
                raise ValueError(f"Invalid cron step {step_part!r} in {expr!r}") from exc
            if step <= 0:
                raise ValueError(f"Cron step must be positive in {expr!r}")
        else:
            range_part = token
            step = 1

        if range_part == "*":
            start, end = min_val, max_val
        elif "-" in range_part:
            lo_str, hi_str = range_part.split("-", 1)
            try:
                start, end = int(lo_str), int(hi_str)
            except ValueError as exc:
                raise ValueError(f"Invalid cron range {range_part!r} in {expr!r}") from exc
            if start > end:
                raise ValueError(f"Cron range start > end in {expr!r}")
        else:
            try:
                single = int(range_part)
            except ValueError as exc:
                raise ValueError(f"Invalid cron value {range_part!r} in {expr!r}") from exc
            if "/" in token:
                start, end = single, max_val
            else:
                start, end = single, single

        upper_limit = 7 if is_dow else max_val
        if start < min_val or end > upper_limit:
            raise ValueError(f"Cron value out of bounds [{min_val}..{upper_limit}] in {expr!r}")

        for val in range(start, end + 1, step):
            if is_dow and val == 7:
                values.add(0)
            else:
                values.add(val)

    return frozenset(values)


@dataclass(slots=True, frozen=True)
class CronExpression:
    """Compiled 5-field cron schedule (minute hour day_of_month month day_of_week)."""

    raw: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days_of_month: frozenset[int]
    months: frozenset[int]
    days_of_week: frozenset[int]
    dom_wildcard: bool
    dow_wildcard: bool

    @classmethod
    def parse(cls, expr: str) -> CronExpression:
        """Parse a standard 5-field cron expression or ``@hourly``/``@daily`` shortcut."""
        normalized = _SHORTCUTS.get(expr.strip().lower(), expr.strip())
        parts = normalized.split()
        if len(parts) != 5:
            raise ValueError(
                f"Cron expression must have 5 fields (minute hour dom month dow), got {expr!r}"
            )
        min_s, hour_s, dom_s, month_s, dow_s = parts
        return cls(
            raw=expr,
            minutes=_parse_cron_field(min_s, 0, 59),
            hours=_parse_cron_field(hour_s, 0, 23),
            days_of_month=_parse_cron_field(dom_s, 1, 31),
            months=_parse_cron_field(month_s, 1, 12),
            days_of_week=_parse_cron_field(dow_s, 0, 6, is_dow=True),
            dom_wildcard=dom_s.strip() == "*",
            dow_wildcard=dow_s.strip() == "*",
        )

    def matches(self, dt: datetime) -> bool:
        """Return True if ``dt`` (minute-resolution) matches this cron schedule."""
        if dt.minute not in self.minutes:
            return False
        if dt.hour not in self.hours:
            return False
        if dt.month not in self.months:
            return False

        # Python weekday(): Monday=0..Sunday=6; Cron: Sunday=0, Monday=1..Saturday=6.
        cron_dow = (dt.weekday() + 1) % 7
        dom_match = dt.day in self.days_of_month
        dow_match = cron_dow in self.days_of_week

        if not self.dom_wildcard and not self.dow_wildcard:
            return dom_match or dow_match
        return dom_match and dow_match


@dataclass(slots=True)
class CronJob:
    """Declarative scheduled recurring background job."""

    name: str
    schedule: str
    task_name: str
    payload: dict[str, Any] = field(default_factory=dict)
    queue: str = "default"
    max_attempts: int = 3
    enabled: bool = True
    _compiled: CronExpression | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self._compiled = CronExpression.parse(self.schedule)

    def matches(self, dt: datetime) -> bool:
        """Return True if this job is enabled and its cron schedule matches ``dt``."""
        if not self.enabled:
            return False
        if self._compiled is None:
            self._compiled = CronExpression.parse(self.schedule)
        return self._compiled.matches(dt)


class CronScheduler:
    """Registry and evaluator for ``CronJob`` definitions."""

    def __init__(self) -> None:
        self._jobs: dict[str, CronJob] = {}
        self._last_run_minute: dict[str, datetime] = {}

    def register(self, job: CronJob) -> CronJob:
        """Register or replace a ``CronJob`` by name."""
        self._jobs[job.name] = job
        return job

    def all(self) -> list[CronJob]:
        """Return all registered ``CronJob`` entries."""
        return list(self._jobs.values())

    def due_jobs(self, now: datetime) -> list[CronJob]:
        """Return all enabled ``CronJob`` entries matching ``now``."""
        return [job for job in self._jobs.values() if job.matches(now)]

    async def run_due(
        self,
        now: datetime | None = None,
        queue: JobQueue | None = None,
        db: DatabasePool | None = None,
        *,
        redis: RedisClient | None = None,
    ) -> list[JobRecord]:
        """Enqueue all due cron jobs for the current minute bucket (deduplicated per minute)."""
        current = now or utc_now()
        if current.tzinfo is None:
            current = current.replace(tzinfo=UTC)
        minute_bucket = current.replace(second=0, microsecond=0)
        jq = queue or JobQueue(registry=default_task_registry)

        enqueued: list[JobRecord] = []
        for job in self.due_jobs(current):
            if self._last_run_minute.get(job.name) == minute_bucket:
                continue
            if redis is not None:
                lock_key = f"crapload:cron:{job.name}:{minute_bucket.isoformat()}"
                try:
                    acquired = await redis.set(lock_key, "1", ex=65, nx=True)
                    if not acquired:
                        self._last_run_minute[job.name] = minute_bucket
                        continue
                except Exception as exc:
                    _logger.warning("Cron Redis lock failed for %s: %s", job.name, exc)
            record = await jq.enqueue(
                job.task_name,
                payload=dict(job.payload),
                queue=job.queue,
                max_attempts=job.max_attempts,
                run_at=current,
                db=db,
            )
            self._last_run_minute[job.name] = minute_bucket
            enqueued.append(record)
        return enqueued


default_cron_scheduler = CronScheduler()

__all__ = [
    "CronExpression",
    "CronJob",
    "CronScheduler",
    "default_cron_scheduler",
]
