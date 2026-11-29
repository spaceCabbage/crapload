"""Pure-stdlib read-only allowlisted Docker Swarm Agent sidecar."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import http.client
import json
import os
import socket
from collections.abc import Awaitable, Callable, Mapping
from http import HTTPStatus
from typing import Any
from urllib.parse import urlsplit

from crapload.logging import get_logger

_logger = get_logger("swarm.agent")

ALLOWED_READONLY_PATHS: frozenset[str] = frozenset(
    {"/health", "/cluster", "/nodes", "/services", "/tasks", "/info"}
)
_REDACTED_KEYS: frozenset[str] = frozenset(
    {"JoinTokens", "UnlockKey", "RootRotationInProgress", "SigningCAKey"}
)


class _UnixHTTPConnection(http.client.HTTPConnection):
    """stdlib HTTP/1.1 connection over a local Unix domain socket."""

    def __init__(self, socket_path: str, timeout: float = 4.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self.socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.socket_path)
        self.sock = sock


class DockerSocketClient:
    """Minimal read-only Docker Engine Unix socket client."""

    def __init__(
        self,
        socket_path: str = "/var/run/docker.sock",
        *,
        timeout: float = 4.0,
    ) -> None:
        self.socket_path = socket_path
        self.timeout = timeout

    def _get_sync(self, path: str) -> Any:
        if not os.path.exists(self.socket_path):
            raise FileNotFoundError(f"Docker socket not found: {self.socket_path}")
        conn = _UnixHTTPConnection(self.socket_path, timeout=self.timeout)
        try:
            conn.request("GET", path, headers={"Host": "docker", "Accept": "application/json"})
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status >= 400:
                detail = raw.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Docker API GET {path} failed ({resp.status}): {detail}")
            if not raw:
                return None
            return json.loads(raw.decode("utf-8"))
        finally:
            with contextlib.suppress(Exception):
                conn.close()

    async def get_json(self, path: str) -> Any:
        """Issue an async read-only GET request to the Docker Engine API."""
        return await asyncio.to_thread(self._get_sync, path)


def _redact_sensitive(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            if k in _REDACTED_KEYS:
                continue
            cleaned[k] = _redact_sensitive(v)
        return cleaned
    if isinstance(value, list):
        return [_redact_sensitive(item) for item in value]
    return value


def normalize_cluster_snapshot(
    info: dict[str, Any] | None,
    swarm: dict[str, Any] | None,
    nodes: list[dict[str, Any]] | None,
    services: list[dict[str, Any]] | None,
    tasks: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Build a sanitized, secret-free normalized Swarm cluster telemetry payload."""
    info_dict = info if isinstance(info, dict) else {}
    swarm_info = info_dict.get("Swarm") if isinstance(info_dict.get("Swarm"), dict) else {}
    swarm_dict = _redact_sensitive(swarm if isinstance(swarm, dict) else {})
    node_list = nodes if isinstance(nodes, list) else []
    service_list = services if isinstance(services, list) else []
    task_list = tasks if isinstance(tasks, list) else []

    local_state = str(swarm_info.get("LocalNodeState") or ("active" if swarm_dict else "inactive"))
    cluster_id = str(swarm_dict.get("ID") or (swarm_info.get("Cluster") or {}).get("ID") or "")
    swarm_active = local_state == "active" or bool(cluster_id) or bool(node_list)

    normalized_nodes: list[dict[str, Any]] = []
    node_names: dict[str, str] = {}
    manager_count = 0
    worker_count = 0

    for raw in node_list:
        if not isinstance(raw, dict):
            continue
        node_id = str(raw.get("ID", ""))
        spec = raw.get("Spec") if isinstance(raw.get("Spec"), dict) else {}
        desc = raw.get("Description") if isinstance(raw.get("Description"), dict) else {}
        status = raw.get("Status") if isinstance(raw.get("Status"), dict) else {}
        resources = desc.get("Resources") if isinstance(desc.get("Resources"), dict) else {}
        engine = desc.get("Engine") if isinstance(desc.get("Engine"), dict) else {}

        hostname = str(desc.get("Hostname") or node_id[:12] or "unknown")
        role = str(spec.get("Role") or "worker")
        if role == "manager":
            manager_count += 1
        else:
            worker_count += 1

        nano_cpus = int(resources.get("NanoCPUs") or 0)
        memory_bytes = int(resources.get("MemoryBytes") or 0)
        labels = spec.get("Labels") if isinstance(spec.get("Labels"), dict) else {}
        node_names[node_id] = hostname

        normalized_nodes.append(
            {
                "id": node_id,
                "short_id": node_id[:12],
                "hostname": hostname,
                "role": role,
                "status": str(status.get("State") or "unknown"),
                "availability": str(spec.get("Availability") or "active"),
                "addr": str(status.get("Addr") or ""),
                "labels": {str(k): str(v) for k, v in labels.items()},
                "cpus": round(nano_cpus / 1_000_000_000, 2) if nano_cpus else 0.0,
                "memory_bytes": memory_bytes,
                "memory_gib": round(memory_bytes / (1024**3), 2) if memory_bytes else 0.0,
                "engine_version": str(engine.get("EngineVersion") or ""),
                "is_leader": bool((raw.get("ManagerStatus") or {}).get("Leader")),
            }
        )

    running_counts: dict[str, int] = {}
    desired_counts: dict[str, int] = {}
    normalized_tasks: list[dict[str, Any]] = []
    service_names: dict[str, str] = {}

    for raw in service_list:
        if isinstance(raw, dict):
            spec = raw.get("Spec") if isinstance(raw.get("Spec"), dict) else {}
            service_names[str(raw.get("ID", ""))] = str(spec.get("Name") or "")

    for raw in task_list:
        if not isinstance(raw, dict):
            continue
        svc_id = str(raw.get("ServiceID", ""))
        node_id = str(raw.get("NodeID", ""))
        desired_state = str(raw.get("DesiredState") or "")
        status = raw.get("Status") if isinstance(raw.get("Status"), dict) else {}
        state = str(status.get("State") or "")
        if desired_state == "running":
            desired_counts[svc_id] = desired_counts.get(svc_id, 0) + 1
            if state == "running":
                running_counts[svc_id] = running_counts.get(svc_id, 0) + 1

        normalized_tasks.append(
            {
                "id": str(raw.get("ID", ""))[:12],
                "service_id": svc_id,
                "service_name": service_names.get(svc_id, svc_id[:12]),
                "node_id": node_id,
                "node_hostname": node_names.get(node_id, node_id[:12]),
                "slot": int(raw.get("Slot") or 0),
                "desired_state": desired_state,
                "state": state,
                "message": str(status.get("Message") or ""),
                "error": str(status.get("Err") or ""),
                "updated_at": str(status.get("Timestamp") or raw.get("UpdatedAt") or ""),
            }
        )

    normalized_services: list[dict[str, Any]] = []
    for raw in service_list:
        if not isinstance(raw, dict):
            continue
        svc_id = str(raw.get("ID", ""))
        spec = raw.get("Spec") if isinstance(raw.get("Spec"), dict) else {}
        mode_cfg = spec.get("Mode") if isinstance(spec.get("Mode"), dict) else {}
        task_tpl = spec.get("TaskTemplate") if isinstance(spec.get("TaskTemplate"), dict) else {}
        container_spec = (
            task_tpl.get("ContainerSpec") if isinstance(task_tpl.get("ContainerSpec"), dict) else {}
        )
        placement = task_tpl.get("Placement") if isinstance(task_tpl.get("Placement"), dict) else {}
        endpoint = raw.get("Endpoint") if isinstance(raw.get("Endpoint"), dict) else {}
        svc_status = raw.get("ServiceStatus") if isinstance(raw.get("ServiceStatus"), dict) else {}
        update_status = raw.get("UpdateStatus") if isinstance(raw.get("UpdateStatus"), dict) else {}

        if "Global" in mode_cfg:
            mode_name = "global"
            desired = int(
                svc_status.get("DesiredTasks")
                or desired_counts.get(svc_id)
                or len(normalized_nodes)
            )
        else:
            mode_name = "replicated"
            replicated = (
                mode_cfg.get("Replicated") if isinstance(mode_cfg.get("Replicated"), dict) else {}
            )
            desired = int(
                replicated.get("Replicas")
                if replicated.get("Replicas") is not None
                else svc_status.get("DesiredTasks", desired_counts.get(svc_id, 0))
            )

        running = int(
            svc_status.get("RunningTasks")
            if svc_status.get("RunningTasks") is not None
            else running_counts.get(svc_id, 0)
        )
        ports = []
        for p in endpoint.get("Ports") or []:
            if isinstance(p, dict):
                ports.append(
                    f"{p.get('PublishedPort', '')}:{p.get('TargetPort', '')}/{p.get('Protocol', 'tcp')}"
                )

        normalized_services.append(
            {
                "id": svc_id,
                "short_id": svc_id[:12],
                "name": str(spec.get("Name") or svc_id[:12]),
                "image": str(container_spec.get("Image") or "").split("@", 1)[0],
                "mode": mode_name,
                "replicas_desired": desired,
                "replicas_running": running,
                "update_state": str(update_status.get("State") or "stable"),
                "constraints": [str(c) for c in (placement.get("Constraints") or [])],
                "ports": ports,
            }
        )

    return {
        "available": True,
        "mode": "read-only",
        "swarm_active": swarm_active,
        "local_node_state": local_state,
        "cluster_id": cluster_id,
        "managers": manager_count or int(bool(swarm_info.get("ControlAvailable"))),
        "workers": worker_count,
        "nodes": normalized_nodes,
        "services": normalized_services,
        "tasks": normalized_tasks,
    }


async def handle_agent_request(
    method: str,
    raw_target: str,
    headers: Mapping[str, str],
    *,
    token: str,
    docker_fetcher: Callable[[str], Awaitable[Any]],
) -> tuple[int, dict[str, Any] | list[Any]]:
    """Process one read-only HTTP request against the allowlisted Swarm Agent."""
    upper_method = method.strip().upper()
    path = urlsplit(raw_target).path or "/"

    if path == "/health":
        if upper_method != "GET":
            return 405, {"error": "Method not allowed; swarm-agent is strictly read-only"}
        return 200, {"status": "ok", "mode": "read-only"}

    if upper_method != "GET":
        return 405, {"error": "Method not allowed; swarm-agent is strictly read-only"}

    if not token:
        return 401, {"error": "SWARM_AGENT_TOKEN is not configured"}

    lower_headers = {k.lower(): v for k, v in headers.items()}
    auth_header = lower_headers.get("authorization", "").strip()
    if not auth_header.startswith("Bearer "):
        return 401, {"error": "Missing or invalid Authorization Bearer token"}
    provided = auth_header[7:].strip()
    if not hmac.compare_digest(provided, token):
        return 401, {"error": "Invalid Swarm Agent Bearer token"}

    if path not in ALLOWED_READONLY_PATHS:
        return 403, {"error": f"Path {path!r} is outside the read-only Swarm allowlist"}

    if path == "/cluster":
        info = await docker_fetcher("/info")
        swarm: dict[str, Any] | None = None
        nodes: list[dict[str, Any]] = []
        services: list[dict[str, Any]] = []
        tasks: list[dict[str, Any]] = []

        local_state = str(((info or {}).get("Swarm") or {}).get("LocalNodeState") or "")
        if local_state == "active":
            with contextlib.suppress(Exception):
                swarm = await docker_fetcher("/swarm")
            with contextlib.suppress(Exception):
                nodes = await docker_fetcher("/nodes")
            with contextlib.suppress(Exception):
                services = await docker_fetcher("/services")
            with contextlib.suppress(Exception):
                tasks = await docker_fetcher("/tasks")

        return 200, normalize_cluster_snapshot(info, swarm, nodes, services, tasks)

    payload = await docker_fetcher(path)
    return 200, _redact_sensitive(payload)


def _format_http_json_response(status_code: int, payload: Any) -> bytes:
    reason = (
        HTTPStatus(status_code).phrase if status_code in HTTPStatus._value2member_map_ else "OK"
    )
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers = (
        f"HTTP/1.1 {status_code} {reason}\r\n"
        "Content-Type: application/json; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    return headers + body


def create_agent_protocol_handler(
    *,
    token: str,
    docker_fetcher: Callable[[str], Awaitable[Any]],
) -> Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]:
    """Build an asyncio stream client handler for the read-only Swarm Agent HTTP API."""

    async def _handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not request_line:
                return
            parts = request_line.decode("latin-1").strip().split()
            if len(parts) < 2:
                writer.write(_format_http_json_response(400, {"error": "Malformed HTTP request"}))
                await writer.drain()
                return
            method, target = parts[0], parts[1]

            headers: dict[str, str] = {}
            for _ in range(64):
                line = await asyncio.wait_for(reader.readline(), timeout=5.0)
                if not line or line in {b"\r\n", b"\n"}:
                    break
                text = line.decode("latin-1").rstrip("\r\n")
                if ":" in text:
                    k, v = text.split(":", 1)
                    headers[k.strip()] = v.strip()

            status_code, payload = await handle_agent_request(
                method,
                target,
                headers,
                token=token,
                docker_fetcher=docker_fetcher,
            )
        except Exception as exc:
            _logger.warning("Swarm agent request error: %s", exc)
            status_code, payload = 502, {"error": str(exc)}

        try:
            writer.write(_format_http_json_response(status_code, payload))
            await writer.drain()
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    return _handle_client


async def serve_swarm_agent(
    host: str = "0.0.0.0",
    port: int = 9099,
    *,
    token: str,
    docker_socket: str = "/var/run/docker.sock",
) -> None:
    """Serve the pure-stdlib read-only Swarm Agent until cancelled."""
    client = DockerSocketClient(docker_socket)
    handler = create_agent_protocol_handler(token=token, docker_fetcher=client.get_json)
    server = await asyncio.start_server(handler, host=host, port=port)
    _logger.info("Swarm read-only agent listening on %s:%s (socket=%s)", host, port, docker_socket)
    async with server:
        await server.serve_forever()


__all__ = [
    "ALLOWED_READONLY_PATHS",
    "DockerSocketClient",
    "create_agent_protocol_handler",
    "handle_agent_request",
    "normalize_cluster_snapshot",
    "serve_swarm_agent",
]
