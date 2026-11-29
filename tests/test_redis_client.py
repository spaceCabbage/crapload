"""Unit and local-socket integration tests for crapload.redis."""

from __future__ import annotations

import asyncio
import contextlib
import math
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest

from crapload.redis import RedisClient, RedisError, encode_command, read_resp


def _make_reader(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


def test_encode_command() -> None:
    assert encode_command("PING") == b"*1\r\n$4\r\nPING\r\n"
    assert (
        encode_command("SET", "k", 42, True, b"\x00\x01")
        == b"*5\r\n$3\r\nSET\r\n$1\r\nk\r\n$2\r\n42\r\n$1\r\n1\r\n$2\r\n\x00\x01\r\n"
    )
    with pytest.raises(ValueError, match="at least one argument"):
        encode_command()


async def test_read_resp_resp2_and_resp3_types() -> None:
    assert await read_resp(_make_reader(b"+OK\r\n")) == "OK"

    with pytest.raises(RedisError, match="ERR unknown"):
        await read_resp(_make_reader(b"-ERR unknown\r\n"))

    assert await read_resp(_make_reader(b":42\r\n")) == 42
    assert await read_resp(_make_reader(b"$3\r\nfoo\r\n")) == "foo"
    assert await read_resp(_make_reader(b"$3\r\nfoo\r\n"), decode=False) == b"foo"
    assert await read_resp(_make_reader(b"$-1\r\n")) is None

    arr = await read_resp(_make_reader(b"*2\r\n$3\r\nfoo\r\n$3\r\nbar\r\n"))
    assert arr == ["foo", "bar"]
    assert await read_resp(_make_reader(b"*-1\r\n")) is None

    # RESP3 types
    assert await read_resp(_make_reader(b"_\r\n")) is None
    assert await read_resp(_make_reader(b"#t\r\n")) is True
    assert await read_resp(_make_reader(b"#f\r\n")) is False
    assert await read_resp(_make_reader(b",3.14\r\n")) == pytest.approx(3.14)
    assert await read_resp(_make_reader(b",inf\r\n")) == math.inf
    assert await read_resp(_make_reader(b",-inf\r\n")) == -math.inf
    assert math.isnan(await read_resp(_make_reader(b",nan\r\n")))

    resp_map = await read_resp(_make_reader(b"%1\r\n+a\r\n:1\r\n"))
    assert resp_map == {"a": 1}

    resp_set = await read_resp(_make_reader(b"~2\r\n+x\r\n+y\r\n"))
    assert resp_set == {"x", "y"}

    resp_push = await read_resp(_make_reader(b">2\r\n+message\r\n$5\r\nhello\r\n"))
    assert resp_push == ["message", "hello"]

    with pytest.raises(RedisError, match="blob err"):
        await read_resp(_make_reader(b"!8\r\nblob err\r\n"))

    assert await read_resp(_make_reader(b"=9\r\ntxt:hello\r\n")) == "hello"


@dataclass(slots=True)
class _SimpleStr:
    value: str


def _encode_resp(value: Any) -> bytes:
    if value is None:
        return b"$-1\r\n"
    if isinstance(value, _SimpleStr):
        return f"+{value.value}\r\n".encode()
    if isinstance(value, bool):
        return b"#t\r\n" if value else b"#f\r\n"
    if isinstance(value, int):
        return f":{value}\r\n".encode("ascii")
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return f"${len(raw)}\r\n".encode("ascii") + raw + b"\r\n"
    if isinstance(value, list):
        parts = [f"*{len(value)}\r\n".encode("ascii")]
        parts.extend(_encode_resp(item) for item in value)
        return b"".join(parts)
    raise TypeError(f"Unsupported mock RESP value: {value!r}")


class _MockRedisServer:
    """Minimal in-process RESP2 server for testing RedisClient over TCP."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.zsets: dict[str, list[tuple[float, str]]] = {}
        self.subscribers: dict[str, list[asyncio.StreamWriter]] = {}
        self.server: asyncio.AbstractServer | None = None
        self.port: int = 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        sock = self.server.sockets[0]
        self.port = int(sock.getsockname()[1])

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        subscribed_channels: list[str] = []
        try:
            while True:
                try:
                    frame = await read_resp(reader, decode=True)
                except (ConnectionError, asyncio.IncompleteReadError):
                    break

                if not isinstance(frame, list) or not frame:
                    writer.write(b"-ERR invalid command\r\n")
                    await writer.drain()
                    continue

                cmd = str(frame[0]).upper()
                args = frame[1:]

                if cmd == "SUBSCRIBE":
                    for idx, ch in enumerate(args, start=1):
                        ch_str = str(ch)
                        subscribed_channels.append(ch_str)
                        self.subscribers.setdefault(ch_str, []).append(writer)
                        writer.write(_encode_resp(["subscribe", ch_str, idx]))
                    await writer.drain()
                    continue

                response = self._dispatch(cmd, args)
                writer.write(_encode_resp(response))
                await writer.drain()
        finally:
            for ch in subscribed_channels:
                writers = self.subscribers.get(ch, [])
                if writer in writers:
                    writers.remove(writer)
            if not writer.is_closing():
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()

    def _dispatch(self, cmd: str, args: list[Any]) -> Any:
        if cmd == "PING":
            return _SimpleStr("PONG")

        if cmd == "GET":
            return self.kv.get(str(args[0]))

        if cmd == "SET":
            key = str(args[0])
            val = str(args[1])
            opts = [str(a).upper() for a in args[2:]]
            if "NX" in opts and key in self.kv:
                return None
            self.kv[key] = val
            if "EX" in opts:
                idx = opts.index("EX")
                self.ttls[key] = int(opts[idx + 1])
            elif "PX" in opts:
                idx = opts.index("PX")
                self.ttls[key] = max(1, int(opts[idx + 1]) // 1000)
            return _SimpleStr("OK")

        if cmd == "DEL":
            deleted = 0
            for k in args:
                key = str(k)
                existed = key in self.kv or key in self.hashes or key in self.zsets
                self.kv.pop(key, None)
                self.ttls.pop(key, None)
                self.hashes.pop(key, None)
                self.zsets.pop(key, None)
                if existed:
                    deleted += 1
            return deleted

        if cmd in {"INCR", "INCRBY"}:
            key = str(args[0])
            delta = int(args[1]) if cmd == "INCRBY" else 1
            cur = int(self.kv.get(key, "0")) + delta
            self.kv[key] = str(cur)
            return cur

        if cmd == "EXPIRE":
            key = str(args[0])
            seconds = int(args[1])
            if key in self.kv or key in self.hashes or key in self.zsets:
                self.ttls[key] = seconds
                return 1
            return 0

        if cmd == "TTL":
            key = str(args[0])
            if key not in self.kv and key not in self.hashes and key not in self.zsets:
                return -2
            return self.ttls.get(key, -1)

        if cmd == "HSET":
            key = str(args[0])
            bucket = self.hashes.setdefault(key, {})
            added = 0
            for i in range(1, len(args), 2):
                f = str(args[i])
                v = str(args[i + 1])
                if f not in bucket:
                    added += 1
                bucket[f] = v
            return added

        if cmd == "HGET":
            return self.hashes.get(str(args[0]), {}).get(str(args[1]))

        if cmd == "HGETALL":
            bucket = self.hashes.get(str(args[0]), {})
            flat: list[str] = []
            for k, v in bucket.items():
                flat.extend([k, v])
            return flat

        if cmd == "PUBLISH":
            ch = str(args[0])
            msg = str(args[1])
            writers = list(self.subscribers.get(ch, []))
            frame = _encode_resp(["message", ch, msg])
            for sub_writer in writers:
                if not sub_writer.is_closing():
                    sub_writer.write(frame)
            return len(writers)

        if cmd == "ZREMRANGEBYSCORE":
            key = str(args[0])
            raw_min = str(args[1])
            max_score = float(args[2])
            min_score = -math.inf if raw_min == "-inf" else float(raw_min)
            items = self.zsets.get(key, [])
            kept = [
                (score, member)
                for score, member in items
                if not (min_score <= score <= max_score)
            ]
            removed = len(items) - len(kept)
            self.zsets[key] = kept
            return removed

        if cmd == "ZADD":
            key = str(args[0])
            score = float(args[1])
            member = str(args[2])
            items = [item for item in self.zsets.setdefault(key, []) if item[1] != member]
            items.append((score, member))
            self.zsets[key] = items
            return 1

        if cmd == "ZCARD":
            return len(self.zsets.get(str(args[0]), []))

        return _SimpleStr("OK")


@pytest.fixture
async def mock_redis() -> AsyncIterator[tuple[_MockRedisServer, RedisClient]]:
    server = _MockRedisServer()
    await server.start()
    client = RedisClient(f"redis://127.0.0.1:{server.port}/0", max_connections=4, timeout=2.0)
    try:
        yield server, client
    finally:
        await client.close()
        await server.stop()


async def test_redis_client_kv_hash_and_ttl(
    mock_redis: tuple[_MockRedisServer, RedisClient],
) -> None:
    _, client = mock_redis

    assert await client.ping() is True
    assert await client.get("missing") is None

    assert await client.set("greeting", "hello", ex=30) is True
    assert await client.get("greeting") == "hello"
    assert await client.ttl("greeting") == 30

    assert await client.set("greeting", "new", nx=True) is False
    assert await client.get("greeting") == "hello"

    assert await client.expire("greeting", 120) is True
    assert await client.ttl("greeting") == 120

    assert await client.incr("counter") == 1
    assert await client.incr("counter", 4) == 5
    assert await client.delete("greeting", "counter") == 2
    assert await client.get("greeting") is None

    assert await client.hset("user:1", {"name": "Alice", "role": "admin"}) == 2
    assert await client.hset("user:1", "name", "Alicia") == 0
    assert await client.hget("user:1", "name") == "Alicia"
    assert await client.hgetall("user:1") == {"name": "Alicia", "role": "admin"}


async def test_redis_client_pubsub(
    mock_redis: tuple[_MockRedisServer, RedisClient],
) -> None:
    server, client = mock_redis
    received: list[tuple[str, str]] = []
    subscribed_ready = asyncio.Event()

    async def consumer() -> None:
        async for ch, msg in client.subscribe("events"):
            received.append((ch, msg))
            if len(received) >= 2:
                break

    task = asyncio.create_task(consumer())

    # Wait briefly until mock server registers the subscriber
    for _ in range(50):
        if server.subscribers.get("events"):
            subscribed_ready.set()
            break
        await asyncio.sleep(0.01)
    assert subscribed_ready.is_set()

    assert await client.publish("events", "first") == 1
    assert await client.publish("events", "second") == 1

    await asyncio.wait_for(task, timeout=2.0)
    assert received == [("events", "first"), ("events", "second")]


async def test_redis_client_rate_limit(
    mock_redis: tuple[_MockRedisServer, RedisClient],
) -> None:
    _, client = mock_redis

    r1 = await client.rate_limit("rl:ip:1.2.3.4", limit=2, window_seconds=60)
    assert r1.allowed is True
    assert r1.remaining == 1
    assert r1.limit == 2

    r2 = await client.rate_limit("rl:ip:1.2.3.4", limit=2, window_seconds=60)
    assert r2.allowed is True
    assert r2.remaining == 0

    r3 = await client.rate_limit("rl:ip:1.2.3.4", limit=2, window_seconds=60)
    assert r3.allowed is False
    assert r3.remaining == 0
    assert r3.reset_after == 60.0
