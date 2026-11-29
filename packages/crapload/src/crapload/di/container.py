"""DI container, Dependency markers (Depends/Provide), scopes, and lifecycle teardown."""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import AsyncIterator, Iterator
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

from crapload.di.resolver import (
    CircularDependencyError,
    DependencyResolutionError,
    compile_callable,
    resolve_and_call,
)

_VALID_SCOPES = frozenset({"app", "request", "transient"})


class Depends:
    """Marker declaring an injectable callable, generator, or type dependency."""

    def __init__(
        self,
        dependency: Any = None,
        *,
        scope: str = "request",
        use_cache: bool = True,
    ) -> None:
        if scope not in _VALID_SCOPES:
            raise ValueError(
                f"Unsupported DI scope: {scope!r} (expected app, request, or transient)"
            )
        self.dependency = dependency
        self.scope = scope
        self.use_cache = bool(use_cache)

    def __repr__(self) -> str:
        target = getattr(self.dependency, "__name__", repr(self.dependency))
        return f"Depends({target}, scope={self.scope!r})"


class Provide(Depends):
    """Explicit container-lookup marker (usable as ``Provide()`` or ``Annotated[T, Provide]``)."""

    def __init__(self, dependency: Any = None, *, scope: str = "request") -> None:
        super().__init__(dependency, scope=scope, use_cache=scope != "transient")


@dataclass(slots=True)
class _Binding:
    interface: Any
    provider: Any
    scope: str


class _OverrideContext:
    """Context manager usable with both ``with`` and ``async with`` to restore DI overrides."""

    def __init__(
        self,
        container: DIContainer,
        interface: Any,
        provider: Any,
        scope: str = "request",
    ) -> None:
        self._container = container
        self._interface = interface
        self._provider = provider
        self._scope = scope
        self._had_binding = False
        self._prev_binding: _Binding | None = None
        self._had_cached = False
        self._prev_cached: Any = None

    def _apply(self) -> DIContainer:
        self._had_binding = self._interface in self._container._bindings
        self._prev_binding = self._container._bindings.get(self._interface)
        self._had_cached = self._interface in self._container._app_cache
        self._prev_cached = self._container._app_cache.get(self._interface)

        self._container._app_cache.pop(self._interface, None)
        if callable(self._provider):
            self._container.register(self._interface, self._provider, scope=self._scope)
        else:
            self._container.register_instance(self._interface, self._provider)
        return self._container

    def _restore(self) -> None:
        self._container._bindings.pop(self._interface, None)
        if self._had_binding and self._prev_binding is not None:
            self._container._bindings[self._interface] = self._prev_binding
        self._container._app_cache.pop(self._interface, None)
        if self._had_cached:
            self._container._app_cache[self._interface] = self._prev_cached

    def __enter__(self) -> DIContainer:
        return self._apply()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._restore()

    async def __aenter__(self) -> DIContainer:
        return self._apply()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._restore()


class DIContainer:
    """Hierarchical dependency injection container supporting app/request/transient scopes."""

    def __init__(self) -> None:
        self._bindings: dict[Any, _Binding] = {}
        self._app_cache: dict[Any, Any] = {}
        self._app_exit_stack: AsyncExitStack | None = None
        self._known_types_by_name: dict[str, Any] = {}

    def _track_name(self, key: Any) -> None:
        name = getattr(key, "__name__", None)
        if isinstance(name, str) and name:
            self._known_types_by_name[name] = key

    def register(
        self,
        interface: Any,
        provider: Any = None,
        *,
        scope: str = "request",
    ) -> None:
        """Register a class or factory provider for ``interface`` under ``scope``."""
        if scope not in _VALID_SCOPES:
            raise ValueError(f"Unsupported DI scope: {scope!r}")
        resolved_provider = interface if provider is None else provider
        self._bindings[interface] = _Binding(
            interface=interface,
            provider=resolved_provider,
            scope=scope,
        )
        self._app_cache.pop(interface, None)
        self._track_name(interface)
        if isinstance(resolved_provider, type):
            self._track_name(resolved_provider)

    def register_instance(self, interface: Any, instance: Any) -> None:
        """Register an existing singleton instance scoped to the application."""
        self._bindings[interface] = _Binding(
            interface=interface,
            provider=lambda: instance,
            scope="app",
        )
        self._app_cache[interface] = instance
        self._track_name(interface)

    def has_binding(self, interface: Any) -> bool:
        return interface in self._bindings

    def get_binding(self, interface: Any) -> _Binding | None:
        return self._bindings.get(interface)

    def override(
        self,
        interface: Any,
        provider: Any,
        *,
        scope: str = "request",
    ) -> _OverrideContext:
        """Temporarily override ``interface`` inside a ``with`` or ``async with`` block."""
        return _OverrideContext(self, interface, provider, scope=scope)

    async def close_app_scope(self) -> None:
        """Tear down app-scoped generator dependencies and clear transient caches."""
        if self._app_exit_stack is not None:
            stack = self._app_exit_stack
            self._app_exit_stack = None
            await stack.aclose()
        # Keep explicitly registered instances untouched? Clear non-instance dynamic app singletons
        to_clear = [
            key
            for key, binding in self._bindings.items()
            if binding.scope == "app" and getattr(binding.provider, "__name__", "") != "<lambda>"
        ]
        for key in to_clear:
            self._app_cache.pop(key, None)

    async def _invoke_provider_with_stack(
        self,
        provider: Any,
        *,
        request: Any,
        app: Any,
        request_cache: dict[Any, Any],
        exit_stack: AsyncExitStack,
        resolution_stack: tuple[Any, ...],
        extra_kwargs: dict[str, Any] | None = None,
    ) -> Any:
        if inspect.isasyncgenfunction(provider):
            compiled = compile_callable(provider, known_types=self._known_types_by_name)
            kwargs = await compiled.resolve_kwargs(
                container=self,
                request=request,
                app=app,
                request_cache=request_cache,
                exit_stack=exit_stack,
                resolution_stack=resolution_stack,
                extra_kwargs=extra_kwargs,
            )
            agen = provider(**kwargs)
            return await exit_stack.enter_async_context(_AsyncGeneratorCM(agen))

        if inspect.isgeneratorfunction(provider):
            compiled = compile_callable(provider, known_types=self._known_types_by_name)
            kwargs = await compiled.resolve_kwargs(
                container=self,
                request=request,
                app=app,
                request_cache=request_cache,
                exit_stack=exit_stack,
                resolution_stack=resolution_stack,
                extra_kwargs=extra_kwargs,
            )
            gen = provider(**kwargs)
            return exit_stack.enter_context(_SyncGeneratorCM(gen))

        if isinstance(provider, type):
            if inspect.isabstract(provider):
                raise DependencyResolutionError(
                    f"Cannot instantiate abstract class {provider.__name__} without a registered provider"
                )
            init_fn = provider.__init__
            if init_fn is object.__init__:
                return provider()
            compiled = compile_callable(
                init_fn,
                skip_self=True,
                owner_type=provider,
                known_types=self._known_types_by_name,
            )
            kwargs = await compiled.resolve_kwargs(
                container=self,
                request=request,
                app=app,
                request_cache=request_cache,
                exit_stack=exit_stack,
                resolution_stack=resolution_stack,
                extra_kwargs=extra_kwargs,
            )
            return provider(**kwargs)

        return await resolve_and_call(
            provider,
            container=self,
            request=request,
            app=app,
            request_cache=request_cache,
            exit_stack=exit_stack,
            resolution_stack=resolution_stack,
            extra_kwargs=extra_kwargs,
        )

    async def resolve(
        self,
        target: Any,
        *,
        scope: str | None = None,
        use_cache: bool = True,
        request: Any = None,
        app: Any = None,
        request_cache: dict[Any, Any] | None = None,
        exit_stack: AsyncExitStack | None = None,
        resolution_stack: tuple[Any, ...] = (),
    ) -> Any:
        """Resolve a class, registered interface, or provider callable with cycle detection."""
        if target in resolution_stack:
            cycle = " -> ".join(
                getattr(item, "__name__", repr(item)) for item in (*resolution_stack, target)
            )
            raise CircularDependencyError(f"Circular dependency detected: {cycle}")

        binding = self._bindings.get(target)
        effective_scope = scope or (binding.scope if binding is not None else "request")
        provider = binding.provider if binding is not None else target

        if use_cache and effective_scope == "app" and target in self._app_cache:
            return self._app_cache[target]

        local_req_cache = request_cache if request_cache is not None else {}
        if use_cache and effective_scope == "request" and target in local_req_cache:
            return local_req_cache[target]

        next_stack = (*resolution_stack, target)
        active_exit = exit_stack
        owns_stack = False
        if effective_scope == "app":
            if self._app_exit_stack is None:
                self._app_exit_stack = AsyncExitStack()
            active_exit = self._app_exit_stack
        elif active_exit is None:
            active_exit = AsyncExitStack()
            owns_stack = True

        try:
            instance = await self._invoke_provider_with_stack(
                provider,
                request=request,
                app=app,
                request_cache=local_req_cache,
                exit_stack=active_exit,
                resolution_stack=next_stack,
            )
            if use_cache:
                if effective_scope == "app":
                    self._app_cache[target] = instance
                elif effective_scope == "request":
                    local_req_cache[target] = instance
            return instance
        finally:
            if owns_stack and active_exit is not None:
                await active_exit.aclose()


class _SyncGeneratorCM:
    """Synchronous context manager wrapping a sync generator yielding 1 dependency."""

    def __init__(self, gen: Iterator[Any]) -> None:
        self._gen = gen

    def __enter__(self) -> Any:
        try:
            return next(self._gen)
        except StopIteration as exc:
            raise DependencyResolutionError("Generator dependency did not yield a value") from exc

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if exc_type is not None and hasattr(self._gen, "throw"):
            try:
                self._gen.throw(exc_type, exc, tb)
            except StopIteration:
                return False
            except Exception as thrown:
                if thrown is exc:
                    return False
                raise
            finally:
                if hasattr(self._gen, "close"):
                    self._gen.close()
            return False
        with contextlib.suppress(StopIteration):
            next(self._gen)
        if hasattr(self._gen, "close"):
            self._gen.close()
        return False


class _AsyncGeneratorCM:
    """Minimal async context manager wrapping an async generator yielding 1 dependency."""

    def __init__(self, agen: AsyncIterator[Any]) -> None:
        self._agen = agen

    async def __aenter__(self) -> Any:
        try:
            return await anext(self._agen)
        except StopAsyncIteration as exc:
            raise DependencyResolutionError(
                "Async generator dependency did not yield a value"
            ) from exc

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if exc_type is not None and hasattr(self._agen, "athrow"):
            try:
                await self._agen.athrow(exc_type, exc, tb)
            except StopAsyncIteration:
                return False
            except Exception as thrown:
                if thrown is exc:
                    return False
                raise
            finally:
                if hasattr(self._agen, "aclose"):
                    await self._agen.aclose()
            return False
        with contextlib.suppress(StopAsyncIteration):
            await anext(self._agen)
        if hasattr(self._agen, "aclose"):
            await self._agen.aclose()
        return False


__all__ = [
    "CircularDependencyError",
    "DIContainer",
    "DependencyResolutionError",
    "Depends",
    "Provide",
]
