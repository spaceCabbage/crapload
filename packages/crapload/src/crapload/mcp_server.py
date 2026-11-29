"""Pure-stdlib Model Context Protocol (MCP) JSON-RPC 2.0 stdio server for Crapload."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, TextIO

from crapload.version import VERSION

_PROTOCOL_VERSION = "2024-11-05"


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
