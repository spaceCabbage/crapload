"""Domain services for bug report creation, log correlation, screenshot saving, and AI export."""

from __future__ import annotations

import base64
import json
import re
import shutil
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from crapload.bugs.models import BUG_SEVERITIES, BUG_STATUSES, BugReport
from crapload.http.exceptions import BadRequestError, NotFoundError
from crapload.orm import DoesNotExist

_MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
_ALLOWED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
_REDACT_BEARER_RE = re.compile(r"(?i)\bbearer\s+[^\s,;\"']+")
_REDACT_HEADER_RE = re.compile(
    r"(?i)\b(authorization|cookie|set-cookie|x-api-key)\s*[:=]\s*[^\r\n]+"
)


def _redact_log_line(line: str) -> str:
    redacted = _REDACT_HEADER_RE.sub(lambda m: f"{m.group(1)}=[REDACTED]", line)
    return _REDACT_BEARER_RE.sub("Bearer [REDACTED]", redacted)


def correlate_recent_logs(log_dir: Path, *, max_lines: int = 80) -> str:
    """Read and redact tail lines from recent ``*.log`` files for bug triage correlation."""
    if not log_dir.is_dir():
        return ""
    log_files = sorted(
        (p for p in log_dir.rglob("*.log") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not log_files:
        return ""

    collected: list[str] = []
    remaining = max(1, max_lines)
    for log_file in log_files[:3]:
        if remaining <= 0:
            break
        try:
            with log_file.open("r", encoding="utf-8", errors="replace") as fh:
                tail = list(deque(fh, maxlen=remaining))
        except OSError:
            continue
        if tail:
            collected.append(f"=== {log_file.name} ===")
            collected.extend(_redact_log_line(ln.rstrip("\r\n")) for ln in tail)
            remaining -= len(tail)
    return "\n".join(collected)


def save_bug_attachment(
    attachment_base64: str,
    *,
    filename: str = "screenshot.png",
    output_dir: Path,
    bug_id: str,
) -> str:
    """Decode a base64 screenshot data URL safely up to 5 MB and return its relative path."""
    raw_b64 = attachment_base64.strip()
    if not raw_b64:
        return ""

    ext = Path(filename or "screenshot.png").suffix.lower()
    if raw_b64.startswith("data:") and "," in raw_b64:
        header, raw_b64 = raw_b64.split(",", 1)
        mime_part = header[5:].split(";", 1)[0].strip().lower()
        mime_ext_map = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/jpg": ".jpg",
            "image/webp": ".webp",
            "image/gif": ".gif",
        }
        ext = mime_ext_map.get(mime_part, ext)

    if ext not in _ALLOWED_IMAGE_EXTS:
        raise BadRequestError(
            "Bug attachment must be a PNG, JPEG, WebP, or GIF image",
            code="invalid_attachment_type",
        )

    try:
        decoded = base64.b64decode(raw_b64, validate=True)
    except Exception as exc:
        raise BadRequestError(
            "Invalid base64 encoding for bug attachment",
            code="invalid_attachment_data",
        ) from exc

    if len(decoded) > _MAX_ATTACHMENT_BYTES:
        raise BadRequestError(
            "Bug attachment exceeds 5 MB limit",
            code="attachment_too_large",
        )

    safe_stem = re.sub(r"[^a-zA-Z0-9._-]+", "_", Path(filename).stem).strip("._") or "screenshot"
    target_dir = output_dir / "bugs" / bug_id
    target_dir.mkdir(parents=True, exist_ok=True)
    target_file = target_dir / f"{safe_stem}{ext}"
    target_file.write_bytes(decoded)
    return f"bugs/{bug_id}/{target_file.name}"


def serialize_bug_report(bug: BugReport) -> dict[str, Any]:
    """Convert a ``BugReport`` model into an API JSON dictionary."""
    created_at = getattr(bug, "created_at", None)
    updated_at = getattr(bug, "updated_at", None)
    return {
        "id": str(bug.pk),
        "title": bug.title,
        "description": bug.description,
        "severity": bug.severity,
        "status": bug.status,
        "page_url": bug.page_url,
        "user_agent": bug.user_agent,
        "app_version": bug.app_version,
        "reporter_id": bug.reporter_id,
        "workspace_id": bug.workspace_id,
        "console_errors": list(bug.console_errors or []),
        "network_errors": list(bug.network_errors or []),
        "server_logs": bug.server_logs,
        "attachment_path": bug.attachment_path,
        "created_at": created_at.isoformat() if created_at is not None else None,
        "updated_at": updated_at.isoformat() if updated_at is not None else None,
    }


async def list_bug_reports(
    *,
    status: str = "",
    limit: int = 50,
    workspace_id: str = "",
    db: Any = None,
) -> list[BugReport]:
    """List recent bug reports ordered newest-first, optionally filtered by status/workspace."""
    qs = BugReport.objects.order_by("-created_at")
    if status and status.strip().lower() in BUG_STATUSES:
        qs = qs.filter(status=status.strip().lower())
    if workspace_id:
        qs = qs.filter(workspace_id=workspace_id)
    return await qs.limit(max(1, min(limit, 200))).all(db=db)


async def get_bug_report(bug_id: str, *, db: Any = None) -> BugReport:
    """Fetch a single bug report by ID or raise ``NotFoundError``."""
    try:
        return await BugReport.objects.get(id=bug_id, db=db)
    except DoesNotExist as exc:
        raise NotFoundError(f"BugReport {bug_id!r} not found") from exc


async def create_bug_report(
    data: dict[str, Any],
    *,
    reporter_id: str = "",
    workspace_id: str = "",
    app_version: str = "",
    user_agent: str = "",
    data_dir: Path = Path("data"),
    db: Any = None,
) -> BugReport:
    """Create a ``BugReport`` with correlated server logs and optional screenshot attachment."""
    title = str(data.get("title") or "").strip()
    if not title:
        raise BadRequestError("Bug title is required", code="title_required")

    severity = str(data.get("severity") or "medium").strip().lower()
    if severity not in BUG_SEVERITIES:
        severity = "medium"

    console_raw = data.get("console_errors") or []
    network_raw = data.get("network_errors") or []
    console_errors = list(console_raw)[:25] if isinstance(console_raw, list) else []
    network_errors = list(network_raw)[:25] if isinstance(network_raw, list) else []

    server_logs = correlate_recent_logs(Path(data_dir) / "logs", max_lines=80)
    bug = BugReport(
        title=title[:200],
        description=str(data.get("description") or "").strip(),
        severity=severity,
        status="open",
        page_url=str(data.get("page_url") or "")[:500],
        user_agent=(user_agent or str(data.get("user_agent") or ""))[:300],
        app_version=(app_version or str(data.get("app_version") or ""))[:40],
        reporter_id=str(reporter_id or "")[:26],
        workspace_id=str(workspace_id or "")[:26],
        console_errors=console_errors,
        network_errors=network_errors,
        server_logs=server_logs,
        attachment_path="",
    )

    attachment_b64 = str(data.get("attachment_base64") or "").strip()
    if attachment_b64:
        filename = str(data.get("attachment_filename") or "screenshot.png")
        bug.attachment_path = save_bug_attachment(
            attachment_b64,
            filename=filename,
            output_dir=Path(data_dir),
            bug_id=str(bug.pk),
        )

    await bug.save(db=db, force_insert=True)
    return bug


async def update_bug_report(
    bug_id: str,
    *,
    status: str | None = None,
    severity: str | None = None,
    db: Any = None,
) -> BugReport:
    """Update status and/or severity on an existing bug report."""
    bug = await get_bug_report(bug_id, db=db)
    if status is not None:
        cleaned_status = status.strip().lower()
        if cleaned_status not in BUG_STATUSES:
            raise BadRequestError(
                f"Invalid status {status!r}; expected one of {sorted(BUG_STATUSES)}",
                code="invalid_status",
            )
        bug.status = cleaned_status
    if severity is not None:
        cleaned_sev = severity.strip().lower()
        if cleaned_sev not in BUG_SEVERITIES:
            raise BadRequestError(
                f"Invalid severity {severity!r}; expected one of {sorted(BUG_SEVERITIES)}",
                code="invalid_severity",
            )
        bug.severity = cleaned_sev
    await bug.save(db=db, force_update=True)
    return bug


def export_bugs_for_ai(
    bugs: Sequence[BugReport],
    output_dir: Path,
    *,
    data_dir: Path = Path("data"),
) -> list[Path]:
    """Write AI-ready ``report.md``, ``report.json``, and screenshots under ``output_dir``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    exported_dirs: list[Path] = []
    for bug in bugs:
        bug_dir = output_dir / str(bug.pk)
        bug_dir.mkdir(parents=True, exist_ok=True)
        payload = serialize_bug_report(bug)
        (bug_dir / "report.json").write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

        console_block = json.dumps(payload["console_errors"], indent=2, ensure_ascii=False)
        network_block = json.dumps(payload["network_errors"], indent=2, ensure_ascii=False)
        logs_block = payload["server_logs"] or "(no server logs captured)"
        attachment_note = payload["attachment_path"] or "none"

        md = (
            f"# Bug Report {payload['id']}: {payload['title']}\n\n"
            f"- **Status**: `{payload['status']}`\n"
            f"- **Severity**: `{payload['severity']}`\n"
            f"- **App Version**: `{payload['app_version'] or 'unknown'}`\n"
            f"- **Page URL**: `{payload['page_url'] or 'unknown'}`\n"
            f"- **Reporter ID**: `{payload['reporter_id'] or 'anonymous'}`\n"
            f"- **Workspace ID**: `{payload['workspace_id'] or 'none'}`\n"
            f"- **Attachment**: `{attachment_note}`\n\n"
            f"## Description\n\n{payload['description'] or '_No description provided._'}\n\n"
            f"## Console Errors\n\n```json\n{console_block}\n```\n\n"
            f"## Failed Network Requests\n\n```json\n{network_block}\n```\n\n"
            f"## Correlated Server Logs\n\n```text\n{logs_block}\n```\n"
        )
        (bug_dir / "report.md").write_text(md, encoding="utf-8")

        if bug.attachment_path:
            src_att = Path(data_dir) / bug.attachment_path
            if src_att.is_file():
                shutil.copy2(src_att, bug_dir / src_att.name)

        exported_dirs.append(bug_dir)
    return exported_dirs


__all__ = [
    "correlate_recent_logs",
    "create_bug_report",
    "export_bugs_for_ai",
    "get_bug_report",
    "list_bug_reports",
    "save_bug_attachment",
    "serialize_bug_report",
    "update_bug_report",
]
