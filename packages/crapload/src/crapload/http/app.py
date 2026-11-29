"""CraploadApp ASGI entrypoint, lifespan manager, and built-in health endpoints."""

from __future__ import annotations

import hmac
import inspect
import ipaddress
import shutil
import time
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any

from crapload.config import Settings
from crapload.http.exceptions import ForbiddenError, NotFoundError, UnauthorizedError
from crapload.http.metrics import MetricsMiddleware, MetricsRegistry
from crapload.http.middleware import (
    AllowedHostsMiddleware,
    CallNext,
    CSRFMiddleware,
    ExceptionMiddleware,
    IdempotencyMiddleware,
    Middleware,
    RequestLoggingMiddleware,
    SecurityHeadersMiddleware,
)
from crapload.http.request import Receive, Request, Scope
from crapload.http.response import HTMLResponse, JSONResponse, Response
from crapload.http.router import Router
from crapload.logging import get_logger, setup_logging
from crapload.orm.queryset import set_default_db
from crapload.signals import request_finished, request_started

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.modules import ModuleRegistry
    from crapload.redis import RedisClient

type Send = Callable[[dict[str, Any]], Awaitable[None]]

_logger = get_logger("app")


def _invoke_handler_accepts(handler: Callable[..., Any], param_names: set[str]) -> tuple[bool, set[str]]:
    if not param_names:
        return False, set()
    try:
        sig = inspect.signature(handler)
    except (TypeError, ValueError):
        return False, set()

    has_var_kw = False
    accepted: set[str] = set()
    for name, param in sig.parameters.items():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            has_var_kw = True
        elif param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ) and name in param_names:
            accepted.add(name)
    return has_var_kw, accepted


class CraploadApp:
    """Main ASGI 3.0 application wiring settings, router, middleware, DB, Redis, and modules."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        router: Router | None = None,
        db: DatabasePool | None = None,
        redis: RedisClient | None = None,
        modules: ModuleRegistry | None = None,
        middleware: Sequence[Middleware] | None = None,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.router = router or Router()
        self.db = db
        self.redis = redis
        self.modules = modules
        self.metrics = metrics or MetricsRegistry()

        if middleware is None:
            self.middleware: list[Middleware] = [
                RequestLoggingMiddleware(),
                MetricsMiddleware(self.metrics),
                ExceptionMiddleware(),
                AllowedHostsMiddleware(),
                SecurityHeadersMiddleware(),
                CSRFMiddleware(),
                IdempotencyMiddleware(),
            ]
        else:
            self.middleware = list(middleware)

        if self.modules is not None:
            for route in self.modules.all_routes(self.settings):
                self.router.add(route)

        self._register_builtin_routes()

    def _register_builtin_routes(self) -> None:
        existing_paths = {r.pattern for r in self.router.routes}
        if "/api/ping" not in existing_paths:
            self.router.path("/api/ping", self._ping_handler, name="crapload:ping", methods=["GET"])
        if "/api/ping/" not in existing_paths:
            self.router.path("/api/ping/", self._ping_handler, name="crapload:ping_slash", methods=["GET"])
        if "/api/health" not in existing_paths:
            self.router.path("/api/health", self._health_handler, name="crapload:health", methods=["GET"])
        if "/api/health/" not in existing_paths:
            self.router.path("/api/health/", self._health_handler, name="crapload:health_slash", methods=["GET"])
        if "/metrics" not in existing_paths:
            self.router.path("/metrics", self._metrics_handler, name="crapload:metrics", methods=["GET"])
        if "/metrics/" not in existing_paths:
            self.router.path("/metrics/", self._metrics_handler, name="crapload:metrics_slash", methods=["GET"])
        if "/api/openapi.json" not in existing_paths:
            self.router.path(
                "/api/openapi.json",
                self._openapi_handler,
                name="crapload:openapi",
                methods=["GET"],
            )
        if "/api/openapi.json/" not in existing_paths:
            self.router.path(
                "/api/openapi.json/",
                self._openapi_handler,
                name="crapload:openapi_slash",
                methods=["GET"],
            )
        if "/api/docs" not in existing_paths:
            self.router.path("/api/docs", self._docs_handler, name="crapload:docs", methods=["GET"])
        if "/api/docs/" not in existing_paths:
            self.router.path("/api/docs/", self._docs_handler, name="crapload:docs_slash", methods=["GET"])

    async def _ping_handler(self, request: Request) -> Response:
        if self.db is not None:
            db_ok = await self.db.ping()
            if not db_ok:
                return JSONResponse({"status": "error", "db": False}, status_code=503)
        return JSONResponse({"status": "ok"})

    async def _health_handler(self, request: Request) -> Response:
        start = time.perf_counter()
        checks: dict[str, Any] = {}
        healthy = True

        if self.db is not None:
            db_ok = await self.db.ping()
            checks["db"] = {"status": "ok" if db_ok else "error"}
            if not db_ok:
                healthy = False
        else:
            checks["db"] = {"status": "unconfigured"}

        if self.redis is not None:
            redis_ok = await self.redis.ping()
            checks["redis"] = {"status": "ok" if redis_ok else "error"}
            if not redis_ok:
                healthy = False
        else:
            checks["redis"] = {"status": "unconfigured"}

        disk_target = self.settings.data_dir if self.settings.data_dir.exists() else self.settings.base_dir
        if not disk_target.exists():
            disk_target = self.settings.base_dir.parent if self.settings.base_dir.parent.exists() else disk_target
        try:
            usage = shutil.disk_usage(disk_target)
            used_pct = round((usage.used / usage.total) * 100, 2) if usage.total > 0 else 0.0
            checks["disk"] = {
                "status": "ok",
                "free_bytes": usage.free,
                "total_bytes": usage.total,
                "used_percent": used_pct,
            }
        except OSError as exc:
            checks["disk"] = {"status": "error", "error": str(exc)}
            healthy = False

        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        payload = {
            "status": "ok" if healthy else "degraded",
            "version": self.settings.version,
            "environment": self.settings.environment,
            "response_time_ms": elapsed_ms,
            "checks": checks,
        }
        return JSONResponse(payload, status_code=200 if healthy else 503)

    def _authorize_metrics(self, request: Request) -> None:
        app = request.app or self
        settings = app.settings
        if settings.debug or settings.environment == "development":
            return

        configured_token = str(getattr(settings, "metrics_token", "") or "")
        bearer = request.bearer_token
        if (
            configured_token
            and bearer is not None
            and hmac.compare_digest(bearer, configured_token)
        ):
            return

        user = request.user
        if (
            user is not None
            and bool(getattr(user, "is_active", True))
            and (
                bool(getattr(user, "is_staff", False))
                or bool(getattr(user, "is_superuser", False))
            )
        ):
            return

        allowed_ips = getattr(settings, "admin_allowed_ips", ()) or ()
        if allowed_ips:
            raw_ip = request.client_ip(settings.num_proxies)
            if raw_ip:
                try:
                    client_addr = ipaddress.ip_address(raw_ip)
                except ValueError:
                    client_addr = None
                if client_addr is not None:
                    for entry in allowed_ips:
                        try:
                            network = ipaddress.ip_network(str(entry).strip(), strict=False)
                        except ValueError:
                            continue
                        if client_addr in network:
                            return

        if user is not None:
            raise ForbiddenError("Metrics access denied")
        raise UnauthorizedError("Authentication required for metrics")

    async def _metrics_handler(self, request: Request) -> Response:
        app = request.app or self
        app._authorize_metrics(request)
        return Response(
            app.metrics.render_prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    def _ensure_openapi_enabled(self, request: Request) -> None:
        app = request.app or self
        if not (app.settings.debug or getattr(app.settings, "openapi_enabled", False)):
            raise NotFoundError("OpenAPI documentation is disabled")

    async def _openapi_handler(self, request: Request) -> Response:
        app = request.app or self
        app._ensure_openapi_enabled(request)
        from crapload.cbv.openapi import generate_openapi_spec

        return JSONResponse(generate_openapi_spec(app))

    async def _docs_handler(self, request: Request) -> Response:
        app = request.app or self
        app._ensure_openapi_enabled(request)
        from crapload.cbv.openapi import render_openapi_docs_html

        nonce = str(request.state.get("csp_nonce", ""))
        html_body = render_openapi_docs_html(
            spec_url="/api/openapi.json",
            title=f"{app.settings.project_name} API Docs",
            nonce=nonce,
        )
        return HTMLResponse(html_body)

    async def _dispatch(self, request: Request) -> Response:
        route, path_params = self.router.match(request.method, request.path)
        request.state["route_pattern"] = route.pattern
        request.path_params = path_params

        has_var_kw, accepted = _invoke_handler_accepts(route.handler, set(path_params))
        if has_var_kw:
            call_kwargs = path_params
        elif accepted:
            call_kwargs = {k: path_params[k] for k in accepted}
        else:
            call_kwargs = {}

        result = route.handler(request, **call_kwargs) if call_kwargs else route.handler(request)
        if inspect.isawaitable(result):
            result = await result

        if isinstance(result, Response):
            return result
        if isinstance(result, (dict, list)):
            return JSONResponse(result)
        if isinstance(result, str):
            return HTMLResponse(result)
        raise TypeError(f"Route handler {route.handler!r} returned unsupported type {type(result).__name__}")

    def _build_pipeline(self) -> CallNext:
        handler: CallNext = self._dispatch
        for mw in reversed(self.middleware):
            handler = partial(self._wrap_middleware, mw, handler)
        return handler

    @staticmethod
    async def _wrap_middleware(mw: Middleware, nxt: CallNext, request: Request) -> Response:
        return await mw(request, nxt)

    async def startup(self) -> None:
        """Run application startup lifecycle hooks."""
        self.settings.validate()
        setup_logging(self.settings)
        if self.db is not None:
            await self.db.open()
            set_default_db(self.db)
        if self.modules is not None:
            for mod in self.modules.enabled_modules(self.settings):
                await mod.on_startup(self)

    async def shutdown(self) -> None:
        """Run application shutdown lifecycle hooks."""
        if self.modules is not None:
            for mod in reversed(self.modules.enabled_modules(self.settings)):
                await mod.on_shutdown(self)
        if self.redis is not None:
            await self.redis.close()
        if self.db is not None:
            await self.db.close()
            set_default_db(None)

    async def _handle_lifespan(self, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            msg_type = message.get("type")
            if msg_type == "lifespan.startup":
                try:
                    await self.startup()
                except Exception as exc:
                    _logger.exception("Application startup failed")
                    await send({"type": "lifespan.startup.failed", "message": str(exc)})
                    return
                await send({"type": "lifespan.startup.complete"})
            elif msg_type == "lifespan.shutdown":
                try:
                    await self.shutdown()
                except Exception as exc:
                    _logger.exception("Application shutdown failed")
                    await send({"type": "lifespan.shutdown.failed", "message": str(exc)})
                    return
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope.get("type")
        if scope_type == "lifespan":
            await self._handle_lifespan(receive, send)
            return

        if scope_type != "http":
            raise NotImplementedError(f"Unsupported ASGI scope type: {scope_type!r}")

        request = Request(scope, receive)
        request.app = self
        await request_started.send_robust(self, request=request)

        pipeline = self._build_pipeline()
        response: Response | None = None
        try:
            response = await pipeline(request)
            await response(scope, receive, send)
        finally:
            await request_finished.send_robust(self, request=request, response=response)


__all__ = ["CraploadApp"]
