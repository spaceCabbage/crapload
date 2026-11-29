"""Interactive Dev Error Page (HTML with 'Copy for AI') and AI-structured 500 trace."""

from __future__ import annotations

import json
import linecache
import traceback
from html import escape as escape_html
from typing import Any

from crapload.db.profiler import current_profiler
from crapload.http.request import Request
from crapload.logging import request_id_var

_SENSITIVE_HEADER_KEYS: frozenset[str] = frozenset(
    {"authorization", "cookie", "x-csrf-token", "x-api-key", "proxy-authorization"}
)


def _sanitized_headers(request: Request) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in request.headers.items():
        if k.lower() in _SENSITIVE_HEADER_KEYS:
            out[k] = "[REDACTED]"
        else:
            out[k] = v
    return out


def _extract_frames(exc: BaseException, limit: int = 8) -> list[dict[str, Any]]:
    tb_frames = traceback.extract_tb(exc.__traceback__) if exc.__traceback__ else []
    recent = tb_frames[-limit:]
    out: list[dict[str, Any]] = []
    for frame in recent:
        context_lines: list[str] = []
        start = max(1, frame.lineno - 3)
        end = frame.lineno + 3
        for ln in range(start, end + 1):
            src = linecache.getline(frame.filename, ln).rstrip("\n")
            marker = ">" if ln == frame.lineno else " "
            if src or ln == frame.lineno:
                context_lines.append(f"{marker} {ln:4d} | {src}")
        out.append(
            {
                "file": frame.filename,
                "line": frame.lineno,
                "function": frame.name,
                "code": frame.line or "",
                "context": "\n".join(context_lines),
            }
        )
    return out


def build_ai_error_payload(request: Request, exc: BaseException) -> dict[str, Any]:
    """Build structured JSON diagnostic payload for AI agents & API clients when DEBUG=true."""
    frames = _extract_frames(exc)
    last = frames[-1] if frames else {"file": "", "line": 0, "function": ""}
    profiler = current_profiler()
    sql_queries = (
        [
            {"sql": q.sql, "duration_ms": q.duration_ms, "caller": q.caller}
            for q in profiler.queries[-25:]
        ]
        if profiler is not None
        else []
    )
    n1_warnings = profiler.n1_warnings() if profiler is not None else []
    return {
        "error": str(exc),
        "code": "internal_server_error",
        "exception_type": type(exc).__name__,
        "file": last["file"],
        "line": last["line"],
        "function": last["function"],
        "request_id": request_id_var.get() or "",
        "method": request.method,
        "path": request.path,
        "headers": _sanitized_headers(request),
        "traceback_frames": frames,
        "sql_queries": sql_queries,
        "n1_warnings": n1_warnings,
        "hint": (
            f"Unhandled {type(exc).__name__} in {last['file']}:{last['line']} "
            f"during {request.method} {request.path}"
        ),
        "details": None,
    }


def render_debug_error_html(request: Request, exc: BaseException) -> str:
    """Render dark-mode interactive diagnostic HTML page with one-click 'Copy for AI'."""
    payload = build_ai_error_payload(request, exc)
    frames = payload["traceback_frames"]
    sql_queries = payload["sql_queries"]
    n1_warnings = payload["n1_warnings"]

    ai_md_lines = [
        f"### {payload['exception_type']}: {payload['error']}",
        f"- **Endpoint**: `{payload['method']} {payload['path']}` (request_id=`{payload['request_id'] or '-'}`)",
        f"- **Location**: `{payload['file']}:{payload['line']}` in `{payload['function']}()`",
        "",
        "#### Traceback",
        "```text",
    ]
    for fr in frames:
        ai_md_lines.append(f"{fr['file']}:{fr['line']} in {fr['function']}: {fr['code']}")
    ai_md_lines.append("```")
    if n1_warnings:
        ai_md_lines.append("\n#### N+1 Warnings")
        for w in n1_warnings:
            ai_md_lines.append(f"- {w['count']}x `{w['normalized_sql']}` ({w['total_ms']}ms)")
    ai_prompt_json = json.dumps("\n".join(ai_md_lines)).replace("</", "<\\/")

    frame_blocks: list[str] = []
    for fr in reversed(frames):
        frame_blocks.append(
            '<div class="frame">'
            f'<div class="frame-head"><strong>{escape_html(fr["function"])}</strong> '
            f"<span>{escape_html(fr['file'])}:{int(fr['line'])}</span></div>"
            f"<pre>{escape_html(fr['context'] or fr['code'])}</pre>"
            "</div>"
        )

    sql_section = ""
    if sql_queries:
        rows = "".join(
            f"<tr><td>{q['duration_ms']:.2f} ms</td><td><code>{escape_html(q['sql'])}</code></td></tr>"
            for q in sql_queries
        )
        sql_section = (
            '<div class="panel"><h2>Executed SQL Queries</h2>'
            f"<table><thead><tr><th>Time</th><th>SQL</th></tr></thead><tbody>{rows}</tbody></table>"
            "</div>"
        )

    header_rows = "".join(
        f"<tr><td><code>{escape_html(k)}</code></td><td><code>{escape_html(v)}</code></td></tr>"
        for k, v in sorted(payload["headers"].items())
    )

    nonce = escape_html(str(request.state.get("csp_nonce", "")))
    nonce_attr = f' nonce="{nonce}"' if nonce else ""
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{escape_html(payload['exception_type'])} — Crapload Debug</title>"
        "<style>"
        "body{font-family:system-ui,-apple-system,sans-serif;background:#090d16;color:#e2e8f0;margin:0;padding:24px;line-height:1.5}"
        ".wrap{max-width:1040px;margin:0 auto}.hero{background:#111827;border:1px solid #ef4444;border-radius:14px;padding:20px;margin-bottom:20px}"
        ".badge{display:inline-block;background:#7f1d1d;color:#fecaca;font-size:12px;font-weight:700;padding:3px 10px;border-radius:999px}"
        "h1{margin:8px 0 6px;font-size:24px;color:#fca5a5}button{background:#4f46e5;color:#fff;border:0;border-radius:8px;padding:9px 14px;font-weight:600;cursor:pointer;margin-top:10px}"
        ".panel,.frame{background:#111827;border:1px solid #1f2937;border-radius:12px;padding:16px;margin-bottom:14px}"
        ".frame-head{display:flex;justify-content:space-between;gap:12px;font-size:13px;color:#93c5fd;margin-bottom:8px}"
        "pre{background:#030712;border:1px solid #1e293b;border-radius:8px;padding:12px;overflow-x:auto;font-size:12px;color:#cbd5e1}"
        "table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #1f2937}"
        "</style></head><body><div class='wrap'><div class='hero'>"
        f"<span class='badge'>500 DEBUG TRACE &middot; {escape_html(payload['method'])} {escape_html(payload['path'])}</span>"
        f"<h1>{escape_html(payload['exception_type'])}: {escape_html(payload['error'])}</h1>"
        f"<div>Location: <code>{escape_html(payload['file'])}:{int(payload['line'])}</code></div>"
        '<button id="copy-ai-btn" type="button">Copy Error for AI</button>'
        "</div>"
        + "".join(frame_blocks)
        + sql_section
        + f'<div class="panel"><h2>Request Headers (Sanitized)</h2><table><tbody>{header_rows}</tbody></table></div>'
        "</div>"
        f"<script{nonce_attr}>"
        f"var _aiPrompt={ai_prompt_json};"
        "document.getElementById('copy-ai-btn').addEventListener('click',function(){"
        "if(navigator.clipboard){navigator.clipboard.writeText(_aiPrompt);}"
        "this.textContent='Copied AI Bug Report';});"
        "</script></body></html>"
    )


__all__ = ["build_ai_error_payload", "render_debug_error_html"]
