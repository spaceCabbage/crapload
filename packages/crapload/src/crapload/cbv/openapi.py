"""OpenAPI 3.1.0 specification generator and zero-CDN interactive API docs explorer."""

from __future__ import annotations

import datetime
import html
import inspect
import json
import re
import types
import typing
from collections.abc import Mapping, Sequence
from typing import Any

from crapload.cbv.permissions import AllowAny, IsReadOnly
from crapload.cbv.schema import _MISSING, EmailStr, Schema, _get_schema_fields, _is_optional
from crapload.cbv.views import ActionView, APIView, ListCreateView, ResourceView
from crapload.di import compile_callable
from crapload.http.router import _PARAM_RE

_SKIP_DOCS_PATHS = frozenset({"/api/openapi.json", "/api/openapi.json/", "/api/docs", "/api/docs/"})

_CONVERTER_SCHEMAS: dict[str, dict[str, Any]] = {
    "int": {"type": "integer"},
    "ulid": {
        "type": "string",
        "format": "ulid",
        "pattern": "^[0-9A-HJKMNP-TV-Za-hjkmnp-tv-z]{26}$",
    },
    "str": {"type": "string"},
    "path": {"type": "string"},
}


def _route_pattern_to_openapi(pattern: str) -> tuple[str, list[dict[str, Any]]]:
    params: list[dict[str, Any]] = []

    def _replace(match: re.Match[str]) -> str:
        conv = match.group("converter") or "str"
        name = match.group("name")
        schema = dict(_CONVERTER_SCHEMAS.get(conv, {"type": "string"}))
        params.append(
            {
                "name": name,
                "in": "path",
                "required": True,
                "schema": schema,
            }
        )
        return f"{{{name}}}"

    openapi_path = _PARAM_RE.sub(_replace, pattern)
    return openapi_path, params


def _is_json_primitive_or_container(val: Any) -> bool:
    if val is None or isinstance(val, (str, int, float, bool)):
        return True
    if isinstance(val, list):
        return all(_is_json_primitive_or_container(item) for item in val)
    if isinstance(val, dict):
        return all(
            isinstance(k, str) and _is_json_primitive_or_container(v) for k, v in val.items()
        )
    return False


def _annotation_to_json_schema(
    annotation: Any,
    schemas: dict[str, dict[str, Any]],
    seen: set[type[Schema]],
) -> dict[str, Any]:
    allows_none, target = _is_optional(annotation)

    def _with_nullable(base: dict[str, Any]) -> dict[str, Any]:
        if not allows_none:
            return base
        if "$ref" in base:
            return {"anyOf": [base, {"type": "null"}]}
        if "type" in base and isinstance(base["type"], str):
            copy = dict(base)
            copy["type"] = [base["type"], "null"]
            return copy
        return {"anyOf": [base, {"type": "null"}]}

    if target is Any or target is object:
        return {}

    origin = typing.get_origin(target)
    args = typing.get_args(target)

    if origin is typing.Literal:
        values = list(args)
        schema: dict[str, Any] = {"enum": values}
        types_set = {type(v) for v in values}
        if types_set == {str}:
            schema["type"] = "string"
        elif types_set == {int}:
            schema["type"] = "integer"
        elif types_set == {bool}:
            schema["type"] = "boolean"
        return _with_nullable(schema)

    if origin is typing.Union or isinstance(target, types.UnionType):
        variants = [
            _annotation_to_json_schema(arg, schemas, seen) for arg in args if arg is not type(None)
        ]
        if allows_none:
            variants.append({"type": "null"})
        if len(variants) == 1:
            return variants[0]
        return {"anyOf": variants}

    if origin in (list, Sequence):
        item_schema = _annotation_to_json_schema(args[0], schemas, seen) if args else {}
        return _with_nullable({"type": "array", "items": item_schema})

    if origin in (dict, Mapping):
        val_schema = _annotation_to_json_schema(args[1], schemas, seen) if len(args) == 2 else True
        return _with_nullable({"type": "object", "additionalProperties": val_schema})

    if isinstance(target, type):
        if issubclass(target, Schema):
            ref_name = _register_schema(target, schemas, seen)
            return _with_nullable({"$ref": f"#/components/schemas/{ref_name}"})
        if target is EmailStr:
            return _with_nullable({"type": "string", "format": "email"})
        if target is bool:
            return _with_nullable({"type": "boolean"})
        if target is int:
            return _with_nullable({"type": "integer"})
        if target is float:
            return _with_nullable({"type": "number"})
        if target is str:
            return _with_nullable({"type": "string"})
        if target is datetime.datetime:
            return _with_nullable({"type": "string", "format": "date-time"})
        if target is datetime.date:
            return _with_nullable({"type": "string", "format": "date"})
        if target is list:
            return _with_nullable({"type": "array"})
        if target is dict:
            return _with_nullable({"type": "object"})

    return _with_nullable({"type": "string"})


def _register_schema(
    schema_cls: type[Schema],
    schemas: dict[str, dict[str, Any]],
    seen: set[type[Schema]],
    *,
    partial: bool = False,
) -> str:
    schema_name = f"{schema_cls.__name__}Patch" if partial else schema_cls.__name__
    if schema_name in schemas or (not partial and schema_cls in seen):
        return schema_name

    seen.add(schema_cls)
    properties: dict[str, Any] = {}
    required: list[str] = []

    for field_name, (ann, default) in _get_schema_fields(schema_cls).items():
        prop_schema = _annotation_to_json_schema(ann, schemas, seen)
        if default is not _MISSING and _is_json_primitive_or_container(default):
            prop_schema = {**prop_schema, "default": default}
        properties[field_name] = prop_schema
        allows_none, _ = _is_optional(ann)
        if not partial and default is _MISSING and not allows_none:
            required.append(field_name)

    obj_schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
    }
    if required:
        obj_schema["required"] = required
    doc = inspect.getdoc(schema_cls)
    if doc:
        obj_schema["description"] = doc

    schemas[schema_name] = obj_schema
    return schema_name


def _is_public_endpoint(view_class: type[APIView] | None, method: str) -> bool:
    if view_class is None:
        return True
    perms = tuple(getattr(view_class, "permission_classes", ()))
    if not perms:
        return True
    for perm in perms:
        perm_cls = perm if isinstance(perm, type) else type(perm)
        if perm_cls is AllowAny:
            continue
        if perm_cls is IsReadOnly and method in {"GET", "HEAD", "OPTIONS"}:
            continue
        return False
    return True


def _extract_docstring(obj: Any) -> tuple[str | None, str | None]:
    doc = inspect.getdoc(obj)
    if not doc:
        return None, None
    lines = [line.strip() for line in doc.splitlines() if line.strip()]
    summary = lines[0] if lines else None
    description = doc if len(lines) > 1 else None
    return summary, description


def _infer_tag(openapi_path: str, view_class: type[APIView] | None) -> str:
    if view_class is not None:
        return view_class.__name__
    parts = [p for p in openapi_path.strip("/").split("/") if p and not p.startswith("{")]
    if parts and parts[0] == "api" and len(parts) > 1:
        return parts[1].capitalize()
    if parts:
        return parts[0].capitalize()
    return "Default"


def _resolve_cbv_methods(
    view_class: type[APIView],
    route_methods: frozenset[str],
    has_path_params: bool,
) -> list[tuple[str, Any]]:
    resolved: list[tuple[str, Any]] = []
    if issubclass(view_class, ResourceView):
        if has_path_params:
            mapping = (
                ("GET", "retrieve"),
                ("PUT", "update"),
                ("PATCH", "partial_update"),
                ("DELETE", "destroy"),
            )
        else:
            mapping = (
                ("GET", "list"),
                ("POST", "create"),
            )
        for http_method, attr_name in mapping:
            if http_method in route_methods:
                resolved.append((http_method, getattr(view_class, attr_name, None)))
        return resolved

    for http_method in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
        if http_method not in route_methods:
            continue
        if http_method == "OPTIONS" and getattr(view_class, "options", None) is APIView.options:
            continue
        if http_method == "POST" and issubclass(view_class, ActionView):
            target = getattr(view_class, "action", None)
        else:
            target = getattr(view_class, http_method.lower(), None)
        resolved.append((http_method, target))
    return resolved


def generate_openapi_spec(
    app_or_router: Any,
    *,
    title: str | None = None,
    version: str | None = None,
) -> dict[str, Any]:
    """Generate an OpenAPI 3.1.0 specification dictionary from an app or ``Router``."""
    settings = getattr(app_or_router, "settings", None)
    router = getattr(app_or_router, "router", app_or_router)
    routes = getattr(router, "routes", ())

    resolved_title = title or (
        f"{settings.project_name} API" if settings is not None else "Crapload API"
    )
    resolved_version = version or (str(settings.version) if settings is not None else "0.1.0")

    paths: dict[str, dict[str, Any]] = {}
    schemas: dict[str, dict[str, Any]] = {}
    seen_schemas: set[type[Schema]] = set()
    used_op_ids: set[str] = set()

    for route in routes:
        if route.pattern in _SKIP_DOCS_PATHS:
            continue

        openapi_path, path_params = _route_pattern_to_openapi(route.pattern)
        path_item = paths.setdefault(openapi_path, {})

        view_class = getattr(route.handler, "view_class", None)
        tag = _infer_tag(openapi_path, view_class)

        if view_class is not None and issubclass(view_class, APIView):
            method_targets = _resolve_cbv_methods(
                view_class,
                route.methods,
                has_path_params=bool(path_params),
            )
        else:
            ordered_methods = [
                m
                for m in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
                if m in route.methods
            ]
            method_targets = [(m, route.handler) for m in ordered_methods]

        for http_method, target_fn in method_targets:
            lower_method = http_method.lower()
            op: dict[str, Any] = {"tags": [tag]}

            summary, description = _extract_docstring(target_fn)
            if not summary and view_class is not None:
                summary, description = _extract_docstring(view_class)
            if not summary:
                summary = route.name or f"{http_method} {openapi_path}"
            op["summary"] = summary
            if description:
                op["description"] = description

            base_op_id = (
                f"{lower_method}_{route.name.replace(':', '_')}"
                if route.name
                else f"{lower_method}_{openapi_path.strip('/').replace('/', '_').replace('{', '').replace('}', '') or 'root'}"
            )
            op_id = base_op_id
            suffix = 2
            while op_id in used_op_ids:
                op_id = f"{base_op_id}_{suffix}"
                suffix += 1
            used_op_ids.add(op_id)
            op["operationId"] = op_id

            params = list(path_params)
            is_paginated_list = (
                http_method == "GET"
                and view_class is not None
                and (
                    issubclass(view_class, ListCreateView)
                    or (issubclass(view_class, ResourceView) and not path_params)
                )
            )
            if is_paginated_list:
                params.extend(
                    [
                        {
                            "name": "page",
                            "in": "query",
                            "required": False,
                            "schema": {"type": "integer", "minimum": 1, "default": 1},
                        },
                        {
                            "name": "page_size",
                            "in": "query",
                            "required": False,
                            "schema": {
                                "type": "integer",
                                "minimum": 1,
                                "default": getattr(view_class, "page_size", 20),
                            },
                        },
                    ]
                )
            if params:
                op["parameters"] = params

            # Request Body from input_schema or DI-annotated Schema parameter
            input_schema = getattr(view_class, "input_schema", None) if view_class else None
            if (
                input_schema is None
                and http_method in {"POST", "PUT", "PATCH"}
                and target_fn is not None
            ):
                compiled = compile_callable(target_fn, skip_self=view_class is not None)
                if compiled.body_schema is not None:
                    input_schema = compiled.body_schema
            has_body = False
            if (
                http_method in {"POST", "PUT", "PATCH"}
                and isinstance(input_schema, type)
                and issubclass(input_schema, Schema)
            ):
                has_body = True
                ref_name = _register_schema(
                    input_schema,
                    schemas,
                    seen_schemas,
                    partial=(http_method == "PATCH"),
                )
                op["requestBody"] = {
                    "required": True,
                    "content": {
                        "application/json": {"schema": {"$ref": f"#/components/schemas/{ref_name}"}}
                    },
                }

            # Responses from output_schema / HTTP semantics
            responses: dict[str, Any] = {}
            output_schema = getattr(view_class, "output_schema", None) if view_class else None
            if http_method == "DELETE":
                responses["204"] = {"description": "No Content"}
            elif isinstance(output_schema, type) and issubclass(output_schema, Schema):
                out_ref = _register_schema(output_schema, schemas, seen_schemas)
                item_ref = {"$ref": f"#/components/schemas/{out_ref}"}
                if is_paginated_list:
                    resp_schema: dict[str, Any] = {
                        "type": "object",
                        "properties": {
                            "items": {"type": "array", "items": item_ref},
                            "total": {"type": "integer"},
                            "page": {"type": "integer"},
                            "page_size": {"type": "integer"},
                            "pages": {"type": "integer"},
                            "has_next": {"type": "boolean"},
                            "has_prev": {"type": "boolean"},
                        },
                        "required": [
                            "items",
                            "total",
                            "page",
                            "page_size",
                            "pages",
                            "has_next",
                            "has_prev",
                        ],
                    }
                else:
                    resp_schema = item_ref

                status_key = (
                    "201"
                    if http_method == "POST"
                    and not (view_class and issubclass(view_class, ActionView))
                    else "200"
                )
                responses[status_key] = {
                    "description": "Created" if status_key == "201" else "Successful Response",
                    "content": {"application/json": {"schema": resp_schema}},
                }
            else:
                status_key = (
                    "201"
                    if http_method == "POST"
                    and view_class is not None
                    and not issubclass(view_class, ActionView)
                    else "200"
                )
                responses[status_key] = {
                    "description": "Created" if status_key == "201" else "Successful Response",
                    "content": {"application/json": {"schema": {"type": "object"}}},
                }

            if has_body:
                responses["422"] = {"description": "Validation Error"}

            is_public = _is_public_endpoint(view_class, http_method)
            if not is_public:
                op["security"] = [{"bearerAuth": []}, {"cookieAuth": []}]
                responses["401"] = {"description": "Authentication Required"}
                responses["403"] = {"description": "Permission Denied"}
            else:
                op["security"] = []

            op["responses"] = responses
            path_item[lower_method] = op

    return {
        "openapi": "3.1.0",
        "info": {
            "title": resolved_title,
            "version": resolved_version,
        },
        "paths": paths,
        "components": {
            "schemas": schemas,
            "securitySchemes": {
                "cookieAuth": {
                    "type": "apiKey",
                    "in": "cookie",
                    "name": "sessionid",
                },
                "bearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "Token",
                },
            },
        },
    }


def render_openapi_docs_html(
    *,
    spec_url: str = "/api/openapi.json",
    title: str = "Crapload API Docs",
    nonce: str = "",
) -> str:
    """Render a zero-CDN, CSP-compliant self-contained HTML OpenAPI explorer."""
    safe_title = html.escape(title, quote=True)
    safe_spec_url = html.escape(spec_url, quote=True)
    js_title = json.dumps(title).replace("</", "<\\/")
    js_spec_url = json.dumps(spec_url).replace("</", "<\\/")
    nonce_attr = f' nonce="{html.escape(nonce, quote=True)}"' if nonce else ""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{safe_title}</title>
  <style>
    :root {{
      --bg: #0f172a;
      --surface: #1e293b;
      --surface-2: #0b1220;
      --border: #334155;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --get: #10b981;
      --post: #3b82f6;
      --put: #f59e0b;
      --patch: #eab308;
      --delete: #ef4444;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }}
    header {{
      padding: 1rem 1.5rem;
      border-bottom: 1px solid var(--border);
      background: var(--surface);
      display: flex;
      flex-wrap: wrap;
      gap: 1rem;
      align-items: center;
      justify-content: space-between;
    }}
    header h1 {{ margin: 0; font-size: 1.25rem; }}
    .badge {{
      display: inline-block;
      padding: 0.15rem 0.5rem;
      border-radius: 4px;
      font-size: 0.75rem;
      font-weight: 700;
      text-transform: uppercase;
      color: #0f172a;
      min-width: 4.2rem;
      text-align: center;
    }}
    .m-get {{ background: var(--get); }}
    .m-post {{ background: var(--post); color: #fff; }}
    .m-put {{ background: var(--put); }}
    .m-patch {{ background: var(--patch); }}
    .m-delete {{ background: var(--delete); color: #fff; }}
    .controls {{
      display: flex;
      gap: 0.5rem;
      flex-wrap: wrap;
      align-items: center;
    }}
    input, textarea {{
      background: var(--surface-2);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 0.45rem 0.65rem;
      font-family: inherit;
      font-size: 0.875rem;
    }}
    textarea {{
      width: 100%;
      min-height: 110px;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    }}
    button {{
      background: var(--accent);
      color: #0f172a;
      border: 0;
      border-radius: 6px;
      padding: 0.45rem 0.85rem;
      font-weight: 600;
      cursor: pointer;
    }}
    main {{
      max-width: 1100px;
      margin: 0 auto;
      padding: 1.5rem;
    }}
    .op-card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 8px;
      margin-bottom: 0.75rem;
      overflow: hidden;
    }}
    .op-head {{
      display: flex;
      align-items: center;
      gap: 0.75rem;
      padding: 0.75rem 1rem;
      cursor: pointer;
    }}
    .op-path {{
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-weight: 600;
    }}
    .op-summary {{ color: var(--muted); font-size: 0.9rem; margin-left: auto; }}
    .op-body {{
      display: none;
      padding: 1rem;
      border-top: 1px solid var(--border);
      background: var(--surface-2);
    }}
    .op-card.open .op-body {{ display: block; }}
    pre {{
      background: #020617;
      padding: 0.75rem;
      border-radius: 6px;
      overflow-x: auto;
      font-size: 0.8rem;
    }}
    .param-row {{
      display: flex;
      gap: 0.5rem;
      align-items: center;
      margin-bottom: 0.5rem;
    }}
    .param-row label {{
      min-width: 130px;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 0.85rem;
    }}
  </style>
</head>
<body>
  <header>
    <div>
      <h1 id="api-title">{safe_title}</h1>
      <small id="api-meta" style="color: var(--muted);">Loading OpenAPI 3.1.0 spec...</small>
    </div>
    <div class="controls">
      <input id="filter-input" type="search" placeholder="Filter endpoints...">
      <input id="bearer-input" type="password" placeholder="Bearer token (optional)">
      <a href="{safe_spec_url}" style="color: var(--accent); font-size: 0.875rem;">openapi.json</a>
    </div>
  </header>
  <main id="ops-root"></main>
  <script{nonce_attr}>
    const SPEC_URL = {js_spec_url};
    const root = document.getElementById("ops-root");
    const filterInput = document.getElementById("filter-input");
    const bearerInput = document.getElementById("bearer-input");
    let specData = null;

    function getCookie(name) {{
      const match = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
      return match ? decodeURIComponent(match[1]) : "";
    }}

    function resolveRef(schema) {{
      if (!schema || !specData) return schema;
      if (schema.$ref && schema.$ref.startsWith("#/components/schemas/")) {{
        const key = schema.$ref.slice("#/components/schemas/".length);
        return (specData.components && specData.components.schemas && specData.components.schemas[key]) || schema;
      }}
      return schema;
    }}

    function exampleFromSchema(schema) {{
      const resolved = resolveRef(schema);
      if (!resolved || !resolved.properties) return {{}};
      const out = {{}};
      for (const [k, prop] of Object.entries(resolved.properties)) {{
        if ("default" in prop) {{ out[k] = prop.default; continue; }}
        const t = Array.isArray(prop.type) ? prop.type[0] : prop.type;
        if (t === "integer" || t === "number") out[k] = 0;
        else if (t === "boolean") out[k] = false;
        else if (t === "array") out[k] = [];
        else if (t === "object") out[k] = {{}};
        else out[k] = "";
      }}
      return out;
    }}

    function renderOps(filterText = "") {{
      if (!specData) return;
      const needle = filterText.trim().toLowerCase();
      root.innerHTML = "";
      const paths = specData.paths || {{}};
      for (const [pathStr, methods] of Object.entries(paths)) {{
        for (const [method, op] of Object.entries(methods)) {{
          const hay = (method + " " + pathStr + " " + (op.summary || "")).toLowerCase();
          if (needle && !hay.includes(needle)) continue;

          const card = document.createElement("section");
          card.className = "op-card";

          const head = document.createElement("div");
          head.className = "op-head";
          const badge = document.createElement("span");
          badge.className = "badge m-" + method.toLowerCase();
          badge.textContent = method;
          const pathEl = document.createElement("span");
          pathEl.className = "op-path";
          pathEl.textContent = pathStr;
          const sumEl = document.createElement("span");
          sumEl.className = "op-summary";
          sumEl.textContent = op.summary || "";
          head.append(badge, pathEl, sumEl);
          head.addEventListener("click", () => card.classList.toggle("open"));

          const body = document.createElement("div");
          body.className = "op-body";
          if (op.description) {{
            const desc = document.createElement("p");
            desc.textContent = op.description;
            body.appendChild(desc);
          }}

          const paramInputs = [];
          for (const param of op.parameters || []) {{
            const row = document.createElement("div");
            row.className = "param-row";
            const lbl = document.createElement("label");
            lbl.textContent = param.name + " (" + param.in + ")";
            const inp = document.createElement("input");
            inp.placeholder = param.required ? "required" : "optional";
            inp.dataset.paramName = param.name;
            inp.dataset.paramIn = param.in;
            row.append(lbl, inp);
            body.appendChild(row);
            paramInputs.push(inp);
          }}

          let bodyArea = null;
          if (op.requestBody && op.requestBody.content && op.requestBody.content["application/json"]) {{
            const reqSchema = op.requestBody.content["application/json"].schema;
            bodyArea = document.createElement("textarea");
            bodyArea.value = JSON.stringify(exampleFromSchema(reqSchema), null, 2);
            body.appendChild(bodyArea);
          }}

          const btn = document.createElement("button");
          btn.type = "button";
          btn.textContent = "Execute";
          btn.style.marginTop = "0.5rem";
          const outPre = document.createElement("pre");
          outPre.textContent = "Responses: " + Object.keys(op.responses || {{}}).join(", ");

          btn.addEventListener("click", async () => {{
            let url = pathStr;
            const query = new URLSearchParams();
            for (const inp of paramInputs) {{
              const val = inp.value.trim();
              if (!val) continue;
              if (inp.dataset.paramIn === "path") {{
                url = url.replace("{{" + inp.dataset.paramName + "}}", encodeURIComponent(val));
              }} else if (inp.dataset.paramIn === "query") {{
                query.set(inp.dataset.paramName, val);
              }}
            }}
            const qs = query.toString();
            if (qs) url += "?" + qs;

            const headers = {{}};
            const token = bearerInput.value.trim();
            if (token) headers["Authorization"] = "Bearer " + token;
            const csrf = getCookie("csrftoken");
            if (csrf && !["get", "head", "options"].includes(method.toLowerCase())) {{
              headers["X-CSRF-Token"] = csrf;
            }}
            const opts = {{ method: method.toUpperCase(), headers }};
            if (bodyArea) {{
              headers["Content-Type"] = "application/json";
              opts.body = bodyArea.value;
            }}
            try {{
              const res = await fetch(url, opts);
              const txt = await res.text();
              let formatted = txt;
              try {{ formatted = JSON.stringify(JSON.parse(txt), null, 2); }} catch {{}}
              outPre.textContent = "HTTP " + res.status + "\\n\\n" + formatted;
            }} catch (err) {{
              outPre.textContent = "Request failed: " + err;
            }}
          }});

          body.append(btn, outPre);
          card.append(head, body);
          root.appendChild(card);
        }}
      }}
    }}

    fetch(SPEC_URL)
      .then((r) => r.json())
      .then((data) => {{
        specData = data;
        document.getElementById("api-title").textContent = data.info?.title || {js_title};
        document.getElementById("api-meta").textContent =
          "OpenAPI " + data.openapi + " · v" + (data.info?.version || "");
        renderOps();
      }})
      .catch((err) => {{
        document.getElementById("api-meta").textContent = "Failed to load spec: " + err;
      }});

    filterInput.addEventListener("input", () => renderOps(filterInput.value));
  </script>
</body>
</html>"""


__all__ = ["generate_openapi_spec", "render_openapi_docs_html"]
