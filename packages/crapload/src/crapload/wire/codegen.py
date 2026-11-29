"""TypeScript @backend interface and client codegen from registered CBVs."""

from __future__ import annotations

import datetime
import json
import re
import types
import typing
from collections.abc import Mapping, Sequence
from typing import Any

from crapload.cbv.schema import _MISSING, EmailStr, Schema, _get_schema_fields, _is_optional
from crapload.cbv.views import (
    ActionView,
    ListCreateView,
    ResourceView,
    RetrieveUpdateDestroyView,
)
from crapload.di import compile_callable
from crapload.http.router import Route, Router

_SKIP_ROUTES = frozenset(
    {
        "/api/ping",
        "/api/ping/",
        "/api/health",
        "/api/health/",
        "/metrics",
        "/metrics/",
        "/api/openapi.json",
        "/api/openapi.json/",
        "/api/docs",
        "/api/docs/",
        "/_crapload/rpc",
        "/_crapload/rpc/",
    }
)


def _to_camel(raw: str) -> str:
    parts = [p for p in re.split(r"[^a-zA-Z0-9]+", raw) if p]
    if not parts:
        return "resource"
    head = parts[0].lower() if len(parts[0]) == 1 or not parts[0].isupper() else parts[0].lower()
    tail = [p[0].upper() + p[1:] for p in parts[1:]]
    ident = head + "".join(tail)
    if ident[0].isdigit():
        return f"r_{ident}"
    return ident


def _infer_resource_key(route: Route) -> str:
    if route.name:
        base = route.name.split(":")[-1]
        for suffix in (
            "-list",
            "-detail",
            "_list",
            "_detail",
            "-create",
            "-retrieve",
            "-update",
            "-destroy",
        ):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
                break
        if base:
            return _to_camel(base)
    segments = [
        seg for seg in route.pattern.strip("/").split("/") if seg and not seg.startswith("<")
    ]
    if segments and segments[0] == "api" and len(segments) > 1:
        return _to_camel(segments[1])
    if segments:
        return _to_camel(segments[0])
    view_cls = getattr(route.handler, "view_class", None)
    if view_cls is not None:
        return _to_camel(view_cls.__name__)
    return "root"


def _annotation_to_ts(
    annotation: Any,
    collected: list[type[Schema]],
    seen: set[type[Schema]],
) -> str:
    allows_none, target = _is_optional(annotation)

    def _wrap_null(ts_type: str) -> str:
        if not allows_none:
            return ts_type
        if ts_type == "unknown":
            return "unknown | null"
        return f"{ts_type} | null"

    if target is Any or target is object:
        return _wrap_null("unknown")

    origin = typing.get_origin(target)
    args = typing.get_args(target)

    if origin is typing.Literal:
        literals = [json.dumps(v) for v in args]
        return _wrap_null(" | ".join(literals) if literals else "unknown")

    if origin is typing.Union or isinstance(target, types.UnionType):
        parts = [_annotation_to_ts(arg, collected, seen) for arg in args if arg is not type(None)]
        if allows_none:
            parts.append("null")
        deduped = list(dict.fromkeys(parts))
        return " | ".join(deduped) if deduped else "unknown"

    if origin in (list, Sequence):
        if args:
            inner = _annotation_to_ts(args[0], collected, seen)
            elem = f"({inner})" if " | " in inner else inner
            return _wrap_null(f"{elem}[]")
        return _wrap_null("unknown[]")

    if origin in (dict, Mapping):
        if len(args) == 2:
            k_ts = _annotation_to_ts(args[0], collected, seen)
            v_ts = _annotation_to_ts(args[1], collected, seen)
            if k_ts not in {"string", "number"}:
                k_ts = "string"
            return _wrap_null(f"Record<{k_ts}, {v_ts}>")
        return _wrap_null("Record<string, unknown>")

    if isinstance(target, type):
        if issubclass(target, Schema):
            _collect_schema(target, collected, seen)
            return _wrap_null(target.__name__)
        if target in {str, EmailStr, datetime.datetime, datetime.date}:
            return _wrap_null("string")
        if target in {int, float}:
            return _wrap_null("number")
        if target is bool:
            return _wrap_null("boolean")
        if target is list:
            return _wrap_null("unknown[]")
        if target is dict:
            return _wrap_null("Record<string, unknown>")

    return _wrap_null("unknown")


def _collect_schema(
    schema_cls: type[Schema],
    collected: list[type[Schema]],
    seen: set[type[Schema]],
) -> None:
    if schema_cls in seen:
        return
    seen.add(schema_cls)
    for _name, (ann, _default) in _get_schema_fields(schema_cls).items():
        _annotation_to_ts(ann, collected, seen)
    collected.append(schema_cls)


def _render_interface(
    schema_cls: type[Schema],
    collected: list[type[Schema]],
    seen: set[type[Schema]],
) -> str:
    lines = [f"export interface {schema_cls.__name__} {{"]
    for field_name, (ann, default) in _get_schema_fields(schema_cls).items():
        ts_type = _annotation_to_ts(ann, collected, seen)
        allows_none, _ = _is_optional(ann)
        optional_mark = "?" if (allows_none or default is not _MISSING) else ""
        lines.append(f"  {field_name}{optional_mark}: {ts_type};")
    lines.append("}")
    return "\n".join(lines)


def _render_patch_interface(
    schema_cls: type[Schema],
    collected: list[type[Schema]],
    seen: set[type[Schema]],
) -> str:
    lines = [f"export interface {schema_cls.__name__}Patch {{"]
    for field_name, (ann, _default) in _get_schema_fields(schema_cls).items():
        ts_type = _annotation_to_ts(ann, collected, seen)
        lines.append(f"  {field_name}?: {ts_type};")
    lines.append("}")
    return "\n".join(lines)


def generate_backend_ts(
    router_or_app: Any,
    *,
    include_client_factory: bool = True,
) -> str:
    """Generate TypeScript schema interfaces and ``createBackend(client)`` from registered CBVs."""
    router: Router = getattr(router_or_app, "router", router_or_app)
    routes = getattr(router, "routes", ())

    collected_schemas: list[type[Schema]] = []
    seen_schemas: set[type[Schema]] = set()
    patch_schemas: list[type[Schema]] = []
    seen_patch: set[type[Schema]] = set()

    resources: dict[str, dict[str, dict[str, Any]]] = {}

    for route in routes:
        if route.pattern in _SKIP_ROUTES:
            continue
        view_class = getattr(route.handler, "view_class", None)
        if view_class is None or not isinstance(view_class, type):
            continue
        if not issubclass(
            view_class,
            (ResourceView, ActionView, ListCreateView, RetrieveUpdateDestroyView),
        ):
            continue

        res_key = _infer_resource_key(route)
        bucket = resources.setdefault(res_key, {})

        input_schema = getattr(view_class, "input_schema", None)
        if input_schema is None:
            for m_name in ("post", "put", "patch"):
                m_fn = getattr(view_class, m_name, None)
                if callable(m_fn):
                    compiled_m = compile_callable(m_fn, skip_self=True, owner_type=view_class)
                    if compiled_m.body_schema is not None:
                        input_schema = compiled_m.body_schema
                        break
        output_schema = getattr(view_class, "output_schema", None)

        in_type = "Record<string, unknown>"
        if isinstance(input_schema, type) and issubclass(input_schema, Schema):
            _collect_schema(input_schema, collected_schemas, seen_schemas)
            in_type = input_schema.__name__

        out_type = "Record<string, unknown>"
        if isinstance(output_schema, type) and issubclass(output_schema, Schema):
            _collect_schema(output_schema, collected_schemas, seen_schemas)
            out_type = output_schema.__name__

        raw_tags = list(getattr(view_class, "invalidate_channels", ()) or ())
        base_tags = [str(t) for t in raw_tags if str(t)] or [res_key]
        has_params = bool(route.converters)
        param_names = list(route.converters.keys())
        id_param = param_names[0] if param_names else "id"
        id_ts = "number" if route.converters.get(id_param) is int else "string"

        if issubclass(view_class, ActionView):
            target = route.name or route.pattern
            bucket.setdefault(
                "call",
                {
                    "kind": "action",
                    "target": target,
                    "method": "POST",
                    "in_type": in_type,
                    "out_type": out_type,
                    "tags": base_tags,
                    "has_input": input_schema is not None,
                },
            )
            continue

        if issubclass(view_class, ResourceView):
            if not has_params:
                if "GET" in route.methods:
                    bucket["list"] = {
                        "kind": "list",
                        "target": route.name or f"{res_key}.list",
                        "method": "GET",
                        "out_type": out_type,
                        "tags": base_tags,
                    }
                if "POST" in route.methods:
                    bucket["create"] = {
                        "kind": "create",
                        "target": route.name or f"{res_key}.create",
                        "method": "POST",
                        "in_type": in_type,
                        "out_type": out_type,
                        "tags": base_tags,
                    }
            else:
                if "GET" in route.methods:
                    bucket["retrieve"] = {
                        "kind": "retrieve",
                        "target": route.name or f"{res_key}.retrieve",
                        "method": "GET",
                        "id_param": id_param,
                        "id_ts": id_ts,
                        "out_type": out_type,
                        "tags": base_tags,
                    }
                if "PUT" in route.methods:
                    bucket["update"] = {
                        "kind": "update",
                        "target": route.name or f"{res_key}.update",
                        "method": "PUT",
                        "id_param": id_param,
                        "id_ts": id_ts,
                        "in_type": in_type,
                        "out_type": out_type,
                        "tags": base_tags,
                    }
                if "PATCH" in route.methods:
                    patch_type = in_type
                    if isinstance(input_schema, type) and issubclass(input_schema, Schema):
                        if input_schema not in seen_patch:
                            seen_patch.add(input_schema)
                            patch_schemas.append(input_schema)
                        patch_type = f"{input_schema.__name__}Patch"
                    bucket["partialUpdate"] = {
                        "kind": "partial_update",
                        "target": route.name or f"{res_key}.partial_update",
                        "method": "PATCH",
                        "id_param": id_param,
                        "id_ts": id_ts,
                        "in_type": patch_type,
                        "out_type": out_type,
                        "tags": base_tags,
                    }
                if "DELETE" in route.methods:
                    bucket["destroy"] = {
                        "kind": "destroy",
                        "target": route.name or f"{res_key}.destroy",
                        "method": "DELETE",
                        "id_param": id_param,
                        "id_ts": id_ts,
                        "tags": base_tags,
                    }
            continue

        if issubclass(view_class, ListCreateView):
            if "GET" in route.methods:
                bucket["list"] = {
                    "kind": "list",
                    "target": route.name or f"{res_key}.list",
                    "method": "GET",
                    "out_type": out_type,
                    "tags": base_tags,
                }
            if "POST" in route.methods:
                bucket["create"] = {
                    "kind": "create",
                    "target": route.name or f"{res_key}.create",
                    "method": "POST",
                    "in_type": in_type,
                    "out_type": out_type,
                    "tags": base_tags,
                }
            continue

        if issubclass(view_class, RetrieveUpdateDestroyView):
            if "GET" in route.methods:
                bucket["retrieve"] = {
                    "kind": "retrieve",
                    "target": route.name or f"{res_key}.retrieve",
                    "method": "GET",
                    "id_param": id_param,
                    "id_ts": id_ts,
                    "out_type": out_type,
                    "tags": base_tags,
                }
            if "PUT" in route.methods:
                bucket["update"] = {
                    "kind": "update",
                    "target": route.name or f"{res_key}.update",
                    "method": "PUT",
                    "id_param": id_param,
                    "id_ts": id_ts,
                    "in_type": in_type,
                    "out_type": out_type,
                    "tags": base_tags,
                }
            if "PATCH" in route.methods:
                patch_type = in_type
                if isinstance(input_schema, type) and issubclass(input_schema, Schema):
                    if input_schema not in seen_patch:
                        seen_patch.add(input_schema)
                        patch_schemas.append(input_schema)
                    patch_type = f"{input_schema.__name__}Patch"
                bucket["partialUpdate"] = {
                    "kind": "partial_update",
                    "target": route.name or f"{res_key}.partial_update",
                    "method": "PATCH",
                    "id_param": id_param,
                    "id_ts": id_ts,
                    "in_type": patch_type,
                    "out_type": out_type,
                    "tags": base_tags,
                }
            if "DELETE" in route.methods:
                bucket["destroy"] = {
                    "kind": "destroy",
                    "target": route.name or f"{res_key}.destroy",
                    "method": "DELETE",
                    "id_param": id_param,
                    "id_ts": id_ts,
                    "tags": base_tags,
                }

    sections: list[str] = [
        "// Auto-generated by crapload.wire.codegen — do not edit manually.",
        "",
        "export interface PaginatedResult<T> {",
        "  items: T[];",
        "  total: number;",
        "  page: number;",
        "  page_size: number;",
        "  pages: number;",
        "  has_next: boolean;",
        "  has_prev: boolean;",
        "}",
    ]

    for schema_cls in collected_schemas:
        sections.append("")
        sections.append(_render_interface(schema_cls, collected_schemas, seen_schemas))

    for schema_cls in patch_schemas:
        sections.append("")
        sections.append(_render_patch_interface(schema_cls, collected_schemas, seen_schemas))

    if include_client_factory:
        sections.extend(
            [
                "",
                "export interface RpcCallOptions {",
                "  method?: string;",
                "  params?: Record<string, unknown>;",
                "  payload?: unknown;",
                "  headers?: Record<string, string>;",
                "}",
                "",
                "export interface BackendClient {",
                "  call<T = unknown>(target: string, options?: RpcCallOptions): Promise<T>;",
                "}",
                "",
                "export function createBackend(client: BackendClient) {",
                "  return {",
            ]
        )

        for res_key, methods in resources.items():
            if not methods:
                continue
            sections.append(f"    {res_key}: {{")
            for m_name, spec in methods.items():
                tags_literal = json.dumps(spec["tags"])
                target_literal = json.dumps(spec["target"])
                kind = spec["kind"]
                if kind == "list":
                    sections.append(
                        f"      {m_name}: Object.assign("
                        f"(params?: Record<string, unknown>) => "
                        f'client.call<PaginatedResult<{spec["out_type"]}>>({target_literal}, {{ method: "GET", params }}), '
                        f"{{ tags: {tags_literal} as const }}),"
                    )
                elif kind == "create":
                    sections.append(
                        f"      {m_name}: Object.assign("
                        f"(payload: {spec['in_type']}) => "
                        f'client.call<{spec["out_type"]}>({target_literal}, {{ method: "POST", payload }}), '
                        f"{{ tags: {tags_literal} as const }}),"
                    )
                elif kind == "retrieve":
                    idp = spec["id_param"]
                    idt = spec["id_ts"]
                    sections.append(
                        f"      {m_name}: Object.assign("
                        f"({idp}: {idt}, params?: Record<string, unknown>) => "
                        f'client.call<{spec["out_type"]}>({target_literal}, {{ method: "GET", params: {{ ...params, {idp} }} }}), '
                        f"{{ tags: {tags_literal} as const }}),"
                    )
                elif kind in {"update", "partial_update"}:
                    idp = spec["id_param"]
                    idt = spec["id_ts"]
                    http_m = spec["method"]
                    sections.append(
                        f"      {m_name}: Object.assign("
                        f"({idp}: {idt}, payload: {spec['in_type']}) => "
                        f"client.call<{spec['out_type']}>({target_literal}, {{ method: {json.dumps(http_m)}, params: {{ {idp} }}, payload }}), "
                        f"{{ tags: {tags_literal} as const }}),"
                    )
                elif kind == "destroy":
                    idp = spec["id_param"]
                    idt = spec["id_ts"]
                    sections.append(
                        f"      {m_name}: Object.assign("
                        f"({idp}: {idt}) => "
                        f'client.call<void>({target_literal}, {{ method: "DELETE", params: {{ {idp} }} }}), '
                        f"{{ tags: {tags_literal} as const }}),"
                    )
                elif kind == "action":
                    arg_sig = (
                        f"payload: {spec['in_type']}"
                        if spec["has_input"]
                        else "payload?: Record<string, unknown>"
                    )
                    sections.append(
                        f"      {m_name}: Object.assign("
                        f"({arg_sig}) => "
                        f'client.call<{spec["out_type"]}>({target_literal}, {{ method: "POST", payload }}), '
                        f"{{ tags: {tags_literal} as const }}),"
                    )
            sections.append("    },")

        sections.extend(
            [
                "  };",
                "}",
            ]
        )

    return "\n".join(sections) + "\n"


__all__ = ["generate_backend_ts"]
