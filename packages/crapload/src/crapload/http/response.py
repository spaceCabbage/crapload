"""ASGI HTTP Response classes with cookie helpers and streaming support."""

from __future__ import annotations

import datetime
import decimal
import inspect
import json
import uuid
from collections.abc import AsyncIterable, Iterable, Iterator, Mapping, MutableMapping, Sequence
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (decimal.Decimal, uuid.UUID, Path)):
        return str(value)
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return value.to_dict()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


class ResponseHeaders(MutableMapping[str, str]):
    """Case-insensitive mutable header collection preserving multi-value headers."""

    def __init__(
        self,
        initial: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
    ) -> None:
        self._items: list[tuple[str, str]] = []
        if initial is None:
            return
        pairs = initial.items() if isinstance(initial, Mapping) else initial
        for name, value in pairs:
            self._items.append((str(name), str(value)))

    def __getitem__(self, key: str) -> str:
        lower = key.lower()
        for name, value in reversed(self._items):
            if name.lower() == lower:
                return value
        raise KeyError(key)

    def __setitem__(self, key: str, value: str) -> None:
        lower = key.lower()
        replaced = False
        updated: list[tuple[str, str]] = []
        for name, existing in self._items:
            if name.lower() == lower:
                if not replaced:
                    updated.append((key, str(value)))
                    replaced = True
            else:
                updated.append((name, existing))
        if not replaced:
            updated.append((key, str(value)))
        self._items = updated

    def __delitem__(self, key: str) -> None:
        lower = key.lower()
        kept = [(n, v) for n, v in self._items if n.lower() != lower]
        if len(kept) == len(self._items):
            raise KeyError(key)
        self._items = kept

    def __iter__(self) -> Iterator[str]:
        seen: set[str] = set()
        for name, _ in self._items:
            lower = name.lower()
            if lower not in seen:
                seen.add(lower)
                yield name

    def __len__(self) -> int:
        return len({n.lower() for n, _ in self._items})

    def append(self, key: str, value: str) -> None:
        """Append a header pair without replacing existing headers of the same name."""
        self._items.append((key, str(value)))

    def get_list(self, key: str) -> list[str]:
        """Return all values for ``key`` (case-insensitive)."""
        lower = key.lower()
        return [v for n, v in self._items if n.lower() == lower]

    def raw_items(self) -> list[tuple[bytes, bytes]]:
        """Encode header pairs as lowercase ASGI byte tuples."""
        return [
            (name.lower().encode("latin-1"), value.encode("latin-1")) for name, value in self._items
        ]


class Response:
    """Base ASGI HTTP response."""

    media_type: str | None = None
    charset: str = "utf-8"

    def __init__(
        self,
        content: bytes | str = b"",
        status_code: int = 200,
        headers: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
        media_type: str | None = None,
    ) -> None:
        self.status_code = int(status_code)
        if media_type is not None:
            self.media_type = media_type

        if isinstance(content, bytes):
            self.body = content
        elif isinstance(content, str):
            self.body = content.encode(self.charset)
        else:
            self.body = bytes(content)

        self.headers = ResponseHeaders(headers)
        self._init_content_headers(set_content_length=True)

    def _init_content_headers(self, *, set_content_length: bool) -> None:
        if self.media_type is not None and "content-type" not in self.headers:
            ctype = self.media_type
            if (
                ctype.startswith("text/") or ctype == "application/json"
            ) and "charset=" not in ctype.lower():
                ctype = f"{ctype}; charset={self.charset}"
            self.headers["Content-Type"] = ctype

        if (
            set_content_length
            and "content-length" not in self.headers
            and self.status_code not in {204, 304}
        ):
            self.headers["Content-Length"] = str(len(self.body))

    def set_header(self, name: str, value: str) -> None:
        """Set or replace a response header."""
        self.headers[name] = value

    def set_cookie(
        self,
        key: str,
        value: str = "",
        *,
        max_age: int | None = None,
        expires: str | datetime.datetime | None = None,
        path: str = "/",
        domain: str | None = None,
        secure: bool = False,
        httponly: bool = False,
        samesite: str | None = "lax",
    ) -> None:
        """Attach a ``Set-Cookie`` header to the response."""
        cookie: SimpleCookie = SimpleCookie()
        cookie[key] = value
        morsel = cookie[key]
        if max_age is not None:
            morsel["max-age"] = max_age
        if expires is not None:
            if isinstance(expires, datetime.datetime):
                utc_dt = (
                    expires.astimezone(datetime.UTC)
                    if expires.tzinfo
                    else expires.replace(tzinfo=datetime.UTC)
                )
                morsel["expires"] = utc_dt.strftime("%a, %d %b %Y %H:%M:%S GMT")
            else:
                morsel["expires"] = expires
        if path:
            morsel["path"] = path
        if domain:
            morsel["domain"] = domain
        if secure:
            morsel["secure"] = True
        if httponly:
            morsel["httponly"] = True
        if samesite:
            morsel["samesite"] = samesite

        header_value = morsel.OutputString()

        # Replace any previous Set-Cookie for this cookie name while keeping others.
        prefix = f"{key}="
        filtered: list[tuple[str, str]] = [
            (n, v)
            for n, v in self.headers._items
            if not (n.lower() == "set-cookie" and v.startswith(prefix))
        ]
        filtered.append(("Set-Cookie", header_value))
        self.headers._items = filtered

    def delete_cookie(
        self,
        key: str,
        *,
        path: str = "/",
        domain: str | None = None,
        secure: bool = False,
        httponly: bool = False,
        samesite: str | None = "lax",
    ) -> None:
        """Expire a cookie by setting an empty value and ``Max-Age=0``."""
        self.set_cookie(
            key,
            "",
            max_age=0,
            expires="Thu, 01 Jan 1970 00:00:00 GMT",
            path=path,
            domain=domain,
            secure=secure,
            httponly=httponly,
            samesite=samesite,
        )

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": self.status_code,
                "headers": self.headers.raw_items(),
            }
        )
        body = b"" if scope.get("method") == "HEAD" else self.body
        await send({"type": "http.response.body", "body": body, "more_body": False})


class JSONResponse(Response):
    """JSON-serialized ASGI HTTP response."""

    media_type = "application/json"

    def __init__(
        self,
        content: Any,
        status_code: int = 200,
        headers: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
        media_type: str = "application/json",
    ) -> None:
        encoded = json.dumps(
            content,
            default=_json_default,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        super().__init__(
            content=encoded,
            status_code=status_code,
            headers=headers,
            media_type=media_type,
        )


class HTMLResponse(Response):
    """HTML ASGI HTTP response."""

    media_type = "text/html"


class RedirectResponse(Response):
    """HTTP redirect response setting the ``Location`` header."""

    def __init__(
        self,
        url: str,
        status_code: int = 302,
        headers: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
    ) -> None:
        super().__init__(content=b"", status_code=status_code, headers=headers)
        self.set_header("Location", url)


class StreamingResponse(Response):
    """Streaming ASGI HTTP response supporting sync and async chunk iterators."""

    media_type = "application/octet-stream"

    def __init__(
        self,
        content: AsyncIterable[bytes | str] | Iterable[bytes | str],
        status_code: int = 200,
        headers: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
        media_type: str | None = None,
    ) -> None:
        self.status_code = int(status_code)
        if media_type is not None:
            self.media_type = media_type
        self.body = b""
        self.body_iterator = content
        self.headers = ResponseHeaders(headers)
        self._init_content_headers(set_content_length=False)

    def _encode_chunk(self, chunk: bytes | str) -> bytes:
        if isinstance(chunk, bytes):
            return chunk
        if isinstance(chunk, str):
            return chunk.encode(self.charset)
        return bytes(chunk)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": self.status_code,
                "headers": self.headers.raw_items(),
            }
        )
        if scope.get("method") == "HEAD":
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            return

        iterator = self.body_iterator
        if inspect.isasyncgen(iterator) or hasattr(iterator, "__aiter__"):
            async for chunk in iterator:  # type: ignore[union-attr]
                data = self._encode_chunk(chunk)
                if data:
                    await send({"type": "http.response.body", "body": data, "more_body": True})
        else:
            for chunk in iterator:  # type: ignore[union-attr]
                data = self._encode_chunk(chunk)
                if data:
                    await send({"type": "http.response.body", "body": data, "more_body": True})

        await send({"type": "http.response.body", "body": b"", "more_body": False})


__all__ = [
    "HTMLResponse",
    "JSONResponse",
    "RedirectResponse",
    "Response",
    "ResponseHeaders",
    "StreamingResponse",
]
