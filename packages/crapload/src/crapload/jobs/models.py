"""ORM models for persistent background jobs and dead-letter queue records."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from crapload.orm import BaseModel, Field, JSONField
from crapload.orm.fields import utc_now


class JobRecord(BaseModel):
    """Persistent PostgreSQL background job record."""

    task_name: str = Field(max_length=200, index=True, python_type=str)
    queue: str = Field(max_length=100, default="default", index=True, python_type=str)
    payload: dict[str, Any] = JSONField(default_factory=dict, python_type=dict)
    status: str = Field(
        max_length=20,
        default="pending",
        choices=("pending", "running", "completed", "failed"),
        index=True,
        python_type=str,
    )
    attempts: int = Field(default=0, python_type=int)
    max_attempts: int = Field(default=3, python_type=int)
    run_at: datetime = Field(default_factory=utc_now, index=True, python_type=datetime)
    locked_at: datetime | None = Field(nullable=True, default=None, python_type=datetime)
    locked_by: str = Field(max_length=120, default="", python_type=str)
    last_error: str = Field(default="", python_type=str)


class DeadLetterJob(BaseModel):
    """Dead-letter queue record storing exhausted background jobs for inspection/retry."""

    original_job_id: str = Field(max_length=26, index=True, python_type=str)
    task_name: str = Field(max_length=200, index=True, python_type=str)
    queue: str = Field(max_length=100, default="default", python_type=str)
    payload: dict[str, Any] = JSONField(default_factory=dict, python_type=dict)
    error: str = Field(default="", python_type=str)
    traceback: str = Field(default="", python_type=str)
    failed_at: datetime = Field(default_factory=utc_now, index=True, python_type=datetime)


__all__ = ["DeadLetterJob", "JobRecord"]
