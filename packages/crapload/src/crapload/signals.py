"""Async/sync signal dispatcher and built-in framework lifecycle signals."""

from __future__ import annotations

import inspect
import weakref
from collections.abc import Callable
from typing import Any

from crapload.logging import get_logger

_logger = get_logger("signals")

type Receiver = Callable[..., Any]


class Signal[T]:
    """In-process signal dispatcher supporting both sync and async receivers."""

    def __init__(self, name: str = "") -> None:
        self.name = name
        self._receivers: list[Receiver | weakref.ref[Receiver]] = []

    def _resolve_live(self) -> list[Receiver]:
        live: list[Receiver] = []
        active_entries: list[Receiver | weakref.ref[Receiver]] = []
        for entry in self._receivers:
            if isinstance(entry, weakref.ref):
                target = entry()
                if target is not None:
                    live.append(target)
                    active_entries.append(entry)
            else:
                live.append(entry)
                active_entries.append(entry)
        self._receivers = active_entries
        return live

    def connect(self, receiver: Receiver, *, weak: bool = False) -> Receiver:
        """Register a receiver callable, optionally held via a weak reference."""
        for existing in self._resolve_live():
            if existing == receiver:
                return receiver

        if weak:
            ref: weakref.ref[Receiver]
            if inspect.ismethod(receiver):
                ref = weakref.WeakMethod(receiver)
            else:
                ref = weakref.ref(receiver)
            self._receivers.append(ref)
        else:
            self._receivers.append(receiver)
        return receiver

    def disconnect(self, receiver: Receiver) -> bool:
        """Unregister a receiver callable. Returns True if it was connected."""
        kept: list[Receiver | weakref.ref[Receiver]] = []
        removed = False
        for entry in self._receivers:
            target = entry() if isinstance(entry, weakref.ref) else entry
            if target is None:
                continue
            if target == receiver:
                removed = True
                continue
            kept.append(entry)
        self._receivers = kept
        return removed

    async def send(self, sender: T | None = None, **kwargs: Any) -> list[tuple[Receiver, Any]]:
        """Invoke all connected receivers in order, propagating any raised exception."""
        results: list[tuple[Receiver, Any]] = []
        for receiver in self._resolve_live():
            outcome = receiver(sender, **kwargs)
            if inspect.isawaitable(outcome):
                outcome = await outcome
            results.append((receiver, outcome))
        return results

    async def send_robust(
        self,
        sender: T | None = None,
        **kwargs: Any,
    ) -> list[tuple[Receiver, Any | Exception]]:
        """Invoke all receivers, catching and returning exceptions instead of aborting."""
        results: list[tuple[Receiver, Any | Exception]] = []
        for receiver in self._resolve_live():
            try:
                outcome = receiver(sender, **kwargs)
                if inspect.isawaitable(outcome):
                    outcome = await outcome
                results.append((receiver, outcome))
            except Exception as exc:
                _logger.exception(
                    "Signal receiver failed",
                    extra={"signal": self.name or "<unnamed>", "receiver": repr(receiver)},
                )
                results.append((receiver, exc))
        return results

    def clear(self) -> None:
        """Remove all connected receivers."""
        self._receivers.clear()


pre_save: Signal[Any] = Signal(name="pre_save")
post_save: Signal[Any] = Signal(name="post_save")
pre_delete: Signal[Any] = Signal(name="pre_delete")
post_delete: Signal[Any] = Signal(name="post_delete")
user_logged_in: Signal[Any] = Signal(name="user_logged_in")
user_logged_out: Signal[Any] = Signal(name="user_logged_out")
user_login_failed: Signal[Any] = Signal(name="user_login_failed")
request_started: Signal[Any] = Signal(name="request_started")
request_finished: Signal[Any] = Signal(name="request_finished")
