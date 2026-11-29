"""Dev mailbox ORM model, in-memory store, and debug-only /dev/mailbox preview view."""

from __future__ import annotations

import contextlib
import html
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.cbv import AllowAny, APIView
from crapload.http.exceptions import NotFoundError
from crapload.http.response import HTMLResponse, JSONResponse, Response
from crapload.orm import BaseModel, Field, JSONField
from crapload.orm.fields import utc_now
from crapload.utils.ulid import generate_ulid

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.http.request import Request


class StoredEmail(BaseModel):
    """Persisted captured email for development inspection and testing."""

    to_addrs: list[str] = JSONField(default_factory=list, python_type=list)
    from_email: str = Field(max_length=254, default="", python_type=str)
    reply_to: str = Field(max_length=254, default="", python_type=str)
    subject: str = Field(max_length=500, default="", python_type=str)
    text_body: str = Field(default="", python_type=str)
    html_body: str = Field(default="", python_type=str)
    headers: dict[str, str] = JSONField(default_factory=dict, python_type=dict)
    backend: str = Field(max_length=50, default="mailbox", python_type=str)
    sent_at: datetime = Field(default_factory=utc_now, index=True, python_type=datetime)


@dataclass(slots=True)
class MemoryMailboxEntry:
    """In-memory captured email record used when no database pool is configured."""

    id: str = field(default_factory=generate_ulid)
    to_addrs: list[str] = field(default_factory=list)
    from_email: str = ""
    reply_to: str = ""
    subject: str = ""
    text_body: str = ""
    html_body: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    backend: str = "mailbox"
    sent_at: datetime = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "to_addrs": list(self.to_addrs),
            "from_email": self.from_email,
            "reply_to": self.reply_to,
            "subject": self.subject,
            "text_body": self.text_body,
            "html_body": self.html_body,
            "headers": dict(self.headers),
            "backend": self.backend,
            "sent_at": self.sent_at.isoformat() if self.sent_at else None,
        }


class MemoryMailboxStore:
    """Thread/async-safe in-memory mailbox storage for dev email inspection."""

    def __init__(self, max_entries: int = 200) -> None:
        self._entries: list[MemoryMailboxEntry] = []
        self._max_entries = max(1, int(max_entries))

    def append(self, entry: MemoryMailboxEntry) -> MemoryMailboxEntry:
        self._entries.insert(0, entry)
        if len(self._entries) > self._max_entries:
            del self._entries[self._max_entries :]
        return entry

    def list(self) -> list[MemoryMailboxEntry]:
        return list(self._entries)

    def get(self, entry_id: str) -> MemoryMailboxEntry | None:
        for entry in self._entries:
            if entry.id == entry_id:
                return entry
        return None

    def clear(self) -> None:
        self._entries.clear()


default_mailbox_store = MemoryMailboxStore()


def _serialize_email_record(record: StoredEmail | MemoryMailboxEntry) -> dict[str, Any]:
    if isinstance(record, MemoryMailboxEntry):
        return record.to_dict()
    return {
        "id": record.pk,
        "to_addrs": list(record.to_addrs or []),
        "from_email": record.from_email,
        "reply_to": record.reply_to,
        "subject": record.subject,
        "text_body": record.text_body,
        "html_body": record.html_body,
        "headers": dict(record.headers or {}),
        "backend": record.backend,
        "sent_at": record.sent_at.isoformat() if record.sent_at else None,
    }


def _wants_json(request: Request) -> bool:
    fmt = request.query_params.get("format", "").strip().lower()
    if fmt == "json":
        return True
    if fmt == "html":
        return False
    accept = request.headers.get("accept", "").lower()
    return "application/json" in accept and "text/html" not in accept


def _render_mailbox_html(
    items: list[dict[str, Any]],
    selected: dict[str, Any] | None = None,
) -> str:
    rows_html: list[str] = []
    for item in items:
        item_id = html.escape(str(item.get("id", "")))
        subj = html.escape(str(item.get("subject") or "(no subject)"))
        to_str = html.escape(", ".join(item.get("to_addrs") or []))
        sent_at = html.escape(str(item.get("sent_at") or ""))
        rows_html.append(
            f'<li><a href="?id={item_id}"><strong>{subj}</strong></a>'
            f' <span class="meta">To: {to_str} &middot; {sent_at}</span></li>'
        )
    list_markup = "".join(rows_html) or '<li class="empty">No captured emails yet.</li>'

    detail_markup = ""
    if selected is not None:
        subj = html.escape(str(selected.get("subject") or "(no subject)"))
        from_e = html.escape(str(selected.get("from_email") or ""))
        to_e = html.escape(", ".join(selected.get("to_addrs") or []))
        text_body = html.escape(str(selected.get("text_body") or ""))
        html_raw = str(selected.get("html_body") or "")
        iframe_html = (
            f'<iframe sandbox="" srcdoc="{html.escape(html_raw, quote=True)}" '
            f'style="width:100%;height:320px;border:1px solid #cbd5e1;border-radius:6px;"></iframe>'
            if html_raw
            else ""
        )
        detail_markup = (
            f'<section class="detail">'
            f"<h2>{subj}</h2>"
            f"<p><strong>From:</strong> {from_e}<br><strong>To:</strong> {to_e}</p>"
            f"{iframe_html}"
            f"<pre>{text_body}</pre>"
            f"</section>"
        )

    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<title>Crapload Dev Mailbox</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;color:#0f172a}"
        "h1{font-size:1.25rem}ul{list-style:none;padding:0}li{padding:.6rem .75rem;border:1px solid #e2e8f0;margin-bottom:.5rem;border-radius:6px}"
        ".meta{color:#64748b;font-size:.85rem}.detail{margin-top:1.5rem;padding:1rem;border:1px solid #cbd5e1;border-radius:8px}"
        "pre{background:#f8fafc;padding:.75rem;border-radius:6px;overflow-x:auto}</style></head>"
        f"<body><h1>Dev Mailbox ({len(items)})</h1><ul>{list_markup}</ul>{detail_markup}</body></html>"
    )


class MailboxDevView(APIView):
    """Debug-only ``/dev/mailbox`` inspector listing and previewing captured emails."""

    permission_classes = (AllowAny,)
    store: MemoryMailboxStore | None = None

    def _ensure_debug_enabled(self, request: Request) -> None:
        app = request.app
        is_debug = bool(app.settings.debug) if app is not None else False
        if not is_debug:
            raise NotFoundError("Not found")

    async def initial(self, request: Request, **kwargs: Any) -> None:
        self._ensure_debug_enabled(request)
        await super().initial(request, **kwargs)

    async def _load_items(self, request: Request) -> list[dict[str, Any]]:
        app = request.app
        db: DatabasePool | None = _resolve_default_db_or_none(app.db if app is not None else None)
        items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        if db is not None:
            with contextlib.suppress(Exception):
                rows = await StoredEmail.objects.order_by("-sent_at").limit(100).all(db=db)
                for row in rows:
                    serialized = _serialize_email_record(row)
                    items.append(serialized)
                    if serialized["id"]:
                        seen_ids.add(str(serialized["id"]))

        active_store = self.store or default_mailbox_store
        for entry in active_store.list():
            if entry.id not in seen_ids:
                items.append(entry.to_dict())

        return items

    async def get(self, request: Request, **kwargs: Any) -> Response:
        self._ensure_debug_enabled(request)
        items = await self._load_items(request)
        email_id = request.query_params.get("id") or kwargs.get("id")
        selected: dict[str, Any] | None = None
        if email_id:
            for item in items:
                if str(item.get("id")) == str(email_id):
                    selected = item
                    break
            if selected is None:
                raise NotFoundError("Email not found")
            if _wants_json(request):
                return JSONResponse(selected)
            return HTMLResponse(_render_mailbox_html(items, selected=selected))

        if _wants_json(request):
            return JSONResponse({"items": items, "total": len(items)})
        return HTMLResponse(_render_mailbox_html(items))

    async def delete(self, request: Request, **kwargs: Any) -> Response:
        self._ensure_debug_enabled(request)
        active_store = self.store or default_mailbox_store
        active_store.clear()
        app = request.app
        db: DatabasePool | None = _resolve_default_db_or_none(app.db if app is not None else None)
        if db is not None:
            with contextlib.suppress(Exception):
                await StoredEmail.objects.delete(db=db)
        return JSONResponse({"cleared": True})


__all__ = [
    "MailboxDevView",
    "MemoryMailboxEntry",
    "MemoryMailboxStore",
    "StoredEmail",
    "default_mailbox_store",
]
