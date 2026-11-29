"""In-process async ChannelHub with Valkey/Redis and Postgres LISTEN/NOTIFY fan-out."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any

from crapload.http.metrics import MetricsRegistry, default_registry
from crapload.http.response import _json_default
from crapload.logging import get_logger
from crapload.utils.ulid import generate_ulid

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.redis import RedisClient

_logger = get_logger("ws")


class ChannelHub:
    """In-process pub/sub hub with optional Valkey/Redis and Postgres LISTEN/NOTIFY bridges."""

    def __init__(self, *, metrics: MetricsRegistry | None = None) -> None:
        self.metrics = metrics if metrics is not None else default_registry
        self._channels: dict[str, set[Any]] = {}
        self._conn_channels: dict[Any, set[str]] = {}
        self._active_conns: set[Any] = set()
        self._explicit_conns: set[Any] = set()
        self._lock = asyncio.Lock()
        self._instance_id = generate_ulid()

        self._redis: RedisClient | None = None
        self._redis_channels: set[str] = set()
        self._redis_pubsub: Any = None
        self._redis_task: asyncio.Task[None] | None = None
        self._pg_tasks: list[asyncio.Task[None]] = []
        self._closed = False

    async def connect(self, conn: Any) -> None:
        """Register an active WebSocket connection and update ``ws_active_connections``."""
        async with self._lock:
            self._explicit_conns.add(conn)
            if conn not in self._active_conns:
                self._active_conns.add(conn)
                self.metrics.inc_gauge("ws_active_connections", 1.0)

    async def disconnect(self, conn: Any) -> list[str]:
        """Unregister a connection, unsubscribe from all channels, and decrement gauge."""
        removed_channels: list[str] = []
        async with self._lock:
            channels = self._conn_channels.pop(conn, None)
            if channels:
                removed_channels = list(channels)
                for channel in channels:
                    subs = self._channels.get(channel)
                    if subs is not None:
                        subs.discard(conn)
                        if not subs:
                            self._channels.pop(channel, None)
            self._explicit_conns.discard(conn)
            if conn in self._active_conns:
                self._active_conns.discard(conn)
                self.metrics.dec_gauge("ws_active_connections", 1.0)
        return removed_channels

    async def subscribe(self, channel: str, conn: Any) -> None:
        """Subscribe ``conn`` to ``channel``."""
        if not channel:
            return
        sync_channel: str | None = None
        use_persistent = False
        async with self._lock:
            self._channels.setdefault(channel, set()).add(conn)
            self._conn_channels.setdefault(conn, set()).add(channel)
            if conn not in self._active_conns:
                self._active_conns.add(conn)
                self.metrics.inc_gauge("ws_active_connections", 1.0)
            if self._redis is not None and channel not in self._redis_channels:
                self._redis_channels.add(channel)
                sync_channel = channel
                use_persistent = self._redis_pubsub is not None

        if sync_channel is not None:
            if use_persistent and self._redis_pubsub is not None:
                with contextlib.suppress(Exception):
                    await self._redis_pubsub.subscribe(sync_channel)
                self._ensure_persistent_redis_loop()
            else:
                self._restart_redis_listener()

    async def unsubscribe(self, channel: str, conn: Any) -> None:
        """Unsubscribe ``conn`` from ``channel``."""
        unsub_remote = False
        async with self._lock:
            subs = self._channels.get(channel)
            if subs is not None:
                subs.discard(conn)
                if not subs:
                    self._channels.pop(channel, None)
                    if self._redis_pubsub is not None and channel in self._redis_channels:
                        self._redis_channels.discard(channel)
                        unsub_remote = True
            channels = self._conn_channels.get(conn)
            if channels is not None:
                channels.discard(channel)
                if not channels:
                    self._conn_channels.pop(conn, None)
                    if conn not in self._explicit_conns and conn in self._active_conns:
                        self._active_conns.discard(conn)
                        self.metrics.dec_gauge("ws_active_connections", 1.0)
        if unsub_remote and self._redis_pubsub is not None:
            with contextlib.suppress(Exception):
                await self._redis_pubsub.unsubscribe(channel)

    async def unsubscribe_all(self, conn: Any) -> list[str]:
        """Unsubscribe ``conn`` from every channel and return the channel names."""
        removed_channels: list[str] = []
        async with self._lock:
            channels = self._conn_channels.pop(conn, None)
            if channels:
                removed_channels = list(channels)
                for channel in channels:
                    subs = self._channels.get(channel)
                    if subs is not None:
                        subs.discard(conn)
                        if not subs:
                            self._channels.pop(channel, None)
            if conn not in self._explicit_conns and conn in self._active_conns:
                self._active_conns.discard(conn)
                self.metrics.dec_gauge("ws_active_connections", 1.0)
        return removed_channels

    def subscribers(self, channel: str) -> list[Any]:
        """Return a snapshot list of connections subscribed to ``channel``."""
        return list(self._channels.get(channel, ()))

    async def _deliver(self, conn: Any, message: dict[str, Any]) -> bool:
        try:
            if hasattr(conn, "send_json"):
                res = conn.send_json(message)
                if inspect.isawaitable(res):
                    await res
                return True
            if isinstance(conn, asyncio.Queue):
                await conn.put(message)
                return True
            if callable(conn):
                res = conn(message)
                if inspect.isawaitable(res):
                    await res
                return True
        except Exception:
            return False
        return False

    async def broadcast(
        self,
        channel: str,
        event: str,
        payload: Any = None,
        *,
        exclude: Any = None,
        extra: dict[str, Any] | None = None,
        _from_bridge: bool = False,
    ) -> int:
        """Broadcast ``event`` and ``payload`` to all subscribers of ``channel``."""
        message: dict[str, Any] = {
            "type": event,
            "channel": channel,
            "payload": payload,
        }
        if extra:
            message.update(extra)

        targets = [c for c in self.subscribers(channel) if c is not exclude]
        delivered = 0
        dead: list[Any] = []
        for conn in targets:
            ok = await self._deliver(conn, message)
            if ok:
                delivered += 1
            else:
                dead.append(conn)

        for conn in dead:
            await self.disconnect(conn)

        if not _from_bridge and self._redis is not None:
            envelope = json.dumps(
                {
                    "_hub_id": self._instance_id,
                    "channel": channel,
                    "event": event,
                    "payload": payload,
                    "extra": extra,
                },
                default=_json_default,
                separators=(",", ":"),
            )
            try:
                await self._redis.publish(channel, envelope)
            except Exception as exc:
                _logger.warning("Redis publish failed on channel %s: %s", channel, exc)

        return delivered

    def _ensure_persistent_redis_loop(self) -> None:
        if self._closed or self._redis_pubsub is None:
            return
        if self._redis_task is not None and not self._redis_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._redis_task = loop.create_task(self._run_persistent_redis_loop())

    async def _run_persistent_redis_loop(self) -> None:
        pubsub = self._redis_pubsub
        if pubsub is None:
            return
        try:
            if self._redis_channels:
                await pubsub.subscribe(*sorted(self._redis_channels))
            async for ch, raw_msg in pubsub.listen():
                if self._closed:
                    break
                await self._handle_bridge_message(ch, raw_msg)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _logger.warning("Persistent Redis pubsub loop ended: %s", exc)

    def _restart_redis_listener(self) -> None:
        if self._closed or self._redis is None or not self._redis_channels:
            return
        if self._redis_pubsub is not None:
            self._ensure_persistent_redis_loop()
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._redis_task is not None and not self._redis_task.done():
            self._redis_task.cancel()
        channels = sorted(self._redis_channels)
        self._redis_task = loop.create_task(self._run_redis_loop(self._redis, channels))

    async def _run_redis_loop(self, redis: RedisClient, channels: Sequence[str]) -> None:
        try:
            async for ch, raw_msg in redis.subscribe(*channels):
                if self._closed:
                    break
                await self._handle_bridge_message(ch, raw_msg)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _logger.warning("Redis subscribe loop ended: %s", exc)

    async def _handle_bridge_message(self, channel: str, raw_msg: str | bytes) -> None:
        text = (
            raw_msg.decode("utf-8", errors="replace")
            if isinstance(raw_msg, bytes)
            else str(raw_msg)
        )
        event = "message"
        payload: Any = text
        extra: dict[str, Any] | None = None
        target_channel = channel

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None

        if isinstance(parsed, dict):
            if parsed.get("_hub_id") == self._instance_id:
                return
            if "event" in parsed or "type" in parsed:
                event = str(parsed.get("event") or parsed.get("type") or "message")
                target_channel = str(parsed.get("channel") or channel)
                payload = parsed.get("payload")
                raw_extra = parsed.get("extra")
                if isinstance(raw_extra, dict):
                    extra = raw_extra
            else:
                payload = parsed

        await self.broadcast(target_channel, event, payload, extra=extra, _from_bridge=True)

    def bind_redis(
        self,
        redis: RedisClient,
        channels: Iterable[str] | str = (),
    ) -> asyncio.Task[None] | None:
        """Bind a ``RedisClient`` for cross-worker pub/sub fan-out."""
        self._redis = redis
        pubsub_factory = getattr(redis, "pubsub", None)
        if callable(pubsub_factory):
            self._redis_pubsub = pubsub_factory()
        if isinstance(channels, str):
            self._redis_channels.add(channels)
        else:
            for ch in channels:
                if ch:
                    self._redis_channels.add(str(ch))
        for ch in self._channels:
            self._redis_channels.add(ch)
        self._restart_redis_listener()
        return self._redis_task

    def bind_postgres(
        self,
        db: DatabasePool,
        channel: str = "crapload_events",
    ) -> asyncio.Task[None]:
        """Bind a ``DatabasePool.listen(channel)`` listener for Postgres NOTIFY fan-out."""
        loop = asyncio.get_running_loop()
        task = loop.create_task(self._run_postgres_loop(db, channel))
        self._pg_tasks.append(task)
        return task

    async def _run_postgres_loop(self, db: DatabasePool, default_channel: str) -> None:
        try:
            async for raw_payload in db.listen(default_channel):
                if self._closed:
                    break
                text = str(raw_payload)
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    parsed = None

                if isinstance(parsed, dict):
                    if isinstance(parsed.get("tags"), list):
                        tags = [str(t) for t in parsed["tags"] if str(t)]
                        for tag in tags:
                            await self.broadcast(
                                tag,
                                "invalidate",
                                {"tags": tags},
                                extra={"tags": tags},
                                _from_bridge=True,
                            )
                        continue
                    target_ch = str(parsed.get("channel") or default_channel)
                    event = str(parsed.get("event") or parsed.get("type") or "notify")
                    data = parsed.get("payload", parsed)
                    await self.broadcast(target_ch, event, data, _from_bridge=True)
                else:
                    await self.broadcast(default_channel, "notify", text, _from_bridge=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _logger.warning("Postgres LISTEN loop on %s ended: %s", default_channel, exc)

    async def close(self) -> None:
        """Stop background Redis and Postgres listener tasks and clear state."""
        self._closed = True
        if self._redis_pubsub is not None:
            with contextlib.suppress(Exception):
                await self._redis_pubsub.close()
            self._redis_pubsub = None
        tasks: list[asyncio.Task[None]] = []
        if self._redis_task is not None and not self._redis_task.done():
            tasks.append(self._redis_task)
        for task in self._pg_tasks:
            if not task.done():
                tasks.append(task)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._redis_task = None
        self._pg_tasks.clear()


_default_hub: ChannelHub | None = None


def get_default_hub() -> ChannelHub:
    """Return the process-wide default ``ChannelHub`` singleton."""
    global _default_hub
    if _default_hub is None:
        _default_hub = ChannelHub()
    return _default_hub


def set_default_hub(hub: ChannelHub | None) -> None:
    """Override the process-wide default ``ChannelHub``."""
    global _default_hub
    _default_hub = hub


__all__ = ["ChannelHub", "get_default_hub", "set_default_hub"]
