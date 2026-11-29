"""Pure-stdlib Model Context Protocol (MCP) JSON-RPC 2.0 stdio server for Crapload."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, TextIO

from crapload.version import VERSION

_PROTOCOL_VERSION = "2024-11-05"
_LOG_REDACT_HEADER_RE = re.compile(
    r"(?i)\b(authorization|cookie|set-cookie|x-api-key)\s*[:=]\s*[^\r\n]+"
)
_LOG_REDACT_BEARER_RE = re.compile(r"(?i)\bbearer\s+[^\s,;\"']+")
_ALLOWED_DOCKER_SERVICES = frozenset(
    {"server", "worker", "cron", "caddy", "client", "ssr", "postgres", "valkey"}
)


def _redact_text(text: str) -> str:
    redacted = _LOG_REDACT_HEADER_RE.sub(lambda m: f"{m.group(1)}=[REDACTED]", text)
    return _LOG_REDACT_BEARER_RE.sub("Bearer [REDACTED]", redacted)


def _sanitize_entry(value: Any) -> Any:
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            low = str(k).lower()
            if low in {"authorization", "cookie", "set-cookie", "x-api-key", "secret", "password"}:
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = _sanitize_entry(v)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_entry(item) for item in value]
    return value


def _discover_docs(project_dir: Path) -> list[dict[str, str]]:
    """Discover Markdown docs in ``<project_dir>/docs`` with optional slug and summary."""
    docs_dir = project_dir / "docs"
    if not docs_dir.is_dir():
        return []
    entries: list[dict[str, str]] = []
    for path in sorted(docs_dir.glob("*.md")):
        slug = path.stem.lower().replace("_", "-")
        title = path.stem.replace("_", " ").title()
        description = ""
        raw = path.read_text(encoding="utf-8")
        if raw.startswith("---"):
            parts = raw.split("---", 2)
            if len(parts) == 3:
                for line in parts[1].splitlines():
                    if line.startswith("title:"):
                        title = line.split(":", 1)[1].strip().strip("\"'")
                    elif line.startswith("slug:"):
                        slug = line.split(":", 1)[1].strip().strip("\"'")
                    elif line.startswith("description:"):
                        description = line.split(":", 1)[1].strip().strip("\"'")
        entries.append(
            {
                "slug": slug,
                "title": title,
                "description": description,
                "path": str(path.relative_to(project_dir)),
            }
        )
    return entries


class MCPServer:
    """Minimal, dependency-free stdio MCP server exposing Crapload diagnostics and schema."""

    def __init__(self, project_dir: Path | str = ".") -> None:
        self.project_dir = Path(project_dir).resolve()

    def list_tools(self) -> list[dict[str, Any]]:
        """Return MCP tool definitions."""
        return [
            {
                "name": "crapload_doctor",
                "description": (
                    "Run Crapload runtime, Settings validation, Compose port-leak, AGENTS byte-cap, "
                    "and AST import-boundary architecture checks as structured JSON."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "project_dir": {
                            "type": "string",
                            "description": "Optional project root directory override.",
                        }
                    },
                },
            },
            {
                "name": "crapload_routes",
                "description": "Return all registered HTTP, WebSocket, and LiveView routes in the project.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "app": {
                            "type": "string",
                            "description": "Optional ASGI app target (e.g. server.app:app).",
                        }
                    },
                },
            },
            {
                "name": "crapload_schema",
                "description": "Inspect registered ORM models, fields, indexes, and OpenAPI 3.1 schema.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "app": {
                            "type": "string",
                            "description": "Optional ASGI app target (e.g. server.app:app).",
                        }
                    },
                },
            },
            {
                "name": "crapload_docs",
                "description": "List framework Markdown documentation or fetch a doc by slug.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "slug": {
                            "type": "string",
                            "description": "Optional doc slug (e.g. architecture, modules, ops-playbook).",
                        }
                    },
                },
            },
            {
                "name": "crapload_manifest",
                "description": (
                    "Return a single deterministic JSON map of all project models, routes, "
                    "services.py signatures, /admin registrations, and Vue pages."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "app": {
                            "type": "string",
                            "description": "Optional ASGI app target (e.g. server.app:app).",
                        }
                    },
                },
            },
            {
                "name": "crapload_logs",
                "description": (
                    "Tail recent structured JSONL logs or running Docker Compose container logs "
                    "with automatic secret/cookie/bearer redaction."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "lines": {
                            "type": "integer",
                            "description": "Number of entries or lines (default 50, max 200).",
                        },
                        "level": {
                            "type": "string",
                            "description": "Filter by INFO, WARNING, ERROR.",
                        },
                        "request_id": {
                            "type": "string",
                            "description": "Filter by request correlation ID.",
                        },
                        "source": {
                            "type": "string",
                            "description": "Log source: 'auto' (default), 'files', or 'docker'.",
                        },
                        "service": {
                            "type": "string",
                            "description": "Optional compose service (server, worker, caddy, client, ssr, postgres, valkey).",
                        },
                    },
                },
            },
            {
                "name": "crapload_migration_preview",
                "description": "Diff current ORM models against the latest migration snapshot without mutating files or DB.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "app_name": {"type": "string", "description": "Optional slice app name."}
                    },
                },
            },
            {
                "name": "crapload_swarm_status",
                "description": "Fetch sanitized read-only Docker Swarm nodes, services, and tasks via swarm-agent.",
                "inputSchema": {"type": "object", "properties": {}},
            },
        ]

    def list_resources(self) -> list[dict[str, Any]]:
        """Return discoverable ``crapload://docs/<slug>`` resources."""
        return [
            {
                "uri": f"crapload://docs/{doc['slug']}",
                "name": doc["title"],
                "description": doc["description"] or f"Crapload doc: {doc['title']}",
                "mimeType": "text/markdown",
            }
            for doc in _discover_docs(self.project_dir)
        ]

    def read_resource(self, uri: str) -> dict[str, Any]:
        """Read a ``crapload://docs/<slug>`` Markdown resource."""
        prefix = "crapload://docs/"
        if not uri.startswith(prefix):
            raise ValueError(f"Unsupported resource URI: {uri!r}")
        target_slug = uri[len(prefix) :].strip().lower()
        for doc in _discover_docs(self.project_dir):
            if doc["slug"] == target_slug:
                text = (self.project_dir / doc["path"]).read_text(encoding="utf-8")
                return {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "text/markdown",
                            "text": text,
                        }
                    ]
                }
        raise FileNotFoundError(f"Doc resource not found: {uri!r}")

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute a registered Crapload MCP tool and return an MCP text content payload."""
        args = dict(arguments or {})

        if name == "crapload_doctor":
            from crapload.cli import _run_doctor

            target_dir = (
                Path(args["project_dir"]).resolve() if args.get("project_dir") else self.project_dir
            )
            payload = _run_doctor(target_dir)
        elif name == "crapload_routes":
            from crapload.cli import _collect_routes_data

            payload = _collect_routes_data(args.get("app"), project_dir=self.project_dir)
        elif name == "crapload_schema":
            from crapload.cli import _collect_schema_data

            payload = _collect_schema_data(args.get("app"), project_dir=self.project_dir)
        elif name == "crapload_docs":
            docs = _discover_docs(self.project_dir)
            slug = str(args.get("slug") or "").strip().lower()
            if not slug:
                payload = {"docs": docs}
            else:
                match = next((d for d in docs if d["slug"] == slug), None)
                if match is None:
                    raise ValueError(f"Unknown documentation slug: {slug!r}")
                payload = {
                    **match,
                    "markdown": (self.project_dir / match["path"]).read_text(encoding="utf-8"),
                }
        elif name == "crapload_manifest":
            from crapload.manifest import collect_app_manifest

            payload = collect_app_manifest(args.get("app"), project_dir=self.project_dir)
        elif name == "crapload_logs":
            from crapload.config import Settings
            from crapload.logging import tail_logs

            settings = Settings.from_env(base_dir=self.project_dir)
            limit = max(1, min(200, int(args.get("lines") or 50)))
            req_id = str(args.get("request_id") or "").strip() or None
            level = str(args.get("level") or "").strip() or None
            source = str(args.get("source") or "auto").strip().lower()
            service = str(args.get("service") or "").strip().lower()

            file_entries: list[dict[str, Any]] = []
            searched_dirs: list[str] = []
            candidate_dirs = [
                settings.logs_dir,
                self.project_dir / "data" / "logs",
                self.project_dir / "starter" / "data" / "logs",
            ]
            seen_dirs: set[Path] = set()
            for log_dir in candidate_dirs:
                resolved = log_dir.resolve()
                if resolved in seen_dirs:
                    continue
                seen_dirs.add(resolved)
                searched_dirs.append(str(resolved))
                if source != "docker" and not service and resolved.is_dir():
                    for item in tail_logs(resolved, lines=limit, level=level, request_id=req_id):
                        sanitized = _sanitize_entry(item)
                        file_entries.append(
                            sanitized
                            if isinstance(sanitized, dict)
                            else {"message": str(sanitized)}
                        )
                    for plain_log in sorted(resolved.glob("*.log"))[:2]:
                        if len(file_entries) >= limit:
                            break
                        try:
                            raw_lines = plain_log.read_text(
                                encoding="utf-8", errors="replace"
                            ).splitlines()[-limit:]
                        except OSError:
                            continue
                        for ln in raw_lines:
                            clean_ln = _redact_text(ln)
                            if level and level.upper() not in clean_ln.upper():
                                continue
                            if req_id and req_id not in clean_ln:
                                continue
                            file_entries.append({"file": plain_log.name, "message": clean_ln})

            docker_lines: list[str] = []
            docker_note = ""
            if source == "docker" or service or (source == "auto" and not file_entries):
                compose_dir = next(
                    (
                        d
                        for d in (self.project_dir, self.project_dir / "starter")
                        if (d / "docker-compose.yml").is_file()
                    ),
                    None,
                )
                if compose_dir is not None:
                    cmd = ["docker", "compose"]
                    if (compose_dir / "docker-compose.dev.yml").is_file():
                        cmd.extend(["-f", "docker-compose.yml", "-f", "docker-compose.dev.yml"])
                    cmd.extend(["logs", "--no-color", "--tail", str(limit)])
                    if service:
                        if service not in _ALLOWED_DOCKER_SERVICES:
                            raise ValueError(
                                f"Unknown service {service!r}; allowed: {sorted(_ALLOWED_DOCKER_SERVICES)}"
                            )
                        cmd.append(service)
                    try:
                        proc = subprocess.run(
                            cmd,
                            cwd=compose_dir,
                            capture_output=True,
                            text=True,
                            timeout=5,
                            check=False,
                        )
                        raw_out = (proc.stdout or proc.stderr or "").splitlines()
                        for ln in raw_out[-limit:]:
                            clean_ln = _redact_text(ln)
                            if level and level.upper() not in clean_ln.upper():
                                continue
                            if req_id and req_id not in clean_ln:
                                continue
                            docker_lines.append(clean_ln)
                    except (OSError, subprocess.TimeoutExpired) as exc:
                        docker_note = f"docker logs unavailable: {exc}"

            payload = {
                "source": source,
                "logs_dirs": searched_dirs,
                "count": len(file_entries) + len(docker_lines),
                "entries": file_entries[-limit:],
                "docker_logs": docker_lines,
                **({"note": docker_note} if docker_note else {}),
            }
        elif name == "crapload_migration_preview":
            from crapload.cli import _resolve_migrations_dir
            from crapload.migrate.diff import diff_schemas
            from crapload.migrate.schema import introspect_models, load_snapshot

            mig_dir = _resolve_migrations_dir(args.get("app_name"), self.project_dir)
            current = introspect_models()
            previous = load_snapshot(mig_dir / "snapshot.json")
            ops = diff_schemas(previous, current)
            up_sql = "\n\n".join(op.to_sql() for op in ops)
            down_sql = "\n\n".join(op.reverse_sql() for op in reversed(ops))
            payload = {
                "migrations_dir": str(mig_dir),
                "has_changes": bool(ops),
                "operations_count": len(ops),
                "up_sql": up_sql,
                "down_sql": down_sql,
            }
        elif name == "crapload_swarm_status":
            import asyncio

            from crapload.config import Settings
            from crapload.swarm import SwarmClient

            settings = Settings.from_env(base_dir=self.project_dir)
            if not settings.swarm_agent_url:
                payload = {
                    "available": False,
                    "reason": "SWARM_AGENT_URL is not configured",
                    "nodes": [],
                    "services": [],
                }
            else:
                client = SwarmClient(settings.swarm_agent_url, token=settings.swarm_agent_token)
                payload = asyncio.run(client.get_cluster_snapshot())
        else:
            raise ValueError(f"Unknown tool: {name!r}")

        return {
            "content": [{"type": "text", "text": json.dumps(payload, indent=2, default=str)}],
            "isError": False,
        }

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Process a single JSON-RPC 2.0 request and return response dict (or None for notifications)."""
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = dict(msg.get("params") or {})

        # Notifications without id require no JSON-RPC response
        if req_id is None and method.startswith("notifications/"):
            return None

        try:
            if method == "initialize":
                result: Any = {
                    "protocolVersion": _PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {"name": "crapload", "version": VERSION},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.list_tools()}
            elif method == "tools/call":
                tool_name = str(params.get("name") or "")
                tool_args = params.get("arguments")
                result = self.call_tool(tool_name, tool_args)
            elif method == "resources/list":
                result = {"resources": self.list_resources()}
            elif method == "resources/read":
                uri = str(params.get("uri") or "")
                result = self.read_resource(uri)
            elif req_id is None:
                return None
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
        except Exception as exc:
            if req_id is None:
                return None
            if method == "tools/call":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Error: {exc}"}],
                        "isError": True,
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": str(exc)},
            }

        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
        """Serve line-delimited MCP JSON-RPC 2.0 requests over stdio until EOF."""
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout

        while True:
            line = in_stream.readline()
            if not line:
                break
            stripped = line.strip()
            if not stripped:
                continue

            # Support Content-Length LSP-style headers if an MCP host uses framed stdio
            if stripped.lower().startswith("content-length:"):
                length = int(stripped.split(":", 1)[1].strip())
                while True:
                    hdr = in_stream.readline()
                    if not hdr or hdr.strip() == "":
                        break
                body_str = in_stream.read(length)
                if not body_str:
                    break
                payload = json.loads(body_str)
            else:
                payload = json.loads(stripped)

            response = self.handle_message(payload)
            if response is not None:
                out_stream.write(json.dumps(response, separators=(",", ":")) + "\n")
                out_stream.flush()

        return 0


__all__ = ["MCPServer"]
