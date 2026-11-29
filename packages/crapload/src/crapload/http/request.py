"""ASGI Request wrapper with lazy body parsing, cookies, and proxy-aware client IP."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from http.cookies import CookieError, SimpleCookie
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs

from crapload.http.exceptions import BadRequestError
from crapload.logging import request_id_var

if TYPE_CHECKING:
    from crapload.http.app import CraploadApp

type Scope = dict[str, Any]
type Receive = Callable[[], Awaitable[dict[str, Any]]]


class Headers(Mapping[str, str]):
    """Case-insensitive read-only mapping over ASGI raw headers."""

    def __init__(
        self,
        raw_headers: Sequence[tuple[bytes, bytes]] | Mapping[str, str] | None = None,
    ) -> None:
        self._values: dict[str, str] = {}
        self._lists: dict[str, list[str]] = {}

        if raw_headers is None:
            return
        if isinstance(raw_headers, Mapping):
            for key, val in raw_headers.items():
                lower = key.lower()
                self._lists.setdefault(lower, []).append(val)
                self._values[lower] = val
        else:
            for raw_name, raw_val in raw_headers:
                name = raw_name.decode("latin-1").lower()
                val = raw_val.decode("latin-1")
                self._lists.setdefault(name, []).append(val)
                if name in self._values:
                    sep = "; " if name == "cookie" else ", "
                    self._values[name] = f"{self._values[name]}{sep}{val}"
                else:
                    self._values[name] = val

    def __getitem__(self, key: str) -> str:
        return self._values[key.lower()]

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        return key.lower() in self._values

    def get_list(self, key: str) -> list[str]:
        """Return all raw header values for ``key`` (case-insensitive)."""
        return list(self._lists.get(key.lower(), []))


class Request:
    """Typed ASGI HTTP request wrapper."""

    def __init__(self, scope: Scope, receive: Receive) -> None:
        self.scope = scope
        self._receive = receive

        self.method: str = str(scope.get("method", "GET")).upper()
        self.path: str = str(scope.get("path", "/"))
        raw_path = scope.get("raw_path")
        self.raw_path: bytes = (
            bytes(raw_path) if raw_path is not None else self.path.encode("utf-8")
        )
        self.query_string: bytes = bytes(scope.get("query_string", b""))
        self.scheme: str = str(scope.get("scheme", "http"))

        self.headers = Headers(scope.get("headers", ()))
        self.path_params: dict[str, Any] = dict(scope.get("path_params", {}))
        self.state: dict[str, Any] = {}
        self.user: Any = None
        self.session: Any = None
        self.app: CraploadApp | None = scope.get("app")

        self._query_list: dict[str, list[str]] | None = None
        self._query_params: dict[str, str] | None = None
        self._cookies: SimpleCookie | None = None
        self._body: bytes | None = None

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
        """Parsed ``http.cookies.SimpleCookie`` from the ``Cookie`` header."""
        if self._cookies is None:
            cookie: SimpleCookie = SimpleCookie()
            raw = self.headers.get("cookie")
            if raw:
                try:
                    cookie.load(raw)
                except CookieError:
                    # Fallback: parse individual semicolon-separated pairs safely.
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
        """Return the string value of cookie ``name`` if present."""
        morsel = self.cookies.get(name)
        return morsel.value if morsel is not None else default

    @property
    def host(self) -> str:
        """Request host from the ``Host`` header or ASGI ``server`` scope."""
        host_header = self.headers.get("host", "").strip()
        if host_header:
            return host_header
        server = self.scope.get("server")
        if server and isinstance(server, (tuple, list)) and server[0]:
            host_name = str(server[0])
            port = server[1] if len(server) > 1 else None
            if port and not (
                (self.scheme == "http" and port == 80) or (self.scheme == "https" and port == 443)
            ):
                return f"{host_name}:{port}"
            return host_name
        return ""

    @property
    def url(self) -> str:
        """Reconstructed full request URL."""
        base = f"{self.scheme}://{self.host}{self.path}" if self.host else self.path
        if self.query_string:
            return f"{base}?{self.query_string.decode('latin-1')}"
        return base

    @property
    def request_id(self) -> str:
        """Current request correlation ID from ``request_id_var``."""
        return request_id_var.get()

    @property
    def bearer_token(self) -> str | None:
        """Extract token from ``Authorization: Bearer <token>`` header if present."""
        auth = self.headers.get("authorization", "").strip()
        if not auth:
            return None
        scheme, _, token = auth.partition(" ")
        if scheme.lower() != "bearer":
            return None
        cleaned = token.strip()
        return cleaned or None

    def client_ip(self, num_proxies: int = 1) -> str:
        """Resolve client IP safely from ``X-Forwarded-For`` or ASGI ``client``."""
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

    async def body(self) -> bytes:
        """Read and cache the full raw request body from ASGI ``receive``."""
        if self._body is None:
            chunks: list[bytes] = []
            while True:
                message = await self._receive()
                msg_type = message.get("type")
                if msg_type == "http.disconnect":
                    break
                if msg_type != "http.request":
                    continue
                chunk = message.get("body", b"")
                if chunk:
                    chunks.append(bytes(chunk))
                if not message.get("more_body", False):
                    break
            self._body = b"".join(chunks)
        return self._body

    async def text(self) -> str:
        """Decode the request body as UTF-8 text."""
        raw = await self.body()
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BadRequestError("Request body is not valid UTF-8") from exc

    async def json(self) -> Any:
        """Parse the request body as JSON, raising ``BadRequestError`` on failure."""
        raw = await self.body()
        if not raw.strip():
            raise BadRequestError("Empty JSON request body")
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise BadRequestError("Invalid JSON request body") from exc

    async def form(self) -> dict[str, str]:
        """Parse an ``application/x-www-form-urlencoded`` body into a dict."""
        text = await self.text()
        if not text:
            return {}
        parsed = parse_qs(text, keep_blank_values=True)
        return {k: v[-1] for k, v in parsed.items() if v}


__all__ = ["Headers", "Request"]
