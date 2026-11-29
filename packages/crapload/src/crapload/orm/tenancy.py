"""Fail-closed opt-out ORM multi-tenancy via ContextVar and TenantAwareModel."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import TYPE_CHECKING, Any, Self, cast

from crapload.orm.fields import Field
from crapload.orm.models import BaseModel
from crapload.orm.queryset import QuerySet

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool

NO_ACTIVE_TENANT_SENTINEL = "__crapload_no_active_tenant__"

_current_tenant_id: ContextVar[str | None] = ContextVar("crapload_tenant_id", default=None)
_multi_tenancy_enabled: bool = True


def set_multi_tenancy_enabled(enabled: bool) -> None:
    """Enable or opt out of ORM-level tenant scoping globally for this process."""
    global _multi_tenancy_enabled
    _multi_tenancy_enabled = bool(enabled)


def is_multi_tenancy_enabled() -> bool:
    """Return True when strict tenant isolation is active, False when opted out."""
    return _multi_tenancy_enabled


def get_current_tenant_id() -> str | None:
    """Return the active tenant/workspace identifier from the current task ContextVar."""
    return _current_tenant_id.get()


def set_current_tenant_id(tenant_id: str | None) -> Token[str | None]:
    """Bind the active tenant identifier and return its ContextVar reset token."""
    cleaned = str(tenant_id).strip() if tenant_id is not None else None
    return _current_tenant_id.set(cleaned or None)


def _extract_tenant_id(tenant: Any) -> str | None:
    if tenant is None:
        return None
    candidate = getattr(tenant, "id", getattr(tenant, "pk", tenant))
    text = str(candidate).strip() if candidate is not None else ""
    return text or None


@contextmanager
def tenant_context(tenant: Any | str | None) -> Iterator[str | None]:
    """Execute a block scoped to a specific tenant/workspace ID (restored on exit)."""
    tid = _extract_tenant_id(tenant)
    token = set_current_tenant_id(tid)
    try:
        yield tid
    finally:
        _current_tenant_id.reset(token)


class _TenantManagerDescriptor:
    """Descriptor returning fail-closed tenant-scoped QuerySets (or unscoped when opted out)."""

    def __get__(self, instance: object, owner: type[BaseModel]) -> QuerySet[Any]:
        qs: QuerySet[Any] = QuerySet(owner)
        if not is_multi_tenancy_enabled():
            return qs
        tid = get_current_tenant_id()
        if tid:
            return qs.filter(workspace_id=tid)
        # Fail closed when multi-tenancy is enabled and no tenant context is active.
        return qs.filter(workspace_id=NO_ACTIVE_TENANT_SENTINEL)


class _AllObjectsDescriptor:
    """Explicit unscoped manager escape hatch for superadmin/system operations."""

    def __get__(self, instance: object, owner: type[BaseModel]) -> QuerySet[Any]:
        return QuerySet(owner)


class TenantAwareModel(BaseModel):
    """Abstract base model with fail-closed ContextVar tenant isolation & opt-out support."""

    abstract = True

    workspace_id: str = Field(
        max_length=26,
        default="",
        index=True,
        python_type=str,
    )

    objects = cast("QuerySet[Self]", _TenantManagerDescriptor())
    all_objects = cast("QuerySet[Self]", _AllObjectsDescriptor())

    async def save(
        self,
        db: DatabasePool | None = None,
        *,
        force_insert: bool = False,
        force_update: bool = False,
    ) -> Self:
        """Auto-populate ``workspace_id`` from ``tenant_context`` when saving a new tenant row."""
        if is_multi_tenancy_enabled() and not self.workspace_id:
            tid = get_current_tenant_id()
            if tid:
                self.workspace_id = tid
        return await super().save(
            db=db,
            force_insert=force_insert,
            force_update=force_update,
        )


__all__ = [
    "NO_ACTIVE_TENANT_SENTINEL",
    "TenantAwareModel",
    "get_current_tenant_id",
    "is_multi_tenancy_enabled",
    "set_current_tenant_id",
    "set_multi_tenancy_enabled",
    "tenant_context",
]
