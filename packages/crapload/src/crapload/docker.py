"""Pure-stdlib Docker Compose runner with .env port-override enforcement."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from crapload.config import Settings, parse_env_content

_SERVICE_LINE_RE = re.compile(r"^(?P<service>[A-Za-z0-9_.-]+?)\s*\|\s*(?P<body>.*)$")
_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


class DockerError(RuntimeError):
    """Raised when Docker or Docker Compose fails or is unavailable."""


def _is_valid_ipv4(value: str) -> bool:
    try:
        addr = ipaddress.ip_address(value.strip())
    except ValueError:
        return False
    return isinstance(addr, ipaddress.IPv4Address)


def detect_tailscale_ip() -> str:
    """Detect the host's Tailscale IPv4 address using ``tailscale ip -4`` or ``ip`` fallback."""
    env_ip = os.environ.get("TAILSCALE_IP", "").strip()
    if env_ip and _is_valid_ipv4(env_ip):
        return env_ip

    ts_bin = shutil.which("tailscale")
    if ts_bin:
        try:
            res = subprocess.run(
                [ts_bin, "ip", "-4"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    candidate = line.strip()
                    if candidate and _is_valid_ipv4(candidate):
                        return candidate
        except (OSError, subprocess.SubprocessError):
            pass

    ip_bin = shutil.which("ip")
    if ip_bin:
        try:
            res = subprocess.run(
                [ip_bin, "-4", "-o", "addr", "show", "dev", "tailscale0"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode == 0:
                for token in res.stdout.split():
                    addr_str = token.split("/", 1)[0]
                    if _is_valid_ipv4(addr_str):
                        addr = ipaddress.ip_address(addr_str)
                        if addr in _TAILSCALE_NET:
                            return addr_str
        except (OSError, subprocess.SubprocessError):
            pass

    raise DockerError(
        "Unable to detect Tailscale IPv4 address. Ensure tailscale0 is up or set TAILSCALE_IP."
    )


def _parse_log_line(raw_line: str) -> dict[str, Any]:
    """Parse a single ``docker compose logs`` output line into a structured dict."""
    service = "compose"
    body = raw_line
    match = _SERVICE_LINE_RE.match(raw_line)
    if match:
        service = match.group("service").strip()
        body = match.group("body")

    stripped = body.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                return {"service": service, **parsed}
        except json.JSONDecodeError:
            pass

    return {"service": service, "message": body}


@dataclass(slots=True)
class ComposeCommandResult:
    """Captured output from a ``docker compose`` command."""

    args: list[str]
    returncode: int
    stdout: str
    stderr: str


class DockerRunner:
    """Safe list-argv wrapper around ``docker compose`` with ``.env`` port bindings."""

    def __init__(
        self,
        project_dir: Path | str = ".",
        *,
        compose_file: Path | str | None = None,
        docker_bin: str | None = None,
    ) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.compose_file = self._resolve_compose_file(compose_file)
        self.docker_bin = docker_bin or shutil.which("docker") or "docker"

    def _resolve_compose_file(self, compose_file: Path | str | None) -> Path | None:
        if compose_file is not None:
            path = Path(compose_file)
            return path if path.is_absolute() else (self.project_dir / path)
        for candidate in (
            "docker-compose.yml",
            "docker-compose.yaml",
            "compose.yml",
            "compose.yaml",
        ):
            path = self.project_dir / candidate
            if path.is_file():
                return path
        return None

    def load_settings(self, env: str | None = None) -> Settings:
        """Load ``Settings`` for ``project_dir`` respecting optional ``env`` override."""
        env_vars: dict[str, str] = {}
        base_env = self.project_dir / ".env"
        if base_env.is_file():
            env_vars.update(parse_env_content(base_env.read_text(encoding="utf-8")))

        target_env = (
            env or os.environ.get("ENVIRONMENT") or env_vars.get("ENVIRONMENT") or "development"
        ).strip()
        prev = os.environ.get("ENVIRONMENT")
        os.environ["ENVIRONMENT"] = target_env
        try:
            return Settings.from_env(base_dir=self.project_dir)
        finally:
            if prev is None:
                os.environ.pop("ENVIRONMENT", None)
            else:
                os.environ["ENVIRONMENT"] = prev

    def build_env(
        self,
        *,
        env: str | None = None,
        ts: bool = False,
        extra_env: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        """Build subprocess env resolving all bind/port overrides from ``Settings``."""
        settings = self.load_settings(env=env)
        bind_ip = settings.bind_ip
        if ts:
            bind_ip = detect_tailscale_ip()

        resolved: dict[str, str] = dict(os.environ)
        resolved.update(
            {
                "ENVIRONMENT": settings.environment,
                "BIND_IP": bind_ip,
                "SERVER_HOST": settings.server_host,
                "SERVER_PORT": str(settings.server_port),
                "CLIENT_HOST": settings.client_host,
                "CLIENT_PORT": str(settings.client_port),
                "SSR_PORT": str(settings.ssr_port),
                "POSTGRES_PORT": str(settings.postgres_port),
                "POSTGRES_HOST_PORT": str(settings.postgres_host_port),
                "REDIS_PORT": str(settings.redis_port),
                "REDIS_HOST_PORT": str(settings.redis_host_port),
                "CADDY_HTTP_PORT": str(settings.caddy_http_port),
                "CADDY_HTTPS_PORT": str(settings.caddy_https_port),
            }
        )
        if extra_env:
            resolved.update({str(k): str(v) for k, v in extra_env.items()})
        return resolved

    def _base_compose_cmd(self, *, env: str | None = None) -> list[str]:
        cmd = [self.docker_bin, "compose"]
        if self.compose_file is not None:
            cmd.extend(["-f", str(self.compose_file)])
        if env:
            env_specific = self.project_dir / f".env.{env.strip().lower()}"
            if env_specific.is_file():
                cmd.extend(["--env-file", str(env_specific)])
        return cmd

    def _run(
        self,
        args: Sequence[str],
        *,
        env: str | None = None,
        ts: bool = False,
        capture_output: bool = True,
        check: bool = True,
        extra_env: Mapping[str, str] | None = None,
    ) -> ComposeCommandResult:
        cmd = [*self._base_compose_cmd(env=env), *args]
        proc_env = self.build_env(env=env, ts=ts, extra_env=extra_env)
        try:
            completed = subprocess.run(
                cmd,
                cwd=self.project_dir,
                env=proc_env,
                capture_output=capture_output,
                text=True,
                check=False,
            )
        except FileNotFoundError as exc:
            raise DockerError(f"Docker binary not found: {self.docker_bin}") from exc
        except subprocess.SubprocessError as exc:
            raise DockerError(f"Failed executing {' '.join(cmd)}: {exc}") from exc

        result = ComposeCommandResult(
            args=cmd,
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
        )
        if check and result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise DockerError(f"Command failed ({result.returncode}): {' '.join(cmd)}\n{detail}")
        return result

    def up(
        self,
        *,
        env: str | None = None,
        ts: bool = False,
        detach: bool = True,
        build: bool = False,
        services: Sequence[str] = (),
    ) -> ComposeCommandResult:
        """Start Docker Compose services with resolved bind/port environment variables."""
        args = ["up"]
        if detach:
            args.append("-d")
        if build:
            args.append("--build")
        args.extend(services)
        return self._run(args, env=env, ts=ts, capture_output=detach)

    def down(
        self,
        *,
        env: str | None = None,
        volumes: bool = False,
        remove_orphans: bool = True,
    ) -> ComposeCommandResult:
        """Stop and remove Docker Compose containers and networks."""
        args = ["down"]
        if volumes:
            args.append("-v")
        if remove_orphans:
            args.append("--remove-orphans")
        return self._run(args, env=env)

    def restart(
        self,
        *,
        env: str | None = None,
        services: Sequence[str] = (),
    ) -> ComposeCommandResult:
        """Restart running Docker Compose services."""
        args = ["restart", *services]
        return self._run(args, env=env)

    def ps(self, *, env: str | None = None) -> list[dict[str, Any]]:
        """Return parsed JSON status entries from ``docker compose ps --format json``."""
        res = self._run(["ps", "--format", "json"], env=env)
        entries: list[dict[str, Any]] = []
        raw = res.stdout.strip()
        if not raw:
            return entries
        if raw.startswith("["):
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [item for item in parsed if isinstance(item, dict)]
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                parsed_line = json.loads(line)
                if isinstance(parsed_line, dict):
                    entries.append(parsed_line)
            except json.JSONDecodeError:
                entries.append({"raw": line})
        return entries

    def logs(
        self,
        *,
        tail: int = 100,
        follow: bool = False,
        as_json: bool = False,
        env: str | None = None,
        services: Sequence[str] = (),
    ) -> list[dict[str, Any]] | str:
        """Fetch or stream container logs, optionally parsed as structured JSON."""
        args = ["logs", "--no-color", "--tail", str(max(0, int(tail)))]
        if follow and not as_json:
            args.append("-f")
            self._run([*args, *services], env=env, capture_output=False)
            return ""
        res = self._run([*args, *services], env=env)
        if not as_json:
            return res.stdout
        return [_parse_log_line(line) for line in res.stdout.splitlines() if line.strip()]

    def _resolve_stack_file(self, stack_file: Path | str | None) -> Path | None:
        if stack_file is not None:
            return Path(stack_file).resolve()
        for candidate in ("docker-stack.yml", "docker-stack.yaml"):
            path = self.project_dir / candidate
            if path.is_file():
                return path
        return None

    def stack_deploy(
        self,
        *,
        stack_name: str | None = None,
        stack_file: Path | str | None = None,
        dev: bool = False,
        env: str | None = None,
        ts: bool = False,
    ) -> ComposeCommandResult:
        """Deploy or update a Docker Swarm stack via ``docker stack deploy``."""
        settings = self.load_settings(env=env)
        resolved_stack = self._resolve_stack_file(stack_file)
        if resolved_stack is None:
            raise DockerError("No docker-stack.yml found in project directory.")
        name = stack_name or settings.stack_name or settings.project_name
        cmd = [self.docker_bin, "stack", "deploy", "-c", str(resolved_stack)]
        if dev:
            dev_file = resolved_stack.parent / "docker-stack.dev.yml"
            if dev_file.is_file():
                cmd.extend(["-c", str(dev_file)])
        cmd.extend(["--with-registry-auth", name])
        try:
            completed = subprocess.run(
                cmd,
                cwd=self.project_dir,
                env=self.build_env(env=env, ts=ts),
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            raise DockerError(f"Docker binary not found: {self.docker_bin}") from exc
        result = ComposeCommandResult(
            args=cmd,
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise DockerError(f"Command failed ({result.returncode}): {' '.join(cmd)}\n{detail}")
        return result

    def stack_rm(
        self,
        *,
        stack_name: str | None = None,
        env: str | None = None,
    ) -> ComposeCommandResult:
        """Remove a deployed Docker Swarm stack."""
        settings = self.load_settings(env=env)
        name = stack_name or settings.stack_name or settings.project_name
        cmd = [self.docker_bin, "stack", "rm", name]
        try:
            completed = subprocess.run(
                cmd,
                cwd=self.project_dir,
                env=self.build_env(env=env),
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            raise DockerError(f"Docker binary not found: {self.docker_bin}") from exc
        return ComposeCommandResult(
            args=cmd,
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
        )

    def stack_services(
        self,
        *,
        stack_name: str | None = None,
        env: str | None = None,
    ) -> list[dict[str, Any]]:
        """List services in a Docker Swarm stack via JSON lines."""
        settings = self.load_settings(env=env)
        name = stack_name or settings.stack_name or settings.project_name
        cmd = [self.docker_bin, "stack", "services", name, "--format", "json"]
        try:
            completed = subprocess.run(
                cmd,
                cwd=self.project_dir,
                env=self.build_env(env=env),
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            raise DockerError(f"Docker binary not found: {self.docker_bin}") from exc
        if completed.returncode != 0:
            return []
        entries: list[dict[str, Any]] = []
        for line in (completed.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    entries.append(parsed)
            except json.JSONDecodeError:
                entries.append({"raw": line})
        return entries

    def status(self, *, env: str | None = None) -> dict[str, Any]:
        """Return a combined status summary including resolved ports and compose services."""
        settings = self.load_settings(env=env)
        services: list[dict[str, Any]] = []
        docker_error: str | None = None
        try:
            services = self.ps(env=env)
        except DockerError as exc:
            docker_error = str(exc)

        return {
            "environment": settings.environment,
            "bind_ip": settings.bind_ip,
            "ports": {
                "server": settings.server_port,
                "client": settings.client_port,
                "ssr": settings.ssr_port,
                "postgres": settings.postgres_host_port,
                "redis": settings.redis_host_port,
                "caddy_http": settings.caddy_http_port,
                "caddy_https": settings.caddy_https_port,
            },
            "compose_file": str(self.compose_file) if self.compose_file else None,
            "services": services,
            "error": docker_error,
        }


__all__ = [
    "ComposeCommandResult",
    "DockerError",
    "DockerRunner",
    "detect_tailscale_ip",
]
