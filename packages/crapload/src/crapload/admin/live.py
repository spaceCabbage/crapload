"""Real-time LiveView Control Plane powering live ops, model search, and flag toggles."""

from __future__ import annotations

import json
from typing import Any

from crapload.admin.registry import AdminSite, admin_site
from crapload.admin.security import IsAdminControlPlaneAccess, record_admin_audit
from crapload.admin.views import (
    collect_ops_snapshot,
    list_feature_flags,
    query_model_records,
    toggle_feature_flag,
)
from crapload.config import Settings
from crapload.http.metrics import MetricsRegistry, default_registry
from crapload.live.diff import escape_html
from crapload.live.view import LiveSocket, LiveView


class AdminLiveView(LiveView):
    """Stateful real-time LiveView for `/admin` ops metrics, model search, and flags."""

    permission_classes = (IsAdminControlPlaneAccess,)
    mode = "html"
    site: AdminSite = admin_site

    def _resolve_site(self, socket: LiveSocket) -> AdminSite:
        app = getattr(socket, "app", None)
        app_site = getattr(app, "admin_site", None) if app is not None else None
        if isinstance(app_site, AdminSite):
            return app_site
        return type(self).site

    def _app_context(self, socket: LiveSocket) -> tuple[Any, Settings, Any, Any, MetricsRegistry]:
        app = getattr(socket, "app", None)
        settings = getattr(app, "settings", None) if app is not None else None
        if not isinstance(settings, Settings):
            settings = Settings()
        db = getattr(app, "db", None) if app is not None else None
        redis = getattr(app, "redis", None) if app is not None else None
        metrics = getattr(app, "metrics", None) if app is not None else None
        if not isinstance(metrics, MetricsRegistry):
            metrics = default_registry
        return app, settings, db, redis, metrics

    async def _load_model_state(
        self,
        socket: LiveSocket,
        *,
        slug: str,
        query: str,
        filters: dict[str, str],
        deleted: str,
        page: int,
    ) -> tuple[str, list[dict[str, Any]], int]:
        site = self._resolve_site(socket)
        _app, _settings, db, _redis, _metrics = self._app_context(socket)

        models = site.registered_models()
        target_admin = site.get_admin(slug) if slug else (models[0] if models else None)
        if target_admin is None:
            return "", [], 0

        page_res = await query_model_records(
            target_admin,
            db=db,
            q=query,
            filters=filters,
            deleted=deleted,
            page=page,
            page_size=target_admin.per_page,
        )
        rows = [target_admin.serialize_instance(item) for item in page_res.items]
        return target_admin.slug, rows, page_res.total

    async def mount(self, socket: LiveSocket, params: dict[str, Any]) -> None:
        """Initialize LiveView state with live ops snapshot, models, and feature flags."""
        app, settings, db, redis, metrics = self._app_context(socket)
        site = self._resolve_site(socket)

        tab = str(params.get("tab") or "ops").strip().lower()
        if tab not in {"ops", "models", "flags"}:
            tab = "ops"

        model_slug = str(params.get("model") or params.get("slug") or "").strip().lower()
        query = str(params.get("q") or "").strip()
        raw_filters = params.get("filters")
        filters = (
            {str(k): str(v) for k, v in raw_filters.items()}
            if isinstance(raw_filters, dict)
            else {}
        )
        deleted = str(params.get("deleted") or "active").strip().lower()
        page = max(1, int(params.get("page") or 1))

        ops = await collect_ops_snapshot(app, settings, db, redis, metrics, log_lines=25)
        resolved_slug, records, total = await self._load_model_state(
            socket,
            slug=model_slug,
            query=query,
            filters=filters,
            deleted=deleted,
            page=page,
        )
        flags_data = await list_feature_flags(app, settings, db)

        socket.assign(
            tab=tab,
            model_slug=resolved_slug,
            query=query,
            filters=filters,
            deleted=deleted,
            page=page,
            models=[m.to_summary() for m in site.registered_models()],
            records=records,
            total=total,
            ops=ops,
            flags=flags_data["flags"],
            flags_source=flags_data["source"],
            status_message="",
        )

    async def handle_event(
        self,
        event: str,
        payload: dict[str, Any],
        socket: LiveSocket,
    ) -> None:
        """Handle real-time ops refresh, model search/filter, and instant flag toggles."""
        app, settings, db, redis, metrics = self._app_context(socket)

        if event in {"switch_tab", "navigate"}:
            tab = str(payload.get("tab") or "ops").strip().lower()
            if tab in {"ops", "models", "flags"}:
                socket.assign(tab=tab)
            if "model" in payload or "slug" in payload:
                slug = str(payload.get("model") or payload.get("slug") or "").strip().lower()
                resolved_slug, records, total = await self._load_model_state(
                    socket,
                    slug=slug,
                    query=str(socket.assigns.get("query", "")),
                    filters=dict(socket.assigns.get("filters") or {}),
                    deleted=str(socket.assigns.get("deleted", "active")),
                    page=1,
                )
                socket.assign(model_slug=resolved_slug, records=records, total=total, page=1)
            return

        if event in {"refresh_ops", "refresh"}:
            ops = await collect_ops_snapshot(app, settings, db, redis, metrics, log_lines=25)
            socket.assign(ops=ops, status_message="Ops snapshot refreshed")
            return

        if event in {"select_model", "search_model", "filter_model"}:
            slug = (
                str(
                    payload.get("model")
                    or payload.get("slug")
                    or socket.assigns.get("model_slug", "")
                )
                .strip()
                .lower()
            )
            query = (
                str(payload["q"]).strip()
                if "q" in payload
                else str(socket.assigns.get("query", ""))
            )
            raw_filters = payload.get("filters")
            if isinstance(raw_filters, dict):
                filters = {str(k): str(v) for k, v in raw_filters.items()}
            else:
                filters = dict(socket.assigns.get("filters") or {})
            deleted = (
                str(payload.get("deleted") or socket.assigns.get("deleted", "active"))
                .strip()
                .lower()
            )
            page = max(1, int(payload.get("page") or 1))

            resolved_slug, records, total = await self._load_model_state(
                socket,
                slug=slug,
                query=query,
                filters=filters,
                deleted=deleted,
                page=page,
            )
            socket.assign(
                tab="models",
                model_slug=resolved_slug,
                query=query,
                filters=filters,
                deleted=deleted,
                page=page,
                records=records,
                total=total,
                status_message="",
            )
            return

        if event == "toggle_flag":
            key = str(payload.get("key") or payload.get("name") or "").strip()
            if not key:
                socket.assign(status_message="Feature flag key is required")
                return
            enabled_raw = payload.get("enabled")
            enabled: bool | None = None if enabled_raw is None else bool(enabled_raw)
            res = await toggle_feature_flag(app, db, key=key, enabled=enabled)
            flags_data = await list_feature_flags(app, settings, db)
            socket.assign(
                flags=flags_data["flags"],
                flags_source=flags_data["source"],
                status_message=f"Updated flag {key}",
            )
            socket.push_event("flag_toggled", res["flag"])
            await record_admin_audit(
                None,
                "admin.live.toggle_flag",
                target_type="FeatureFlag",
                target_id=key,
                metadata=res["flag"],
            )
            return

    async def handle_info(self, message: Any, socket: LiveSocket) -> None:
        """Refresh ops metrics on periodic mailbox tick messages."""
        msg_type = message.get("type") if isinstance(message, dict) else str(message)
        if msg_type in {"metrics_tick", "refresh"}:
            app, settings, db, redis, metrics = self._app_context(socket)
            ops = await collect_ops_snapshot(app, settings, db, redis, metrics, log_lines=25)
            socket.assign(ops=ops)

    def render(self, assigns: dict[str, Any]) -> str:
        """Render keyed, XSS-safe HTML fragments for minimal LiveView diff patching."""
        tab = str(assigns.get("tab") or "ops")
        ops = assigns.get("ops") or {}
        metrics_summary = (ops.get("metrics") or {}).get("summary") or {}
        checks = ops.get("checks") or {}
        db_ok = bool((checks.get("db") or {}).get("ok"))
        redis_ok = bool((checks.get("redis") or {}).get("ok"))
        model_slug = str(assigns.get("model_slug") or "")
        query = str(assigns.get("query") or "")
        records: list[dict[str, Any]] = list(assigns.get("records") or [])
        flags: list[dict[str, Any]] = list(assigns.get("flags") or [])
        status_msg = str(assigns.get("status_message") or "")

        parts: list[str] = ['<div id="admin-live-root" data-tab="' + escape_html(tab) + '">']

        if status_msg:
            parts.append(
                f'<div data-key="status-msg" class="admin-live-status">{escape_html(status_msg)}</div>'
            )

        parts.append(
            '<div data-key="ops-panel" class="admin-live-ops">'
            f'<span data-key="ops-requests">Requests: {int(metrics_summary.get("http_requests_total", 0))}</span> '
            f'<span data-key="ops-errors">Errors: {int(metrics_summary.get("errors_total", 0))}</span> '
            f'<span data-key="ops-ws">WS: {int(metrics_summary.get("ws_active_connections", 0))}</span> '
            f'<span data-key="ops-actors">Actors: {int(metrics_summary.get("liveview_active_actors", 0))}</span> '
            f'<span data-key="ops-db">DB: {"ok" if db_ok else "down"}</span> '
            f'<span data-key="ops-redis">Redis: {"ok" if redis_ok else "down"}</span>'
            "</div>"
        )

        if tab == "models":
            parts.append(
                f'<div data-key="models-panel" data-model="{escape_html(model_slug)}" '
                f'data-query="{escape_html(query)}">'
            )
            for idx, row in enumerate(records):
                row_key = str(row.get("id") or row.get("pk") or idx)
                parts.append(
                    f'<div data-key="row-{escape_html(row_key)}" class="admin-live-row">'
                    f"{escape_html(json.dumps(row, default=str))}"
                    "</div>"
                )
            parts.append("</div>")

        if tab == "flags" or flags:
            parts.append('<div data-key="flags-panel">')
            for flag in flags:
                fkey = str(flag.get("key") or flag.get("name") or "")
                enabled = bool(flag.get("enabled", False))
                parts.append(
                    f'<div data-key="flag-{escape_html(fkey)}" class="admin-live-flag">'
                    f"<strong>{escape_html(fkey)}</strong>: "
                    f"<span>{'enabled' if enabled else 'disabled'}</span>"
                    "</div>"
                )
            parts.append("</div>")

        parts.append("</div>")
        return "".join(parts)


__all__ = ["AdminLiveView"]
