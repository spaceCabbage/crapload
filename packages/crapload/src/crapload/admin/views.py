"""Mountable /admin Control Plane router: JSON APIs and XSS-safe HTML dashboard."""

from __future__ import annotations

import contextlib
import datetime
import importlib
import inspect
import json
import shutil
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from crapload.admin.registry import AdminSite, ModelAdmin, admin_site
from crapload.admin.security import (
    AdminAccessGuard,
    get_impersonator_id,
    record_admin_audit,
    start_impersonation,
    stop_impersonation,
)
from crapload.auth.models import Session
from crapload.auth.sessions import SessionManager, _resolve_default_db_or_none, serialize_user
from crapload.cbv.export import BulkExportImportMixin
from crapload.config import Settings
from crapload.http.exceptions import (
    BadRequestError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
    UnauthorizedError,
    ValidationFailedError,
)
from crapload.http.metrics import MetricsRegistry, default_registry
from crapload.http.response import HTMLResponse, JSONResponse, RedirectResponse, Response
from crapload.http.router import Router
from crapload.live.diff import SafeHTML, escape_html
from crapload.logging import tail_logs
from crapload.orm.fields import ValidationError, utc_now
from crapload.orm.queryset import DoesNotExist, MultipleObjectsReturned, Page, Q
from crapload.rbac.models import Group, Permission, User, UserGroup, UserPermission

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.http.request import Request
    from crapload.redis import RedisClient

_SAFE_SETTINGS_KEYS: tuple[str, ...] = (
    "project_name",
    "version",
    "environment",
    "debug",
    "domain",
    "server_host",
    "server_port",
    "num_proxies",
    "log_level",
    "enabled_modules",
    "auth_allow_registration",
    "auth_allow_password_reset",
    "auth_allow_magic_links",
    "session_ttl_seconds",
    "default_locale",
    "supported_locales",
    "openapi_enabled",
    "ssr_enabled",
    "admin_allowed_ips",
    "allowed_hosts",
    "throttle_rates",
)


def _safe_import(module_name: str) -> Any | None:
    try:
        return importlib.import_module(module_name)
    except ImportError:
        return None


def _resolve_context(
    request: Request,
) -> tuple[Any, Settings, DatabasePool | None, RedisClient | None, MetricsRegistry]:
    app = getattr(request, "app", None)
    settings = getattr(app, "settings", None)
    if not isinstance(settings, Settings):
        settings = Settings()
    db = _resolve_default_db_or_none(getattr(app, "db", None) if app is not None else None)
    redis = getattr(app, "redis", None) if app is not None else None
    metrics = getattr(app, "metrics", None) if app is not None else None
    if not isinstance(metrics, MetricsRegistry):
        metrics = default_registry
    return app, settings, db, redis, metrics


def _require_db(db: DatabasePool | None) -> DatabasePool:
    if db is None:
        raise ServiceUnavailableError("Database is not configured", code="db_unconfigured")
    return db


def _wants_json(request: Request) -> bool:
    fmt = request.query_params.get("format", "").strip().lower()
    if fmt == "json":
        return True
    if fmt == "html":
        return False
    if request.headers.get("x-requested-with", "").strip().lower() == "xmlhttprequest":
        return True
    accept = request.headers.get("accept", "").lower()
    return "application/json" in accept and "text/html" not in accept


async def _parse_payload(request: Request) -> tuple[dict[str, Any], bool]:
    content_type = request.headers.get("content-type", "").lower()
    if "application/x-www-form-urlencoded" in content_type:
        form = await request.form()
        return dict(form), True
    raw = await request.body()
    if not raw.strip():
        return {}, False
    data = await request.json()
    if not isinstance(data, dict):
        raise BadRequestError("Request body must be a JSON object")
    return data, False


def _serialize_any(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        return dict(item)
    if hasattr(item, "to_dict") and callable(item.to_dict):
        return dict(item.to_dict())
    if hasattr(item, "_meta"):
        return {
            fname: item._data.get(field.column_name)
            for fname, field in item._meta.fields.items()
            if fname not in {"password_hash", "token_hash", "csrf_secret"}
        }
    return {"value": str(item)}


def snapshot_metrics(registry: MetricsRegistry) -> dict[str, Any]:
    """Capture a JSON-safe snapshot of counters, gauges, and histograms from ``MetricsRegistry``."""
    counters: dict[str, list[dict[str, Any]]] = {}
    gauges: dict[str, list[dict[str, Any]]] = {}
    histograms: dict[str, list[dict[str, Any]]] = {}

    with registry._lock:
        for family in registry._families.values():
            if family.metric_type == "counter":
                counters[family.name] = [
                    {"labels": dict(k), "value": v} for k, v in sorted(family.samples.items())
                ]
            elif family.metric_type == "gauge":
                gauges[family.name] = [
                    {"labels": dict(k), "value": v} for k, v in sorted(family.samples.items())
                ]
            elif family.metric_type == "histogram":
                histograms[family.name] = [
                    {
                        "labels": dict(k),
                        "count": series.count,
                        "sum": round(series.total_sum, 6),
                    }
                    for k, series in sorted(family.hist_samples.items())
                ]

    def _single_gauge(name: str) -> float:
        entries = gauges.get(name, [])
        return float(entries[0]["value"]) if entries else 0.0

    total_requests = sum(float(item["value"]) for item in counters.get("http_requests_total", []))
    total_errors = sum(float(item["value"]) for item in counters.get("errors_total", []))

    return {
        "summary": {
            "http_requests_total": total_requests,
            "errors_total": total_errors,
            "ws_active_connections": _single_gauge("ws_active_connections"),
            "liveview_active_actors": _single_gauge("liveview_active_actors"),
            "jobs_queue_depth": _single_gauge("jobs_queue_depth"),
        },
        "counters": counters,
        "gauges": gauges,
        "histograms": histograms,
        "prometheus": registry.render_prometheus(),
    }


async def collect_ops_snapshot(
    app: Any,
    settings: Settings,
    db: DatabasePool | None,
    redis: RedisClient | None,
    metrics: MetricsRegistry,
    *,
    log_lines: int = 50,
    log_level: str | None = None,
) -> dict[str, Any]:
    """Collect live database, Redis/Valkey, disk, metrics, and tail_logs operational state."""
    if db is not None:
        try:
            db_ok = await db.ping()
        except Exception:
            db_ok = False
        db_status: dict[str, Any] = {
            "configured": True,
            "ok": db_ok,
            "opened": bool(getattr(db, "_opened", False)),
            "closed": bool(getattr(db, "_closed", False)),
            "min_size": int(getattr(db, "_min_size", 0)),
            "max_size": int(getattr(db, "_max_size", 0)),
            "idle_connections": db._queue.qsize() if hasattr(db, "_queue") else 0,
        }
    else:
        db_status = {"configured": False, "ok": False}

    if redis is not None:
        try:
            redis_ok = await redis.ping()
        except Exception:
            redis_ok = False
        redis_status: dict[str, Any] = {
            "configured": True,
            "ok": redis_ok,
            "host": str(getattr(redis, "host", "")),
            "port": int(getattr(redis, "port", 0)),
        }
    else:
        redis_status = {"configured": False, "ok": False}

    disk_target = settings.data_dir if settings.data_dir.exists() else settings.base_dir
    if not disk_target.exists() and disk_target.parent.exists():
        disk_target = disk_target.parent
    try:
        usage = shutil.disk_usage(disk_target)
        used_pct = round((usage.used / usage.total) * 100, 2) if usage.total > 0 else 0.0
        disk_status: dict[str, Any] = {
            "ok": True,
            "path": str(disk_target),
            "free_bytes": usage.free,
            "used_bytes": usage.used,
            "total_bytes": usage.total,
            "used_percent": used_pct,
        }
    except OSError as exc:
        disk_status = {"ok": False, "error": str(exc)}

    logs = tail_logs(settings.logs_dir / "app.jsonl", lines=max(1, log_lines), level=log_level)
    ws_hub = getattr(app, "ws_hub", None) if app is not None else None
    ws_channels = len(getattr(ws_hub, "_channels", {}) or {}) if ws_hub is not None else 0

    return {
        "app": {
            "project_name": settings.project_name,
            "version": settings.version,
            "environment": settings.environment,
            "debug": settings.debug,
            "enabled_modules": list(settings.enabled_modules),
            "ws_channels": ws_channels,
        },
        "checks": {
            "db": db_status,
            "redis": redis_status,
            "disk": disk_status,
        },
        "metrics": snapshot_metrics(metrics),
        "logs": logs,
    }


def _coerce_value_for_field(field: Any, raw: Any, *, allow_empty_str: bool = True) -> Any:
    py_type = getattr(field, "python_type", None)
    pg_type = field.pg_type().upper() if hasattr(field, "pg_type") else ""

    if raw is None:
        return None
    if raw == "" and (field.nullable or py_type is not str):
        if py_type is str and not field.nullable and allow_empty_str:
            return ""
        if field.nullable:
            return None

    if py_type is bool:
        if isinstance(raw, bool):
            return raw
        lowered = str(raw).strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
        raise ValueError(f"Invalid boolean value {raw!r}")

    if py_type is int:
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
        return int(str(raw).strip())

    if py_type is float:
        return float(str(raw).strip())

    if pg_type == "JSONB" or py_type in {dict, list}:
        if isinstance(raw, (dict, list)):
            return raw
        if isinstance(raw, str):
            stripped = raw.strip()
            if not stripped:
                return {} if py_type is dict else []
            return json.loads(stripped)

    if py_type is datetime.datetime:
        if isinstance(raw, datetime.datetime):
            return raw
        return datetime.datetime.fromisoformat(str(raw))

    if py_type is datetime.date:
        if isinstance(raw, datetime.date):
            return raw
        return datetime.date.fromisoformat(str(raw))

    return raw


def _build_filtered_queryset(
    model_admin: ModelAdmin,
    *,
    q: str = "",
    filters: dict[str, str] | None = None,
    ordering: str = "",
    deleted: str = "active",
) -> Any:
    del_mode = deleted.strip().lower()
    qs = model_admin.get_queryset(
        include_deleted=(del_mode == "all"),
        only_deleted=(del_mode == "only"),
    )

    cleaned_q = q.strip()
    if cleaned_q and model_admin.search_fields:
        q_nodes: list[Q] = []
        for sfield in model_admin.search_fields:
            field_obj = model_admin.model._meta.fields.get(sfield)
            if field_obj is None:
                continue
            py_type = getattr(field_obj, "python_type", None)
            if py_type is int:
                with contextlib.suppress(ValueError):
                    q_nodes.append(Q(**{sfield: int(cleaned_q)}))
            elif py_type is bool:
                lowered = cleaned_q.lower()
                if lowered in {"true", "false"}:
                    q_nodes.append(Q(**{sfield: lowered == "true"}))
            else:
                q_nodes.append(Q(**{f"{sfield}__icontains": cleaned_q}))
        if q_nodes:
            combined = q_nodes[0]
            for extra in q_nodes[1:]:
                combined = combined | extra
            qs = qs.filter(combined)

    if filters:
        for fname in model_admin.list_filter:
            raw_val = filters.get(fname)
            if raw_val is None or raw_val == "":
                continue
            field_obj = model_admin.model._meta.fields.get(fname)
            if field_obj is None:
                continue
            try:
                coerced = _coerce_value_for_field(field_obj, raw_val)
            except (ValueError, json.JSONDecodeError) as exc:
                raise BadRequestError(f"Invalid filter value for {fname!r}: {exc}") from exc
            qs = qs.filter(**{fname: coerced})

    order_specs: list[str] = []
    if ordering.strip():
        for part in ordering.split(","):
            spec = part.strip()
            if not spec:
                continue
            fname = spec[1:] if spec.startswith("-") else spec
            if fname not in model_admin.model._meta.fields:
                raise BadRequestError(f"Unknown ordering field: {fname!r}")
            order_specs.append(spec)
    elif model_admin.ordering:
        order_specs = list(model_admin.ordering)

    if order_specs:
        qs = qs.order_by(*order_specs)

    return qs


async def query_model_records(
    model_admin: ModelAdmin,
    *,
    db: DatabasePool | None,
    q: str = "",
    filters: dict[str, str] | None = None,
    ordering: str = "",
    deleted: str = "active",
    page: int = 1,
    page_size: int | None = None,
) -> Page[Any]:
    """Execute filtered, searched, ordered, paginated query for ``model_admin``."""
    size = page_size if page_size is not None else model_admin.per_page
    if page < 1 or size < 1 or size > 200:
        raise BadRequestError("Pagination requires page >= 1 and 1 <= page_size <= 200")

    if db is None:
        return Page(
            items=[],
            total=0,
            page=page,
            page_size=size,
            pages=0,
            has_next=False,
            has_prev=False,
        )

    qs = _build_filtered_queryset(
        model_admin,
        q=q,
        filters=filters,
        ordering=ordering,
        deleted=deleted,
    )
    return await qs.paginate(page=page, page_size=size, db=db)


class _AdminExportHelper(BulkExportImportMixin):
    def __init__(self, model_admin: ModelAdmin) -> None:
        self.model_admin = model_admin

    def serialize(self, obj: Any) -> dict[str, Any]:
        return self.model_admin.serialize_instance(obj)


def _prepare_model_write_data(
    model_admin: ModelAdmin,
    payload: dict[str, Any],
    *,
    partial: bool,
    existing: Any = None,
) -> dict[str, Any]:
    fields = model_admin.model._meta.fields
    pk_name = model_admin.model._meta.pk_name
    explicit_readonly = set(model_admin.readonly_fields)
    auto_readonly = {
        fname
        for fname, f in fields.items()
        if not f.editable or f.auto_now or f.auto_now_add or fname == pk_name
    }

    cleaned: dict[str, Any] = {}
    errors: dict[str, list[str]] = {}

    for key, raw_val in payload.items():
        if key.startswith("_"):
            continue
        if key in explicit_readonly:
            if existing is not None:
                current_val = existing._data.get(fields[key].column_name) if key in fields else None
                if raw_val == current_val:
                    continue
            raise BadRequestError(f"Field {key!r} is read-only", code="readonly_field")
        if key in auto_readonly:
            continue

        field = fields.get(key)
        if field is None:
            for candidate in fields.values():
                if candidate.column_name == key:
                    field = candidate
                    break
        if field is None:
            continue

        try:
            cleaned[field.name] = _coerce_value_for_field(field, raw_val)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            errors.setdefault(field.name, []).append(str(exc))

    if not partial and not cleaned and not payload:
        raise BadRequestError("Empty payload")
    if errors:
        raise ValidationFailedError("Validation failed", details={"fields": errors})
    return cleaned


def _safe_runtime_settings(settings: Settings) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for key in _SAFE_SETTINGS_KEYS:
        if hasattr(settings, key):
            val = getattr(settings, key)
            data[key] = list(val) if isinstance(val, tuple) else val
    return data


def _app_flag_fallback_store(app: Any) -> dict[str, dict[str, Any]]:
    if app is None:
        return {}
    store = getattr(app, "_admin_flags_fallback", None)
    if store is None:
        store = {}
        app._admin_flags_fallback = store
    return store


async def list_feature_flags(
    app: Any,
    settings: Settings,
    db: DatabasePool | None,
) -> dict[str, Any]:
    """Load feature flags defensively from ``crapload.flags``/``feature_flags`` plus safe settings."""
    flags: list[dict[str, Any]] = []
    source = "unconfigured"

    for mod_name in ("crapload.flags", "crapload.flags.models", "crapload.feature_flags"):
        mod = _safe_import(mod_name)
        if mod is None:
            continue
        list_fn = getattr(mod, "list_flags", None) or getattr(mod, "all_flags", None)
        if callable(list_fn):
            try:
                res = list_fn(db=db, redis=getattr(app, "redis", None))
                if inspect.isawaitable(res):
                    res = await res
                flags = [_serialize_any(item) for item in (res or ())]
                source = mod_name
                break
            except Exception:
                pass
        flag_cls = getattr(mod, "FeatureFlag", None)
        if flag_cls is not None and hasattr(flag_cls, "objects") and db is not None:
            try:
                rows = await flag_cls.objects.all(db=db)
                flags = [_serialize_any(row) for row in rows]
                source = mod_name
                break
            except Exception:
                pass

    if not flags:
        fallback = _app_flag_fallback_store(app)
        if fallback:
            flags = list(fallback.values())
            source = "runtime"

    return {
        "source": source,
        "flags": flags,
        "runtime_settings": _safe_runtime_settings(settings),
    }


async def toggle_feature_flag(
    app: Any,
    db: DatabasePool | None,
    *,
    key: str,
    enabled: bool | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """Toggle or set a feature flag defensively via ``crapload.flags`` or runtime store."""
    cleaned_key = key.strip()
    if not cleaned_key:
        raise BadRequestError("Feature flag key is required")

    for mod_name in ("crapload.flags", "crapload.flags.models", "crapload.feature_flags"):
        mod = _safe_import(mod_name)
        if mod is None:
            continue
        set_fn = getattr(mod, "set_flag", None) or getattr(mod, "toggle_flag", None)
        if callable(set_fn):
            try:
                res = set_fn(
                    cleaned_key,
                    enabled=enabled,
                    db=db,
                    redis=getattr(app, "redis", None),
                )
                if inspect.isawaitable(res):
                    res = await res
                return {"source": mod_name, "flag": _serialize_any(res)}
            except Exception:
                pass

        flag_cls = getattr(mod, "FeatureFlag", None)
        if flag_cls is not None and hasattr(flag_cls, "objects") and db is not None:
            try:
                key_field = "key" if "key" in flag_cls._meta.fields else "name"
                existing = await flag_cls.objects.filter(**{key_field: cleaned_key}).first(db=db)
                if existing is None:
                    target_val = True if enabled is None else bool(enabled)
                    create_kw: dict[str, Any] = {key_field: cleaned_key, "enabled": target_val}
                    if description is not None and "description" in flag_cls._meta.fields:
                        create_kw["description"] = description
                    existing = await flag_cls.objects.create(db=db, **create_kw)
                else:
                    current = bool(getattr(existing, "enabled", False))
                    existing.enabled = (not current) if enabled is None else bool(enabled)
                    if description is not None and hasattr(existing, "description"):
                        existing.description = description
                    await existing.save(db=db)
                return {"source": mod_name, "flag": _serialize_any(existing)}
            except Exception:
                pass

    fallback = _app_flag_fallback_store(app)
    entry = fallback.get(cleaned_key)
    current = bool(entry["enabled"]) if entry else False
    new_val = (not current) if enabled is None else bool(enabled)
    updated = {
        "key": cleaned_key,
        "enabled": new_val,
        "description": description
        if description is not None
        else (entry or {}).get("description", ""),
    }
    fallback[cleaned_key] = updated
    return {"source": "runtime", "flag": updated}


async def _collect_jobs_data(app: Any, db: DatabasePool | None) -> dict[str, Any]:
    mod = _safe_import("crapload.jobs")
    models_mod = _safe_import("crapload.jobs.models")
    if mod is None and models_mod is None:
        return {"available": False, "pending": [], "failed": [], "dlq": [], "crons": []}

    pending: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    dlq: list[dict[str, Any]] = []
    crons: list[dict[str, Any]] = []

    job_cls = getattr(models_mod, "Job", None) or getattr(mod, "Job", None)
    dlq_cls = getattr(models_mod, "DeadLetterJob", None) or getattr(mod, "DeadLetterJob", None)
    cron_cls = getattr(models_mod, "CronJob", None) or getattr(mod, "CronJob", None)

    if db is not None and job_cls is not None and hasattr(job_cls, "objects"):
        with contextlib.suppress(Exception):
            rows = (
                await job_cls.objects.filter(status__in=["pending", "queued", "running"])
                .limit(50)
                .all(db=db)
            )
            pending = [_serialize_any(r) for r in rows]
        with contextlib.suppress(Exception):
            rows = await job_cls.objects.filter(status="failed").limit(50).all(db=db)
            failed = [_serialize_any(r) for r in rows]

    if db is not None and dlq_cls is not None and hasattr(dlq_cls, "objects"):
        with contextlib.suppress(Exception):
            rows = await dlq_cls.objects.limit(50).all(db=db)
            dlq = [_serialize_any(r) for r in rows]

    if db is not None and cron_cls is not None and hasattr(cron_cls, "objects"):
        with contextlib.suppress(Exception):
            rows = await cron_cls.objects.limit(50).all(db=db)
            crons = [_serialize_any(r) for r in rows]
    elif mod is not None:
        cron_reg = getattr(mod, "cron_registry", None) or getattr(mod, "registered_crons", None)
        if isinstance(cron_reg, dict):
            crons = [{"name": k, "schedule": str(v)} for k, v in cron_reg.items()]
        elif isinstance(cron_reg, Sequence):
            crons = [_serialize_any(c) for c in cron_reg]

    return {
        "available": True,
        "pending": pending,
        "failed": failed,
        "dlq": dlq,
        "crons": crons,
    }


async def _collect_module_records(
    module_names: Sequence[str],
    model_names: Sequence[str],
    db: DatabasePool | None,
    *,
    limit: int = 50,
    list_fn_names: Sequence[str] = (),
) -> dict[str, Any]:
    loaded_mods = [m for name in module_names if (m := _safe_import(name)) is not None]
    if not loaded_mods:
        return {"available": False, "items": []}

    for mod in loaded_mods:
        for fn_name in list_fn_names:
            fn = getattr(mod, fn_name, None)
            if callable(fn):
                try:
                    res = (
                        fn(db=db, limit=limit)
                        if "limit" in inspect.signature(fn).parameters
                        else fn()
                    )
                    if inspect.isawaitable(res):
                        res = await res
                    return {"available": True, "items": [_serialize_any(x) for x in (res or ())]}
                except Exception:
                    pass

    if db is None:
        return {"available": True, "items": []}

    for mod in loaded_mods:
        for cls_name in model_names:
            model_cls = getattr(mod, cls_name, None)
            if model_cls is not None and hasattr(model_cls, "objects"):
                with contextlib.suppress(Exception):
                    qs = model_cls.objects
                    if "created_at" in model_cls._meta.fields:
                        qs = qs.order_by("-created_at")
                    rows = await qs.limit(limit).all(db=db)
                    return {"available": True, "items": [_serialize_any(r) for r in rows]}

    return {"available": True, "items": []}


async def _collect_billing_data(db: DatabasePool | None) -> dict[str, Any]:
    mod = _safe_import("crapload.billing")
    models_mod = _safe_import("crapload.billing.models")
    if mod is None and models_mod is None:
        return {
            "available": False,
            "plans": [],
            "subscriptions": [],
            "invoices": [],
            "entitlements": [],
        }

    out: dict[str, Any] = {
        "available": True,
        "plans": [],
        "subscriptions": [],
        "invoices": [],
        "entitlements": [],
    }
    if db is None:
        return out

    mapping = {
        "plans": ("Plan",),
        "subscriptions": ("Subscription",),
        "invoices": ("Invoice", "Order"),
        "entitlements": ("Entitlement",),
    }
    for key, cls_names in mapping.items():
        for src in (models_mod, mod):
            if src is None:
                continue
            for cls_name in cls_names:
                cls = getattr(src, cls_name, None)
                if cls is not None and hasattr(cls, "objects"):
                    with contextlib.suppress(Exception):
                        rows = await cls.objects.limit(50).all(db=db)
                        out[key] = [_serialize_any(r) for r in rows]
                        break
            if out[key]:
                break
    return out


async def _collect_swarm_data(app: Any, settings: Settings) -> dict[str, Any]:
    swarm_client = getattr(app, "swarm_client", None) if app is not None else None
    cli_commands = {
        "status": "crapload swarm status",
        "join_worker": "crapload swarm join-command --role worker",
        "provision_worker": "sudo bash ops/provision.sh --swarm-worker --registry <tailscale-ip>:5000",
        "scale_server": "crapload swarm scale server=3",
        "drain_node": "crapload swarm drain <node-hostname>",
        "activate_node": "crapload swarm activate <node-hostname>",
        "label_node": "crapload swarm label <node-hostname> crapload.edge=true",
    }
    if swarm_client is not None:
        snapshot = await swarm_client.get_cluster_snapshot()
    elif settings.swarm_agent_url:
        swarm_mod = _safe_import("crapload.swarm")
        if swarm_mod is not None and hasattr(swarm_mod, "SwarmClient"):
            client = swarm_mod.SwarmClient(
                settings.swarm_agent_url,
                token=settings.swarm_agent_token,
            )
            snapshot = await client.get_cluster_snapshot()
        else:
            snapshot = {
                "available": False,
                "swarm_active": False,
                "error": "crapload.swarm module is unavailable",
                "nodes": [],
                "services": [],
                "tasks": [],
            }
    else:
        snapshot = {
            "available": False,
            "swarm_active": False,
            "reason": "SWARM_AGENT_URL is not configured (single-node / local mode)",
            "nodes": [],
            "services": [],
            "tasks": [],
        }
    result = dict(snapshot)
    result["read_only"] = True
    result["cli_commands"] = cli_commands
    return result


# ---------------------------------------------------------------------------
# XSS-Safe Responsive Control Plane HTML Renderer
# ---------------------------------------------------------------------------

_CONTROL_PLANE_CSS = """
:root {
  color-scheme: light dark;
  --bg: #f8fafc;
  --surface: #ffffff;
  --surface-2: #f1f5f9;
  --border: #e2e8f0;
  --text: #0f172a;
  --muted: #64748b;
  --accent: #2563eb;
  --accent-soft: rgba(37, 99, 235, 0.12);
  --ok: #16a34a;
  --warn: #d97706;
  --danger: #dc2626;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #0b1120;
    --surface: #111827;
    --surface-2: #1e293b;
    --border: #334155;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --accent: #60a5fa;
    --accent-soft: rgba(96, 165, 250, 0.15);
    --ok: #4ade80;
    --warn: #fbbf24;
    --danger: #f87171;
  }
}
:root[data-theme="dark"] {
  --bg: #0b1120;
  --surface: #111827;
  --surface-2: #1e293b;
  --border: #334155;
  --text: #f1f5f9;
  --muted: #94a3b8;
  --accent: #60a5fa;
  --accent-soft: rgba(96, 165, 250, 0.15);
  --ok: #4ade80;
  --warn: #fbbf24;
  --danger: #f87171;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.5;
}
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
.layout { display: grid; grid-template-columns: 240px 1fr; min-height: 100vh; }
.sidebar {
  background: var(--surface);
  border-right: 1px solid var(--border);
  padding: 1rem;
  display: flex;
  flex-direction: column;
  gap: 1rem;
}
.brand { font-weight: 700; font-size: 1rem; display: flex; justify-content: space-between; align-items: center; }
.nav-group { display: flex; flex-direction: column; gap: 0.25rem; }
.nav-label { font-size: 0.7rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); padding: 0.25rem 0.5rem; }
.nav-link {
  display: block;
  padding: 0.45rem 0.65rem;
  border-radius: 0.45rem;
  color: var(--text);
  font-size: 0.875rem;
}
.nav-link:hover { background: var(--surface-2); text-decoration: none; }
.nav-link.active { background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.main { padding: 1.25rem 1.5rem; min-width: 0; }
.topbar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 0.75rem;
  margin-bottom: 1.25rem;
  padding-bottom: 0.75rem;
  border-bottom: 1px solid var(--border);
}
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 0.9rem; margin-bottom: 1.25rem; }
.card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 0.65rem;
  padding: 1rem;
}
.card h3 { margin: 0 0 0.4rem 0; font-size: 0.85rem; color: var(--muted); font-weight: 600; }
.metric-val { font-size: 1.45rem; font-weight: 700; }
.badge {
  display: inline-block;
  padding: 0.15rem 0.5rem;
  border-radius: 9999px;
  font-size: 0.75rem;
  font-weight: 600;
  background: var(--surface-2);
}
.badge.ok { color: var(--ok); }
.badge.warn { color: var(--warn); }
.badge.danger { color: var(--danger); }
.banner {
  background: rgba(217, 119, 6, 0.15);
  border: 1px solid var(--warn);
  color: var(--text);
  padding: 0.65rem 1rem;
  border-radius: 0.5rem;
  margin-bottom: 1rem;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 0.75rem;
}
.toolbar { display: flex; flex-wrap: wrap; gap: 0.5rem; align-items: center; margin-bottom: 0.9rem; }
input, select, textarea {
  background: var(--surface);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 0.4rem;
  padding: 0.4rem 0.6rem;
  font-size: 0.875rem;
}
.btn {
  background: var(--surface-2);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 0.4rem;
  padding: 0.4rem 0.75rem;
  font-size: 0.85rem;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
}
.btn.primary { background: var(--accent); color: #ffffff; border-color: transparent; }
.btn.danger { background: var(--danger); color: #ffffff; border-color: transparent; }
.table-wrap { overflow-x: auto; background: var(--surface); border: 1px solid var(--border); border-radius: 0.65rem; }
table { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
th, td { text-align: left; padding: 0.55rem 0.75rem; border-bottom: 1px solid var(--border); vertical-align: top; }
th { background: var(--surface-2); font-weight: 600; white-space: nowrap; }
pre { background: var(--surface-2); padding: 0.75rem; border-radius: 0.5rem; overflow-x: auto; font-size: 0.8rem; }
@media (max-width: 820px) {
  .layout { grid-template-columns: 1fr; }
  .sidebar { border-right: none; border-bottom: 1px solid var(--border); }
}
"""

_CONTROL_PLANE_JS = """
(function() {
  function getCookie(name) {
    var parts = document.cookie ? document.cookie.split('; ') : [];
    for (var i = 0; i < parts.length; i++) {
      var idx = parts[i].indexOf('=');
      var k = idx === -1 ? parts[i] : parts[i].slice(0, idx);
      if (k === name) return decodeURIComponent(parts[i].slice(idx + 1));
    }
    return '';
  }

  function applyTheme(theme) {
    if (theme === 'dark' || theme === 'light') {
      document.documentElement.setAttribute('data-theme', theme);
      try { localStorage.setItem('crapload_admin_theme', theme); } catch (_) {}
    }
  }
  try {
    var saved = localStorage.getItem('crapload_admin_theme');
    if (saved) applyTheme(saved);
  } catch (_) {}

  document.addEventListener('click', async function(ev) {
    var target = ev.target.closest('[data-admin-action]');
    if (!target) return;
    var action = target.getAttribute('data-admin-action');
    if (action === 'toggle-theme') {
      var cur = document.documentElement.getAttribute('data-theme');
      applyTheme(cur === 'dark' ? 'light' : 'dark');
      return;
    }
    var url = target.getAttribute('data-url');
    var method = (target.getAttribute('data-method') || 'POST').toUpperCase();
    var bodyRaw = target.getAttribute('data-body');
    if (!url) return;
    ev.preventDefault();
    var headers = { 'Accept': 'application/json' };
    var csrf = getCookie('csrftoken');
    if (csrf) headers['X-CSRF-Token'] = csrf;
    var opts = { method: method, headers: headers, credentials: 'same-origin' };
    if (bodyRaw) {
      headers['Content-Type'] = 'application/json';
      opts.body = bodyRaw;
    }
    try {
      var resp = await fetch(url, opts);
      if (resp.ok) {
        window.location.reload();
      } else {
        var data = await resp.json().catch(function() { return {}; });
        alert(data.error || ('Request failed: ' + resp.status));
      }
    } catch (err) {
      alert('Network error: ' + err);
    }
  });
})();
"""


def _nav_items(prefix: str, site: AdminSite) -> list[tuple[str, str, str]]:
    base = prefix.rstrip("/")
    items: list[tuple[str, str, str]] = [
        ("Overview", f"{base}/" if base else "/", "core"),
        ("Live Ops", f"{base}/ops", "core"),
        ("Swarm Nodes", f"{base}/swarm", "ops"),
        ("Users & RBAC", f"{base}/users", "access"),
        ("Sessions", f"{base}/sessions", "access"),
        ("Jobs & Cron", f"{base}/jobs", "ops"),
        ("Analytics", f"{base}/analytics", "ops"),
        ("Feature Flags", f"{base}/flags", "ops"),
        ("Mail", f"{base}/mail", "ops"),
        ("Audit Log", f"{base}/audit", "security"),
        ("Error Inbox", f"{base}/errors", "security"),
        ("Webhooks", f"{base}/webhooks", "integrations"),
        ("Billing", f"{base}/billing", "integrations"),
        ("AI / LLM", f"{base}/ai", "integrations"),
    ]
    for model_admin in site.registered_models():
        items.append((model_admin.label, f"{base}/models/{model_admin.slug}", "models"))
    return items


def _render_shell(
    request: Request,
    *,
    site: AdminSite,
    prefix: str,
    title: str,
    active_path: str,
    body_html: SafeHTML,
) -> HTMLResponse:
    nonce = escape_html(str(request.state.get("csp_nonce", "")))
    user = getattr(request, "user", None)
    user_email = escape_html(getattr(user, "email", "admin") if user else "anonymous")
    impersonator_id = get_impersonator_id(request)
    base = prefix.rstrip("/")

    grouped: dict[str, list[str]] = {
        "core": [],
        "models": [],
        "access": [],
        "ops": [],
        "security": [],
        "integrations": [],
    }
    for label, href, group in _nav_items(prefix, site):
        cls = "nav-link active" if href == active_path else "nav-link"
        grouped.setdefault(group, []).append(
            f'<a class="{cls}" href="{escape_html(href)}">{escape_html(label)}</a>'
        )

    section_titles = [
        ("core", "Control Plane"),
        ("models", "Models"),
        ("access", "Identity & Access"),
        ("ops", "Operations"),
        ("security", "Security & Logs"),
        ("integrations", "Integrations"),
    ]
    sidebar_sections = []
    for key, sec_title in section_titles:
        links = grouped.get(key) or []
        if not links:
            continue
        sidebar_sections.append(
            f'<div class="nav-group"><div class="nav-label">{escape_html(sec_title)}</div>'
            + "".join(links)
            + "</div>"
        )

    impersonation_banner = ""
    if impersonator_id:
        stop_url = escape_html(f"{base}/impersonate/stop")
        impersonation_banner = (
            '<div class="banner">'
            f"<span><strong>Impersonation Active</strong> — Acting as {user_email} "
            f"(Admin ID: <code>{escape_html(impersonator_id)}</code>)</span>"
            f'<button class="btn danger" type="button" data-admin-action="stop-impersonate" '
            f'data-url="{stop_url}" data-method="POST">Stop Impersonation</button>'
            "</div>"
        )

    html_doc = (
        "<!DOCTYPE html>"
        '<html lang="en">'
        "<head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape_html(title)} — {escape_html(site.title)}</title>"
        f"<style>{_CONTROL_PLANE_CSS}</style>"
        "</head>"
        "<body>"
        '<div class="layout">'
        '<aside class="sidebar">'
        '<div class="brand">'
        f"<span>{escape_html(site.title)}</span>"
        '<button class="btn" type="button" data-admin-action="toggle-theme">Theme</button>'
        "</div>" + "".join(sidebar_sections) + "</aside>"
        '<main class="main">'
        '<div class="topbar">'
        f'<h1 style="margin:0;font-size:1.25rem;">{escape_html(title)}</h1>'
        f'<div class="badge">Signed in: {user_email}</div>'
        "</div>"
        + impersonation_banner
        + f'<div id="admin-live-mount" data-live-view="crapload:admin">{body_html}</div>'
        "</main>"
        "</div>"
        f'<script nonce="{nonce}">{_CONTROL_PLANE_JS}</script>'
        "</body>"
        "</html>"
    )
    return HTMLResponse(html_doc)


def _render_kv_table(items: list[dict[str, Any]], empty_msg: str = "No records found.") -> SafeHTML:
    if not items:
        return SafeHTML(
            f'<div class="card"><p style="margin:0;color:var(--muted);">{escape_html(empty_msg)}</p></div>'
        )
    headers: list[str] = []
    seen: set[str] = set()
    for row in items:
        for k in row:
            if k not in seen:
                seen.add(k)
                headers.append(k)
    head_html = "".join(f"<th>{escape_html(h)}</th>" for h in headers)
    rows_html: list[str] = []
    for row in items:
        cells = []
        for h in headers:
            val = row.get(h, "")
            if isinstance(val, (dict, list)):
                rendered = json.dumps(val, default=str)
            else:
                rendered = "" if val is None else str(val)
            cells.append(f"<td>{escape_html(rendered)}</td>")
        rows_html.append(f"<tr>{''.join(cells)}</tr>")
    return SafeHTML(
        f'<div class="table-wrap"><table><thead><tr>{head_html}</tr></thead>'
        f"<tbody>{''.join(rows_html)}</tbody></table></div>"
    )


# ---------------------------------------------------------------------------
# Router Factory
# ---------------------------------------------------------------------------


def admin_router(site: AdminSite | None = None, prefix: str = "/admin") -> Router:
    """Build a mountable ``Router`` exposing the full ``/admin`` Control Plane."""
    target_site = site or admin_site
    cleaned = prefix.strip("/")
    clean_prefix = f"/{cleaned}" if cleaned else ""
    guard = AdminAccessGuard()
    router = Router()

    def _p(subpath: str) -> str:
        if not subpath or subpath == "/":
            return f"{clean_prefix}/" if clean_prefix else "/"
        norm = subpath if subpath.startswith("/") else f"/{subpath}"
        return f"{clean_prefix}{norm}" if clean_prefix else norm

    def _resolve_model_admin(slug: str) -> ModelAdmin:
        ma = target_site.get_admin(slug)
        if ma is None:
            raise NotFoundError(f"Admin model {slug!r} is not registered")
        return ma

    # -- Overview ---------------------------------------------------------

    async def overview_handler(request: Request) -> Response:
        await guard.authorize(request)
        app, settings, db, redis, metrics = _resolve_context(request)
        ops = await collect_ops_snapshot(app, settings, db, redis, metrics, log_lines=20)
        models_summary = [m.to_summary() for m in target_site.registered_models()]
        payload = {
            "title": target_site.title,
            "models": models_summary,
            "ops": ops,
            "impersonator_id": get_impersonator_id(request),
        }
        if _wants_json(request):
            return JSONResponse(payload)

        summary = ops["metrics"]["summary"]
        db_ok = ops["checks"]["db"].get("ok", False)
        redis_ok = ops["checks"]["redis"].get("ok", False)
        cards = (
            '<div class="grid">'
            f'<div class="card"><h3>Registered Models</h3><div class="metric-val">{len(models_summary)}</div></div>'
            f'<div class="card"><h3>HTTP Requests</h3><div class="metric-val">{int(summary["http_requests_total"])}</div></div>'
            f'<div class="card"><h3>Errors Total</h3><div class="metric-val">{int(summary["errors_total"])}</div></div>'
            f'<div class="card"><h3>Database</h3><div class="badge {"ok" if db_ok else "warn"}">{"Healthy" if db_ok else ("Down" if ops["checks"]["db"].get("configured") else "Unconfigured")}</div></div>'
            f'<div class="card"><h3>Valkey / Redis</h3><div class="badge {"ok" if redis_ok else "warn"}">{"Healthy" if redis_ok else ("Down" if ops["checks"]["redis"].get("configured") else "Unconfigured")}</div></div>'
            "</div>"
        )
        model_rows = [
            {
                "model": m["label"],
                "slug": m["slug"],
                "table": m["table_name"],
                "soft_delete": m["supports_soft_delete"],
                "fields": len(m["fields"]),
            }
            for m in models_summary
        ]
        body = SafeHTML(
            cards
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Registered Admin Models</h2>'
            + _render_kv_table(model_rows, "No models registered on AdminSite yet.")
        )
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="Control Plane Overview",
            active_path=_p("/"),
            body_html=body,
        )

    # -- Live Ops ---------------------------------------------------------

    async def ops_handler(request: Request) -> Response:
        await guard.authorize(request)
        app, settings, db, redis, metrics = _resolve_context(request)
        try:
            lines = int(request.query_params.get("lines", "50"))
        except ValueError as exc:
            raise BadRequestError("Invalid 'lines' parameter") from exc
        level = request.query_params.get("level") or None
        ops = await collect_ops_snapshot(
            app, settings, db, redis, metrics, log_lines=min(500, max(1, lines)), log_level=level
        )
        if _wants_json(request):
            return JSONResponse(ops)

        summary = ops["metrics"]["summary"]
        disk = ops["checks"]["disk"]
        disk_pct = f"{disk.get('used_percent', 0)}%" if disk.get("ok") else "unavailable"
        cards = (
            '<div class="grid">'
            f'<div class="card"><h3>Requests</h3><div class="metric-val">{int(summary["http_requests_total"])}</div></div>'
            f'<div class="card"><h3>WS Connections</h3><div class="metric-val">{int(summary["ws_active_connections"])}</div></div>'
            f'<div class="card"><h3>LiveView Actors</h3><div class="metric-val">{int(summary["liveview_active_actors"])}</div></div>'
            f'<div class="card"><h3>Jobs Queue Depth</h3><div class="metric-val">{int(summary["jobs_queue_depth"])}</div></div>'
            f'<div class="card"><h3>Disk Used</h3><div class="metric-val">{escape_html(disk_pct)}</div></div>'
            "</div>"
        )
        log_entries = [
            entry if isinstance(entry, dict) else {"line": str(entry)} for entry in ops["logs"]
        ]
        body = SafeHTML(
            cards
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Recent Structured Logs</h2>'
            + _render_kv_table(log_entries, "No log entries found.")
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Prometheus Metrics</h2>'
            + f"<pre>{escape_html(ops['metrics']['prometheus'])}</pre>"
        )
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="Live Ops & Health",
            active_path=_p("/ops"),
            body_html=body,
        )

    # -- Swarm Nodes & Cluster Health (Read-Only) -------------------------

    async def swarm_handler(request: Request) -> Response:
        await guard.authorize(request)
        app, settings, _db, _redis, _metrics = _resolve_context(request)
        swarm_data = await _collect_swarm_data(app, settings)
        if _wants_json(request):
            return JSONResponse(swarm_data)

        nodes = list(swarm_data.get("nodes") or [])
        services = list(swarm_data.get("services") or [])
        tasks = list(swarm_data.get("tasks") or [])
        ready_nodes = sum(1 for n in nodes if n.get("status") == "ready")
        healthy_services = sum(
            1
            for s in services
            if int(s.get("replicas_running") or 0) >= int(s.get("replicas_desired") or 0)
            and int(s.get("replicas_desired") or 0) > 0
        )
        running_tasks = sum(1 for t in tasks if t.get("state") == "running")
        cluster_label = "Active" if swarm_data.get("swarm_active") else "Unavailable"

        notice = ""
        if not swarm_data.get("available"):
            reason = (
                swarm_data.get("error") or swarm_data.get("reason") or "Swarm agent unreachable"
            )
            notice = (
                '<div class="card" style="margin-bottom:1rem;border-color:#f59e0b;">'
                f"<strong>Read-Only Cluster Telemetry:</strong> {escape_html(str(reason))}"
                "</div>"
            )
        else:
            cluster_id = str(swarm_data.get("cluster_id") or "-")
            notice = (
                '<div class="card" style="margin-bottom:1rem;">'
                "<strong>Read-Only Cluster Telemetry</strong> — mutations run exclusively via "
                f"<code>crapload swarm</code> CLI &middot; Cluster <code>{escape_html(cluster_id[:16])}</code>"
                "</div>"
            )

        cards = (
            '<div class="grid">'
            f'<div class="card"><h3>Swarm State</h3><div class="metric-val">{escape_html(cluster_label)}</div></div>'
            f'<div class="card"><h3>Nodes Ready</h3><div class="metric-val">{ready_nodes} / {len(nodes)}</div></div>'
            f'<div class="card"><h3>Services Healthy</h3><div class="metric-val">{healthy_services} / {len(services)}</div></div>'
            f'<div class="card"><h3>Running Tasks</h3><div class="metric-val">{running_tasks}</div></div>'
            "</div>"
        )

        node_rows = [
            {
                "hostname": n.get("hostname", ""),
                "role": ("manager (leader)" if n.get("is_leader") else n.get("role", "")),
                "status": n.get("status", ""),
                "availability": n.get("availability", ""),
                "addr": n.get("addr", ""),
                "resources": f"{n.get('cpus', 0)} vCPU / {n.get('memory_gib', 0)} GiB",
                "labels": ", ".join(f"{k}={v}" for k, v in sorted((n.get("labels") or {}).items()))
                or "-",
                "cli_action": (
                    f"crapload swarm activate {n.get('hostname', '')}"
                    if n.get("availability") == "drain"
                    else f"crapload swarm drain {n.get('hostname', '')}"
                ),
            }
            for n in nodes
        ]
        service_rows = [
            {
                "name": s.get("name", ""),
                "replicas": f"{s.get('replicas_running', 0)} / {s.get('replicas_desired', 0)}",
                "image": s.get("image", ""),
                "update_state": s.get("update_state", "stable"),
                "ports": ", ".join(s.get("ports") or []) or "-",
                "scale_cli": f"crapload swarm scale {s.get('name', '').split('_')[-1]}={max(1, int(s.get('replicas_desired') or 1))}",
            }
            for s in services
        ]
        attention_tasks = [
            {
                "service": t.get("service_name", ""),
                "node": t.get("node_hostname", ""),
                "desired": t.get("desired_state", ""),
                "state": t.get("state", ""),
                "detail": t.get("error") or t.get("message") or "-",
            }
            for t in tasks
            if t.get("error")
            or (t.get("desired_state") == "running" and t.get("state") != "running")
        ][:20]

        cli_cmds = swarm_data.get("cli_commands") or {}
        scale_box = (
            '<div class="card" style="margin-top:1rem;">'
            "<h3>Scale-Out &amp; Node Management CLI Reference</h3>"
            "<pre>"
            + escape_html(
                "\n".join(
                    [
                        f"# Add a worker VPS over Tailscale:\n{cli_cmds.get('join_worker', '')}",
                        f"\n# Inspect cluster & scale stateless services:\n{cli_cmds.get('status', '')}\n{cli_cmds.get('scale_server', '')}",
                        f"\n# Maintenance drain / label placement:\n{cli_cmds.get('drain_node', '')}\n{cli_cmds.get('label_node', '')}",
                    ]
                )
            )
            + "</pre></div>"
        )

        body = SafeHTML(
            notice
            + cards
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Swarm Nodes</h2>'
            + _render_kv_table(node_rows, "No Swarm nodes reported.")
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Swarm Services</h2>'
            + _render_kv_table(service_rows, "No Swarm services deployed.")
            + (
                '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Attention Tasks</h2>'
                + _render_kv_table(attention_tasks, "No failing tasks.")
                if attention_tasks
                else ""
            )
            + scale_box
        )
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="Swarm Nodes & Cluster",
            active_path=_p("/swarm"),
            body_html=body,
        )

    # -- Model Export (registered BEFORE <slug>/<id>) ---------------------

    async def model_export_handler(request: Request, slug: str) -> Response:
        await guard.authorize(request)
        ma = _resolve_model_admin(slug)
        _app, _settings, db, _redis, _metrics = _resolve_context(request)

        fmt = request.query_params.get("format", "csv").strip().lower()
        if fmt not in {"csv", "jsonl", "ndjson"}:
            raise BadRequestError("Unsupported export format; expected 'csv' or 'jsonl'")

        q = request.query_params.get("q", "")
        ordering = request.query_params.get("ordering", "")
        deleted = request.query_params.get("deleted", "active")
        filters = {
            fname: request.query_params.get(f"filter_{fname}", request.query_params.get(fname, ""))
            for fname in ma.list_filter
        }

        items: list[Any] = []
        if db is not None:
            qs = _build_filtered_queryset(
                ma, q=q, filters=filters, ordering=ordering, deleted=deleted
            )
            items = await qs.all(db=db)

        exporter = _AdminExportHelper(ma)
        export_fields = [f["name"] for f in ma.field_metadata()]
        await record_admin_audit(
            request,
            "admin.model.export",
            target_type=ma.model.__name__,
            metadata={"format": fmt, "count": len(items)},
        )
        if fmt == "csv":
            return exporter.export_csv(
                items,
                fields=export_fields,
                filename=f"{ma.slug}.csv",
            )
        return exporter.export_jsonl(
            items,
            fields=export_fields,
            filename=f"{ma.slug}.jsonl",
        )

    # -- Model Bulk Actions (registered BEFORE <slug>/<id>) ---------------

    async def model_bulk_handler(request: Request, slug: str) -> Response:
        await guard.authorize(request)
        ma = _resolve_model_admin(slug)
        _app, _settings, db, _redis, _metrics = _resolve_context(request)
        pool = _require_db(db)

        payload, _is_form = await _parse_payload(request)
        action_name = str(payload.get("action") or "").strip()
        raw_ids = payload.get("ids")
        if isinstance(raw_ids, str):
            ids = [part.strip() for part in raw_ids.split(",") if part.strip()]
        elif isinstance(raw_ids, list):
            ids = [str(x).strip() for x in raw_ids if str(x).strip()]
        else:
            ids = []

        if not action_name:
            raise BadRequestError("Bulk action 'action' is required")
        if not ids:
            raise BadRequestError("Bulk action requires at least one item ID in 'ids'")

        pk_name = ma.model._meta.pk_name or "id"
        affected = 0

        if action_name == "delete":
            if not ma.can_delete:
                raise ForbiddenError(f"Deleting {ma.label} records is disabled")
            objs = await ma.get_queryset().filter(**{f"{pk_name}__in": ids}).all(db=pool)
            for obj in objs:
                if ma.supports_soft_delete:
                    await obj.soft_delete(db=pool)
                else:
                    await obj.delete(db=pool)
                affected += 1
        elif action_name == "hard_delete":
            if not ma.can_delete:
                raise ForbiddenError(f"Deleting {ma.label} records is disabled")
            objs = (
                await ma.get_queryset(include_deleted=True)
                .filter(**{f"{pk_name}__in": ids})
                .all(db=pool)
            )
            for obj in objs:
                await obj.delete(db=pool)
                affected += 1
        elif action_name == "restore":
            if not ma.supports_soft_delete:
                raise BadRequestError(f"{ma.label} does not support soft-delete restore")
            objs = (
                await ma.get_queryset(only_deleted=True)
                .filter(**{f"{pk_name}__in": ids})
                .all(db=pool)
            )
            for obj in objs:
                await obj.restore(db=pool)
                affected += 1
        else:
            custom_action = ma.get_action(action_name)
            if custom_action is None:
                raise BadRequestError(f"Unknown bulk action: {action_name!r}")
            objs = (
                await ma.get_queryset(include_deleted=True)
                .filter(**{f"{pk_name}__in": ids})
                .all(db=pool)
            )
            res = custom_action.handler(request, objs)
            if inspect.isawaitable(res):
                res = await res
            affected = int(res) if isinstance(res, int) else len(objs)

        await record_admin_audit(
            request,
            f"admin.model.bulk.{action_name}",
            target_type=ma.model.__name__,
            metadata={"ids": ids, "affected": affected},
        )
        return JSONResponse({"ok": True, "action": action_name, "affected": affected, "ids": ids})

    # -- Model List & Create ----------------------------------------------

    async def model_list_create_handler(request: Request, slug: str) -> Response:
        await guard.authorize(request)
        ma = _resolve_model_admin(slug)
        _app, _settings, db, _redis, _metrics = _resolve_context(request)

        if request.method == "POST":
            if not ma.can_create:
                raise ForbiddenError(f"Creating {ma.label} records is disabled")
            pool = _require_db(db)
            payload, is_form = await _parse_payload(request)
            cleaned = _prepare_model_write_data(ma, payload, partial=False)
            try:
                obj = await ma.model.objects.create(db=pool, **cleaned)
            except ValidationError as exc:
                raise ValidationFailedError(
                    "Validation failed", details={"fields": exc.errors}
                ) from exc
            await record_admin_audit(
                request,
                "admin.model.create",
                target_type=ma.model.__name__,
                target_id=str(obj.pk or ""),
                metadata={"fields": sorted(cleaned.keys())},
            )
            if is_form and not _wants_json(request):
                return RedirectResponse(_p(f"/models/{ma.slug}"))
            return JSONResponse({"item": ma.serialize_instance(obj)}, status_code=201)

        q = request.query_params.get("q", "")
        ordering = request.query_params.get("ordering", "")
        deleted = request.query_params.get("deleted", "active")
        try:
            page_num = int(request.query_params.get("page", "1"))
            page_size = int(request.query_params.get("page_size", str(ma.per_page)))
        except ValueError as exc:
            raise BadRequestError("Invalid pagination parameters") from exc

        filters = {
            fname: request.query_params.get(f"filter_{fname}", request.query_params.get(fname, ""))
            for fname in ma.list_filter
        }
        page = await query_model_records(
            ma,
            db=db,
            q=q,
            filters=filters,
            ordering=ordering,
            deleted=deleted,
            page=page_num,
            page_size=page_size,
        )
        serialized_items = [ma.serialize_instance(item) for item in page.items]
        payload = {
            "model": ma.to_summary(),
            "items": serialized_items,
            "total": page.total,
            "page": page.page,
            "page_size": page.page_size,
            "pages": page.pages,
            "has_next": page.has_next,
            "has_prev": page.has_prev,
            "deleted": deleted,
        }
        if _wants_json(request):
            return JSONResponse(payload)

        export_qs = urlencode({"q": q, "deleted": deleted, "ordering": ordering})
        toolbar_parts = [
            f'<form class="toolbar" method="get" action="{escape_html(_p(f"/models/{ma.slug}"))}">',
            f'<input type="search" name="q" value="{escape_html(q)}" placeholder="Search {escape_html(ma.label)}...">',
        ]
        if ma.supports_soft_delete:
            toolbar_parts.append('<select name="deleted">')
            for mode_val, mode_lbl in (
                ("active", "Active"),
                ("only", "Trash Bin (Deleted)"),
                ("all", "All"),
            ):
                sel = " selected" if deleted == mode_val else ""
                toolbar_parts.append(
                    f'<option value="{mode_val}"{sel}>{escape_html(mode_lbl)}</option>'
                )
            toolbar_parts.append("</select>")
        toolbar_parts.append('<button class="btn primary" type="submit">Filter</button>')
        toolbar_parts.append(
            f'<a class="btn" href="{escape_html(_p(f"/models/{ma.slug}/export?format=csv&{export_qs}"))}">Export CSV</a>'
        )
        toolbar_parts.append(
            f'<a class="btn" href="{escape_html(_p(f"/models/{ma.slug}/export?format=jsonl&{export_qs}"))}">Export JSONL</a>'
        )
        toolbar_parts.append("</form>")

        display_cols = list(ma.list_display)
        pk_name = ma.model._meta.pk_name or "id"
        if pk_name not in display_cols:
            display_cols.insert(0, pk_name)

        table_rows: list[dict[str, Any]] = []
        for row in serialized_items:
            entry = {col: row.get(col) for col in display_cols}
            table_rows.append(entry)

        body = SafeHTML(
            "".join(toolbar_parts) + _render_kv_table(table_rows, f"No {ma.label} records.")
        )
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title=ma.label,
            active_path=_p(f"/models/{ma.slug}"),
            body_html=body,
        )

    # -- Model Detail, Update, Delete & Soft-Delete Restore ---------------

    async def model_detail_handler(request: Request, slug: str, item_id: str) -> Response:
        await guard.authorize(request)
        ma = _resolve_model_admin(slug)
        _app, _settings, db, _redis, _metrics = _resolve_context(request)
        pool = _require_db(db)
        pk_name = ma.model._meta.pk_name or "id"

        try:
            obj = await ma.get_queryset(include_deleted=True).get(**{pk_name: item_id}, db=pool)
        except (DoesNotExist, MultipleObjectsReturned) as exc:
            raise NotFoundError(f"{ma.label} record {item_id!r} not found") from exc

        if request.method == "GET":
            serialized = ma.serialize_instance(obj)
            if _wants_json(request):
                return JSONResponse({"model": ma.slug, "item": serialized})
            body = SafeHTML(
                _render_kv_table([{"field": k, "value": v} for k, v in serialized.items()])
            )
            return _render_shell(
                request,
                site=target_site,
                prefix=clean_prefix,
                title=f"{ma.label} — {item_id}",
                active_path=_p(f"/models/{ma.slug}"),
                body_html=body,
            )

        if request.method in {"PATCH", "PUT"}:
            if not ma.can_edit:
                raise ForbiddenError(f"Editing {ma.label} records is disabled")
            payload, _is_form = await _parse_payload(request)
            cleaned = _prepare_model_write_data(
                ma, payload, partial=(request.method == "PATCH"), existing=obj
            )
            for k, v in cleaned.items():
                setattr(obj, k, v)
            try:
                await obj.save(db=pool)
            except ValidationError as exc:
                raise ValidationFailedError(
                    "Validation failed", details={"fields": exc.errors}
                ) from exc
            await record_admin_audit(
                request,
                "admin.model.update",
                target_type=ma.model.__name__,
                target_id=str(obj.pk or item_id),
                metadata={"fields": sorted(cleaned.keys())},
            )
            return JSONResponse({"item": ma.serialize_instance(obj)})

        if request.method == "DELETE":
            if not ma.can_delete:
                raise ForbiddenError(f"Deleting {ma.label} records is disabled")
            hard = request.query_params.get("hard", "").strip().lower() in {"1", "true", "yes"}
            if ma.supports_soft_delete and not hard:
                await obj.soft_delete(db=pool)
                delete_kind = "soft"
            else:
                await obj.delete(db=pool)
                delete_kind = "hard"
            await record_admin_audit(
                request,
                f"admin.model.{delete_kind}_delete",
                target_type=ma.model.__name__,
                target_id=str(item_id),
            )
            return JSONResponse({"deleted": True, "mode": delete_kind, "id": item_id})

        raise BadRequestError(f"Unsupported method {request.method}")

    async def model_restore_handler(request: Request, slug: str, item_id: str) -> Response:
        await guard.authorize(request)
        ma = _resolve_model_admin(slug)
        if not ma.supports_soft_delete:
            raise BadRequestError(
                f"{ma.label} does not support soft-delete recovery",
                code="soft_delete_unsupported",
            )
        _app, _settings, db, _redis, _metrics = _resolve_context(request)
        pool = _require_db(db)
        pk_name = ma.model._meta.pk_name or "id"

        try:
            obj = await ma.get_queryset(include_deleted=True).get(**{pk_name: item_id}, db=pool)
        except (DoesNotExist, MultipleObjectsReturned) as exc:
            raise NotFoundError(f"{ma.label} record {item_id!r} not found") from exc

        await obj.restore(db=pool)
        await record_admin_audit(
            request,
            "admin.model.restore",
            target_type=ma.model.__name__,
            target_id=str(item_id),
        )
        return JSONResponse({"restored": True, "item": ma.serialize_instance(obj)})

    # -- Users, Groups & Permissions -------------------------------------

    async def users_handler(request: Request) -> Response:
        actor = await guard.authorize(request)
        _app, _settings, db, _redis, _metrics = _resolve_context(request)

        if request.method == "POST":
            pool = _require_db(db)
            payload, _is_form = await _parse_payload(request)
            action = (
                str(payload.get("action") or ("update" if payload.get("id") else "create"))
                .strip()
                .lower()
            )

            if action == "create":
                email = str(payload.get("email") or "").strip().lower()
                password = str(payload.get("password") or "")
                if not email or len(password) < 10:
                    raise ValidationFailedError(
                        "Valid email and password (>= 10 chars) are required",
                        details={"fields": {"email": ["Required"], "password": ["Min 10 chars"]}},
                    )
                want_super = bool(payload.get("is_superuser", False))
                if want_super and not bool(getattr(actor, "is_superuser", False)):
                    raise ForbiddenError("Only superusers may create superuser accounts")
                user = User(
                    email=email,
                    first_name=str(payload.get("first_name") or ""),
                    last_name=str(payload.get("last_name") or ""),
                    is_active=bool(payload.get("is_active", True)),
                    is_staff=bool(payload.get("is_staff", False)) or want_super,
                    is_superuser=want_super,
                )
                user.set_password(password)
                await user.save(db=pool)
                await record_admin_audit(
                    request,
                    "admin.user.create",
                    target_type="User",
                    target_id=str(user.pk),
                    metadata={
                        "email": user.email,
                        "is_staff": user.is_staff,
                        "is_superuser": user.is_superuser,
                    },
                )
                return JSONResponse({"user": serialize_user(user)}, status_code=201)

            user_id = str(payload.get("id") or payload.get("user_id") or "").strip()
            if not user_id:
                raise BadRequestError("User 'id' is required")
            target = await User.objects.filter(id=user_id).first(db=pool)
            if target is None:
                raise NotFoundError("User not found")

            if "is_superuser" in payload:
                req_super = bool(payload["is_superuser"])
                if req_super != bool(target.is_superuser) and not bool(
                    getattr(actor, "is_superuser", False)
                ):
                    raise ForbiddenError("Only superusers may change superuser status")
                target.is_superuser = req_super
            if "is_staff" in payload:
                target.is_staff = bool(payload["is_staff"])
            if "is_active" in payload:
                target.is_active = bool(payload["is_active"])
            if "first_name" in payload:
                target.first_name = str(payload["first_name"])
            if "last_name" in payload:
                target.last_name = str(payload["last_name"])
            await target.save(db=pool)

            if payload.get("group"):
                grp_name = str(payload["group"]).strip()
                grp = await Group.objects.filter(name=grp_name).first(db=pool)
                if grp is None:
                    grp = await Group.objects.create(db=pool, name=grp_name)
                existing_ug = await UserGroup.objects.filter(user=target.pk, group=grp.pk).first(
                    db=pool
                )
                if existing_ug is None:
                    await UserGroup.objects.create(db=pool, user=target, group=grp)

            if payload.get("permission"):
                codename = str(payload["permission"]).strip()
                perm = await Permission.objects.filter(codename=codename).first(db=pool)
                if perm is None:
                    perm = await Permission.objects.create(
                        db=pool, codename=codename, name=codename
                    )
                existing_up = await UserPermission.objects.filter(
                    user=target.pk, permission=perm.pk
                ).first(db=pool)
                if existing_up is None:
                    await UserPermission.objects.create(db=pool, user=target, permission=perm)

            await record_admin_audit(
                request,
                "admin.user.update",
                target_type="User",
                target_id=str(target.pk),
                metadata={"action": action},
            )
            return JSONResponse({"user": serialize_user(target)})

        q = request.query_params.get("q", "").strip()
        users_data: list[dict[str, Any]] = []
        groups_data: list[dict[str, Any]] = []
        perms_data: list[dict[str, Any]] = []

        if db is not None:
            u_qs = User.objects
            if q:
                u_qs = u_qs.filter(
                    Q(email__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q)
                )
            users = await u_qs.order_by("-created_at").limit(100).all(db=db)
            for u in users:
                with contextlib.suppress(Exception):
                    await u.load_groups(db=db)
                with contextlib.suppress(Exception):
                    await u.load_permissions(db=db)
                entry = serialize_user(u)
                entry["groups"] = sorted(getattr(u, "_group_cache", set()))
                entry["permissions"] = sorted(getattr(u, "_perm_cache", set()))
                users_data.append(entry)
            with contextlib.suppress(Exception):
                groups_data = [_serialize_any(g) for g in await Group.objects.all(db=db)]
            with contextlib.suppress(Exception):
                perms_data = [_serialize_any(p) for p in await Permission.objects.all(db=db)]

        payload = {
            "users": users_data,
            "groups": groups_data,
            "permissions": perms_data,
        }
        if _wants_json(request):
            return JSONResponse(payload)

        body = SafeHTML(
            '<h2 style="font-size:1rem;margin:0 0 0.5rem;">Users</h2>'
            + _render_kv_table(users_data, "No users found.")
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Groups</h2>'
            + _render_kv_table(groups_data, "No groups configured.")
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Permissions</h2>'
            + _render_kv_table(perms_data, "No permissions configured.")
        )
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="Users, Groups & RBAC",
            active_path=_p("/users"),
            body_html=body,
        )

    # -- Sessions ---------------------------------------------------------

    async def sessions_handler(request: Request) -> Response:
        await guard.authorize(request)
        _app, _settings, db, redis, _metrics = _resolve_context(request)

        if request.method == "DELETE":
            pool = _require_db(db)
            payload, _ = await _parse_payload(request)
            session_id = str(request.query_params.get("id") or payload.get("id") or "").strip()
            user_id = str(payload.get("user_id") or "").strip()
            mgr = SessionManager()

            if user_id and payload.get("revoke_all"):
                count = await mgr.revoke_all_user_sessions(user_id, db=pool, redis=redis)
                await record_admin_audit(
                    request,
                    "admin.sessions.revoke_all",
                    target_type="User",
                    target_id=user_id,
                    metadata={"count": count},
                )
                return JSONResponse({"revoked": count, "user_id": user_id})

            if not session_id:
                raise BadRequestError("Session 'id' is required")
            sess = await Session.objects.filter(id=session_id, revoked_at__isnull=True).first(
                db=pool
            )
            if sess is None:
                raise NotFoundError("Active session not found")
            await mgr.revoke_session(sess, db=pool, redis=redis)
            await record_admin_audit(
                request,
                "admin.session.revoke",
                target_type="Session",
                target_id=session_id,
                metadata={"user_id": str(sess.user_id or "")},
            )
            return JSONResponse({"revoked": True, "id": session_id})

        sessions_list: list[dict[str, Any]] = []
        current_sess_id = getattr(getattr(request, "session", None), "pk", None)
        if db is not None:
            now = utc_now()
            rows = (
                await Session.objects.filter(revoked_at__isnull=True, expires_at__gt=now)
                .select_related("user")
                .order_by("-created_at")
                .limit(100)
                .all(db=db)
            )
            for s in rows:
                sessions_list.append(
                    {
                        "id": s.pk,
                        "user_id": s.user_id,
                        "user_email": s.user.email if s.user is not None else "",
                        "ip_address": s.ip_address,
                        "user_agent": s.user_agent,
                        "created_at": s.created_at.isoformat() if s.created_at else None,
                        "last_seen_at": s.last_seen_at.isoformat() if s.last_seen_at else None,
                        "expires_at": s.expires_at.isoformat() if s.expires_at else None,
                        "is_current": current_sess_id is not None and s.pk == current_sess_id,
                    }
                )

        if _wants_json(request):
            return JSONResponse({"sessions": sessions_list})

        body = SafeHTML(_render_kv_table(sessions_list, "No active sessions."))
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="Active Sessions",
            active_path=_p("/sessions"),
            body_html=body,
        )

    # -- Impersonation (stop registered BEFORE <user_id>) -----------------

    async def impersonate_stop_handler(request: Request) -> Response:
        guard.check_ip(request)
        if getattr(request, "user", None) is None:
            raise UnauthorizedError("Authentication required", code="admin_auth_required")
        if (
            not bool(getattr(request.user, "is_superuser", False))
            and get_impersonator_id(request) is None
        ):
            raise ForbiddenError("No active impersonation session", code="not_impersonating")

        admin_user, session, resp = await stop_impersonation(request)
        if isinstance(resp, JSONResponse):
            return resp
        return JSONResponse(
            {"impersonating": False, "user": serialize_user(admin_user), "session_id": session.pk}
        )

    async def impersonate_start_handler(request: Request, user_id: str) -> Response:
        await guard.authorize(request)
        _app, _settings, db, redis, _metrics = _resolve_context(request)
        pool = _require_db(db)
        target_user = await User.objects.filter(id=user_id).first(db=pool)
        if target_user is None:
            raise NotFoundError(f"User {user_id!r} not found")
        _session, resp = await start_impersonation(request, target_user, db=pool, redis=redis)
        return resp

    # -- Jobs & Cron ------------------------------------------------------

    async def jobs_handler(request: Request) -> Response:
        await guard.authorize(request)
        app, _settings, db, _redis, _metrics = _resolve_context(request)

        if request.method == "POST":
            pool = _require_db(db)
            payload, _ = await _parse_payload(request)
            action = str(payload.get("action") or "retry").strip().lower()
            job_id = str(payload.get("job_id") or payload.get("id") or "").strip()
            if not job_id:
                raise BadRequestError("job_id is required")

            mod = _safe_import("crapload.jobs")
            models_mod = _safe_import("crapload.jobs.models")
            retried = False
            if mod is not None:
                retry_fn = getattr(mod, "retry_dead_letter_job", None) or getattr(
                    mod, "retry_job", None
                )
                if callable(retry_fn):
                    res = retry_fn(job_id, db=pool)
                    if inspect.isawaitable(res):
                        await res
                    retried = True
            if not retried and models_mod is not None:
                dlq_cls = getattr(models_mod, "DeadLetterJob", None)
                job_cls = getattr(models_mod, "Job", None)
                if action == "retry" and dlq_cls is not None and job_cls is not None:
                    dlq_row = await dlq_cls.objects.filter(id=job_id).first(db=pool)
                    if dlq_row is None:
                        raise NotFoundError("Dead-letter job not found")
                    await job_cls.objects.create(
                        db=pool,
                        task=getattr(dlq_row, "task", ""),
                        payload=getattr(dlq_row, "payload", {}),
                        status="pending",
                    )
                    await dlq_row.delete(db=pool)
                    retried = True
            await record_admin_audit(
                request,
                f"admin.jobs.{action}",
                target_type="Job",
                target_id=job_id,
                metadata={"retried": retried},
            )
            return JSONResponse(
                {"ok": True, "action": action, "job_id": job_id, "retried": retried}
            )

        data = await _collect_jobs_data(app, db)
        if _wants_json(request):
            return JSONResponse(data)

        body = SafeHTML(
            '<h2 style="font-size:1rem;margin:0 0 0.5rem;">Pending Jobs</h2>'
            + _render_kv_table(data["pending"], "No pending jobs.")
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Failed & Dead-Letter Jobs</h2>'
            + _render_kv_table(data["dlq"] or data["failed"], "No failed or dead-letter jobs.")
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Scheduled Crons</h2>'
            + _render_kv_table(data["crons"], "No cron schedules registered.")
        )
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="Jobs & Cron Console",
            active_path=_p("/jobs"),
            body_html=body,
        )

    # -- Feature Flags & Runtime Settings ---------------------------------

    async def flags_handler(request: Request) -> Response:
        await guard.authorize(request)
        app, settings, db, _redis, _metrics = _resolve_context(request)

        if request.method in {"PATCH", "POST"}:
            payload, _ = await _parse_payload(request)
            key = str(payload.get("key") or payload.get("name") or "").strip()
            enabled_raw = payload.get("enabled")
            enabled: bool | None
            if enabled_raw is None:
                enabled = None
            elif isinstance(enabled_raw, bool):
                enabled = enabled_raw
            else:
                enabled = str(enabled_raw).strip().lower() in {"1", "true", "yes", "on"}
            description = payload.get("description")
            result = await toggle_feature_flag(
                app,
                db,
                key=key,
                enabled=enabled,
                description=str(description) if description is not None else None,
            )
            await record_admin_audit(
                request,
                "admin.flags.toggle",
                target_type="FeatureFlag",
                target_id=key,
                metadata=result["flag"],
            )
            return JSONResponse(result)

        data = await list_feature_flags(app, settings, db)
        if _wants_json(request):
            return JSONResponse(data)

        settings_rows = [{"setting": k, "value": v} for k, v in data["runtime_settings"].items()]
        body = SafeHTML(
            '<h2 style="font-size:1rem;margin:0 0 0.5rem;">Feature Flags</h2>'
            + _render_kv_table(data["flags"], "No feature flags configured.")
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Runtime Settings (Non-Secret)</h2>'
            + _render_kv_table(settings_rows, "No runtime settings.")
        )
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="Feature Flags & Runtime Settings",
            active_path=_p("/flags"),
            body_html=body,
        )

    # -- Mail, Audit, Errors, Webhooks, Billing, AI -----------------------

    async def mail_handler(request: Request) -> Response:
        await guard.authorize(request)
        _app, _settings, db, _redis, _metrics = _resolve_context(request)
        data = await _collect_module_records(
            ("crapload.email", "crapload.email.models", "crapload.email.dev"),
            ("EmailMessage", "OutboundEmail", "MailLog"),
            db,
            list_fn_names=("list_mailbox", "get_mailbox_messages"),
        )
        if _wants_json(request):
            return JSONResponse(data)
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="Email Console",
            active_path=_p("/mail"),
            body_html=_render_kv_table(data["items"], "No emails recorded."),
        )

    async def audit_handler(request: Request) -> Response:
        await guard.authorize(request)
        _app, _settings, db, _redis, _metrics = _resolve_context(request)
        data = await _collect_module_records(
            ("crapload.audit", "crapload.audit.models"),
            ("AuditLog",),
            db,
        )
        if _wants_json(request):
            return JSONResponse(data)
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="Security & Model Audit Log",
            active_path=_p("/audit"),
            body_html=_render_kv_table(data["items"], "No audit log entries found."),
        )

    async def errors_handler(request: Request) -> Response:
        await guard.authorize(request)
        _app, _settings, db, _redis, _metrics = _resolve_context(request)

        if request.method == "PATCH":
            pool = _require_db(db)
            payload, _ = await _parse_payload(request)
            group_id = str(payload.get("id") or payload.get("group_id") or "").strip()
            new_status = str(payload.get("status") or "resolved").strip().lower()
            if not group_id:
                raise BadRequestError("Error group 'id' is required")
            if new_status not in {"open", "resolved", "ignored"}:
                raise BadRequestError("Invalid error status; expected open, resolved, or ignored")

            err_models = _safe_import("crapload.errors.models") or _safe_import("crapload.errors")
            group_cls = getattr(err_models, "ErrorGroup", None) if err_models else None
            if group_cls is None:
                raise ServiceUnavailableError("Error Inbox module is not installed")
            grp = await group_cls.objects.filter(id=group_id).first(db=pool)
            if grp is None:
                raise NotFoundError("Error group not found")
            grp.status = new_status
            await grp.save(db=pool)
            await record_admin_audit(
                request,
                f"admin.errors.{new_status}",
                target_type="ErrorGroup",
                target_id=group_id,
            )
            return JSONResponse({"ok": True, "item": _serialize_any(grp)})

        data = await _collect_module_records(
            ("crapload.errors", "crapload.errors.models"),
            ("ErrorGroup", "ErrorEvent"),
            db,
        )
        if _wants_json(request):
            return JSONResponse(data)
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="Error Inbox",
            active_path=_p("/errors"),
            body_html=_render_kv_table(data["items"], "No error groups captured."),
        )

    async def webhooks_handler(request: Request) -> Response:
        await guard.authorize(request)
        _app, _settings, db, _redis, _metrics = _resolve_context(request)
        inbound = await _collect_module_records(
            ("crapload.webhooks", "crapload.webhooks.models"),
            ("InboundWebhook", "WebhookEvent"),
            db,
        )
        outbound = await _collect_module_records(
            ("crapload.webhooks", "crapload.webhooks.models"),
            ("OutboundWebhook", "WebhookDelivery", "WebhookEndpoint"),
            db,
        )
        data = {
            "available": inbound["available"] or outbound["available"],
            "inbound": inbound["items"],
            "outbound": outbound["items"],
        }
        if _wants_json(request):
            return JSONResponse(data)
        body = SafeHTML(
            '<h2 style="font-size:1rem;margin:0 0 0.5rem;">Inbound Webhooks</h2>'
            + _render_kv_table(data["inbound"], "No inbound webhook events.")
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Outbound Webhooks & Deliveries</h2>'
            + _render_kv_table(data["outbound"], "No outbound webhook deliveries.")
        )
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="Webhooks Console",
            active_path=_p("/webhooks"),
            body_html=body,
        )

    async def billing_handler(request: Request) -> Response:
        await guard.authorize(request)
        _app, _settings, db, _redis, _metrics = _resolve_context(request)
        data = await _collect_billing_data(db)
        if _wants_json(request):
            return JSONResponse(data)
        body = SafeHTML(
            '<h2 style="font-size:1rem;margin:0 0 0.5rem;">Plans</h2>'
            + _render_kv_table(data["plans"], "No billing plans configured.")
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Subscriptions</h2>'
            + _render_kv_table(data["subscriptions"], "No active subscriptions.")
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Invoices & Orders</h2>'
            + _render_kv_table(data["invoices"], "No invoices recorded.")
        )
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="Billing & Entitlements",
            active_path=_p("/billing"),
            body_html=body,
        )

    async def ai_handler(request: Request) -> Response:
        await guard.authorize(request)
        _app, _settings, db, _redis, _metrics = _resolve_context(request)
        data = await _collect_module_records(
            ("crapload.ai", "crapload.ai.models"),
            ("AIUsageRecord", "AIBudget"),
            db,
        )
        if _wants_json(request):
            return JSONResponse(data)
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="AI / LLM Usage & Budgets",
            active_path=_p("/ai"),
            body_html=_render_kv_table(data["items"], "No AI usage records logged."),
        )

    async def analytics_handler(request: Request) -> Response:
        await guard.authorize(request)
        _app, _settings, db, _redis, _metrics = _resolve_context(request)
        analytics_mod = _safe_import("crapload.analytics")
        summary: dict[str, Any] = {
            "days": 7,
            "total_events": 0,
            "unique_visitors": 0,
            "top_paths": [],
            "top_events": [],
        }
        if analytics_mod is not None and hasattr(analytics_mod, "summarize_analytics"):
            with contextlib.suppress(Exception):
                summary = await analytics_mod.summarize_analytics(db=db, days=7)
        if _wants_json(request):
            return JSONResponse(summary)
        cards = (
            '<div class="grid">'
            f'<div class="card"><h3>Events (7d)</h3><div class="metric-val">{int(summary["total_events"])}</div></div>'
            f'<div class="card"><h3>Unique Visitors (7d)</h3><div class="metric-val">{int(summary["unique_visitors"])}</div></div>'
            "</div>"
        )
        body = SafeHTML(
            cards
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Top Paths</h2>'
            + _render_kv_table(list(summary.get("top_paths") or []), "No pageviews tracked.")
            + '<h2 style="font-size:1rem;margin:1rem 0 0.5rem;">Top Events</h2>'
            + _render_kv_table(list(summary.get("top_events") or []), "No events tracked.")
        )
        return _render_shell(
            request,
            site=target_site,
            prefix=clean_prefix,
            title="First-Party Analytics",
            active_path=_p("/analytics"),
            body_html=body,
        )

    # -- Register routes in conflict-free order --------------------------
    if clean_prefix:
        router.path(clean_prefix, overview_handler, name="admin:overview_noslash", methods=["GET"])
    router.path(_p("/"), overview_handler, name="admin:overview", methods=["GET"])
    router.path(_p("/ops"), ops_handler, name="admin:ops", methods=["GET"])
    router.path(_p("/swarm"), swarm_handler, name="admin:swarm", methods=["GET"])

    router.path(
        _p("/models/<slug>/export"),
        model_export_handler,
        name="admin:model_export",
        methods=["GET"],
    )
    router.path(
        _p("/models/<slug>/bulk"),
        model_bulk_handler,
        name="admin:model_bulk",
        methods=["POST"],
    )
    router.path(
        _p("/models/<slug>"),
        model_list_create_handler,
        name="admin:model_list",
        methods=["GET", "POST"],
    )
    router.path(
        _p("/models/<slug>/<item_id>/restore"),
        model_restore_handler,
        name="admin:model_restore",
        methods=["POST"],
    )
    router.path(
        _p("/models/<slug>/<item_id>"),
        model_detail_handler,
        name="admin:model_detail",
        methods=["GET", "PATCH", "PUT", "DELETE"],
    )

    router.path(_p("/users"), users_handler, name="admin:users", methods=["GET", "POST"])
    router.path(_p("/sessions"), sessions_handler, name="admin:sessions", methods=["GET", "DELETE"])
    router.path(
        _p("/impersonate/stop"),
        impersonate_stop_handler,
        name="admin:impersonate_stop",
        methods=["POST"],
    )
    router.path(
        _p("/impersonate/<user_id>"),
        impersonate_start_handler,
        name="admin:impersonate_start",
        methods=["POST"],
    )

    router.path(_p("/jobs"), jobs_handler, name="admin:jobs", methods=["GET", "POST"])
    router.path(_p("/flags"), flags_handler, name="admin:flags", methods=["GET", "PATCH", "POST"])
    router.path(_p("/mail"), mail_handler, name="admin:mail", methods=["GET"])
    router.path(_p("/audit"), audit_handler, name="admin:audit", methods=["GET"])
    router.path(_p("/errors"), errors_handler, name="admin:errors", methods=["GET", "PATCH"])
    router.path(_p("/webhooks"), webhooks_handler, name="admin:webhooks", methods=["GET"])
    router.path(_p("/billing"), billing_handler, name="admin:billing", methods=["GET"])
    router.path(_p("/ai"), ai_handler, name="admin:ai", methods=["GET"])
    router.path(_p("/analytics"), analytics_handler, name="admin:analytics", methods=["GET"])

    return router


__all__ = [
    "admin_router",
    "collect_ops_snapshot",
    "list_feature_flags",
    "query_model_records",
    "snapshot_metrics",
    "toggle_feature_flag",
]
