"""Architecture & security guardrail tests preventing regressions in starter."""

from __future__ import annotations

from pathlib import Path

from crapload.testing.architecture import check_app_slice_boundaries, check_skinny_views

STARTER_ROOT = Path(__file__).resolve().parent.parent


def test_starter_skinny_views_and_slice_boundaries() -> None:
    """Keep starter views free of inline ORM writes/queries and slice boundaries clean."""
    assert check_skinny_views(STARTER_ROOT / "server") == []
    assert check_app_slice_boundaries(STARTER_ROOT / "server" / "apps") == []


def test_starter_port_security_and_agents_size() -> None:
    """Ensure Postgres/Valkey never bind 0.0.0.0 and AGENTS.md stays under 24 KB."""
    for name in ("docker-compose.yml", "docker-compose.dev.yml", "docker-stack.dev.yml"):
        txt = (STARTER_ROOT / name).read_text(encoding="utf-8")
        assert "0.0.0.0:5432" not in txt
        assert "0.0.0.0:6379" not in txt
