"""Multi-tenant Workspace, WorkspaceMember, and WorkspaceInvite ORM models."""

from __future__ import annotations

from datetime import UTC, datetime

from crapload.orm import BaseModel, EmailField, Field, ForeignKey, SoftDeleteModel
from crapload.orm.fields import utc_now
from crapload.rbac.models import User


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class Workspace(SoftDeleteModel):
    """Tenant workspace container with soft-delete support."""

    name: str = Field(max_length=120, python_type=str)
    slug: str = Field(unique=True, max_length=120, python_type=str)
    owner: User = ForeignKey(User, on_delete="CASCADE")
    plan_tier: str = Field(max_length=32, default="free", python_type=str)


class WorkspaceMember(BaseModel):
    """Membership linking a ``User`` to a ``Workspace`` with a tenant role."""

    workspace: Workspace = ForeignKey(Workspace, on_delete="CASCADE")
    user: User = ForeignKey(User, on_delete="CASCADE")
    role: str = Field(
        max_length=32,
        default="member",
        choices=("owner", "admin", "member", "viewer"),
        python_type=str,
    )


class WorkspaceInvite(BaseModel):
    """Single-use hashed workspace invitation token."""

    workspace: Workspace = ForeignKey(Workspace, on_delete="CASCADE")
    email: str = EmailField()
    role: str = Field(
        max_length=32,
        default="member",
        choices=("admin", "member", "viewer"),
        python_type=str,
    )
    token_hash: str = Field(unique=True, max_length=64, python_type=str)
    expires_at: datetime = Field(index=True, python_type=datetime)
    accepted_at: datetime | None = Field(nullable=True, default=None, python_type=datetime)

    def is_valid(self, now: datetime | None = None) -> bool:
        """Return True if this invite has not been accepted or expired."""
        if self.accepted_at is not None or self.expires_at is None:
            return False
        current = _ensure_utc(now or utc_now())
        return _ensure_utc(self.expires_at) > current


__all__ = ["Workspace", "WorkspaceInvite", "WorkspaceMember"]
