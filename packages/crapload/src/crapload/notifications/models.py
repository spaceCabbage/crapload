"""ORM model for in-app user notifications."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from crapload.orm import BaseModel, Field, ForeignKey, JSONField
from crapload.rbac.models import User


class Notification(BaseModel):
    """Persisted per-user notification supporting realtime WebSocket delivery."""

    user: User = ForeignKey(User, on_delete="CASCADE")
    title: str = Field(max_length=200, python_type=str)
    body: str = Field(default="", python_type=str)
    kind: str = Field(max_length=32, default="info", index=True, python_type=str)
    action_url: str = Field(max_length=500, default="", python_type=str)
    read_at: datetime | None = Field(nullable=True, default=None, index=True, python_type=datetime)
    data: dict[str, Any] = JSONField(default_factory=dict, python_type=dict)


__all__ = ["Notification"]
