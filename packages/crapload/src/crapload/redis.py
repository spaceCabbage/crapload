"""Pure-Python async RESP2/RESP3 client for Valkey 8 and Redis 7."""

from __future__ import annotations

import asyncio
import contextlib
import math
import secrets
import ssl
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlparse


class RedisError(Exception):
    """Error returned by a Redis/Valkey server or RESP protocol violation."""


@dataclass(slots=True, frozen=True)
class RateLimitResult:
    """Result of a sliding-window rate limit check."""

    allowed: bool
    remaining: int
    reset_after: float
    limit: int


def encode_command(*args: Any) -> bytes:
    """Encode a Redis command and its arguments as a RESP2 array of bulk strings."""
    if not args:
        raise ValueError("Redis command requires at least one argument")
    parts: list[bytes] = [f"*{len(args)}\r\n".encode("ascii")]
    for arg in args:
        if isinstance(arg, bytes):
            raw = arg
        elif isinstance(arg, bytearray | memoryview):
            raw = bytes(arg)
        elif isinstance(arg, bool):
            raw = b"1" if arg else b"0"
        else:
            raw = str(arg).encode("utf-8")
        parts.append(f"${len(raw)}\r\n".encode("ascii"))
        parts.append(raw)
        parts.append(b"\r\n")
    return b"".join(parts)


async def read_resp(reader: asyncio.StreamReader, *, decode: bool = True) -> Any:
    """Read and parse a single RESP2 or RESP3 frame from an asyncio StreamReader."""
    line = await reader.readline()
    if not line:
        raise ConnectionError("Redis connection closed unexpectedly")

    payload = line[:-2] if line.endswith(b"\r\n") else line.rstrip(b"\r\n")

    if not payload:
        raise RedisError("Malformed empty RESP frame")

    prefix = chr(payload[0])
    rest = payload[1:]

    if prefix == "+":
        return rest.decode("utf-8", errors="replace")

    if prefix == "-":
        raise RedisError(rest.decode("utf-8", errors="replace"))

    if prefix == ":":
        return int(rest)

    if prefix == "$":
        length = int(rest)
        if length == -1:
            return None
        data = await reader.readexactly(length)
        await reader.readexactly(2)
        if not decode:
            return data
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data

    if prefix == "*":
        count = int(rest)
        if count == -1:
            return None
        return [await read_resp(reader, decode=decode) for _ in range(count)]

    # RESP3 types
    if prefix == "_":
        return None

    if prefix == "#":
        if rest == b"t":
            return True
        if rest == b"f":
            return False
        raise RedisError(f"Invalid RESP3 boolean frame: {rest!r}")

    if prefix == ",":
        val = rest.decode("ascii").lower()
        if val == "inf":
            return math.inf
        if val == "-inf":
            return -math.inf
        if val == "nan":
            return math.nan
        return float(val)

    if prefix == "%":
        pairs = int(rest)
        result: dict[Any, Any] = {}
        for _ in range(pairs):
            k = await read_resp(reader, decode=decode)
            v = await read_resp(reader, decode=decode)
            result[k] = v
        return result

    if prefix == "~":
        count = int(rest)
        items = [await read_resp(reader, decode=decode) for _ in range(count)]
        try:
            return set(items)
        except TypeError:
            return items

    if prefix == ">":
        count = int(rest)
        return [await read_resp(reader, decode=decode) for _ in range(count)]

    if prefix == "!":
        length = int(rest)
        data = await reader.readexactly(length)
        await reader.readexactly(2)
        raise RedisError(data.decode("utf-8", errors="replace"))

    if prefix == "=":
        length = int(rest)
        data = await reader.readexactly(length)
        await reader.readexactly(2)
        text = data.decode("utf-8", errors="replace")
        if len(text) >= 4 and text[3] == ":":
            return text[4:]
        return text

    raise RedisError(f"Unsupported RESP prefix: {prefix!r}")


@dataclass(slots=True)
class _RedisConn:
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter

    @property
    def is_closing(self) -> bool:
        return self.writer.is_closing()

    async def close(self) -> None:
        if not self.writer.is_closing():
            self.writer.close()
            with contextlib.suppress(Exception):
                await self.writer.wait_closed()


class RedisClient:
    """Async pooled RESP2/RESP3 client over asyncio.open_connection."""

    def __init__(
        self,
        url: str = "redis://localhost:6379/0",
        *,
        max_connections: int = 10,
        timeout: float = 5.0,
        decode_responses: bool = True,
    ) -> None:
        if max_connections < 1:
            raise ValueError("max_connections must be >= 1")
        parsed = urlparse(url)
        if parsed.scheme not in ("redis", "rediss"):
            raise ValueError(f"Unsupported Redis URL scheme: {parsed.scheme!r}")

        self._url = url
        self._host = parsed.hostname or "localhost"
        self._port = parsed.port or 6379
        self._use_tls = parsed.scheme == "rediss"
        self._username = unquote(parsed.username) if parsed.username else None
        self._password = unquote(parsed.password) if parsed.password else None
        path_db = parsed.path.lstrip("/")
        self._db = int(path_db) if path_db else 0
        self._max_connections = max_connections
        self._timeout = timeout
        self._decode = decode_responses
        self._pool: asyncio.Queue[_RedisConn] = asyncio.Queue(maxsize=max_connections)
        self._semaphore = asyncio.Semaphore(max_connections)
        self._closed = False

    async def _open_connection(self) -> _RedisConn:
        ssl_ctx = ssl.create_default_context() if self._use_tls else None
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self._host, self._port, ssl=ssl_ctx),
            timeout=self._timeout,
        )
        conn = _RedisConn(reader=reader, writer=writer)
        try:
            if self._password is not None:
                if self._username:
                    await self._send_on_conn(conn, "AUTH", self._username, self._password)
                else:
                    await self._send_on_conn(conn, "AUTH", self._password)
            if self._db != 0:
                await self._send_on_conn(conn, "SELECT", self._db)
        except Exception:
            await conn.close()
            raise
        return conn

    async def _send_on_conn(self, conn: _RedisConn, *args: Any) -> Any:
        conn.writer.write(encode_command(*args))
        await conn.writer.drain()
        return await asyncio.wait_for(
            read_resp(conn.reader, decode=self._decode),
            timeout=self._timeout,
        )

    async def _acquire(self) -> _RedisConn:
        if self._closed:
            raise RuntimeError("RedisClient is closed")
        await self._semaphore.acquire()
        try:
            while not self._pool.empty():
                try:
                    candidate = self._pool.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if candidate.is_closing:
                    await candidate.close()
                    continue
                return candidate
            return await self._open_connection()
        except Exception:
            self._semaphore.release()
            raise

    async def _release(self, conn: _RedisConn, *, discard: bool = False) -> None:
        try:
            if discard or self._closed or conn.is_closing:
                await conn.close()
            else:
                try:
                    self._pool.put_nowait(conn)
                except asyncio.QueueFull:
                    await conn.close()
        finally:
            self._semaphore.release()

    async def close(self) -> None:
        """Close all pooled connections."""
        self._closed = True
        while not self._pool.empty():
            try:
                conn = self._pool.get_nowait()
            except asyncio.QueueEmpty:
                break
            await conn.close()

    async def execute(self, *args: Any) -> Any:
        """Execute an arbitrary Redis command on a pooled connection."""
        conn = await self._acquire()
        discard = False
        try:
            return await self._send_on_conn(conn, *args)
        except (ConnectionError, TimeoutError, asyncio.IncompleteReadError, OSError):
            discard = True
            raise
        finally:
            await self._release(conn, discard=discard)

    async def _pipeline(self, commands: list[tuple[Any, ...]]) -> list[Any]:
        """Send multiple commands in one round-trip on a single pooled connection."""
        conn = await self._acquire()
        discard = False
        try:
            payload = b"".join(encode_command(*cmd) for cmd in commands)
            conn.writer.write(payload)
            await conn.writer.drain()
            results: list[Any] = []
            first_error: Exception | None = None
            for _ in commands:
                try:
                    res = await asyncio.wait_for(
                        read_resp(conn.reader, decode=self._decode),
                        timeout=self._timeout,
                    )
                    results.append(res)
                except RedisError as exc:
                    if first_error is None:
                        first_error = exc
                    results.append(exc)
            if first_error is not None:
                raise first_error
            return results
        except (ConnectionError, TimeoutError, asyncio.IncompleteReadError, OSError):
            discard = True
            raise
        finally:
            await self._release(conn, discard=discard)

    async def ping(self) -> bool:
        """Check Redis/Valkey server health."""
        try:
            res = await self.execute("PING")
            return res == "PONG" or res is True
        except Exception:
            return False

    async def get(self, key: str) -> str | bytes | None:
        return await self.execute("GET", key)

    async def set(
        self,
        key: str,
        value: Any,
        *,
        ex: int | None = None,
        px: int | None = None,
        nx: bool = False,
    ) -> bool:
        cmd: list[Any] = ["SET", key, value]
        if ex is not None:
            cmd.extend(["EX", ex])
        if px is not None:
            cmd.extend(["PX", px])
        if nx:
            cmd.append("NX")
        res = await self.execute(*cmd)
        return res == "OK" or res is True

    async def delete(self, *keys: str) -> int:
        if not keys:
            return 0
        return int(await self.execute("DEL", *keys))

    async def incr(self, key: str, amount: int = 1) -> int:
        if amount == 1:
            return int(await self.execute("INCR", key))
        return int(await self.execute("INCRBY", key, amount))

    async def expire(self, key: str, seconds: int) -> bool:
        return bool(await self.execute("EXPIRE", key, seconds))

    async def ttl(self, key: str) -> int:
        return int(await self.execute("TTL", key))

    async def hget(self, key: str, field: str) -> str | bytes | None:
        return await self.execute("HGET", key, field)

    async def hset(
        self,
        key: str,
        mapping_or_field: Mapping[str, Any] | str,
        value: Any = None,
    ) -> int:
        if isinstance(mapping_or_field, Mapping):
            if not mapping_or_field:
                return 0
            args: list[Any] = ["HSET", key]
            for field_name, field_val in mapping_or_field.items():
                args.extend([field_name, field_val])
            return int(await self.execute(*args))
        return int(await self.execute("HSET", key, mapping_or_field, value))

    async def hdel(self, key: str, *fields: str) -> int:
        if not fields:
            return 0
        return int(await self.execute("HDEL", key, *fields))

    async def hgetall(self, key: str) -> dict[str, str]:
        res = await self.execute("HGETALL", key)
        if not res:
            return {}
        if isinstance(res, dict):
            return {str(k): str(v) for k, v in res.items()}
        if isinstance(res, list):
            out: dict[str, str] = {}
            for i in range(0, len(res) - 1, 2):
                out[str(res[i])] = str(res[i + 1])
            return out
        return {}

    async def publish(self, channel: str, message: str | bytes) -> int:
        return int(await self.execute("PUBLISH", channel, message))

    async def subscribe(self, *channels: str) -> AsyncIterator[tuple[str, str]]:
        """Subscribe to channels on a dedicated connection and yield (channel, message)."""
        if not channels:
            return
        conn = await self._open_connection()
        try:
            conn.writer.write(encode_command("SUBSCRIBE", *channels))
            await conn.writer.drain()
            while True:
                frame = await read_resp(conn.reader, decode=self._decode)
                if isinstance(frame, list) and len(frame) >= 3:
                    kind = frame[0]
                    if kind == "message":
                        yield (str(frame[1]), str(frame[2]))
                    elif kind == "pmessage" and len(frame) >= 4:
                        yield (str(frame[2]), str(frame[3]))
        finally:
            await conn.close()

    def pubsub(self) -> RedisPubSub:
        """Create a persistent, incrementally-updatable ``RedisPubSub`` listener."""
        return RedisPubSub(self)

    async def rate_limit(
        self,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitResult:
        """Sliding-window rate limiter backed by a Redis sorted set."""
        if limit < 0:
            raise ValueError("limit must be >= 0")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")

        now = time.time()
        window_start = now - window_seconds
        member = f"{now:.6f}:{secrets.token_hex(6)}"

        results = await self._pipeline(
            [
                ("ZREMRANGEBYSCORE", key, "-inf", window_start),
                ("ZADD", key, now, member),
                ("ZCARD", key),
                ("EXPIRE", key, window_seconds),
            ]
        )
        count = int(results[2])
        allowed = count <= limit
        remaining = max(0, limit - count)
        return RateLimitResult(
            allowed=allowed,
            remaining=remaining,
            reset_after=float(window_seconds),
            limit=limit,
        )


class RedisPubSub:
    """Persistent Valkey/Redis pub/sub session supporting incremental SUBSCRIBE/UNSUBSCRIBE."""

    def __init__(self, client: RedisClient, *, reconnect_delay: float = 0.25) -> None:
        self._client = client
        self._reconnect_delay = float(reconnect_delay)
        self._conn: _RedisConn | None = None
        self._channels: set[str] = set()
        self._patterns: set[str] = set()
        self._closed = False
        self._lock = asyncio.Lock()

    async def _ensure_conn(self) -> _RedisConn:
        if self._closed:
            raise RuntimeError("RedisPubSub is closed")
        if self._conn is None or self._conn.is_closing:
            self._conn = await self._client._open_connection()
            if self._channels:
                self._conn.writer.write(encode_command("SUBSCRIBE", *sorted(self._channels)))
            if self._patterns:
                self._conn.writer.write(encode_command("PSUBSCRIBE", *sorted(self._patterns)))
            if self._channels or self._patterns:
                await self._conn.writer.drain()
        return self._conn

    async def subscribe(self, *channels: str) -> None:
        """Incrementally subscribe to additional channels on the persistent socket."""
        added = [str(ch) for ch in channels if ch and str(ch) not in self._channels]
        if not added:
            return
        async with self._lock:
            self._channels.update(added)
            if self._conn is not None and not self._conn.is_closing:
                self._conn.writer.write(encode_command("SUBSCRIBE", *added))
                await self._conn.writer.drain()

    async def unsubscribe(self, *channels: str) -> None:
        """Incrementally unsubscribe from channels on the persistent socket."""
        removed = [str(ch) for ch in channels if str(ch) in self._channels]
        if not removed:
            return
        async with self._lock:
            self._channels.difference_update(removed)
            if self._conn is not None and not self._conn.is_closing:
                self._conn.writer.write(encode_command("UNSUBSCRIBE", *removed))
                await self._conn.writer.drain()

    async def psubscribe(self, *patterns: str) -> None:
        """Incrementally subscribe to pattern channels on the persistent socket."""
        added = [str(pat) for pat in patterns if pat and str(pat) not in self._patterns]
        if not added:
            return
        async with self._lock:
            self._patterns.update(added)
            if self._conn is not None and not self._conn.is_closing:
                self._conn.writer.write(encode_command("PSUBSCRIBE", *added))
                await self._conn.writer.drain()

    async def listen(self) -> AsyncIterator[tuple[str, str]]:
        """Yield ``(channel, payload)`` continuously without tearing down on new subscriptions."""
        while not self._closed:
            if not self._channels and not self._patterns:
                await asyncio.sleep(0.05)
                continue
            try:
                async with self._lock:
                    conn = await self._ensure_conn()
                while not self._closed:
                    frame = await read_resp(conn.reader, decode=self._client._decode)
                    if isinstance(frame, list) and len(frame) >= 3:
                        kind = frame[0]
                        if kind == "message":
                            yield (str(frame[1]), str(frame[2]))
                        elif kind == "pmessage" and len(frame) >= 4:
                            yield (str(frame[2]), str(frame[3]))
            except asyncio.CancelledError:
                raise
            except Exception:
                if self._conn is not None:
                    await self._conn.close()
                    self._conn = None
                if self._closed:
                    break
                await asyncio.sleep(self._reconnect_delay)

    async def close(self) -> None:
        """Close the persistent pub/sub connection."""
        self._closed = True
        if self._conn is not None:
            await self._conn.close()
            self._conn = None


__all__ = [
    "RateLimitResult",
    "RedisClient",
    "RedisError",
    "RedisPubSub",
    "encode_command",
    "read_resp",
]
