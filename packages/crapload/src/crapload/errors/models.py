"""ORM models for grouped error inbox tracking and individual error events."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from crapload.orm import BaseModel, Field, ForeignKey, JSONField
from crapload.orm.fields import utc_now


class ErrorGroup(BaseModel):
    """Deduplicated error group keyed by a stable SHA-256 stack fingerprint."""

    fingerprint: str = Field(unique=True, max_length=64, python_type=str)
    title: str = Field(max_length=300, python_type=str)
    source: str = Field(
        max_length=20,
        default="server",
        choices=("server", "browser"),
        index=True,
        python_type=str,
    )
    level: str = Field(max_length=20, default="error", index=True, python_type=str)
    count: int = Field(default=1, python_type=int)
    status: str = Field(
        max_length=20,
        default="open",
        choices=("open", "resolved", "ignored"),
        index=True,
        python_type=str,
    )
    last_seen_at: datetime = Field(default_factory=utc_now, index=True, python_type=datetime)
    sample_stack: str = Field(default="", python_type=str)


class ErrorEvent(BaseModel):
    """Individual server or browser error occurrence linked to an ``ErrorGroup``."""

    group: ErrorGroup = ForeignKey(ErrorGroup, on_delete="CASCADE")
    message: str = Field(default="", python_type=str)
    stack: str = Field(default="", python_type=str)
    url: str = Field(max_length=1000, default="", python_type=str)
    user_id: str | None = Field(
        nullable=True, default=None, max_length=26, index=True, python_type=str
    )
    context: dict[str, Any] = JSONField(default_factory=dict, python_type=dict)


__all__ = ["ErrorEvent", "ErrorGroup"]
