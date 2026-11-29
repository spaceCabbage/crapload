"""Wire RPC dispatcher and realtime query tag invalidation."""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable, Mapping
from functools import partial
from typing import Any
from urllib.parse import urlencode

from crapload.http.exceptions import BadRequestError, HTTPException, NotFoundError
from crapload.http.metrics import MetricsMiddleware
from crapload.http.middleware import (
    CSRFMiddleware,
    ExceptionMiddleware,
    IdempotencyMiddleware,
    RequestLoggingMiddleware,
    SecurityHeadersMiddleware,
)
from crapload.http.request import Request
from crapload.http.response import HTMLResponse, JSONResponse, Response
from crapload.http.router import Route, Router
from crapload.ws.hub import ChannelHub, get_default_hub

_SKIP_RPC_MIDDLEWARE = (
    CSRFMiddleware,
    RequestLoggingMiddleware,
    MetricsMiddleware,
    SecurityHeadersMiddleware,
)

_ACTION_METHODS: dict[str, tuple[str, bool | None]] = {
    "list": ("GET", False),
    "create": ("POST", False),
    "retrieve": ("GET", True),
    "get": ("GET", True),
    "update": ("PUT", True),
    "put": ("PUT", True),
    "partial_update": ("PATCH", True),
    "partialUpdate": ("PATCH", True),
    "patch": ("PATCH", True),
    "destroy": ("DELETE", True),
    "delete": ("DELETE", True),
}


async def invalidate_tags(
    *tags: str,
    hub: ChannelHub | None = None,
) -> int:
    """Broadcast a query tag invalidation frame over ``ChannelHub``."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        name = str(tag).strip()
        if name and name not in seen:
            seen.add(name)
            cleaned.append(name)
    if not cleaned:
        return 0

    target_hub = hub or get_default_hub()
    delivered = 0
    payload = {"tags": cleaned}
    for tag in cleaned:
        delivered += await target_hub.broadcast(
            tag,
            "invalidate",
            payload,
            extra={"tags": cleaned},
        )
    if "invalidate" not in seen and target_hub.subscribers("invalidate"):
        delivered += await target_hub.broadcast(
            "invalidate",
            "invalidate",
            payload,
            extra={"tags": cleaned},
        )
    return delivered


def _infer_route_resource(route: Route) -> str:
    if route.name:
        base = route.name.split(":")[-1]
        for suffix in (
            "-list",
            "-detail",
            "_list",
            "_detail",
            "-create",
            "-retrieve",
            "-update",
            "-destroy",
        ):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
                break
        if base:
            return base
    segments = [
        seg for seg in route.pattern.strip("/").split("/") if seg and not seg.startswith("<")
    ]
    if segments and segments[0] == "api" and len(segments) > 1:
        return segments[1]
    return segments[0] if segments else ""


def _route_has_params(route: Route) -> bool:
    return bool(route.converters)


class RPCDispatcher:
    """Dispatch named or path-targeted RPC envelopes through registered CBVs and routes."""

    def __init__(self, app: Any = None, *, router: Router | None = None) -> None:
        self.app = app
        self._router = router

    def _get_router(self, app: Any = None) -> Router:
        target_app = app or self.app
        if self._router is not None:
            return self._router
        if target_app is not None and hasattr(target_app, "router"):
            return target_app.router
        raise RuntimeError("RPCDispatcher requires an app or router")

    def _find_route_for_resource(
        self,
        router: Router,
        resource: str,
        action: str | None,
        want_detail: bool | None,
        method: str,
    ) -> Route | None:
        candidate_names: list[str] = []
        if action:
            candidate_names.extend(
                [
                    f"{resource}:{action}",
                    f"{resource}-{action}",
                    f"{resource}_{action}",
                    f"{resource.replace('.', ':')}:{action}",
                ]
            )
        if want_detail is True:
            candidate_names.extend([f"{resource}-detail", f"{resource}_detail"])
        elif want_detail is False:
            candidate_names.extend([f"{resource}-list", f"{resource}_list"])
        candidate_names.append(resource)

        named = getattr(router, "_named", {})
        for cname in candidate_names:
            route = named.get(cname)
            if route is not None and (
                want_detail is None or _route_has_params(route) == want_detail
            ):
                return route

        candidates = [
            route
            for route in router.routes
            if _infer_route_resource(route) == resource and method in route.methods
        ]
        if not candidates:
            candidates = [
                route for route in router.routes if _infer_route_resource(route) == resource
            ]
        if not candidates:
            return None

        if want_detail is not None:
            for route in candidates:
                if _route_has_params(route) == want_detail:
                    return route
        return candidates[0]

    def _format_route_url(self, route: Route, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        remaining = dict(params)
        path_kwargs: dict[str, Any] = {}
        for pname in route.converters:
            if pname not in remaining:
                raise BadRequestError(
                    f"Missing required path parameter {pname!r} for {route.pattern}"
                )
            path_kwargs[pname] = remaining.pop(pname)
        return route.format_path(**path_kwargs), remaining

    def _resolve_target(
        self,
        router: Router,
        target: str,
        method: str | None,
        params: Mapping[str, Any],
    ) -> tuple[str, str, dict[str, Any]]:
        cleaned_target = target.strip()
        if not cleaned_target:
            raise BadRequestError("RPC target is required")

        param_dict = dict(params)
        if cleaned_target.startswith("/"):
            resolved_method = (method or "GET").upper()
            return resolved_method, cleaned_target, param_dict

        named = getattr(router, "_named", {})
        direct_route = named.get(cleaned_target) or named.get(cleaned_target.replace(".", ":"))
        if direct_route is not None:
            if method:
                resolved_method = method.upper()
            elif "POST" in direct_route.methods and "GET" not in direct_route.methods:
                resolved_method = "POST"
            elif "GET" in direct_route.methods:
                resolved_method = "GET"
            else:
                resolved_method = sorted(direct_route.methods)[0]
            url_path, query_params = self._format_route_url(direct_route, param_dict)
            return resolved_method, url_path, query_params

        if "." in cleaned_target:
            resource, action = cleaned_target.rsplit(".", 1)
            default_method, want_detail = _ACTION_METHODS.get(action, ("POST", None))
            resolved_method = (method or default_method).upper()
            route = self._find_route_for_resource(
                router,
                resource,
                action,
                want_detail,
                resolved_method,
            )
            if route is not None:
                url_path, query_params = self._format_route_url(route, param_dict)
                return resolved_method, url_path, query_params

        resolved_method = (method or "GET").upper()
        route = self._find_route_for_resource(router, cleaned_target, None, None, resolved_method)
        if route is not None:
            url_path, query_params = self._format_route_url(route, param_dict)
            return resolved_method, url_path, query_params

        raise NotFoundError(f"Unknown RPC target: {cleaned_target}")

    @staticmethod
    def _encode_query(query_params: Mapping[str, Any]) -> bytes:
        if not query_params:
            return b""
        pairs: list[tuple[str, str]] = []
        for key, val in query_params.items():
            if val is None:
                continue
            if isinstance(val, (list, tuple)):
                for item in val:
                    pairs.append((str(key), str(item)))
            else:
                pairs.append((str(key), str(val)))
        return urlencode(pairs).encode("ascii")

    @staticmethod
    async def _invoke_router_only(router: Router, request: Request) -> Response:
        route, path_params = router.match(request.method, request.path)
        request.state["route_pattern"] = route.pattern
        request.path_params = path_params
        result = route.handler(request, **path_params) if path_params else route.handler(request)
        if inspect.isawaitable(result):
            result = await result
        if isinstance(result, Response):
            return result
        if isinstance(result, (dict, list)):
            return JSONResponse(result)
        if isinstance(result, str):
            return HTMLResponse(result)
        raise TypeError(f"Unsupported route result: {type(result).__name__}")

    @staticmethod
    def _decode_response_body(response: Response) -> Any:
        if not response.body:
            return None
        ctype = response.headers.get("content-type", "").lower()
        text = response.body.decode("utf-8", errors="replace")
        if "application/json" in ctype or text.startswith(("{", "[")):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text
        return text

    async def dispatch(
        self,
        envelope: Mapping[str, Any],
        *,
        app: Any = None,
        user: Any = None,
        session: Any = None,
        base_headers: Mapping[str, str] | None = None,
        scope: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a single RPC call envelope and return a structured result dictionary."""
        rpc_id = envelope.get("id")
        target = str(envelope.get("target") or "")
        method = envelope.get("method")
        raw_params = envelope.get("params")
        params = dict(raw_params) if isinstance(raw_params, Mapping) else {}
        payload = envelope.get("payload")
        raw_rpc_headers = envelope.get("headers")
        rpc_headers = (
            {str(k).lower(): str(v) for k, v in raw_rpc_headers.items()}
            if isinstance(raw_rpc_headers, Mapping)
            else {}
        )
        if envelope.get("idempotency_key") and "idempotency-key" not in rpc_headers:
            rpc_headers["idempotency-key"] = str(envelope["idempotency_key"])

        target_app = app or self.app
        router = self._get_router(target_app)

        try:
            resolved_method, url_path, query_dict = self._resolve_target(
                router,
                target,
                str(method) if method is not None else None,
                params,
            )
        except HTTPException as exc:
            return {
                "id": rpc_id,
                "ok": False,
                "status": exc.status_code,
                "data": None,
                "error": exc.to_dict(),
            }

        merged_headers: dict[str, str] = {}
        if base_headers:
            for k, v in base_headers.items():
                merged_headers[str(k).lower()] = str(v)
        merged_headers.update(rpc_headers)
        if "host" not in merged_headers:
            if target_app is not None and getattr(target_app, "settings", None) is not None:
                merged_headers["host"] = str(target_app.settings.domain or "localhost")
            else:
                merged_headers["host"] = "localhost"

        body_bytes = b""
        if payload is not None:
            body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            merged_headers.setdefault("content-type", "application/json")
            merged_headers["content-length"] = str(len(body_bytes))

        asgi_headers = [
            (k.encode("latin-1"), v.encode("latin-1")) for k, v in merged_headers.items()
        ]
        parent_scope = scope or {}
        inner_scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": resolved_method,
            "scheme": "https" if parent_scope.get("scheme") in {"https", "wss"} else "http",
            "path": url_path,
            "raw_path": url_path.encode("utf-8"),
            "query_string": self._encode_query(query_dict),
            "headers": asgi_headers,
            "client": parent_scope.get("client", ("127.0.0.1", 0)),
            "server": parent_scope.get("server", ("localhost", 80)),
        }

        body_sent = False

        async def receive() -> dict[str, Any]:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            return {"type": "http.disconnect"}

        inner_request = Request(inner_scope, receive)
        inner_request.app = target_app
        inner_request.user = user
        inner_request.session = session
        inner_request.state["is_rpc"] = True

        if target_app is not None and hasattr(target_app, "_dispatch"):
            pipeline: Callable[[Request], Awaitable[Response]] = target_app._dispatch
            middlewares = [
                mw
                for mw in getattr(target_app, "middleware", ())
                if not isinstance(mw, _SKIP_RPC_MIDDLEWARE)
            ]
            if not any(isinstance(mw, ExceptionMiddleware) for mw in middlewares):
                middlewares.insert(0, ExceptionMiddleware())
            for mw in reversed(middlewares):
                pipeline = partial(self._wrap_mw, mw, pipeline)
            response = await pipeline(inner_request)
        else:
            exc_mw = ExceptionMiddleware()
            idemp_mw = IdempotencyMiddleware()
            pipeline = partial(
                self._wrap_mw,
                exc_mw,
                partial(self._wrap_mw, idemp_mw, partial(self._invoke_router_only, router)),
            )
            response = await pipeline(inner_request)

        decoded = self._decode_response_body(response)
        ok = 200 <= response.status_code < 400
        result: dict[str, Any] = {
            "id": rpc_id,
            "ok": ok,
            "status": response.status_code,
            "data": decoded if ok else None,
        }
        if not ok:
            result["error"] = decoded
        return result

    @staticmethod
    async def _wrap_mw(
        mw: Any,
        nxt: Callable[[Request], Awaitable[Response]],
        req: Request,
    ) -> Response:
        return await mw(req, nxt)


__all__ = ["RPCDispatcher", "invalidate_tags"]
