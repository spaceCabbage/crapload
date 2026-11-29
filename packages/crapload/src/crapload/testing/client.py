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


__all__ = ["TestClient", "TestResponse"]
