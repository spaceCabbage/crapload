"""Compile-once signature analysis, schema validation, and request-scoped DI resolution."""

from __future__ import annotations

import contextlib
import dataclasses
import inspect
import sys
import types
import typing
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack
from enum import Enum
from typing import Any

import httpx

from crapload.config import Settings
from crapload.db.pool import DatabasePool
from crapload.http.exceptions import (
    BadRequestError,
    ForbiddenError,
    UnauthorizedError,
    ValidationFailedError,
)
from crapload.http.request import Request
from crapload.rbac.models import User
from crapload.redis import RedisClient

_UNSET = object()
_SAFE_METHODS = frozenset({"GET", "HEAD", "DELETE", "OPTIONS"})
_COMPILE_CACHE: dict[tuple[Any, bool], CompiledCallable] = {}


class CircularDependencyError(RuntimeError):
    """Raised when the DI dependency graph contains a cycle."""


class DependencyResolutionError(RuntimeError):
    """Raised when a required typed dependency cannot be resolved."""


def _is_optional_annotation(annotation: Any) -> tuple[bool, Any]:
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        allows_none = len(args) < len(typing.get_args(annotation))
        if len(args) == 1:
            return allows_none, args[0]
        return allows_none, annotation
    return False, annotation


def _coerce_primitive(raw: str, target_type: Any, param_name: str) -> Any:
    if target_type is inspect.Parameter.empty or target_type is Any or target_type is str:
        return raw
    if target_type is bool:
        low = raw.strip().lower()
        if low in {"1", "true", "yes", "on"}:
            return True
        if low in {"0", "false", "no", "off"}:
            return False
        raise ValidationFailedError(
            f"Invalid boolean for {param_name!r}",
            details={param_name: [f"Invalid boolean: {raw!r}"]},
        )
    if target_type is int:
        try:
            return int(raw)
        except ValueError as exc:
            raise ValidationFailedError(
                f"Invalid integer for {param_name!r}",
                details={param_name: [f"Invalid integer: {raw!r}"]},
            ) from exc
    if target_type is float:
        try:
            return float(raw)
        except ValueError as exc:
            raise ValidationFailedError(
                f"Invalid float for {param_name!r}",
                details={param_name: [f"Invalid float: {raw!r}"]},
            ) from exc
    return raw


def _is_schema_class(tp: Any) -> bool:
    if not isinstance(tp, type):
        return False
    from crapload.cbv.schema import Schema

    return issubclass(tp, Schema)


def _is_workspace_class(tp: Any) -> bool:
    if not isinstance(tp, type):
        return False
    from crapload.workspaces.models import Workspace

    return issubclass(tp, Workspace)


def _is_ai_service_class(tp: Any) -> bool:
    if not isinstance(tp, type):
        return False
    from crapload.ai.service import AIService

    return issubclass(tp, AIService)


def _is_crapload_app_class(tp: Any) -> bool:
    return (
        isinstance(tp, type)
        and tp.__name__ == "CraploadApp"
        and (tp.__module__.startswith("crapload.http"))
    )


def _collect_localns(
    fn: Any,
    owner_type: type[Any] | None = None,
    known_types: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    localns: dict[str, Any] = {
        "Any": Any,
        "Request": Request,
        "DatabasePool": DatabasePool,
        "RedisClient": RedisClient,
        "Settings": Settings,
        "User": User,
        "httpx": httpx,
    }
    if known_types:
        localns.update(known_types)
    if owner_type is not None:
        mod = sys.modules.get(owner_type.__module__)
        if mod is not None:
            localns.update(vars(mod))
        localns[owner_type.__name__] = owner_type
    with contextlib.suppress(Exception):
        from crapload.ai.service import AIService
        from crapload.cbv.schema import Schema
        from crapload.workspaces.models import Workspace

        localns.setdefault("AIService", AIService)
        localns.setdefault("Schema", Schema)
        localns.setdefault("Workspace", Workspace)

    # Include caller stack locals ONCE during compilation for local classes under `from __future__ import annotations`
    frame = inspect.currentframe()
    depth = 0
    try:
        while frame is not None and depth < 64:
            for k, v in frame.f_locals.items():
                if k not in localns and (isinstance(v, type) or callable(v)):
                    localns[k] = v
            frame = frame.f_back
            depth += 1
    finally:
        del frame

    return localns


def _resolve_type_hints(
    fn: Any,
    *,
    owner_type: type[Any] | None = None,
    known_types: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        return typing.get_type_hints(fn, include_extras=True)
    except Exception:
        localns = _collect_localns(fn, owner_type=owner_type, known_types=known_types)
        globalns = dict(getattr(fn, "__globals__", {}) or {})
        try:
            return typing.get_type_hints(
                fn, globalns=globalns, localns=localns, include_extras=True
            )
        except Exception:
            # Resolve per-parameter best effort so one forward ref doesn't fail everything
            raw_ann = dict(getattr(fn, "__annotations__", {}) or {})
            out: dict[str, Any] = {}
            merged = {**globalns, **localns}
            for k, val in raw_ann.items():
                if isinstance(val, str):
                    with contextlib.suppress(Exception):
                        out[k] = eval(val, merged)  # noqa: S307
                else:
                    out[k] = val
            return out


class ParamKind(Enum):
    REQUEST = "request"
    APP = "app"
    DB = "db"
    REDIS = "redis"
    SETTINGS = "settings"
    HTTP_CLIENT = "http_client"
    AI_SERVICE = "ai_service"
    USER = "user"
    WORKSPACE = "workspace"
    SCHEMA = "schema"
    DEPENDS = "depends"
    CONTAINER_TYPE = "container_type"
    SCALAR = "scalar"


@dataclasses.dataclass(slots=True, frozen=True)
class ParamPlan:
    """Pre-compiled injection plan for a single parameter."""

    name: str
    kind: ParamKind
    annotation: Any
    base_type: Any
    allows_none: bool
    has_default: bool
    default: Any
    depends_target: Any = None
    depends_scope: str = "request"
    depends_use_cache: bool = True


class CompiledCallable:
    """Compile-once wrapper describing all typed DI bindings of a function or method."""

    def __init__(
        self,
        fn: Callable[..., Any],
        *,
        skip_self: bool = False,
        owner_type: type[Any] | None = None,
        known_types: Mapping[str, Any] | None = None,
    ) -> None:
        self.fn = fn
        self.is_async = inspect.iscoroutinefunction(fn)
        self.params: list[ParamPlan] = []
        self.has_var_kw = False
        self.body_schema: type[Any] | None = None
        self.query_schema: type[Any] | None = None

        from crapload.di.container import Depends, Provide

        sig = inspect.signature(fn)
        hints = _resolve_type_hints(fn, owner_type=owner_type, known_types=known_types)

        raw_params = list(sig.parameters.values())
        if skip_self and raw_params and raw_params[0].name in {"self", "cls"}:
            raw_params = raw_params[1:]

        for param in raw_params:
            if param.kind == inspect.Parameter.VAR_KEYWORD:
                self.has_var_kw = True
                continue
            if param.kind == inspect.Parameter.VAR_POSITIONAL:
                continue

            raw_ann = hints.get(param.name, param.annotation)
            depends_marker: Depends | None = None
            unwrapped = raw_ann

            if typing.get_origin(raw_ann) is typing.Annotated:
                ann_args = typing.get_args(raw_ann)
                unwrapped = ann_args[0]
                for meta in ann_args[1:]:
                    if isinstance(meta, Depends):
                        depends_marker = meta
                        break
                    if meta is Provide:
                        depends_marker = Provide()
                        break

            default_val = param.default
            has_default = default_val is not inspect.Parameter.empty
            if isinstance(default_val, Depends):
                depends_marker = default_val
                has_default = False
                default_val = inspect.Parameter.empty
            elif default_val is Provide:
                depends_marker = Provide()
                has_default = False
                default_val = inspect.Parameter.empty

            allows_none, base_type = _is_optional_annotation(unwrapped)

            if depends_marker is not None:
                dep_target = (
                    depends_marker.dependency
                    if depends_marker.dependency is not None
                    else base_type
                )
                self.params.append(
                    ParamPlan(
                        name=param.name,
                        kind=ParamKind.DEPENDS,
                        annotation=raw_ann,
                        base_type=base_type,
                        allows_none=allows_none,
                        has_default=has_default,
                        default=default_val,
                        depends_target=dep_target,
                        depends_scope=depends_marker.scope,
                        depends_use_cache=depends_marker.use_cache,
                    )
                )
                continue

            if base_type is Request or param.name == "request":
                kind = ParamKind.REQUEST
            elif _is_crapload_app_class(base_type):
                kind = ParamKind.APP
            elif isinstance(base_type, type) and issubclass(base_type, DatabasePool):
                kind = ParamKind.DB
            elif isinstance(base_type, type) and issubclass(base_type, RedisClient):
                kind = ParamKind.REDIS
            elif isinstance(base_type, type) and issubclass(base_type, Settings):
                kind = ParamKind.SETTINGS
            elif isinstance(base_type, type) and issubclass(base_type, httpx.AsyncClient):
                kind = ParamKind.HTTP_CLIENT
            elif _is_ai_service_class(base_type):
                kind = ParamKind.AI_SERVICE
            elif isinstance(base_type, type) and issubclass(base_type, User):
                kind = ParamKind.USER
            elif _is_workspace_class(base_type):
                kind = ParamKind.WORKSPACE
            elif _is_schema_class(base_type):
                kind = ParamKind.SCHEMA
                self.body_schema = base_type
            elif isinstance(base_type, type) and base_type not in (
                int,
                float,
                str,
                bool,
                bytes,
                list,
                dict,
                tuple,
                set,
                object,
            ):
                kind = ParamKind.CONTAINER_TYPE
            else:
                kind = ParamKind.SCALAR

            self.params.append(
                ParamPlan(
                    name=param.name,
                    kind=kind,
                    annotation=raw_ann,
                    base_type=base_type,
                    allows_none=allows_none,
                    has_default=has_default,
                    default=default_val,
                )
            )

    @property
    def uses_di(self) -> bool:
        """Return True if any parameter needs DI, Schema validation, or param coercion."""
        return any(p.kind is not ParamKind.REQUEST for p in self.params)

    async def resolve_kwargs(
        self,
        *,
        container: Any = None,
        request: Request | None = None,
        app: Any = None,
        request_cache: dict[Any, Any] | None = None,
        exit_stack: AsyncExitStack | None = None,
        resolution_stack: tuple[Any, ...] = (),
        extra_kwargs: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        resolved: dict[str, Any] = {}
        active_app = app or (getattr(request, "app", None) if request is not None else None)
        path_params = getattr(request, "path_params", {}) if request is not None else {}
        query_params = getattr(request, "query_params", {}) if request is not None else {}
        req_cache = request_cache if request_cache is not None else {}
        extras = dict(extra_kwargs or {})

        for plan in self.params:
            val: Any = _UNSET

            if plan.kind == ParamKind.REQUEST:
                val = request

            elif plan.kind == ParamKind.APP:
                if container is not None and container.has_binding(plan.base_type):
                    val = await container.resolve(
                        plan.base_type,
                        request=request,
                        app=active_app,
                        request_cache=req_cache,
                        exit_stack=exit_stack,
                        resolution_stack=resolution_stack,
                    )
                else:
                    val = active_app

            elif plan.kind == ParamKind.DB:
                if container is not None and container.has_binding(plan.base_type):
                    val = await container.resolve(
                        plan.base_type,
                        request=request,
                        app=active_app,
                        request_cache=req_cache,
                        exit_stack=exit_stack,
                        resolution_stack=resolution_stack,
                    )
                else:
                    val = getattr(active_app, "db", None) if active_app is not None else None
                    if val is None:
                        from crapload.orm.queryset import get_default_db

                        with contextlib.suppress(RuntimeError):
                            val = get_default_db()
                if val is None and not plan.allows_none:
                    raise DependencyResolutionError("DatabasePool is not configured on app")

            elif plan.kind == ParamKind.REDIS:
                if container is not None and container.has_binding(plan.base_type):
                    val = await container.resolve(
                        plan.base_type,
                        request=request,
                        app=active_app,
                        request_cache=req_cache,
                        exit_stack=exit_stack,
                        resolution_stack=resolution_stack,
                    )
                else:
                    val = getattr(active_app, "redis", None) if active_app is not None else None
                if val is None and not plan.allows_none:
                    raise DependencyResolutionError("RedisClient is not configured on app")

            elif plan.kind == ParamKind.SETTINGS:
                if container is not None and container.has_binding(plan.base_type):
                    val = await container.resolve(
                        plan.base_type,
                        request=request,
                        app=active_app,
                        request_cache=req_cache,
                        exit_stack=exit_stack,
                        resolution_stack=resolution_stack,
                    )
                elif active_app is not None and getattr(active_app, "settings", None) is not None:
                    val = active_app.settings
                else:
                    val = Settings.from_env()

            elif plan.kind == ParamKind.HTTP_CLIENT:
                if container is not None and container.has_binding(plan.base_type):
                    val = await container.resolve(
                        plan.base_type,
                        request=request,
                        app=active_app,
                        request_cache=req_cache,
                        exit_stack=exit_stack,
                        resolution_stack=resolution_stack,
                    )
                elif active_app is not None and getattr(active_app, "http", None) is not None:
                    val = active_app.http
                else:
                    from crapload.http.client import get_shared_http_client

                    val = get_shared_http_client()

            elif plan.kind == ParamKind.AI_SERVICE:
                if container is not None and container.has_binding(plan.base_type):
                    val = await container.resolve(
                        plan.base_type,
                        request=request,
                        app=active_app,
                        request_cache=req_cache,
                        exit_stack=exit_stack,
                        resolution_stack=resolution_stack,
                    )
                else:
                    from crapload.ai.service import AIService

                    settings = (
                        getattr(active_app, "settings", None) if active_app is not None else None
                    ) or Settings.from_env()
                    val = AIService(settings=settings)

            elif plan.kind == ParamKind.USER:
                if container is not None and container.has_binding(plan.base_type):
                    val = await container.resolve(
                        plan.base_type,
                        request=request,
                        app=active_app,
                        request_cache=req_cache,
                        exit_stack=exit_stack,
                        resolution_stack=resolution_stack,
                    )
                else:
                    val = getattr(request, "user", None) if request is not None else None
                if val is None and not plan.allows_none:
                    raise UnauthorizedError("Authentication credentials were not provided")

            elif plan.kind == ParamKind.WORKSPACE:
                if container is not None and container.has_binding(plan.base_type):
                    val = await container.resolve(
                        plan.base_type,
                        request=request,
                        app=active_app,
                        request_cache=req_cache,
                        exit_stack=exit_stack,
                        resolution_stack=resolution_stack,
                    )
                else:
                    val = None
                    if request is not None:
                        val = request.state.get("workspace") or getattr(request, "workspace", None)
                if val is None and not plan.allows_none:
                    if getattr(request, "user", None) is None:
                        raise UnauthorizedError("Authentication credentials were not provided")
                    raise ForbiddenError("Active workspace is required")

            elif plan.kind == ParamKind.SCHEMA:
                if request is None:
                    if plan.name in extras:
                        raw_data = extras[plan.name]
                        val = (
                            raw_data
                            if isinstance(raw_data, plan.base_type)
                            else plan.base_type.validate(raw_data)
                        )
                    else:
                        raise DependencyResolutionError(
                            f"Cannot validate Schema parameter {plan.name!r} without Request"
                        )
                elif request.method.upper() in _SAFE_METHODS:
                    from crapload.cbv.schema import _get_schema_fields

                    raw_q = dict(query_params)
                    coerced_q: dict[str, Any] = dict(raw_q)
                    for fname, fmeta in _get_schema_fields(plan.base_type).items():
                        if fname in raw_q and isinstance(raw_q[fname], str):
                            _, ftype = _is_optional_annotation(fmeta[0])
                            coerced_q[fname] = _coerce_primitive(raw_q[fname], ftype, fname)
                    val = plan.base_type.validate(coerced_q)
                else:
                    try:
                        payload = await request.json()
                    except Exception as exc:
                        raise BadRequestError("Malformed JSON request body") from exc
                    if not isinstance(payload, Mapping):
                        raise ValidationFailedError(
                            "Validation failed",
                            details={"body": ["JSON request body must be an object."]},
                        )
                    val = plan.base_type.validate(payload)

            elif plan.kind == ParamKind.DEPENDS:
                if container is None:
                    from crapload.di.container import DIContainer

                    container = DIContainer()
                val = await container.resolve(
                    plan.depends_target,
                    scope=plan.depends_scope,
                    use_cache=plan.depends_use_cache,
                    request=request,
                    app=active_app,
                    request_cache=req_cache,
                    exit_stack=exit_stack,
                    resolution_stack=resolution_stack,
                )

            elif plan.kind == ParamKind.CONTAINER_TYPE:
                if plan.name in extras and isinstance(extras[plan.name], plan.base_type):
                    val = extras[plan.name]
                else:
                    if container is None:
                        from crapload.di.container import DIContainer

                        container = DIContainer()
                    if not container.has_binding(plan.base_type) and plan.allows_none:
                        # Optional unregistered service? Still try concrete auto-wire if concrete class
                        if inspect.isabstract(plan.base_type):
                            val = None
                        else:
                            val = await container.resolve(
                                plan.base_type,
                                request=request,
                                app=active_app,
                                request_cache=req_cache,
                                exit_stack=exit_stack,
                                resolution_stack=resolution_stack,
                            )
                    else:
                        val = await container.resolve(
                            plan.base_type,
                            request=request,
                            app=active_app,
                            request_cache=req_cache,
                            exit_stack=exit_stack,
                            resolution_stack=resolution_stack,
                        )

            else:
                # SCALAR / path param / query param / task payload key / default
                if plan.name in path_params:
                    val = _coerce_primitive(
                        str(path_params[plan.name]),
                        plan.base_type,
                        plan.name,
                    )
                elif plan.name in extras:
                    val = extras[plan.name]
                elif request is not None and plan.name in query_params:
                    val = _coerce_primitive(
                        str(query_params[plan.name]),
                        plan.base_type,
                        plan.name,
                    )
                elif plan.has_default:
                    val = plan.default
                elif plan.allows_none:
                    val = None
                else:
                    raise ValidationFailedError(
                        f"Missing required parameter {plan.name!r}",
                        details={plan.name: ["This field is required."]},
                    )

            resolved[plan.name] = val

        if self.has_var_kw:
            for k, v in path_params.items():
                resolved.setdefault(k, v)
            for k, v in extras.items():
                resolved.setdefault(k, v)

        return resolved


def compile_callable(
    fn: Callable[..., Any],
    *,
    skip_self: bool = False,
    owner_type: type[Any] | None = None,
    known_types: Mapping[str, Any] | None = None,
) -> CompiledCallable:
    """Compile and cache DI metadata for ``fn`` once."""
    cache_key = (fn, skip_self)
    cached = _COMPILE_CACHE.get(cache_key)
    if cached is not None:
        return cached
    compiled = CompiledCallable(
        fn,
        skip_self=skip_self,
        owner_type=owner_type,
        known_types=known_types,
    )
    with contextlib.suppress(TypeError):
        _COMPILE_CACHE[cache_key] = compiled
    return compiled


async def resolve_and_call(
    fn: Callable[..., Any],
    *,
    container: Any = None,
    request: Request | None = None,
    app: Any = None,
    request_cache: dict[Any, Any] | None = None,
    exit_stack: AsyncExitStack | None = None,
    resolution_stack: tuple[Any, ...] = (),
    extra_kwargs: Mapping[str, Any] | None = None,
    bound_self: Any = _UNSET,
) -> Any:
    """Resolve typed arguments for ``fn`` and invoke it (awaiting coroutines automatically)."""
    target_fn = fn if bound_self is _UNSET else getattr(type(bound_self), fn.__name__, fn)
    compiled = compile_callable(
        target_fn,
        skip_self=bound_self is not _UNSET,
        owner_type=type(bound_self) if bound_self is not _UNSET else None,
        known_types=getattr(container, "_known_types_by_name", None),
    )

    local_req_cache = request_cache if request_cache is not None else {}
    owns_stack = exit_stack is None
    active_stack = exit_stack if exit_stack is not None else AsyncExitStack()

    try:
        kwargs = await compiled.resolve_kwargs(
            container=container,
            request=request,
            app=app,
            request_cache=local_req_cache,
            exit_stack=active_stack,
            resolution_stack=resolution_stack,
            extra_kwargs=extra_kwargs,
        )
        call_target = fn if bound_self is _UNSET else getattr(bound_self, fn.__name__, fn)
        result = call_target(**kwargs)
        if inspect.isawaitable(result):
            return await result
        return result
    finally:
        if owns_stack:
            await active_stack.aclose()


__all__ = [
    "CircularDependencyError",
    "CompiledCallable",
    "DependencyResolutionError",
    "ParamKind",
    "ParamPlan",
    "compile_callable",
    "resolve_and_call",
]
