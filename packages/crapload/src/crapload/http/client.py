"""Pooled async HTTP client factory and SSRF-guarded request helpers built on ``httpx``."""

from __future__ import annotations

import asyncio
import contextlib
import weakref
from collections.abc import Callable, Mapping
from urllib.parse import urljoin

import httpx

_LOOP_CLIENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)


def create_http_client(
    *,
    timeout: float = 15.0,
    max_connections: int = 100,
    max_keepalive_connections: int = 20,
    uds: str | None = None,
    follow_redirects: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """Create a configured keep-alive pooled ``httpx.AsyncClient``."""
    limits = httpx.Limits(
        max_connections=max_connections,
        max_keepalive_connections=max_keepalive_connections,
    )
    resolved_transport = transport
    if resolved_transport is None and uds is not None:
        resolved_transport = httpx.AsyncHTTPTransport(uds=uds)
    return httpx.AsyncClient(
        timeout=httpx.Timeout(float(timeout)),
        limits=limits,
        follow_redirects=follow_redirects,
        transport=resolved_transport,
    )


def get_shared_http_client() -> httpx.AsyncClient:
    """Return a per-event-loop pooled ``httpx.AsyncClient`` (recreated if closed)."""
    loop = asyncio.get_running_loop()
    client = _LOOP_CLIENTS.get(loop)
    if client is None or client.is_closed:
        client = create_http_client()
        _LOOP_CLIENTS[loop] = client
    return client


async def close_shared_http_client() -> None:
    """Close the current event loop's shared ``httpx.AsyncClient`` if open."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    client = _LOOP_CLIENTS.pop(loop, None)
    if client is not None and not client.is_closed:
        with contextlib.suppress(Exception):
            await client.aclose()


async def post_with_ssrf_guard(
    url: str,
    *,
    content: bytes,
    headers: Mapping[str, str],
    timeout: float,
    validate_url: Callable[[str], str],
    client: httpx.AsyncClient | None = None,
    max_redirects: int = 5,
) -> httpx.Response:
    """Send an HTTP POST validating the initial URL and every redirect target against SSRF."""
    active_client = client or get_shared_http_client()
    current_url = validate_url(url)
    current_method = "POST"
    current_body: bytes | None = content

    for _ in range(max_redirects + 1):
        resp = await active_client.request(
            current_method,
            current_url,
            content=current_body,
            headers=dict(headers),
            timeout=timeout,
            follow_redirects=False,
        )
        if resp.status_code in {301, 302, 303, 307, 308} and "location" in resp.headers:
            next_url = urljoin(current_url, resp.headers["location"])
            current_url = validate_url(next_url)
            if resp.status_code in {301, 302, 303}:
                current_method = "GET"
                current_body = None
            continue
        return resp

    raise httpx.TooManyRedirects(f"Exceeded {max_redirects} redirects")


__all__ = [
    "close_shared_http_client",
    "create_http_client",
    "get_shared_http_client",
    "post_with_ssrf_guard",
]
