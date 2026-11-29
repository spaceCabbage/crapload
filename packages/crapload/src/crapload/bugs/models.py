"""ORM models for Crapload in-app bug reporter."""

from __future__ import annotations

from typing import Any

from crapload.orm import BaseModel, Field, JSONField

BUG_SEVERITIES = frozenset({"low", "medium", "high", "critical"})
BUG_STATUSES = frozenset({"open", "triaged", "resolved", "closed"})


class BugReport(BaseModel):
    """Captured user bug report with console/network trace and correlated server logs."""

    table_name = "crapload_bug_reports"

    title: str = Field(max_length=200)
    description: str = Field(default="")
    severity: str = Field(max_length=20, default="medium", index=True)
    status: str = Field(max_length=20, default="open", index=True)
    page_url: str = Field(max_length=500, default="")
    user_agent: str = Field(max_length=300, default="")
    app_version: str = Field(max_length=40, default="")
    reporter_id: str = Field(max_length=26, default="", index=True)
    workspace_id: str = Field(max_length=26, default="", index=True)
    console_errors: list[dict[str, Any]] = JSONField(default_factory=list)
    network_errors: list[dict[str, Any]] = JSONField(default_factory=list)
    server_logs: str = Field(default="")
    attachment_path: str = Field(max_length=500, default="")


__all__ = ["BUG_SEVERITIES", "BUG_STATUSES", "BugReport"]
