"""Tests for single-node-to-multi-node Docker Swarm scaling, secrets, agent, and /admin/swarm."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from crapload.admin import AdminSite, admin_router
from crapload.cli import main as cli_main
from crapload.config import Settings
from crapload.http import CraploadApp, ExceptionMiddleware, Response
from crapload.jobs import CronJob, CronScheduler
from crapload.rbac import User
from crapload.scaffold import scaffold_project
from crapload.swarm import (
    SwarmClient,
    create_agent_protocol_handler,
    handle_agent_request,
    normalize_cluster_snapshot,
)
from crapload.testing import TestClient
from crapload.ws import ChannelHub, PresenceTracker

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeRedisCluster:
    """Shared in-memory Redis/Valkey mock verifying cross-replica locks and hashes."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.ttls: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def set(
        self,
        key: str,
        value: Any,
        *,
        ex: int | None = None,
        px: int | None = None,
        nx: bool = False,
    ) -> bool:
        if nx and key in self.kv:
            return False
        self.kv[key] = str(value)
        if ex is not None:
            self.ttls[key] = ex
        return True

    async def hset(self, key: str, mapping_or_field: Any, value: Any = None) -> int:
        bucket = self.hashes.setdefault(key, {})
        if isinstance(mapping_or_field, dict):
            bucket.update({str(k): str(v) for k, v in mapping_or_field.items()})
            return len(mapping_or_field)
        bucket[str(mapping_or_field)] = str(value)
        return 1

    async def hdel(self, key: str, *fields: str) -> int:
        bucket = self.hashes.get(key)
        if not bucket:
            return 0
        removed = 0
        for field in fields:
            if field in bucket:
                bucket.pop(field)
                removed += 1
        return removed

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def expire(self, key: str, seconds: int) -> bool:
        self.ttls[key] = seconds
        return True


def _sample_docker_payloads() -> dict[str, Any]:
    return {
        "/info": {
            "Swarm": {
                "LocalNodeState": "active",
                "ControlAvailable": True,
                "Cluster": {"ID": "cluster_abc123456789"},
            }
        },
        "/swarm": {
            "ID": "cluster_abc123456789",
            "JoinTokens": {
                "Worker": "SWMTKN-1-secret-worker-token",
                "Manager": "SWMTKN-1-secret-manager-token",
            },
            "UnlockKey": "SWMKEY-1-secret-unlock",
        },
        "/nodes": [
            {
                "ID": "node111111111111",
                "Spec": {
                    "Role": "manager",
                    "Availability": "active",
                    "Labels": {"crapload.data": "true", "crapload.edge": "true"},
                },
                "Description": {
                    "Hostname": "vps-mgr-01",
                    "Resources": {
                        "NanoCPUs": 4_000_000_000,
                        "MemoryBytes": 8 * 1024**3,
                    },
                    "Engine": {"EngineVersion": "27.5.1"},
                },
                "Status": {"State": "ready", "Addr": "100.79.129.73"},
                "ManagerStatus": {"Leader": True},
            },
            {
                "ID": "node222222222222",
                "Spec": {
                    "Role": "worker",
                    "Availability": "active",
                    "Labels": {"crapload.compute": "true"},
                },
                "Description": {
                    "Hostname": "vps-wrk-02",
                    "Resources": {
                        "NanoCPUs": 2_000_000_000,
                        "MemoryBytes": 4 * 1024**3,
                    },
                    "Engine": {"EngineVersion": "27.5.1"},
                },
                "Status": {"State": "ready", "Addr": "100.79.129.74"},
            },
        ],
        "/services": [
            {
                "ID": "svc111111111111",
                "Spec": {
                    "Name": "crapload_server",
                    "Mode": {"Replicated": {"Replicas": 2}},
                    "TaskTemplate": {
                        "ContainerSpec": {"Image": "100.79.129.73:5000/app-server:v1@sha256:aaa"},
                        "Placement": {"Constraints": []},
                    },
                },
                "UpdateStatus": {"State": "completed"},
            }
        ],
        "/tasks": [
            {
                "ID": "task111111111",
                "ServiceID": "svc111111111111",
                "NodeID": "node111111111111",
                "Slot": 1,
                "DesiredState": "running",
                "Status": {"State": "running", "Message": "started"},
            },
            {
                "ID": "task222222222",
                "ServiceID": "svc111111111111",
                "NodeID": "node222222222222",
                "Slot": 2,
                "DesiredState": "running",
                "Status": {"State": "running", "Message": "started"},
            },
        ],
    }


def test_settings_from_env_resolves_file_secrets(tmp_path: Path, monkeypatch: Any) -> None:
    secret_file = tmp_path / "secret_key.txt"
    db_pass_file = tmp_path / "pg_pass.txt"
    secret_file.write_text("file-loaded-super-secret-key-at-least-32-chars\n", encoding="utf-8")
    db_pass_file.write_text("pg-secret-from-file\n", encoding="utf-8")

    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "ENVIRONMENT=production",
                "DEBUG=false",
                "DOMAIN=app.example.com",
                f"SECRET_KEY_FILE={secret_file}",
                "POSTGRES_PASSWORD=",
                f"POSTGRES_PASSWORD_FILE={db_pass_file}",
                f"MISSING_TOKEN_FILE={tmp_path / 'does_not_exist.txt'}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    settings = Settings.from_env(base_dir=tmp_path)
    settings.validate()
    assert settings.secret_key == "file-loaded-super-secret-key-at-least-32-chars"
    assert settings.postgres_password == "pg-secret-from-file"

    # Explicit non-empty env var overrides *_FILE
    monkeypatch.setenv("POSTGRES_PASSWORD", "explicit-env-override")
    overridden = Settings.from_env(base_dir=tmp_path)
    assert overridden.postgres_password == "explicit-env-override"


@pytest.mark.asyncio
async def test_distributed_cron_dedup_and_cross_replica_presence() -> None:
    redis = _FakeRedisCluster()

    # 1. Two independent CronScheduler instances sharing Valkey/Redis must only enqueue once/min
    class _RecordingQueue:
        def __init__(self) -> None:
            self.enqueued: list[str] = []

        async def enqueue(
            self,
            task_name: str,
            *,
            payload: dict[str, Any] | None = None,
            queue: str = "default",
            max_attempts: int = 3,
            run_at: Any = None,
            db: Any = None,
        ) -> dict[str, Any]:
            self.enqueued.append(task_name)
            return {"task_name": task_name, "payload": payload, "queue": queue}

    sched_a = CronScheduler()
    sched_b = CronScheduler()
    sched_a.register(CronJob(name="nightly_cleanup", schedule="* * * * *", task_name="cleanup"))
    sched_b.register(CronJob(name="nightly_cleanup", schedule="* * * * *", task_name="cleanup"))

    q_a = _RecordingQueue()
    q_b = _RecordingQueue()
    tick = datetime(2026, 11, 29, 10, 30, 12, tzinfo=UTC)

    ran_a = await sched_a.run_due(now=tick, queue=q_a, redis=redis)  # type: ignore[arg-type]
    ran_b = await sched_b.run_due(now=tick, queue=q_b, redis=redis)  # type: ignore[arg-type]
    assert len(ran_a) == 1
    assert len(ran_b) == 0
    assert q_a.enqueued == ["cleanup"]
    assert q_b.enqueued == []

    # 2. Two independent PresenceTracker instances sharing Valkey/Redis see unified membership
    hub_a = ChannelHub()
    hub_b = ChannelHub()
    pres_a = PresenceTracker(hub_a, redis=redis)  # type: ignore[arg-type]
    pres_b = PresenceTracker(hub_b, redis=redis)  # type: ignore[arg-type]

    await pres_a.join("doc:1", "client-1", {"name": "Alice"})
    snap_after_b = await pres_b.join("doc:1", "client-2", {"name": "Bob"})
    ids = {m["client_id"] for m in snap_after_b}
    assert ids == {"client-1", "client-2"}

    listed_a = await pres_a.list_distributed("doc:1")
    assert {m["client_id"] for m in listed_a} == {"client-1", "client-2"}

    await pres_a.update("doc:1", "client-1", {"cursor": 42})
    listed_b = await pres_b.list_distributed("doc:1")
    alice = next(m for m in listed_b if m["client_id"] == "client-1")
    assert alice["meta"]["cursor"] == 42

    snap_after_leave = await pres_a.leave("doc:1", "client-1")
    assert [m["client_id"] for m in snap_after_leave] == ["client-2"]


@pytest.mark.asyncio
async def test_swarm_agent_security_redaction_and_live_client() -> None:
    payloads = _sample_docker_payloads()

    async def fake_docker(path: str) -> Any:
        return payloads[path]

    snap = normalize_cluster_snapshot(
        payloads["/info"],
        payloads["/swarm"],
        payloads["/nodes"],
        payloads["/services"],
        payloads["/tasks"],
    )
    assert snap["swarm_active"] is True
    assert snap["cluster_id"] == "cluster_abc123456789"
    assert snap["managers"] == 1
    assert snap["workers"] == 1
    assert len(snap["nodes"]) == 2
    assert snap["nodes"][0]["is_leader"] is True
    assert snap["nodes"][0]["cpus"] == 4.0
    assert snap["services"][0]["replicas_running"] == 2
    assert snap["services"][0]["replicas_desired"] == 2
    assert "JoinTokens" not in json.dumps(snap)
    assert "SWMTKN" not in json.dumps(snap)

    token = "swarm-agent-secret-token-xyz"

    # Method guard (405), auth guard (401), path allowlist guard (403)
    st_health, body_health = await handle_agent_request(
        "GET", "/health", {}, token=token, docker_fetcher=fake_docker
    )
    assert st_health == 200 and body_health["mode"] == "read-only"

    st_unauth, _ = await handle_agent_request(
        "GET", "/cluster", {}, token=token, docker_fetcher=fake_docker
    )
    assert st_unauth == 401

    st_post, _ = await handle_agent_request(
        "POST",
        "/nodes",
        {"Authorization": f"Bearer {token}"},
        token=token,
        docker_fetcher=fake_docker,
    )
    assert st_post == 405

    st_del, _ = await handle_agent_request(
        "DELETE",
        "/services/crapload_server",
        {"Authorization": f"Bearer {token}"},
        token=token,
        docker_fetcher=fake_docker,
    )
    assert st_del == 405

    for forbidden in ("/containers/json", "/secrets", "/exec/123", "/volumes"):
        st_forb, _ = await handle_agent_request(
            "GET",
            forbidden,
            {"Authorization": f"Bearer {token}"},
            token=token,
            docker_fetcher=fake_docker,
        )
        assert st_forb == 403

    # Spin up live loopback TCP server for SwarmClient HTTP round-trip
    handler = create_agent_protocol_handler(token=token, docker_fetcher=fake_docker)
    server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
    port = server.sockets[0].getsockname()[1]
    serve_task = asyncio.create_task(server.serve_forever())
    try:
        client = SwarmClient(f"http://127.0.0.1:{port}", token=token)
        cluster = await client.get_cluster_snapshot()
        assert cluster["available"] is True
        assert cluster["cluster_id"] == "cluster_abc123456789"
        assert "SWMTKN" not in json.dumps(cluster)
    finally:
        serve_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await serve_task
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_admin_swarm_readonly_route() -> None:
    payloads = _sample_docker_payloads()
    expected_snap = normalize_cluster_snapshot(
        payloads["/info"],
        payloads["/swarm"],
        payloads["/nodes"],
        payloads["/services"],
        payloads["/tasks"],
    )

    class _FakeSwarmClient:
        async def get_cluster_snapshot(self) -> dict[str, Any]:
            return expected_snap

    superuser = User(
        id="usr_root_01",
        email="root@crapload.dev",
        is_superuser=True,
        is_staff=True,
        is_active=True,
    )
    active_actor: dict[str, User | None] = {"user": None}

    async def attach_actor(request: Any, call_next: Any) -> Response:
        request.user = active_actor["user"]
        return await call_next(request)

    app = CraploadApp(
        settings=Settings(admin_allowed_ips=["127.0.0.0/8"]),
        router=admin_router(site=AdminSite(title="Swarm Admin"), prefix="/admin"),
        middleware=[ExceptionMiddleware(), attach_actor],
    )
    app.swarm_client = _FakeSwarmClient()  # type: ignore[attr-defined]
    client = TestClient(app)

    # Unauthenticated access is denied
    unauth = await client.get("/admin/swarm")
    assert unauth.status_code in {401, 403}

    # Authenticated superuser JSON + HTML
    active_actor["user"] = superuser
    json_resp = await client.get("/admin/swarm", headers={"accept": "application/json"})
    assert json_resp.status_code == 200
    data = json_resp.json()
    assert data["read_only"] is True
    assert len(data["nodes"]) == 2
    assert data["nodes"][0]["hostname"] == "vps-mgr-01"

    html_resp = await client.get("/admin/swarm")
    assert html_resp.status_code == 200
    assert "vps-mgr-01" in html_resp.text
    assert "vps-wrk-02" in html_resp.text
    assert "crapload.data=true" in html_resp.text
    assert "crapload swarm drain vps-mgr-01" in html_resp.text

    # POST is rejected (read-only view)
    post_resp = await client.post("/admin/swarm", json={"action": "drain"})
    assert post_resp.status_code == 405


def test_ops_swarm_scripts_starter_and_scaffold_doctor(
    tmp_path: Path, capsys: Any, monkeypatch: Any
) -> None:
    swarm_sh = REPO_ROOT / "ops" / "swarm.sh"
    provision_sh = REPO_ROOT / "ops" / "provision.sh"
    assert swarm_sh.is_file() and os.access(swarm_sh, os.X_OK)

    for script in (swarm_sh, provision_sh, REPO_ROOT / "ops" / "deploy.sh"):
        res = subprocess.run(
            ["bash", "-n", str(script)], capture_output=True, text=True, check=False
        )
        assert res.returncode == 0, res.stderr

    help_res = subprocess.run(
        [str(swarm_sh), "--help"], capture_output=True, text=True, check=False
    )
    assert help_res.returncode == 0
    assert "join-command" in help_res.stdout

    dry_res = subprocess.run(
        [
            "bash",
            str(provision_sh),
            "--dry-run",
            "--swarm-worker",
            "--registry",
            "100.79.129.73:5000",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry_res.returncode == 0, dry_res.stderr
    assert "tailscale0" in dry_res.stdout
    assert "7946" in dry_res.stdout
    assert "4789" in dry_res.stdout
    assert '"live-restore": false' in dry_res.stdout
    assert "100.79.129.73:5000" in dry_res.stdout

    # Starter Swarm stack verification
    starter = REPO_ROOT / "starter"
    stack_yml = starter / "docker-stack.yml"
    assert stack_yml.is_file()
    assert (starter / "docker-stack.dev.yml").is_file()
    assert (starter / "Dockerfile.caddy").is_file()
    assert (starter / "Dockerfile.ssr").is_file()

    stack_txt = stack_yml.read_text(encoding="utf-8")
    assert "node.labels.crapload.data == true" in stack_txt
    assert "node.labels.crapload.edge == true" in stack_txt
    assert "node.labels.crapload.registry == true" in stack_txt
    assert "swarm-agent" in stack_txt
    # server stays behind caddy on internal overlay network (no published ingress port)
    server_section = stack_txt.split("  server:", 1)[1].split("  worker:", 1)[0]
    assert "ports:" not in server_section

    # Scaffold project generates Swarm-ready stack + ops/ scripts + doctor scaling warnings
    created = scaffold_project("swarm-ready-app", target_dir=tmp_path, with_git=False)
    for expected in (
        "docker-stack.yml",
        "docker-stack.dev.yml",
        "Dockerfile",
        "Dockerfile.caddy",
        "Dockerfile.ssr",
        "ops/swarm.sh",
    ):
        assert (created / expected).is_file(), f"Missing scaffolded {expected}"

    (created / ".env").write_text(
        "\n".join(
            [
                "ENVIRONMENT=development",
                "SERVER_REPLICAS=3",
                "UVICORN_WORKERS=4",
                "DATABASE_POOL_MAX=10",
                "MEDIA_BACKEND=local",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(created)
    assert cli_main(["doctor", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    checks = {c["name"]: c for c in doc["checks"]}
    assert checks["swarm:db_pool_budget"]["status"] == "warn"
    assert checks["swarm:media_storage"]["status"] == "warn"
    assert checks["swarm:stack_file"]["status"] == "ok"
