"""Per-app /admin Control Plane: registry, security guards, views, and LiveView."""

from __future__ import annotations

from crapload.admin.live import AdminLiveView
from crapload.admin.registry import AdminAction, AdminSite, ModelAdmin, admin_site, register
from crapload.admin.security import (
    IMPERSONATOR_COOKIE_NAME,
    AdminAccessGuard,
    AdminSecurityMiddleware,
    IsAdminControlPlaneAccess,
    get_impersonator_id,
    record_admin_audit,
    start_impersonation,
    stop_impersonation,
)
from crapload.admin.views import (
    admin_router,
    collect_ops_snapshot,
    list_feature_flags,
    query_model_records,
    snapshot_metrics,
    toggle_feature_flag,
)

__all__ = [
    "IMPERSONATOR_COOKIE_NAME",
    "AdminAccessGuard",
    "AdminAction",
    "AdminLiveView",
    "AdminSecurityMiddleware",
    "AdminSite",
    "IsAdminControlPlaneAccess",
    "ModelAdmin",
    "admin_router",
    "admin_site",
    "collect_ops_snapshot",
    "get_impersonator_id",
    "list_feature_flags",
    "query_model_records",
    "record_admin_audit",
    "register",
    "snapshot_metrics",
    "start_impersonation",
    "stop_impersonation",
    "toggle_feature_flag",
]
