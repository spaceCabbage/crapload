"""ORM model for security and user-action audit logs."""

from __future__ import annotations

from typing import Any

from crapload.orm import BaseModel, Field, JSONField


class AuditLog(BaseModel):
    """Immutable-style security and activity audit trail entry."""

    actor_id: str | None = Field(
        nullable=True, default=None, max_length=26, index=True, python_type=str
    )
    actor_email: str = Field(max_length=254, default="", index=True, python_type=str)
    action: str = Field(max_length=120, index=True, python_type=str)
    target_type: str = Field(max_length=120, default="", index=True, python_type=str)
    target_id: str = Field(max_length=120, default="", index=True, python_type=str)
    ip_address: str = Field(max_length=64, default="", python_type=str)
    metadata: dict[str, Any] = JSONField(default_factory=dict, python_type=dict)


__all__ = ["AuditLog"]
