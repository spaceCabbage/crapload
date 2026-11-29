"""In-process ASGI TestClient and TestResponse for Crapload applications."""

from __future__ import annotations

import asyncio
import contextlib
import json as json_module
from collections.abc import Mapping, Sequence
from http.cookies import CookieError, SimpleCookie
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from crapload.http.request import Headers
from crapload.ws.connection import WebSocketDisconnect

if TYPE_CHECKING:
    from crapload.http.app import CraploadApp

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


class TestResponse:
    """Captured ASGI HTTP response returned by ``TestClient``."""

    __test__ = False

    def __init__(
        self,
        *,
        status_code: int,
        raw_headers: Sequence[tuple[bytes, bytes]],
        content: bytes,
    ) -> None:
        self.status_code = status_code
        self.raw_headers = list(raw_headers)
        self.headers = Headers(self.raw_headers)
        self.content = content
        self._cookies: SimpleCookie | None = None

    @property
    def cookies(self) -> SimpleCookie:
        """Parsed ``Set-Cookie`` headers as a ``SimpleCookie``."""
        if self._cookies is None:
            jar: SimpleCookie = SimpleCookie()
            for header_val in self.headers.get_list("set-cookie"):
                with contextlib.suppress(CookieError):
                    jar.load(header_val)
            self._cookies = jar
        return self._cookies

    @property
    def text(self) -> str:
        """Decoded UTF-8 response body."""
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        """Parse the response body as JSON."""
        return json_module.loads(self.content)


class TestClient:
    """In-process ASGI test client with lifespan management and persistent cookies."""

    __test__ = False

    def __init__(
        self,
        app: CraploadApp,
        *,
        base_url: str = "http://localhost",
        auto_csrf: bool = False,
    ) -> None:
        self.app = app
        self.base_url = base_url.rstrip("/")
        self.auto_csrf = auto_csrf
        self._cookies: dict[str, str] = {}
        self._lifespan_in: asyncio.Queue[dict[str, Any]] | None = None
        self._lifespan_out: asyncio.Queue[dict[str, Any]] | None = None
        self._lifespan_task: asyncio.Task[None] | None = None

        parsed = urlsplit(self.base_url)
        self._scheme = parsed.scheme or "http"
        self._host_header = parsed.netloc or "localhost"
        self._server_host = parsed.hostname or "localhost"
        self._server_port = parsed.port or (443 if self._scheme == "https" else 80)

    @property
    def csrf_token(self) -> str | None:
        """Return the current ``csrftoken`` cookie value from the cookie jar, if any."""
        return self._cookies.get("csrftoken")

    def set_cookie(self, key: str, value: str) -> None:
        """Manually set a cookie in the client's persistent cookie jar."""
        self._cookies[key] = value

    def clear_cookies(self) -> None:
        """Clear all cookies from the client's persistent cookie jar."""
        self._cookies.clear()

    def override(self, interface: Any, provider: Any, *, scope: str = "request") -> Any:
        """Temporarily override a DI dependency on ``self.app.di`` during tests."""
        return self.app.di.override(interface, provider, scope=scope)

    async def __aenter__(self) -> TestClient:
        self._lifespan_in = asyncio.Queue()
        self._lifespan_out = asyncio.Queue()
        scope = {"type": "lifespan", "asgi": {"version": "3.0", "spec_version": "2.0"}}
        self._lifespan_task = asyncio.create_task(
            self.app(scope, self._lifespan_in.get, self._lifespan_out.put)
        )
        await self._lifespan_in.put({"type": "lifespan.startup"})
        event = await self._lifespan_out.get()
        if event.get("type") == "lifespan.startup.failed":
            raise RuntimeError(f"ASGI lifespan startup failed: {event.get('message', '')}")
        if event.get("type") != "lifespan.startup.complete":
            raise RuntimeError(f"Unexpected lifespan startup event: {event!r}")
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._lifespan_in is not None and self._lifespan_out is not None:
            await self._lifespan_in.put({"type": "lifespan.shutdown"})
            event = await self._lifespan_out.get()
            if self._lifespan_task is not None:
                await self._lifespan_task
            if event.get("type") == "lifespan.shutdown.failed":
                raise RuntimeError(f"ASGI lifespan shutdown failed: {event.get('message', '')}")

    def _update_cookies(self, response: TestResponse) -> None:
        for name, morsel in response.cookies.items():
            max_age = morsel.get("max-age")
            if max_age is not None and str(max_age).strip() == "0":
                self._cookies.pop(name, None)
            else:
                self._cookies[name] = morsel.value

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        cookies: Mapping[str, str] | None = None,
        json: Any = None,
        data: Mapping[str, Any] | str | bytes | None = None,
        content: bytes | str | None = None,
    ) -> TestResponse:
        """Dispatch an in-process ASGI HTTP request and return a ``TestResponse``."""
        upper_method = method.upper()
        split = urlsplit(path)
        req_path = split.path or "/"
        raw_path = req_path.encode("utf-8")

        query_pairs = parse_qsl(split.query, keep_blank_values=True)
        if params:
            for k, v in params.items():
                if isinstance(v, (list, tuple)):
                    for item in v:
                        query_pairs.append((str(k), str(item)))
                else:
                    query_pairs.append((str(k), str(v)))
        query_string = urlencode(query_pairs).encode("ascii")

        req_headers: list[tuple[bytes, bytes]] = []
        provided_lower: set[str] = set()
        if headers:
            for name, value in headers.items():
                lower = name.lower()
                provided_lower.add(lower)
                req_headers.append((lower.encode("latin-1"), str(value).encode("latin-1")))

        if "host" not in provided_lower:
            req_headers.append((b"host", self._host_header.encode("latin-1")))

        merged_cookies = dict(self._cookies)
        if cookies:
            merged_cookies.update({str(k): str(v) for k, v in cookies.items()})

        if merged_cookies and "cookie" not in provided_lower:
            cookie_str = "; ".join(f"{k}={v}" for k, v in merged_cookies.items())
            req_headers.append((b"cookie", cookie_str.encode("latin-1")))

        if (
            self.auto_csrf
            and upper_method not in _SAFE_METHODS
            and "x-csrf-token" not in provided_lower
            and "csrftoken" in merged_cookies
        ):
            req_headers.append((b"x-csrf-token", merged_cookies["csrftoken"].encode("latin-1")))

        body_bytes = b""
        if json is not None:
            body_bytes = json_module.dumps(json).encode("utf-8")
            if "content-type" not in provided_lower:
                req_headers.append((b"content-type", b"application/json"))
        elif data is not None:
            if isinstance(data, Mapping):
                body_bytes = urlencode([(str(k), str(v)) for k, v in data.items()]).encode("utf-8")
                if "content-type" not in provided_lower:
                    req_headers.append((b"content-type", b"application/x-www-form-urlencoded"))
            elif isinstance(data, str):
                body_bytes = data.encode("utf-8")
            else:
                body_bytes = bytes(data)
        elif content is not None:
            body_bytes = content.encode("utf-8") if isinstance(content, str) else bytes(content)

        if body_bytes and "content-length" not in provided_lower:
            req_headers.append((b"content-length", str(len(body_bytes)).encode("ascii")))

        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": upper_method,
            "scheme": self._scheme,
            "path": unquote(req_path),
            "raw_path": raw_path,
            "query_string": query_string,
            "headers": req_headers,
            "client": ("127.0.0.1", 12345),
            "server": (self._server_host, self._server_port),
        }

        body_sent = False

        async def receive() -> dict[str, Any]:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            return {"type": "http.disconnect"}

        status_code = 500
        resp_headers: list[tuple[bytes, bytes]] = []
        body_chunks: list[bytes] = []

        async def send(message: dict[str, Any]) -> None:
            nonlocal status_code, resp_headers
            msg_type = message.get("type")
            if msg_type == "http.response.start":
                status_code = int(message["status"])
                resp_headers = list(message.get("headers", ()))
            elif msg_type == "http.response.body":
                chunk = message.get("body", b"")
                if chunk:
                    body_chunks.append(bytes(chunk))

        await self.app(scope, receive, send)
        response = TestResponse(
            status_code=status_code,
            raw_headers=resp_headers,
            content=b"".join(body_chunks),
        )
        self._update_cookies(response)
        return response

    async def get(self, path: str, **kwargs: Any) -> TestResponse:
        return await self.request("GET", path, **kwargs)

    async def post(self, path: str, **kwargs: Any) -> TestResponse:
        return await self.request("POST", path, **kwargs)

    async def put(self, path: str, **kwargs: Any) -> TestResponse:
        return await self.request("PUT", path, **kwargs)

    async def patch(self, path: str, **kwargs: Any) -> TestResponse:
        return await self.request("PATCH", path, **kwargs)

    async def delete(self, path: str, **kwargs: Any) -> TestResponse:
        return await self.request("DELETE", path, **kwargs)

    async def options(self, path: str, **kwargs: Any) -> TestResponse:
        return await self.request("OPTIONS", path, **kwargs)

    async def head(self, path: str, **kwargs: Any) -> TestResponse:
        return await self.request("HEAD", path, **kwargs)

    def websocket(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        cookies: Mapping[str, str] | None = None,
        subprotocols: Sequence[str] | None = None,
    ) -> TestWebSocket:
        """Open an in-process ASGI WebSocket session as an async context manager."""
        split = urlsplit(path)
        req_path = split.path or "/"
        raw_path = req_path.encode("utf-8")

        query_pairs = parse_qsl(split.query, keep_blank_values=True)
        if params:
            for k, v in params.items():
                if isinstance(v, (list, tuple)):
                    for item in v:
                        query_pairs.append((str(k), str(item)))
                else:
                    query_pairs.append((str(k), str(v)))
        query_string = urlencode(query_pairs).encode("ascii")

        req_headers: list[tuple[bytes, bytes]] = []
        provided_lower: set[str] = set()
        if headers:
            for name, value in headers.items():
                lower = name.lower()
                provided_lower.add(lower)
                req_headers.append((lower.encode("latin-1"), str(value).encode("latin-1")))

        if "host" not in provided_lower:
            req_headers.append((b"host", self._host_header.encode("latin-1")))

        merged_cookies = dict(self._cookies)
        if cookies:
            merged_cookies.update({str(k): str(v) for k, v in cookies.items()})
        if merged_cookies and "cookie" not in provided_lower:
            cookie_str = "; ".join(f"{k}={v}" for k, v in merged_cookies.items())
            req_headers.append((b"cookie", cookie_str.encode("latin-1")))

        ws_scheme = "wss" if self._scheme == "https" else "ws"
        scope: dict[str, Any] = {
            "type": "websocket",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "scheme": ws_scheme,
            "path": unquote(req_path),
            "raw_path": raw_path,
            "query_string": query_string,
            "headers": req_headers,
            "client": ("127.0.0.1", 12345),
            "server": (self._server_host, self._server_port),
            "subprotocols": list(subprotocols or ()),
        }
        return TestWebSocket(self.app, scope)


class TestWebSocket:
    """In-process ASGI WebSocket test harness returned by ``TestClient.websocket()``."""

    __test__ = False

    def __init__(self, app: CraploadApp, scope: dict[str, Any]) -> None:
        self.app = app
        self.scope = scope
        self.accepted = False
        self.closed = False
        self.subprotocol: str | None = None
        self.accepted_headers: Headers = Headers()
        self._to_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._from_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> TestWebSocket:
        async def receive() -> dict[str, Any]:
            return await self._to_app.get()

        async def send(message: dict[str, Any]) -> None:
            await self._from_app.put(message)

        self._task = asyncio.create_task(self.app(self.scope, receive, send))
        await self._to_app.put({"type": "websocket.connect"})

        first = await asyncio.wait_for(self._from_app.get(), timeout=2.0)
        msg_type = first.get("type")
        if msg_type == "websocket.accept":
            self.accepted = True
            self.subprotocol = first.get("subprotocol")
            if first.get("headers"):
                self.accepted_headers = Headers(first["headers"])
            return self
        if msg_type == "websocket.close":
            self.closed = True
            if self._task is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self._task, timeout=1.0)
            raise WebSocketDisconnect(
                code=int(first.get("code", 1000)),
                reason=str(first.get("reason", "")),
            )
        raise RuntimeError(f"Unexpected ASGI WebSocket handshake event: {first!r}")

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=2.0)
            except TimeoutError:
                self._task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._task

    async def send_text(self, data: str) -> None:
        """Send a text frame to the application."""
        if self.closed:
            raise WebSocketDisconnect()
        await self._to_app.put({"type": "websocket.receive", "text": str(data)})
        await asyncio.sleep(0)

    async def send_bytes(self, data: bytes) -> None:
        """Send a binary frame to the application."""
        if self.closed:
            raise WebSocketDisconnect()
        await self._to_app.put({"type": "websocket.receive", "bytes": bytes(data)})
        await asyncio.sleep(0)

    async def send_json(self, data: Any) -> None:
        """Serialize ``data`` to JSON and send as a text frame."""
        await self.send_text(json_module.dumps(data))

    async def _receive_event(self, timeout: float = 2.0) -> dict[str, Any]:
        if self.closed and self._from_app.empty():
            raise WebSocketDisconnect()
        msg = await asyncio.wait_for(self._from_app.get(), timeout=timeout)
        if msg.get("type") == "websocket.close":
            self.closed = True
            raise WebSocketDisconnect(
                code=int(msg.get("code", 1000)),
                reason=str(msg.get("reason", "")),
            )
        return msg

    async def receive_text(self, *, timeout: float = 2.0) -> str:
        """Receive a text frame from the application."""
        msg = await self._receive_event(timeout=timeout)
        if msg.get("text") is not None:
            return str(msg["text"])
        raw_bytes = msg.get("bytes")
        if raw_bytes is not None:
            return bytes(raw_bytes).decode("utf-8")
        return ""

    async def receive_bytes(self, *, timeout: float = 2.0) -> bytes:
        """Receive a binary frame from the application."""
        msg = await self._receive_event(timeout=timeout)
        if msg.get("bytes") is not None:
            return bytes(msg["bytes"])
        text = msg.get("text")
        if text is not None:
            return str(text).encode("utf-8")
        return b""

    async def receive_json(self, *, timeout: float = 2.0) -> Any:
        """Receive a JSON frame from the application."""
        raw = await self.receive_text(timeout=timeout)
        return json_module.loads(raw)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        """Send ``websocket.disconnect`` to the application."""
        if not self.closed:
            self.closed = True
            await self._to_app.put(
                {"type": "websocket.disconnect", "code": int(code), "reason": reason}
            )
            await asyncio.sleep(0)


__all__ = ["TestClient", "TestResponse", "TestWebSocket"]
