"""ASGI WebSocket wrapper, origin validation, and optional wsproto frame codec."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from http.cookies import CookieError, SimpleCookie
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from crapload.http.request import Headers, Receive, Scope
from crapload.http.response import _json_default
from crapload.utils.ulid import generate_ulid

try:
    import wsproto
    from wsproto import ConnectionType, WSConnection
    from wsproto import events as ws_events
except ImportError:  # pragma: no cover - wsproto is an optional transport dependency
    wsproto = None  # type: ignore[assignment]
    ConnectionType = None  # type: ignore[assignment,misc]
    WSConnection = None  # type: ignore[assignment,misc]
    ws_events = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from crapload.config import Settings
    from crapload.http.app import CraploadApp

type Send = Callable[[dict[str, Any]], Awaitable[None]]


class WebSocketDisconnect(Exception):
    """Raised when a WebSocket connection disconnects or is rejected."""

    def __init__(self, code: int = 1000, reason: str = "") -> None:
        self.code = int(code)
        self.reason = reason
        super().__init__(reason or f"WebSocket disconnected ({self.code})")


def _strip_port(host: str) -> str:
    raw = host.strip()
    if not raw:
        return ""
    if raw.startswith("["):
        end_bracket = raw.find("]")
        if end_bracket != -1:
            return raw[: end_bracket + 1].lower()
    return raw.split(":", 1)[0].lower()


def _host_matches(hostname: str, pattern: str) -> bool:
    pat = _strip_port(pattern)
    if not pat:
        return False
    if pat == "*":
        return True
    if pat.startswith("."):
        base = pat[1:]
        return hostname == base or hostname.endswith(pat)
    return hostname == pat


def validate_websocket_host(ws: WebSocket, settings: Settings) -> bool:
    """Validate the WebSocket ``Host`` header against ``settings.allowed_hosts``."""
    allowed = list(getattr(settings, "allowed_hosts", ()) or ())
    if not allowed:
        return True
    hostname = _strip_port(ws.host)
    if not hostname:
        return False
    return any(_host_matches(hostname, pattern) for pattern in allowed)


def validate_websocket_origin(ws: WebSocket, settings: Settings) -> bool:
    """Validate WebSocket ``Origin`` against ``trusted_origins`` / ``allowed_hosts`` in staging/prod."""
    env = str(getattr(settings, "environment", "development")).strip().lower()
    origin = ws.headers.get("origin", "").strip()

    if env not in {"staging", "production"}:
        return True

    if not origin:
        # Reject cookie-authenticated browser handshakes that omit Origin in staging/prod.
        return not bool(ws.headers.get("cookie", "").strip())

    parsed = urlsplit(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False

    normalized_origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    trusted = {
        str(item).strip().rstrip("/").lower()
        for item in (getattr(settings, "trusted_origins", ()) or ())
        if str(item).strip()
    }
    if normalized_origin in trusted:
        return True

    allowed_hosts = list(getattr(settings, "allowed_hosts", ()) or ())
    hostname = parsed.hostname.lower()
    return parsed.scheme.lower() == "https" and any(
        _host_matches(hostname, pattern) for pattern in allowed_hosts
    )


class WebSocket:
    """Clean ASGI 3.0 WebSocket connection wrapper."""

    def __init__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.scope = scope
        self._receive = receive
        self._send = send

        self.path: str = str(scope.get("path", "/"))
        raw_path = scope.get("raw_path")
        self.raw_path: bytes = (
            bytes(raw_path) if raw_path is not None else self.path.encode("utf-8")
        )
        self.query_string: bytes = bytes(scope.get("query_string", b""))
        self.scheme: str = str(scope.get("scheme", "ws"))
        self.headers = Headers(scope.get("headers", ()))
        self.path_params: dict[str, Any] = dict(scope.get("path_params", {}))
        self.state: dict[str, Any] = {}
        self.user: Any = scope.get("user")
        self.session: Any = scope.get("session")
        self.app: CraploadApp | None = scope.get("app")
        self.client_id: str = generate_ulid()

        self.accepted: bool = False
        self.closed: bool = False
        self.subprotocol: str | None = None
        self._connect_received: bool = False
        self._query_list: dict[str, list[str]] | None = None
        self._query_params: dict[str, str] | None = None
        self._cookies: SimpleCookie | None = None

    @property
    def query_list(self) -> dict[str, list[str]]:
        """Multi-value dictionary of decoded query string parameters."""
        if self._query_list is None:
            qs = self.query_string.decode("latin-1")
            self._query_list = parse_qs(qs, keep_blank_values=True) if qs else {}
        return self._query_list

    @property
    def query_params(self) -> dict[str, str]:
        """Single-value dictionary of decoded query string parameters."""
        if self._query_params is None:
            self._query_params = {k: v[-1] for k, v in self.query_list.items() if v}
        return self._query_params

    @property
    def cookies(self) -> SimpleCookie:
        """Parsed ``SimpleCookie`` from the handshake ``Cookie`` header."""
        if self._cookies is None:
            cookie: SimpleCookie = SimpleCookie()
            raw = self.headers.get("cookie")
            if raw:
                try:
                    cookie.load(raw)
                except CookieError:
                    for part in raw.split(";"):
                        chunk = part.strip()
                        if "=" in chunk:
                            k, v = chunk.split("=", 1)
                            key = k.strip()
                            if key:
                                try:
                                    cookie[key] = v.strip()
                                except CookieError:
                                    continue
            self._cookies = cookie
        return self._cookies

    def get_cookie(self, name: str, default: str | None = None) -> str | None:
        """Return the string value of handshake cookie ``name`` if present."""
        morsel = self.cookies.get(name)
        return morsel.value if morsel is not None else default

    @property
    def host(self) -> str:
        """Handshake host from ``Host`` header or ASGI ``server`` scope."""
        host_header = self.headers.get("host", "").strip()
        if host_header:
            return host_header
        server = self.scope.get("server")
        if server and isinstance(server, (tuple, list)) and server[0]:
            host_name = str(server[0])
            port = server[1] if len(server) > 1 else None
            if port and not (
                (self.scheme == "ws" and port == 80) or (self.scheme == "wss" and port == 443)
            ):
                return f"{host_name}:{port}"
            return host_name
        return ""

    @property
    def bearer_token(self) -> str | None:
        """Extract token from ``Authorization: Bearer <token>`` handshake header if present."""
        auth = self.headers.get("authorization", "").strip()
        if not auth:
            return None
        scheme, _, token = auth.partition(" ")
        if scheme.lower() != "bearer":
            return None
        cleaned = token.strip()
        return cleaned or None

    def client_ip(self, num_proxies: int = 1) -> str:
        """Resolve client IP from ``X-Forwarded-For`` or ASGI ``client`` tuple."""
        if num_proxies > 0:
            xff = self.headers.get("x-forwarded-for", "")
            if xff:
                ips = [part.strip() for part in xff.split(",") if part.strip()]
                if len(ips) >= num_proxies:
                    return ips[-num_proxies]
        client = self.scope.get("client")
        if client and isinstance(client, (tuple, list)) and client[0]:
            return str(client[0])
        return ""

    async def _ensure_connect_received(self) -> None:
        if self._connect_received:
            return
        while True:
            message = await self._receive()
            msg_type = message.get("type")
            if msg_type == "websocket.connect":
                self._connect_received = True
                return
            if msg_type == "websocket.disconnect":
                self.closed = True
                raise WebSocketDisconnect(
                    code=int(message.get("code", 1000)),
                    reason=str(message.get("reason", "")),
                )

    async def accept(
        self,
        subprotocol: str | None = None,
        headers: Sequence[tuple[bytes, bytes]] | Mapping[str, str] | None = None,
    ) -> None:
        """Complete the ASGI WebSocket handshake."""
        if self.accepted:
            return
        await self._ensure_connect_received()
        payload: dict[str, Any] = {"type": "websocket.accept"}
        if subprotocol is not None:
            payload["subprotocol"] = subprotocol
            self.subprotocol = subprotocol
        if headers is not None:
            if isinstance(headers, Mapping):
                payload["headers"] = [
                    (k.lower().encode("latin-1"), str(v).encode("latin-1"))
                    for k, v in headers.items()
                ]
            else:
                payload["headers"] = list(headers)
        await self._send(payload)
        self.accepted = True

    async def close(self, code: int = 1000, reason: str = "") -> None:
        """Close (or reject before accept) the WebSocket connection."""
        if self.closed:
            return
        if not self._connect_received:
            try:
                await self._ensure_connect_received()
            except WebSocketDisconnect:
                return
        self.closed = True
        await self._send({"type": "websocket.close", "code": int(code), "reason": reason})

    async def receive_message(self) -> dict[str, Any]:
        """Receive the next ``websocket.receive`` ASGI frame or raise ``WebSocketDisconnect``."""
        if not self.accepted:
            raise RuntimeError("WebSocket must be accepted before receiving messages")
        if self.closed:
            raise WebSocketDisconnect()
        while True:
            message = await self._receive()
            msg_type = message.get("type")
            if msg_type == "websocket.disconnect":
                self.closed = True
                raise WebSocketDisconnect(
                    code=int(message.get("code", 1000)),
                    reason=str(message.get("reason", "")),
                )
            if msg_type == "websocket.receive":
                return message

    async def receive_text(self) -> str:
        """Receive a text WebSocket frame (decoding bytes as UTF-8 if needed)."""
        message = await self.receive_message()
        if message.get("text") is not None:
            return str(message["text"])
        raw_bytes = message.get("bytes")
        if raw_bytes is not None:
            return bytes(raw_bytes).decode("utf-8")
        return ""

    async def receive_bytes(self) -> bytes:
        """Receive a binary WebSocket frame (encoding text as UTF-8 if needed)."""
        message = await self.receive_message()
        if message.get("bytes") is not None:
            return bytes(message["bytes"])
        text = message.get("text")
        if text is not None:
            return str(text).encode("utf-8")
        return b""

    async def receive_json(self) -> Any:
        """Receive a text/binary WebSocket frame and decode it as JSON."""
        raw = await self.receive_text()
        return json.loads(raw)

    async def send_text(self, data: str) -> None:
        """Send a UTF-8 text WebSocket frame."""
        if not self.accepted:
            raise RuntimeError("WebSocket must be accepted before sending messages")
        if self.closed:
            raise WebSocketDisconnect()
        await self._send({"type": "websocket.send", "text": str(data)})

    async def send_bytes(self, data: bytes) -> None:
        """Send a binary WebSocket frame."""
        if not self.accepted:
            raise RuntimeError("WebSocket must be accepted before sending messages")
        if self.closed:
            raise WebSocketDisconnect()
        await self._send({"type": "websocket.send", "bytes": bytes(data)})

    async def send_json(self, data: Any) -> None:
        """Serialize ``data`` as JSON and send it as a text WebSocket frame."""
        encoded = json.dumps(data, default=_json_default, ensure_ascii=False, separators=(",", ":"))
        await self.send_text(encoded)


class WSProtoCodec:
    """Optional RFC 6455 protocol/frame helper powered by ``wsproto``."""

    def __init__(self, role: str = "server") -> None:
        if wsproto is None or WSConnection is None or ConnectionType is None:
            raise RuntimeError("wsproto is required for WSProtoCodec")
        conn_type = ConnectionType.SERVER if role == "server" else ConnectionType.CLIENT
        self.conn = WSConnection(conn_type)

    def feed(self, data: bytes) -> list[Any]:
        """Feed raw wire bytes into the state machine and return parsed ``wsproto`` events."""
        self.conn.receive_data(data)
        return list(self.conn.events())

    def accept_handshake(self, subprotocol: str | None = None) -> bytes:
        """Emit RFC 6455 HTTP 101 Switching Protocols response bytes."""
        assert ws_events is not None
        return self.conn.send(ws_events.AcceptConnection(subprotocol=subprotocol))

    def request_handshake(self, host: str = "localhost", target: str = "/ws") -> bytes:
        """Emit RFC 6455 client Upgrade request bytes."""
        assert ws_events is not None
        return self.conn.send(ws_events.Request(host=host, target=target))

    def encode_text(self, text: str) -> bytes:
        """Encode a text message into RFC 6455 wire frame bytes."""
        assert ws_events is not None
        return self.conn.send(ws_events.TextMessage(data=text))

    def encode_bytes(self, payload: bytes) -> bytes:
        """Encode a binary message into RFC 6455 wire frame bytes."""
        assert ws_events is not None
        return self.conn.send(ws_events.BytesMessage(data=payload))

    def encode_close(self, code: int = 1000, reason: str = "") -> bytes:
        """Encode an RFC 6455 Close frame."""
        assert ws_events is not None
        return self.conn.send(ws_events.CloseConnection(code=code, reason=reason))


__all__ = [
    "WSProtoCodec",
    "WebSocket",
    "WebSocketDisconnect",
    "validate_websocket_host",
    "validate_websocket_origin",
]
