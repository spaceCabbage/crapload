"""Crapload multi-tenant workspaces, memberships, invitations, and TenantMixin."""

from __future__ import annotations

from crapload.orm.tenancy import (
    TenantAwareModel,
    get_current_tenant_id,
    is_multi_tenancy_enabled,
    set_multi_tenancy_enabled,
    tenant_context,
)
from crapload.workspaces.middleware import (
    WORKSPACE_COOKIE_NAME,
    WORKSPACE_HEADER_NAME,
    TenantMixin,
    WorkspaceMiddleware,
)
from crapload.workspaces.models import Workspace, WorkspaceInvite, WorkspaceMember
from crapload.workspaces.views import (
    WorkspaceAcceptInviteView,
    WorkspaceInviteView,
    WorkspaceListCreateView,
    WorkspaceSwitchView,
)

__all__ = [
    "TenantAwareModel",
    "TenantMixin",
    "WORKSPACE_COOKIE_NAME",
    "WORKSPACE_HEADER_NAME",
    "Workspace",
    "WorkspaceAcceptInviteView",
    "WorkspaceInvite",
    "WorkspaceInviteView",
    "WorkspaceListCreateView",
    "WorkspaceMember",
    "WorkspaceMiddleware",
    "WorkspaceSwitchView",
    "get_current_tenant_id",
    "is_multi_tenancy_enabled",
    "set_multi_tenancy_enabled",
    "tenant_context",
]
