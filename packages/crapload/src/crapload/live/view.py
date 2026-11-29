"""Elixir-style LiveView base class, LiveActor asyncio mailbox, and LiveRegistry."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import inspect
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal

from crapload.cbv.permissions import BasePermission, IsAuthenticated, check_permissions
from crapload.di import compile_callable, resolve_and_call
from crapload.http.exceptions import HTTPException
from crapload.http.metrics import MetricsRegistry, default_registry
from crapload.http.request import Headers, Request
from crapload.live.diff import (
    SafeHTML,
    compute_html_diff,
    compute_json_patch,
    escape_html,
    safe_html,
)
from crapload.logging import get_logger
from crapload.utils.ulid import generate_ulid

if TYPE_CHECKING:
    from crapload.ws.connection import WebSocket

_logger = get_logger("live")


class LiveSocket:
    """Per-actor socket context passed to ``LiveView`` lifecycle callbacks."""

    def __init__(
        self,
        *,
        view_id: str,
        view_name: str,
        view: LiveView,
        websocket: WebSocket | Any,
        app: Any = None,
    ) -> None:
        self.id = view_id
        self.view_id = view_id
        self.view_name = view_name
        self._view = view
        self.websocket = websocket
        self.app = app if app is not None else getattr(websocket, "app", None)
        self.user = getattr(websocket, "user", None)
        self.session = getattr(websocket, "session", None)
        self.headers: Headers = getattr(websocket, "headers", Headers())
        self.query_params: dict[str, str] = dict(getattr(websocket, "query_params", {}))
        self.client_id: str = str(getattr(websocket, "client_id", view_id))

    @property
    def assigns(self) -> dict[str, Any]:
        """Current state assigns dictionary owned by the ``LiveView``."""
        return self._view.assigns

    def assign(self, **kwargs: Any) -> dict[str, Any]:
        """Merge ``kwargs`` into the ``LiveView`` assigns dictionary."""
        return self._view.assign(**kwargs)

    def push_event(self, name: str, payload: Any = None) -> None:
        """Queue an out-of-band client event frame."""
        self._view.push_event(name, payload)

    def stream_chunk(self, target: str, chunk: str, *, done: bool = False) -> None:
        """Queue a streaming text chunk for ``target``."""
        self._view.stream_chunk(target, chunk, done=done)


class LiveView:
    """Stateful server-side component driven by an isolated ``LiveActor``."""

    permission_classes: Sequence[BasePermission | type[BasePermission]] = (IsAuthenticated,)
    mode: Literal["html", "vue"] = "html"
    component: str | None = None

    def __init__(self) -> None:
        self.assigns: dict[str, Any] = {}
        self.socket: LiveSocket | None = None
        self._pending_events: list[tuple[str, Any]] = []
        self._pending_streams: list[tuple[str, str, bool]] = []

    def get_permissions(self) -> Sequence[BasePermission | type[BasePermission]]:
        """Return permission classes evaluated on mount and every incoming event."""
        return self.permission_classes

    def assign(self, **kwargs: Any) -> dict[str, Any]:
        """Update state assigns."""
        self.assigns.update(kwargs)
        return self.assigns

    def push_event(self, name: str, payload: Any = None) -> None:
        """Queue a custom ``live:event`` frame to be pushed to the client."""
        self._pending_events.append((name, payload))

    def stream_chunk(self, target: str, chunk: str, *, done: bool = False) -> None:
        """Queue a ``live:stream`` chunk frame for progressive token streaming."""
        self._pending_streams.append((target, chunk, done))

    @staticmethod
    def escape(value: Any) -> str:
        """Escape dynamic values for HTML output unless wrapped in ``safe_html()``."""
        return escape_html(value)

    @staticmethod
    def safe(value: str) -> SafeHTML:
        """Mark a string as trusted pre-escaped HTML."""
        return safe_html(value)

    async def mount(self, socket: LiveSocket, params: dict[str, Any]) -> None:
        """Initialize assigns when the LiveView mounts."""

    async def handle_event(self, event: str, payload: dict[str, Any], socket: LiveSocket) -> None:
        """Handle an interactive client event."""

    async def handle_info(self, message: Any, socket: LiveSocket) -> None:
        """Handle an internal actor mailbox message."""

    async def unmount(self, socket: LiveSocket) -> None:
        """Cleanup hook called when the actor shuts down."""

    def render(self, assigns: dict[str, Any]) -> str:
        """Render HTML string from ``assigns`` when ``mode == 'html'``."""
        return ""

    def props(self, assigns: dict[str, Any]) -> dict[str, Any]:
        """Return reactive Vue props dict from ``assigns`` when ``mode == 'vue'``."""
        return dict(assigns)


class LiveActor:
    """Isolated per-connection asyncio Task mailbox managing one ``LiveView`` instance."""

    def __init__(
        self,
        view_cls: type[LiveView],
        websocket: Any,
        *,
        view_id: str | None = None,
        view_name: str | None = None,
        app: Any = None,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self.view_cls = view_cls
        self.view = view_cls()
        self.websocket = websocket
        self.view_id = view_id or generate_ulid()
        self.view_name = view_name or view_cls.__name__
        self.app = app if app is not None else getattr(websocket, "app", None)
        self.metrics = metrics if metrics is not None else default_registry

        self.socket = LiveSocket(
            view_id=self.view_id,
            view_name=self.view_name,
            view=self.view,
            websocket=websocket,
            app=self.app,
        )
        self.view.socket = self.socket

        self._mailbox: asyncio.Queue[tuple[Any, ...]] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._prev_html: str = ""
        self._prev_props: dict[str, Any] = {}
        self._mounted: bool = False
        self._stopped: bool = False
        self._metric_active: bool = False

    def _build_permission_request(self, method: str) -> Request:
        ws_scope = dict(getattr(self.websocket, "scope", {}) or {})
        scope: dict[str, Any] = {
            "type": "http",
            "method": method.upper(),
            "path": ws_scope.get("path", "/ws"),
            "query_string": ws_scope.get("query_string", b""),
            "headers": ws_scope.get("headers", ()),
            "client": ws_scope.get("client", ("127.0.0.1", 0)),
            "server": ws_scope.get("server", ("localhost", 80)),
        }

        async def _receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        req = Request(scope, _receive)
        req.app = self.app
        req.user = getattr(self.websocket, "user", None)
        req.session = getattr(self.websocket, "session", None)
        return req

    async def _send_frame(self, payload: dict[str, Any]) -> None:
        if hasattr(self.websocket, "send_json"):
            res = self.websocket.send_json(payload)
            if inspect.isawaitable(res):
                await res

    async def _flush_outbox(self) -> None:
        while self.view._pending_events:
            ev_name, ev_payload = self.view._pending_events.pop(0)
            await self._send_frame(
                {
                    "type": "live:event",
                    "view_id": self.view_id,
                    "event": ev_name,
                    "payload": ev_payload,
                }
            )
        while self.view._pending_streams:
            target, chunk, done = self.view._pending_streams.pop(0)
            await self._send_frame(
                {
                    "type": "live:stream",
                    "view_id": self.view_id,
                    "target": target,
                    "chunk": chunk,
                    "done": done,
                }
            )

    async def _push_diff(self) -> None:
        if self.view.mode == "vue":
            new_props = copy.deepcopy(self.view.props(self.view.assigns))
            ops = compute_json_patch(self._prev_props, new_props)
            if ops:
                self._prev_props = new_props
                await self._send_frame(
                    {
                        "type": "live:props",
                        "view_id": self.view_id,
                        "component": self.view.component or self.view_name,
                        "ops": ops,
                    }
                )
        else:
            new_html = str(self.view.render(self.view.assigns))
            if new_html != self._prev_html:
                diff = compute_html_diff(self._prev_html, new_html)
                self._prev_html = new_html
                await self._send_frame(
                    {
                        "type": "live:patch",
                        "view_id": self.view_id,
                        "diff": diff,
                    }
                )

    async def start(self, params: dict[str, Any] | None = None) -> bool:
        """Check mount permissions, invoke ``mount()``, send initial frame, and start mailbox."""
        req = self._build_permission_request("GET")
        try:
            await check_permissions(self.view.get_permissions(), req, self.view)
        except HTTPException as exc:
            await self._send_frame(
                {
                    "type": "live:error",
                    "view_id": self.view_id,
                    "code": exc.code,
                    "error": exc.detail,
                    "status": exc.status_code,
                }
            )
            return False

        di = getattr(self.app, "di", None) if self.app is not None else None
        mount_fn = getattr(type(self.view), "mount", self.view.mount)
        compiled_mount = compile_callable(
            mount_fn,
            skip_self=True,
            owner_type=type(self.view),
            known_types=getattr(di, "_known_types_by_name", None),
        )
        if any(p.name not in {"socket", "params"} for p in compiled_mount.params):
            await resolve_and_call(
                self.view.mount,
                container=di,
                request=req,
                app=self.app,
                extra_kwargs={"socket": self.socket, "params": dict(params or {})},
                bound_self=self.view,
            )
        else:
            mount_res = self.view.mount(self.socket, dict(params or {}))
            if inspect.isawaitable(mount_res):
                await mount_res

        self._mounted = True
        self._metric_active = True
        self.metrics.inc_gauge("liveview_active_actors", 1.0)

        if self.view.mode == "vue":
            initial_props = copy.deepcopy(self.view.props(self.view.assigns))
            self._prev_props = initial_props
            await self._send_frame(
                {
                    "type": "live:mount",
                    "view_id": self.view_id,
                    "name": self.view_name,
                    "mode": "vue",
                    "component": self.view.component or self.view_name,
                    "props": initial_props,
                }
            )
        else:
            initial_html = str(self.view.render(self.view.assigns))
            self._prev_html = initial_html
            await self._send_frame(
                {
                    "type": "live:mount",
                    "view_id": self.view_id,
                    "name": self.view_name,
                    "mode": "html",
                    "html": initial_html,
                }
            )

        await self._flush_outbox()
        self._task = asyncio.create_task(self._run_loop())
        return True

    async def _run_loop(self) -> None:
        try:
            while not self._stopped:
                msg = await self._mailbox.get()
                kind = msg[0]
                if kind == "stop":
                    break
                if kind == "event":
                    _, event, payload, fut = msg
                    try:
                        await self._handle_event_item(event, payload)
                    finally:
                        if fut is not None and not fut.done():
                            fut.set_result(None)
                elif kind == "info":
                    _, message, fut = msg
                    try:
                        await self._handle_info_item(message)
                    finally:
                        if fut is not None and not fut.done():
                            fut.set_result(None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _logger.exception("LiveActor %s crashed: %s", self.view_id, exc)
        finally:
            await self._cleanup()

    async def _handle_event_item(self, event: str, payload: dict[str, Any]) -> None:
        req = self._build_permission_request("POST")
        try:
            await check_permissions(self.view.get_permissions(), req, self.view)
        except HTTPException as exc:
            await self._send_frame(
                {
                    "type": "live:error",
                    "view_id": self.view_id,
                    "code": exc.code,
                    "error": exc.detail,
                    "status": exc.status_code,
                }
            )
            return

        di = getattr(self.app, "di", None) if self.app is not None else None
        ev_fn = getattr(type(self.view), "handle_event", self.view.handle_event)
        compiled_ev = compile_callable(
            ev_fn,
            skip_self=True,
            owner_type=type(self.view),
            known_types=getattr(di, "_known_types_by_name", None),
        )
        if any(p.name not in {"event", "payload", "socket"} for p in compiled_ev.params):
            await resolve_and_call(
                self.view.handle_event,
                container=di,
                request=req,
                app=self.app,
                extra_kwargs={"event": event, "payload": payload, "socket": self.socket},
                bound_self=self.view,
            )
        else:
            res = self.view.handle_event(event, payload, self.socket)
            if inspect.isawaitable(res):
                await res
        await self._push_diff()
        await self._flush_outbox()

    async def _handle_info_item(self, message: Any) -> None:
        di = getattr(self.app, "di", None) if self.app is not None else None
        info_fn = getattr(type(self.view), "handle_info", self.view.handle_info)
        compiled_info = compile_callable(
            info_fn,
            skip_self=True,
            owner_type=type(self.view),
            known_types=getattr(di, "_known_types_by_name", None),
        )
        if any(p.name not in {"message", "socket"} for p in compiled_info.params):
            await resolve_and_call(
                self.view.handle_info,
                container=di,
                app=self.app,
                extra_kwargs={"message": message, "socket": self.socket},
                bound_self=self.view,
            )
        else:
            res = self.view.handle_info(message, self.socket)
            if inspect.isawaitable(res):
                await res
        await self._push_diff()
        await self._flush_outbox()

    async def send_event(self, event: str, payload: dict[str, Any] | None = None) -> None:
        """Enqueue a UI event onto this actor's mailbox and await processing."""
        if self._stopped or not self._mounted:
            return
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()
        await self._mailbox.put(("event", event, dict(payload or {}), fut))
        await fut

    async def send_info(self, message: Any) -> None:
        """Enqueue an internal info message onto this actor's mailbox and await processing."""
        if self._stopped or not self._mounted:
            return
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()
        await self._mailbox.put(("info", message, fut))
        await fut

    async def _cleanup(self) -> None:
        if self._metric_active:
            self._metric_active = False
            self.metrics.dec_gauge("liveview_active_actors", 1.0)
        if self._mounted:
            self._mounted = False
            with contextlib.suppress(Exception):
                res = self.view.unmount(self.socket)
                if inspect.isawaitable(res):
                    await res

    async def stop(self) -> None:
        """Gracefully stop the actor task and decrement active actor metrics."""
        if self._stopped:
            return
        self._stopped = True
        await self._mailbox.put(("stop",))
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(self._task, timeout=1.0)
            self._task = None
        await self._cleanup()


class LiveRegistry:
    """Registry mapping LiveView route names to ``LiveView`` classes."""

    def __init__(self) -> None:
        self._views: dict[str, type[LiveView]] = {}

    def register(self, name: str, view_cls: type[LiveView]) -> None:
        """Register a ``LiveView`` subclass under ``name``."""
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("LiveView name cannot be empty")
        if not (isinstance(view_cls, type) and issubclass(view_cls, LiveView)):
            raise TypeError(f"{view_cls!r} must be a LiveView subclass")
        self._views[cleaned] = view_cls

    def get(self, name: str) -> type[LiveView] | None:
        """Look up a registered ``LiveView`` class by ``name``."""
        return self._views.get(name.strip())

    def names(self) -> list[str]:
        """Return all registered LiveView names."""
        return list(self._views.keys())

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name.strip() in self._views

    def __getitem__(self, name: str) -> type[LiveView]:
        return self._views[name.strip()]


__all__ = ["LiveActor", "LiveRegistry", "LiveSocket", "LiveView"]
