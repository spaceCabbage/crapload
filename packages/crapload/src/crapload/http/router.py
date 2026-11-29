"""Explicit Django-style URL routing with typed path converters and introspection."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from crapload.http.exceptions import MethodNotAllowedError, NotFoundError

_DEFAULT_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
_PARAM_RE = re.compile(
    r"<(?:(?P<converter>[a-zA-Z_][a-zA-Z0-9_]*):)?(?P<name>[a-zA-Z_][a-zA-Z0-9_]*)>"
)

_CONVERTERS: dict[str, tuple[str, Callable[[str], Any]]] = {
    "str": (r"[^/]+", str),
    "int": (r"[0-9]+", int),
    "ulid": (r"[0-9A-HJKMNP-TV-Za-hjkmnp-tv-z]{26}", str),
    "path": (r".+", str),
}


def _normalize_pattern(pattern: str) -> str:
    if not pattern:
        return "/"
    return pattern if pattern.startswith("/") else f"/{pattern}"


def _compile_pattern(
    pattern: str,
) -> tuple[re.Pattern[str], dict[str, Callable[[str], Any]], dict[str, re.Pattern[str]]]:
    normalized = _normalize_pattern(pattern)
    regex_parts: list[str] = ["^"]
    converters: dict[str, Callable[[str], Any]] = {}
    param_validators: dict[str, re.Pattern[str]] = {}

    last_idx = 0
    for match in _PARAM_RE.finditer(normalized):
        start, end = match.span()
        if start > last_idx:
            regex_parts.append(re.escape(normalized[last_idx:start]))

        conv_name = match.group("converter") or "str"
        param_name = match.group("name")
        if conv_name not in _CONVERTERS:
            raise ValueError(f"Unknown route parameter converter {conv_name!r} in {pattern!r}")
        if param_name in converters:
            raise ValueError(f"Duplicate route parameter {param_name!r} in {pattern!r}")

        conv_regex, conv_fn = _CONVERTERS[conv_name]
        regex_parts.append(f"(?P<{param_name}>{conv_regex})")
        converters[param_name] = conv_fn
        param_validators[param_name] = re.compile(f"^{conv_regex}$")
        last_idx = end

    if last_idx < len(normalized):
        regex_parts.append(re.escape(normalized[last_idx:]))
    regex_parts.append("$")
    return re.compile("".join(regex_parts)), converters, param_validators


def _handler_qualname(handler: Callable[..., Any]) -> str:
    view_cls = getattr(handler, "view_class", None)
    if view_cls is not None:
        return f"{view_cls.__module__}.{view_cls.__qualname__}"
    mod = getattr(handler, "__module__", "")
    qual = getattr(handler, "__qualname__", getattr(handler, "__name__", repr(handler)))
    return f"{mod}.{qual}" if mod else qual


@dataclass(slots=True)
class Route:
    """Single compiled URL route entry."""

    pattern: str
    handler: Callable[..., Any]
    name: str | None
    methods: frozenset[str]
    regex: re.Pattern[str]
    converters: dict[str, Callable[[str], Any]]
    param_validators: dict[str, re.Pattern[str]]

    def match_path(self, req_path: str) -> dict[str, Any] | None:
        """Match ``req_path`` against this route, returning converted params or ``None``."""
        m = self.regex.match(req_path)
        if m is None:
            return None
        params: dict[str, Any] = {}
        for key, raw_val in m.groupdict().items():
            params[key] = self.converters[key](raw_val)
        return params

    def format_path(self, **params: Any) -> str:
        """Reverse-format this route pattern using ``params``."""
        remaining = dict(params)

        def _replace(match: re.Match[str]) -> str:
            pname = match.group("name")
            if pname not in remaining:
                raise KeyError(
                    f"Missing route parameter {pname!r} for route {self.name or self.pattern!r}"
                )
            val = str(remaining.pop(pname))
            if not self.param_validators[pname].match(val):
                raise ValueError(
                    f"Value {val!r} does not match converter for parameter {pname!r} in {self.pattern!r}"
                )
            return val

        url = _PARAM_RE.sub(_replace, self.pattern)
        if remaining:
            extra = ", ".join(sorted(remaining))
            raise ValueError(
                f"Unexpected route parameters for {self.name or self.pattern!r}: {extra}"
            )
        return url


def path(
    route: str,
    handler: Callable[..., Any],
    *,
    name: str | None = None,
    methods: Iterable[str] | None = None,
) -> Route:
    """Create a compiled ``Route`` binding a URL pattern to a handler or CBV view."""
    normalized = _normalize_pattern(route)
    regex, converters, param_validators = _compile_pattern(normalized)

    if methods is not None:
        method_set = {m.upper() for m in methods}
        if "GET" in method_set:
            method_set.add("HEAD")
        resolved_methods = frozenset(method_set)
    else:
        view_methods = getattr(handler, "allowed_methods", None)
        if view_methods is not None:
            method_set = {str(m).upper() for m in view_methods}
            if "GET" in method_set:
                method_set.add("HEAD")
            resolved_methods = frozenset(method_set)
        else:
            resolved_methods = _DEFAULT_METHODS

    return Route(
        pattern=normalized,
        handler=handler,
        name=name,
        methods=resolved_methods,
        regex=regex,
        converters=converters,
        param_validators=param_validators,
    )


def include(
    prefix: str,
    router: Router | Sequence[Route],
    namespace: str | None = None,
) -> list[Route]:
    """Mount a child ``Router`` or route list under ``prefix`` and optional ``namespace``."""
    clean_prefix = "/" + prefix.strip("/") if prefix.strip("/") else ""
    source_routes = router.routes if isinstance(router, Router) else list(router)

    mounted: list[Route] = []
    for route in source_routes:
        joined_pattern = f"{clean_prefix}{route.pattern}" if clean_prefix else route.pattern
        joined_pattern = _normalize_pattern(joined_pattern)
        regex, converters, param_validators = _compile_pattern(joined_pattern)
        if namespace and route.name:
            route_name: str | None = f"{namespace}:{route.name}"
        else:
            route_name = route.name
        mounted.append(
            Route(
                pattern=joined_pattern,
                handler=route.handler,
                name=route_name,
                methods=route.methods,
                regex=regex,
                converters=converters,
                param_validators=param_validators,
            )
        )
    return mounted


class Router:
    """Explicit URL router supporting path converters, namespaces, and route listing."""

    def __init__(self, routes: Iterable[Route | Sequence[Route]] | None = None) -> None:
        self.routes: list[Route] = []
        self._named: dict[str, Route] = {}
        self.live_views: dict[str, Any] = {}
        if routes is not None:
            for item in routes:
                if isinstance(item, Route):
                    self.add(item)
                else:
                    for sub in item:
                        self.add(sub)

    def add(self, route: Route | Sequence[Route]) -> Route | list[Route]:
        """Register an existing ``Route`` or sequence of ``Route``s on this router."""
        if not isinstance(route, Route):
            added: list[Route] = []
            for item in route:
                self._add_one(item)
                added.append(item)
            return added
        return self._add_one(route)

    def _add_one(self, route: Route) -> Route:
        self.routes.append(route)
        if route.name:
            self._named[route.name] = route
        return route

    def path(
        self,
        route: str,
        handler: Callable[..., Any],
        *,
        name: str | None = None,
        methods: Iterable[str] | None = None,
    ) -> Route:
        """Create and register a ``Route`` on this router."""
        return self.add(path(route, handler, name=name, methods=methods))

    def add_live_view(self, name: str, view_cls: Any) -> None:
        """Register a ``LiveView`` class under ``name`` on this router."""
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("LiveView name cannot be empty")
        self.live_views[cleaned] = view_cls

    def include(
        self,
        prefix: str,
        router: Router | Sequence[Route],
        namespace: str | None = None,
    ) -> list[Route]:
        """Include all routes from ``router`` under ``prefix``."""
        mounted = include(prefix, router, namespace=namespace)
        for route in mounted:
            self.add(route)
        return mounted

    def match(self, method: str, req_path: str) -> tuple[Route, dict[str, Any]]:
        """Resolve ``(method, req_path)`` to ``(Route, path_params)`` or raise 404/405."""
        normalized_method = method.upper()
        normalized_path = _normalize_pattern(req_path)

        matched_routes: list[tuple[Route, dict[str, Any]]] = []
        for route in self.routes:
            params = route.match_path(normalized_path)
            if params is not None:
                if normalized_method in route.methods:
                    return route, params
                matched_routes.append((route, params))

        if matched_routes:
            allowed: set[str] = set()
            for route, _ in matched_routes:
                allowed.update(route.methods)
            raise MethodNotAllowedError(
                f"Method {normalized_method} not allowed for {normalized_path}",
                allowed_methods=sorted(allowed),
            )

        raise NotFoundError(f"No route matching {normalized_path}")

    def reverse(self, name: str, **params: Any) -> str:
        """Build a URL path for the named route ``name``."""
        route = self._named.get(name)
        if route is None:
            raise KeyError(f"Route named {name!r} is not registered")
        return route.format_path(**params)

    def list_routes(self) -> list[dict[str, Any]]:
        """Return structured metadata for all registered routes."""
        return [
            {
                "path": route.pattern,
                "name": route.name,
                "methods": sorted(route.methods),
                "handler": _handler_qualname(route.handler),
            }
            for route in self.routes
        ]


__all__ = ["Route", "Router", "include", "path"]
