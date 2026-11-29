"""Crapload Elixir-style LiveView actors, HTML diff engine, and JSON Patch."""

from __future__ import annotations

from crapload.live.diff import (
    SafeHTML,
    compute_html_diff,
    compute_json_patch,
    escape_html,
    html_format,
    safe_html,
)
from crapload.live.view import LiveActor, LiveRegistry, LiveSocket, LiveView

__all__ = [
    "LiveActor",
    "LiveRegistry",
    "LiveSocket",
    "LiveView",
    "SafeHTML",
    "compute_html_diff",
    "compute_json_patch",
    "escape_html",
    "html_format",
    "safe_html",
]
