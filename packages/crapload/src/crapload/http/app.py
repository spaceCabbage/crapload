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
from crapload.di import DIContainer, compile_callable, resolve_and_call
from crapload.http.exceptions import (
    BadRequestError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
)
from crapload.http.metrics import MetricsMiddleware, MetricsRegistry
from crapload.http.middleware import (
    AllowedHostsMiddleware,
    BodySizeLimitMiddleware,
    CallNext,
    CORSMiddleware,
    CSRFMiddleware,
    ExceptionMiddleware,
    IdempotencyMiddleware,
    MaintenanceMiddleware,
    Middleware,
    QueryProfilerMiddleware,
    RequestLoggingMiddleware,
    SecurityHeadersMiddleware,
)
from crapload.http.request import Receive, Request, Scope
from crapload.http.response import HTMLResponse, JSONResponse, Response
from crapload.http.router import Router
from crapload.logging import get_logger, setup_logging
from crapload.orm.fields import set_field_encryption_key
from crapload.orm.queryset import set_default_db
from crapload.orm.tenancy import set_multi_tenancy_enabled
from crapload.signals import request_finished, request_started
from crapload.utils.ulid import generate_ulid

if TYPE_CHECKING:
    import httpx

    from crapload.db.pool import DatabasePool
    from crapload.live.view import LiveRegistry, LiveView
    from crapload.modules import ModuleRegistry
    from crapload.redis import RedisClient
    from crapload.wire.rpc import RPCDispatcher
    from crapload.ws.connection import WebSocket
    from crapload.ws.hub import ChannelHub
    from crapload.ws.presence import PresenceTracker

type Send = Callable[[dict[str, Any]], Awaitable[None]]

_logger = get_logger("app")


def _invoke_handler_accepts(
    handler: Callable[..., Any], param_names: set[str]
) -> tuple[bool, set[str]]:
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
        elif (
            param.kind
            in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            )
            and name in param_names
        ):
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
        ws_hub: ChannelHub | None = None,
        presence: PresenceTracker | None = None,
        live_registry: LiveRegistry | None = None,
        rpc_dispatcher: RPCDispatcher | None = None,
        http_client: httpx.AsyncClient | None = None,
        auto_connect: bool = False,
    ) -> None:
        from crapload.live.view import LiveRegistry
        from crapload.wire.rpc import RPCDispatcher
        from crapload.ws.hub import ChannelHub
        from crapload.ws.presence import PresenceTracker

        self.settings = settings or Settings()
        self._auto_connect = bool(auto_connect)
        self.router = router or Router()
        self.db = db
        self.redis = redis
        self.modules = modules
        self.metrics = metrics or MetricsRegistry()
        self.ws_hub = ws_hub or ChannelHub(metrics=self.metrics)
        self.presence = presence or PresenceTracker(self.ws_hub, redis=self.redis)
        self.live_registry = live_registry or LiveRegistry()
        self.rpc_dispatcher = rpc_dispatcher or RPCDispatcher(self)
        self.http: httpx.AsyncClient | None = http_client
        self._owns_http = False
        self.di = DIContainer()
        self.di.register_instance(Settings, self.settings)
        self.di.register_instance(CraploadApp, self)

        set_field_encryption_key(self.settings.field_encryption_key or self.settings.secret_key)
        set_multi_tenancy_enabled(self.settings.multi_tenancy_enabled)

        for live_name, live_cls in getattr(self.router, "live_views", {}).items():
            self.live_registry.register(live_name, live_cls)

        if middleware is None:
            from crapload.auth.sessions import AuthMiddleware
            from crapload.i18n.catalog import I18nMiddleware

            self.middleware: list[Middleware] = [
                RequestLoggingMiddleware(),
                MetricsMiddleware(self.metrics),
                ExceptionMiddleware(),
                BodySizeLimitMiddleware(),
                CORSMiddleware(),
                AllowedHostsMiddleware(),
                SecurityHeadersMiddleware(),
                MaintenanceMiddleware(),
                QueryProfilerMiddleware(),
                AuthMiddleware(),
                I18nMiddleware(),
                CSRFMiddleware(),
                IdempotencyMiddleware(),
            ]
        else:
            self.middleware = list(middleware)

        if self.modules is not None:
            for route in self.modules.all_routes(self.settings):
                self.router.add(route)

        self._register_builtin_routes()

    def add_live_view(self, name: str, view_cls: type[LiveView]) -> None:
        """Register a ``LiveView`` class on this application."""
        self.live_registry.register(name, view_cls)

    def _register_builtin_routes(self) -> None:
        existing_paths = {r.pattern for r in self.router.routes}
        if "/api/ping" not in existing_paths:
            self.router.path("/api/ping", self._ping_handler, name="crapload:ping", methods=["GET"])
        if "/api/ping/" not in existing_paths:
            self.router.path(
                "/api/ping/", self._ping_handler, name="crapload:ping_slash", methods=["GET"]
            )
        if "/api/health" not in existing_paths:
            self.router.path(
                "/api/health", self._health_handler, name="crapload:health", methods=["GET"]
            )
        if "/api/health/" not in existing_paths:
            self.router.path(
                "/api/health/", self._health_handler, name="crapload:health_slash", methods=["GET"]
            )
        if "/metrics" not in existing_paths:
            self.router.path(
                "/metrics", self._metrics_handler, name="crapload:metrics", methods=["GET"]
            )
        if "/metrics/" not in existing_paths:
            self.router.path(
                "/metrics/", self._metrics_handler, name="crapload:metrics_slash", methods=["GET"]
            )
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
            self.router.path(
                "/api/docs/", self._docs_handler, name="crapload:docs_slash", methods=["GET"]
            )
        if "/_crapload/rpc" not in existing_paths:
            self.router.path(
                "/_crapload/rpc", self._rpc_handler, name="crapload:rpc", methods=["POST"]
            )
        if "/_crapload/rpc/" not in existing_paths:
            self.router.path(
                "/_crapload/rpc/", self._rpc_handler, name="crapload:rpc_slash", methods=["POST"]
            )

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

        disk_target = (
            self.settings.data_dir if self.settings.data_dir.exists() else self.settings.base_dir
        )
        if not disk_target.exists():
            disk_target = (
                self.settings.base_dir.parent
                if self.settings.base_dir.parent.exists()
                else disk_target
            )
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
                bool(getattr(user, "is_staff", False)) or bool(getattr(user, "is_superuser", False))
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

    async def _rpc_handler(self, request: Request) -> Response:
        app = request.app or self
        body = await request.json()
        if isinstance(body, list):
            results = []
            for item in body:
                if not isinstance(item, dict):
                    raise BadRequestError("Each batch RPC entry must be a JSON object")
                results.append(
                    await app.rpc_dispatcher.dispatch(
                        item,
                        app=app,
                        user=request.user,
                        session=request.session,
                        base_headers=request.headers,
                        scope=request.scope,
                    )
                )
            return JSONResponse(results)

        if not isinstance(body, dict):
            raise BadRequestError("RPC payload must be a JSON object or array")

        result = await app.rpc_dispatcher.dispatch(
            body,
            app=app,
            user=request.user,
            session=request.session,
            base_headers=request.headers,
            scope=request.scope,
        )
        status = 200 if result.get("ok") else int(result.get("status", 400))
        return JSONResponse(result, status_code=status)

    async def _dispatch(self, request: Request) -> Response:
        route, path_params = self.router.match(request.method, request.path)
        request.state["route_pattern"] = route.pattern
        request.path_params = path_params

        compiled = compile_callable(route.handler, known_types=self.di._known_types_by_name)
        if compiled.uses_di:
            result = await resolve_and_call(
                route.handler,
                container=self.di,
                request=request,
                app=self,
            )
        else:
            has_var_kw, accepted = _invoke_handler_accepts(route.handler, set(path_params))
            if has_var_kw:
                call_kwargs = path_params
            elif accepted:
                call_kwargs = {k: path_params[k] for k in accepted}
            else:
                call_kwargs = {}

            result = (
                route.handler(request, **call_kwargs) if call_kwargs else route.handler(request)
            )
            if inspect.isawaitable(result):
                result = await result

        if isinstance(result, Response):
            return result
        if isinstance(result, (dict, list)):
            return JSONResponse(result)
        if isinstance(result, str):
            return HTMLResponse(result)
        raise TypeError(
            f"Route handler {route.handler!r} returned unsupported type {type(result).__name__}"
        )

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
        from crapload.http.client import create_http_client

        self.settings.validate()
        setup_logging(self.settings)
        set_field_encryption_key(self.settings.field_encryption_key or self.settings.secret_key)
        set_multi_tenancy_enabled(self.settings.multi_tenancy_enabled)
        if self.http is None:
            self.http = create_http_client()
            self._owns_http = True
        if self._auto_connect:
            if self.db is None and self.settings.postgres_host:
                from crapload.db.pool import DatabasePool

                self.db = DatabasePool(
                    self.settings.postgres_dsn,
                    min_size=self.settings.database_pool_min,
                    max_size=self.settings.database_pool_max,
                )
            if self.redis is None and self.settings.redis_host:
                from crapload.redis import RedisClient

                candidate_redis = RedisClient(self.settings.redis_url)
                try:
                    if await candidate_redis.ping():
                        self.redis = candidate_redis
                        self.ws_hub.bind_redis(self.redis)
                        self.presence.bind_redis(self.redis)
                    else:
                        await candidate_redis.close()
                except Exception as exc:
                    _logger.warning("Valkey/Redis auto-connect deferred: %s", exc)
                    await candidate_redis.close()
        if self.db is not None:
            await self.db.open()
            set_default_db(self.db)
        if self.modules is not None:
            for mod in self.modules.enabled_modules(self.settings):
                await mod.on_startup(self)

    async def shutdown(self) -> None:
        """Run application shutdown lifecycle hooks."""
        from crapload.http.client import close_shared_http_client

        await self.ws_hub.close()
        if self.modules is not None:
            for mod in reversed(self.modules.enabled_modules(self.settings)):
                await mod.on_shutdown(self)
        if self.http is not None and self._owns_http:
            await self.http.aclose()
            self.http = None
            self._owns_http = False
        await self.di.close_app_scope()
        await close_shared_http_client()
        if self.redis is not None:
            await self.redis.close()
        if self.db is not None:
            await self.db.close()
            set_default_db(None)

    async def _resolve_ws_auth(self, ws: WebSocket) -> None:
        custom_middlewares = [
            mw
            for mw in self.middleware
            if not isinstance(
                mw,
                (
                    RequestLoggingMiddleware,
                    MetricsMiddleware,
                    ExceptionMiddleware,
                    BodySizeLimitMiddleware,
                    CORSMiddleware,
                    AllowedHostsMiddleware,
                    SecurityHeadersMiddleware,
                    MaintenanceMiddleware,
                    QueryProfilerMiddleware,
                    CSRFMiddleware,
                    IdempotencyMiddleware,
                ),
            )
        ]
        if not custom_middlewares:
            return

        probe_scope: dict[str, Any] = {
            "type": "http",
            "method": "GET",
            "scheme": "https" if ws.scheme == "wss" else "http",
            "path": ws.path,
            "query_string": ws.query_string,
            "headers": ws.scope.get("headers", ()),
            "client": ws.scope.get("client", ("127.0.0.1", 0)),
            "server": ws.scope.get("server", ("localhost", 80)),
        }

        async def _empty_receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        probe_req = Request(probe_scope, _empty_receive)
        probe_req.app = self
        probe_req.user = ws.user
        probe_req.session = ws.session

        async def _noop_next(req: Request) -> Response:
            return Response(status_code=200)

        pipeline: CallNext = _noop_next
        for mw in reversed(custom_middlewares):
            pipeline = partial(self._wrap_middleware, mw, pipeline)

        try:
            await pipeline(probe_req)
        except Exception:
            return
        ws.user = probe_req.user
        ws.session = probe_req.session

    async def _handle_websocket(self, scope: Scope, receive: Receive, send: Send) -> None:
        from crapload.live.view import LiveActor
        from crapload.ws.connection import (
            WebSocket,
            WebSocketDisconnect,
            validate_websocket_host,
            validate_websocket_origin,
        )

        ws = WebSocket(scope, receive, send)
        ws.app = self

        if ws.path not in {"/ws", "/ws/"}:
            await ws.close(code=1008, reason="Unknown WebSocket endpoint")
            return

        if not validate_websocket_host(ws, self.settings):
            await ws.close(code=1008, reason="Invalid Host header")
            return

        if not validate_websocket_origin(ws, self.settings):
            await ws.close(code=1008, reason="Origin not allowed")
            return

        await self._resolve_ws_auth(ws)
        try:
            await ws.accept()
        except WebSocketDisconnect:
            return

        await self.ws_hub.connect(ws)
        live_actors: dict[str, LiveActor] = {}
        presence_members: set[tuple[str, str]] = set()

        try:
            while True:
                try:
                    msg = await ws.receive_json()
                except WebSocketDisconnect:
                    break
                except (ValueError, TypeError):
                    await ws.send_json({"type": "error", "error": "Invalid JSON frame"})
                    continue

                if not isinstance(msg, dict):
                    await ws.send_json(
                        {"type": "error", "error": "WebSocket frame must be a JSON object"}
                    )
                    continue

                frame_type = str(msg.get("type") or "")

                if frame_type == "ping":
                    pong: dict[str, Any] = {"type": "pong"}
                    if "ts" in msg:
                        pong["ts"] = msg["ts"]
                    await ws.send_json(pong)

                elif frame_type == "sub":
                    channel = str(msg.get("channel") or "").strip()
                    if channel:
                        await self.ws_hub.subscribe(channel, ws)
                        if "id" in msg or msg.get("ack"):
                            await ws.send_json(
                                {"type": "sub:ok", "id": msg.get("id"), "channel": channel}
                            )

                elif frame_type == "unsub":
                    channel = str(msg.get("channel") or "").strip()
                    if channel:
                        await self.ws_hub.unsubscribe(channel, ws)
                        if "id" in msg or msg.get("ack"):
                            await ws.send_json(
                                {"type": "unsub:ok", "id": msg.get("id"), "channel": channel}
                            )

                elif frame_type == "rpc":
                    result = await self.rpc_dispatcher.dispatch(
                        msg,
                        app=self,
                        user=ws.user,
                        session=ws.session,
                        base_headers=ws.headers,
                        scope=ws.scope,
                    )
                    await ws.send_json({"type": "rpc:result", **result})

                elif frame_type == "presence:join":
                    channel = str(msg.get("channel") or "").strip()
                    if channel:
                        client_id = str(msg.get("client_id") or ws.client_id)
                        meta = msg.get("meta") if isinstance(msg.get("meta"), dict) else {}
                        await self.ws_hub.subscribe(channel, ws)
                        presence_members.add((channel, client_id))
                        await self.presence.join(channel, client_id, meta)

                elif frame_type == "presence:update":
                    channel = str(msg.get("channel") or "").strip()
                    if channel:
                        client_id = str(msg.get("client_id") or ws.client_id)
                        meta = msg.get("meta") if isinstance(msg.get("meta"), dict) else {}
                        await self.presence.update(channel, client_id, meta)

                elif frame_type == "presence:leave":
                    channel = str(msg.get("channel") or "").strip()
                    if channel:
                        client_id = str(msg.get("client_id") or ws.client_id)
                        presence_members.discard((channel, client_id))
                        await self.presence.leave(channel, client_id)

                elif frame_type == "live:mount":
                    name = str(msg.get("name") or msg.get("view") or "").strip()
                    view_id = str(msg.get("view_id") or msg.get("id") or generate_ulid())
                    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                    view_cls = self.live_registry.get(name)
                    if view_cls is None:
                        await ws.send_json(
                            {
                                "type": "live:error",
                                "view_id": view_id,
                                "code": "not_found",
                                "error": f"Unknown LiveView: {name}",
                                "status": 404,
                            }
                        )
                        continue
                    existing = live_actors.pop(view_id, None)
                    if existing is not None:
                        await existing.stop()
                    actor = LiveActor(
                        view_cls,
                        ws,
                        view_id=view_id,
                        view_name=name,
                        app=self,
                        metrics=self.metrics,
                    )
                    started = await actor.start(params)
                    if started:
                        live_actors[view_id] = actor

                elif frame_type == "live:event":
                    view_id = str(msg.get("view_id") or msg.get("id") or "")
                    event = str(msg.get("event") or "")
                    payload = msg.get("payload") if isinstance(msg.get("payload"), dict) else {}
                    actor = live_actors.get(view_id)
                    if actor is None:
                        await ws.send_json(
                            {
                                "type": "live:error",
                                "view_id": view_id,
                                "code": "not_found",
                                "error": f"LiveView {view_id!r} is not mounted",
                                "status": 404,
                            }
                        )
                        continue
                    await actor.send_event(event, payload)

                elif frame_type == "live:unmount":
                    view_id = str(msg.get("view_id") or msg.get("id") or "")
                    actor = live_actors.pop(view_id, None)
                    if actor is not None:
                        await actor.stop()

                else:
                    await ws.send_json(
                        {
                            "type": "error",
                            "error": f"Unsupported WebSocket frame type: {frame_type!r}",
                        }
                    )
        finally:
            for actor in list(live_actors.values()):
                await actor.stop()
            live_actors.clear()
            for channel, client_id in list(presence_members):
                await self.presence.leave(channel, client_id)
            presence_members.clear()
            await self.ws_hub.disconnect(ws)
            if not ws.closed:
                await ws.close()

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
        if scope_type == "websocket":
            await self._handle_websocket(scope, receive, send)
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
