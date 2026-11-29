"""Built-in zero-dep in-app bug reporter with log correlation and AI triage exports."""

from __future__ import annotations

from crapload.bugs.models import BUG_SEVERITIES, BUG_STATUSES, BugReport
from crapload.bugs.services import (
    correlate_recent_logs,
    create_bug_report,
    export_bugs_for_ai,
    get_bug_report,
    list_bug_reports,
    save_bug_attachment,
    serialize_bug_report,
    update_bug_report,
)
from crapload.bugs.views import (
    BugReportDetailView,
    BugReportIn,
    BugReportListCreateView,
    BugReportPatchIn,
    bugs_router,
)

__all__ = [
    "BUG_SEVERITIES",
    "BUG_STATUSES",
    "BugReport",
    "BugReportDetailView",
    "BugReportIn",
    "BugReportListCreateView",
    "BugReportPatchIn",
    "bugs_router",
    "correlate_recent_logs",
    "create_bug_report",
    "export_bugs_for_ai",
    "get_bug_report",
    "list_bug_reports",
    "save_bug_attachment",
    "serialize_bug_report",
    "update_bug_report",
]
