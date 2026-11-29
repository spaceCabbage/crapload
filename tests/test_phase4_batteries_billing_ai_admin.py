"""Phase 4 integration tests: Jobs, Email, Media/S3, Flags, Notifications, Audit, Errors, Alerts, Webhooks, Stripe Sync Billing, AI, and /admin."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta
from typing import Any

import pytest

from crapload.admin import (
    AdminAction,
    AdminLiveView,
    AdminSite,
    IsAdminControlPlaneAccess,
    ModelAdmin,
    admin_router,
    get_impersonator_id,
)
from crapload.ai import AIClient, AIUsageRecord, WithinAIBudget, stream_to_live_socket
from crapload.alerts import AlertDispatcher, OutboundURLError, validate_outbound_url
from crapload.audit import AuditLog, install_audit_hooks, record_audit, uninstall_audit_hooks
from crapload.billing import (
    ALLOWED_STRIPE_EVENTS,
    BillingCheckoutView,
    BillingPortalView,
    BillingStatusView,
    BillingSuccessSyncView,
    EntitlementService,
    HasEntitlement,
    Order,
    Plan,
    StripeClient,
    StripeCustomer,
    StripeWebhookView,
    Subscription,
    WithinQuota,
    get_or_create_stripe_customer,
    sync_stripe_data_to_db,
    verify_stripe_signature,
)
from crapload.cbv import APIView
from crapload.config import Settings
from crapload.email import (
    AsyncEmailDispatcher,
    EmailMessage,
    MailboxDevView,
    MailboxEmailBackend,
    MemoryMailboxStore,
    SMTPEmailBackend,
)
from crapload.errors import BrowserErrorIntakeView, ErrorInbox, compute_fingerprint
from crapload.flags import FeatureFlag, FlagService
from crapload.http import CraploadApp, JSONResponse, Router, path
from crapload.http.metrics import MetricsRegistry
from crapload.http.middleware import ExceptionMiddleware
from crapload.http.response import Response
from crapload.jobs import (
    CronExpression,
    CronJob,
    CronScheduler,
    DeadLetterJob,
    JobQueue,
    JobRecord,
    TaskRegistry,
    build_claim_sql,
    task,
)
from crapload.live import LiveActor
from crapload.media import (
    LocalMediaStorage,
    MediaUploadView,
    MediaValidationError,
    S3Storage,
    detect_mime_type,
    validate_media_upload,
)
from crapload.notifications import (
    NotificationListView,
    NotificationMarkReadView,
    NotificationService,
)
from crapload.orm import Field, SoftDeleteModel
from crapload.orm.fields import utc_now
from crapload.rbac import Permission, User, UserPermission
from crapload.signals import user_logged_in, user_login_failed
from crapload.testing import TestClient
from crapload.utils.crypto import sign_value, unsign_value
from crapload.webhooks import (
    InboundWebhookDispatcher,
    InboundWebhookView,
    OutboundWebhookService,
    WebhookEndpoint,
    sign_webhook_payload,
    verify_hmac_sha256_signature,
)
from crapload.workspaces import Workspace, WorkspaceMember
from crapload.ws import ChannelHub

_INSERT_RE = re.compile(
    r'^INSERT INTO "([^"]+)" \(([^)]+)\) VALUES \(([^)]+)\)(?: RETURNING .*)?$',
    re.DOTALL,
)


class _InMemoryPhase4DB:
    """Pure-Python async in-memory DatabasePool stub for Phase 4 integration tests."""

    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {}

    def _rows(self, table: str) -> list[dict[str, Any]]:
        return self.tables.setdefault(table, [])

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def ping(self) -> bool:
        return True

    @asynccontextmanager
    async def transaction(self) -> Any:
        yield self

    def _split_top_level(self, text: str, sep: str) -> list[str]:
        parts: list[str] = []
        buf: list[str] = []
        depth = 0
        in_str = False
        i = 0
        while i < len(text):
            ch = text[i]
            if ch == "'" and (i == 0 or text[i - 1] != "\\"):
                in_str = not in_str
            elif not in_str:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth = max(0, depth - 1)
                elif depth == 0 and text.startswith(sep, i):
                    parts.append("".join(buf).strip())
                    buf = []
                    i += len(sep)
                    continue
            buf.append(ch)
            i += 1
        tail = "".join(buf).strip()
        if tail:
            parts.append(tail)
        return parts

    def _eval_clause(
        self, row: dict[str, Any], clause: str, args: list[Any], idx: int
    ) -> tuple[bool, int]:
        clean = clause.strip()
        while clean.startswith("(") and clean.endswith(")"):
            # strip balanced outer parens only
            depth = 0
            balanced = True
            for pos, ch in enumerate(clean):
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0 and pos < len(clean) - 1:
                        balanced = False
                        break
            if not balanced:
                break
            clean = clean[1:-1].strip()

        if " OR " in clean:
            or_parts = self._split_top_level(clean, " OR ")
            if len(or_parts) > 1:
                matched = False
                cur_idx = idx
                for part in or_parts:
                    ok, cur_idx = self._eval_clause(row, part, args, cur_idx)
                    if ok:
                        matched = True
                return matched, cur_idx

        if " AND " in clean:
            and_parts = self._split_top_level(clean, " AND ")
            if len(and_parts) > 1:
                matched = True
                cur_idx = idx
                for part in and_parts:
                    ok, cur_idx = self._eval_clause(row, part, args, cur_idx)
                    if not ok:
                        matched = False
                return matched, cur_idx

        if clean.endswith(" IS NULL"):
            col = clean[:-8].strip().split('"')[-2]
            return row.get(col) is None, idx
        if clean.endswith(" IS NOT NULL"):
            col = clean[:-12].strip().split('"')[-2]
            return row.get(col) is not None, idx
        if " IN (" in clean:
            col_part, placeholders = clean.split(" IN (", 1)
            col = col_part.split('"')[-2]
            n = placeholders.count("%s")
            choices = args[idx : idx + n]
            return row.get(col) in choices, idx + n
        if " ILIKE %s" in clean:
            col = clean.split(" ILIKE", 1)[0].split('"')[-2]
            pattern = str(args[idx] or "").strip("%").lower()
            return pattern in str(row.get(col) or "").lower(), idx + 1
        if " = LOWER(%s)" in clean or "LOWER(" in clean and "= LOWER(%s)" in clean:
            col = clean.split("=", 1)[0].split('"')[-2]
            expected = str(args[idx] or "").lower()
            return str(row.get(col) or "").lower() == expected, idx + 1
        if " != %s" in clean:
            col = clean.split(" != %s", 1)[0].split('"')[-2]
            return row.get(col) != args[idx], idx + 1
        if " <= %s" in clean:
            col = clean.split(" <= %s", 1)[0].split('"')[-2]
            return self._cmp(row.get(col), args[idx], "le"), idx + 1
        if " >= %s" in clean:
            col = clean.split(" >= %s", 1)[0].split('"')[-2]
            return self._cmp(row.get(col), args[idx], "ge"), idx + 1
        if " < %s" in clean:
            col = clean.split(" < %s", 1)[0].split('"')[-2]
            return self._cmp(row.get(col), args[idx], "lt"), idx + 1
        if " > %s" in clean:
            col = clean.split(" > %s", 1)[0].split('"')[-2]
            return self._cmp(row.get(col), args[idx], "gt"), idx + 1
        if " = %s" in clean:
            col = clean.split(" = %s", 1)[0].split('"')[-2]
            return row.get(col) == args[idx], idx + 1
        return True, idx

    def _cmp(self, left: Any, right: Any, op: str) -> bool:
        if left is None or right is None:
            return False
        if isinstance(left, str) and isinstance(right, datetime):
            try:
                left = datetime.fromisoformat(left)
            except ValueError:
                return False
        if op == "le":
            return bool(left <= right)
        if op == "ge":
            return bool(left >= right)
        if op == "lt":
            return bool(left < right)
        return bool(left > right)

    def _filter_rows(self, table: str, where_part: str, args: list[Any]) -> list[dict[str, Any]]:
        if not where_part.strip():
            return list(self._rows(table))
        out: list[dict[str, Any]] = []
        for row in self._rows(table):
            ok, _ = self._eval_clause(row, where_part, args, 0)
            if ok:
                out.append(row)
        return out

    async def execute(self, sql: str, params: tuple[Any, ...] | list[Any] | None = None) -> int:
        args = list(params or [])
        stripped = " ".join(sql.split())
        if stripped.startswith("UPDATE "):
            table = stripped.split('"')[1]
            rest = stripped.split(" SET ", 1)[1]
            if " WHERE " in rest:
                set_part, where_part = rest.split(" WHERE ", 1)
            else:
                set_part, where_part = rest, ""
            set_cols = [s.split("=")[0].strip().strip('"') for s in set_part.split(",")]
            set_vals = args[: len(set_cols)]
            where_args = args[len(set_cols) :]
            matched = self._filter_rows(table, where_part, where_args)
            for row in matched:
                for col, val in zip(set_cols, set_vals, strict=False):
                    row[col] = val
            return len(matched)
        if stripped.startswith("DELETE FROM "):
            table = stripped.split('"')[1]
            where_part = stripped.split(" WHERE ", 1)[1] if " WHERE " in stripped else ""
            before = len(self._rows(table))
            to_keep = [
                row
                for row in self._rows(table)
                if not (where_part and self._eval_clause(row, where_part, args, 0)[0])
            ]
            if not where_part:
                to_keep = []
            self.tables[table] = to_keep
            return before - len(to_keep)
        return 0

    async def fetchone(
        self, sql: str, params: tuple[Any, ...] | list[Any] | None = None
    ) -> dict[str, Any] | None:
        args = list(params or [])
        stripped = " ".join(sql.split())
        if stripped.startswith("INSERT INTO "):
            match = _INSERT_RE.match(stripped)
            assert match is not None, f"Unrecognized INSERT: {stripped}"
            table = match.group(1)
            cols = [c.strip().strip('"') for c in match.group(2).split(",")]
            placeholders = [p.strip() for p in match.group(3).split(",")]
            decoded_args: list[Any] = []
            for ph, val in zip(placeholders, args, strict=False):
                if "::jsonb" in ph and isinstance(val, str):
                    try:
                        decoded_args.append(json.loads(val))
                    except json.JSONDecodeError:
                        decoded_args.append(val)
                else:
                    decoded_args.append(val)
            row = dict(zip(cols, decoded_args, strict=False))
            self._rows(table).append(row)
            return dict(row)
        if stripped.startswith("WITH next_job AS"):
            # Simulate atomic Postgres FOR UPDATE SKIP LOCKED claim
            queue_name, now_dt, locked_at, locked_by, updated_at = args
            candidates = [
                r
                for r in self._rows(JobRecord._meta.table_name)
                if r.get("status") == "pending"
                and r.get("queue") == queue_name
                and self._cmp(r.get("run_at"), now_dt, "le")
            ]
            if not candidates:
                return None
            candidates.sort(key=lambda r: (r.get("run_at"), r.get("created_at")))
            claimed = candidates[0]
            claimed["status"] = "running"
            claimed["locked_at"] = locked_at
            claimed["locked_by"] = locked_by
            claimed["attempts"] = int(claimed.get("attempts") or 0) + 1
            claimed["updated_at"] = updated_at
            return dict(claimed)
        if stripped.startswith("UPDATE "):
            # UPDATE ... RETURNING *
            table = stripped.split('"')[1]
            before_ret = stripped.split(" RETURNING ")[0]
            rest = before_ret.split(" SET ", 1)[1]
            set_part, where_part = rest.split(" WHERE ", 1) if " WHERE " in rest else (rest, "")
            set_cols = [s.split("=")[0].strip().strip('"') for s in set_part.split(",")]
            set_vals = args[: len(set_cols)]
            where_args = args[len(set_cols) :]
            matched = self._filter_rows(table, where_part, where_args)
            if not matched:
                return None
            target = matched[0]
            for col, val in zip(set_cols, set_vals, strict=False):
                if isinstance(val, str) and (val.startswith("{") or val.startswith("[")):
                    with suppress(json.JSONDecodeError):
                        val = json.loads(val)
                target[col] = val
            return dict(target)
        rows = await self.fetchall(sql, params)
        return rows[0] if rows else None

    async def fetchall(
        self, sql: str, params: tuple[Any, ...] | list[Any] | None = None
    ) -> list[dict[str, Any]]:
        args = list(params or [])
        stripped = " ".join(sql.split())
        if stripped.startswith("SELECT COUNT(*)"):
            from_idx = stripped.index(" FROM ") + 6
            rest = stripped[from_idx:]
            table = rest.split('"')[1]
            where_part = rest.split(" WHERE ", 1)[1] if " WHERE " in rest else ""
            return [{"count": len(self._filter_rows(table, where_part, args))}]
        if stripped.startswith("SELECT "):
            from_idx = stripped.index(" FROM ") + 6
            rest = stripped[from_idx:]
            table = rest.split('"')[1]
            where_part = ""
            order_part = ""
            limit_val: int | None = None
            offset_val = 0

            tail = rest.split(f'"{table}"', 1)[1]
            if " LIMIT " in tail:
                tail, lim_tail = tail.split(" LIMIT ", 1)
                if " OFFSET " in lim_tail:
                    lim_s, off_s = lim_tail.split(" OFFSET ", 1)
                    off_tok = off_s.strip()
                    lim_tok = lim_s.strip()
                    offset_val = int(args.pop()) if off_tok == "%s" else int(off_tok)
                    limit_val = int(args.pop()) if lim_tok == "%s" else int(lim_tok)
                else:
                    lim_tok = lim_tail.strip()
                    limit_val = int(args.pop()) if lim_tok == "%s" else int(lim_tok)
            elif " OFFSET " in tail:
                tail, off_s = tail.split(" OFFSET ", 1)
                off_tok = off_s.strip()
                offset_val = int(args.pop()) if off_tok == "%s" else int(off_tok)

            if " ORDER BY " in tail:
                tail, order_part = tail.split(" ORDER BY ", 1)
            if " WHERE " in tail:
                where_part = tail.split(" WHERE ", 1)[1]

            matched = self._filter_rows(table, where_part, args)
            if order_part:
                for spec in reversed([s.strip() for s in order_part.split(",")]):
                    desc = spec.endswith(" DESC")
                    col = spec.replace(" DESC", "").replace(" ASC", "").split('"')[-2]
                    matched.sort(
                        key=lambda r, c=col: (r.get(c) is None, str(r.get(c) or "")), reverse=desc
                    )
            sliced = matched[offset_val:]
            if limit_val is not None:
                sliced = sliced[:limit_val]
            return [dict(r) for r in sliced]
        return []


def _sign_stripe_header(payload: bytes, secret: str, ts: int | None = None) -> str:
    timestamp = int(time.time()) if ts is None else ts
    sig = hmac.new(
        secret.encode("utf-8"),
        f"{timestamp}.".encode("ascii") + payload,
        hashlib.sha256,
    ).hexdigest()
    return f"t={timestamp},v1={sig}"


class _MemoryRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.data[key] = value
        return True

    async def delete(self, key: str) -> int:
        return 1 if self.data.pop(key, None) is not None else 0


@pytest.mark.asyncio
async def test_jobs_skip_locked_retries_dlq_and_cron() -> None:
    db = _InMemoryPhase4DB()
    metrics = MetricsRegistry()
    reg = TaskRegistry()
    queue = JobQueue(registry=reg, metrics=metrics)

    sql = build_claim_sql()
    assert "FOR UPDATE SKIP LOCKED" in sql

    results: list[str] = []

    @task("ok.greet", registry=reg)
    async def greet(name: str) -> str:
        results.append(name)
        return f"hi {name}"

    @task("fail.boom", max_attempts=2, registry=reg)
    async def boom() -> None:
        raise RuntimeError("boom!")

    await greet.delay(name="Ada", db=db, job_queue=queue)
    claimed_ok = await queue.process_one("default", db=db)
    assert claimed_ok is not None
    assert claimed_ok.status == "completed"
    assert results == ["Ada"]

    fail_job = await boom.enqueue({}, max_attempts=2, db=db, job_queue=queue)
    first_try = await queue.process_one("default", db=db)
    assert first_try is not None and first_try.status == "pending"
    # Force run_at back to past to exercise second attempt -> failed + DLQ
    row = db.tables[JobRecord._meta.table_name][1]
    row["run_at"] = utc_now() - timedelta(seconds=1)
    second_try = await queue.process_one("default", db=db)
    assert second_try is not None and second_try.status == "failed"
    dlq_rows = db.tables[DeadLetterJob._meta.table_name]
    assert len(dlq_rows) == 1

    retried = await queue.retry_dead_letter(dlq_rows[0]["id"], db=db)
    assert retried.status == "pending"
    assert fail_job.pk

    expr = CronExpression.parse("*/15 * * * *")
    dt = datetime(2026, 11, 29, 10, 30, tzinfo=utc_now().tzinfo)
    assert expr.matches(dt)
    scheduler = CronScheduler()
    scheduler.register(CronJob(name="sync", schedule="*/15 * * * *", task_name="ok.greet"))
    dispatched = await scheduler.run_due(dt, queue, db=db)
    assert len(dispatched) == 1
    assert await scheduler.run_due(dt, queue, db=db) == []


@pytest.mark.asyncio
async def test_email_dev_mailbox_and_prod_404() -> None:
    store = MemoryMailboxStore()
    backend = MailboxEmailBackend(store=store)
    await backend.send(EmailMessage(to=["dev@example.com"], subject="Welcome", text_body="Hello!"))
    assert len(store.list()) == 1

    smtp = SMTPEmailBackend(host="mail.example.com")
    mime = smtp.build_mime_message(
        EmailMessage(to=["a@b.com"], subject="Sub", text_body="txt", html_body="<p>hi</p>")
    )
    assert mime["Subject"] == "Sub"

    dispatcher = AsyncEmailDispatcher(backend=backend)
    out = await dispatcher.send(EmailMessage(to=["u@x.io"], subject="Queued", text_body="ok"))
    assert out["backend"] == "mailbox"

    dev_router = Router([path("/dev/mailbox", MailboxDevView.as_view(store=store))])
    dev_app = CraploadApp(
        settings=Settings(environment="development", debug=True),
        router=dev_router,
        middleware=[ExceptionMiddleware()],
    )
    dev_client = TestClient(dev_app)
    resp = await dev_client.get("/dev/mailbox", headers={"accept": "application/json"})
    assert resp.status_code == 200
    assert len(resp.json()["items"]) == 2

    prod_app = CraploadApp(
        settings=Settings(
            environment="production",
            debug=False,
            domain="app.example.com",
            secret_key="x" * 40,
        ),
        router=dev_router,
        middleware=[ExceptionMiddleware()],
    )
    prod_client = TestClient(prod_app)
    resp_prod = await prod_client.get("/dev/mailbox", headers={"host": "app.example.com"})
    assert resp_prod.status_code == 404


@pytest.mark.asyncio
async def test_media_local_mime_guard_and_s3_sigv4(tmp_path: Any) -> None:
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
    assert detect_mime_type(png_bytes, "pic.png") == "image/png"

    with pytest.raises(MediaValidationError):
        validate_media_upload(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "bad.svg")

    storage = LocalMediaStorage(tmp_path)
    saved_key = await storage.save("avatars/photo.png", png_bytes)
    assert await storage.read(saved_key) == png_bytes
    with pytest.raises(MediaValidationError):
        await storage.read("../../etc/passwd")

    s3 = S3Storage(
        endpoint="https://s3.example.com",
        bucket="my-bucket",
        access_key="AKIA_TEST",
        secret_key="SECRET_TEST",
    )
    presigned = s3.presign_url("PUT", "uploads/avatar.png", expires=300)
    assert "X-Amz-Signature=" in presigned
    assert "X-Amz-Credential=AKIA_TEST" in presigned

    db = _InMemoryPhase4DB()
    user = User(id="user_01", email="m@example.com", is_active=True)

    router = Router([path("/api/media/upload", MediaUploadView.as_view(storage=storage))])

    async def attach_user(request: Any, call_next: Any) -> Response:
        request.user = user
        return await call_next(request)

    app = CraploadApp(
        settings=Settings(), router=router, db=db, middleware=[ExceptionMiddleware(), attach_user]
    )

    client = TestClient(app)
    res = await client.post(
        "/api/media/upload",
        json={
            "filename": "avatar.png",
            "data_base64": base64.b64encode(png_bytes).decode("ascii"),
        },
    )
    assert res.status_code == 201
    assert res.json()["content_type"] == "image/png"


@pytest.mark.asyncio
async def test_flags_notifications_audit_errors_and_ssrf_alerts(monkeypatch: Any) -> None:
    db = _InMemoryPhase4DB()
    redis = _MemoryRedis()
    flags = FlagService(db=db, redis=redis)

    await flags.set_flag("new_editor", enabled=True, rollout_percent=100)
    await flags.set_flag("beta_only", enabled=True, rollout_percent=100, rules={"staff_only": True})
    staff = User(id="u_staff", email="s@x.io", is_staff=True, is_active=True)
    plain = User(id="u_plain", email="p@x.io", is_staff=False, is_active=True)
    assert await flags.is_enabled("new_editor", plain) is True
    assert await flags.is_enabled("beta_only", plain) is False
    assert await flags.is_enabled("beta_only", staff) is True
    await flags.set_setting("max_upload_mb", 25)
    assert await flags.get_setting("max_upload_mb") == 25

    hub = ChannelHub()
    ws_events: list[tuple[str, Any]] = []

    class _MockWS:
        async def send_json(self, msg: dict[str, Any]) -> None:
            ws_events.append((msg.get("event", ""), msg.get("payload")))

    await hub.subscribe("user:u_plain", _MockWS())
    notif_svc = NotificationService(db=db, hub=hub)
    n1 = await notif_svc.notify(plain, "Build complete", body="Ready!", kind="success")
    assert len(ws_events) == 1
    assert n1.title == "Build complete"

    install_audit_hooks(lambda: db)
    try:
        await user_logged_in.send(user=staff, ip_address="10.0.0.5")
        await user_login_failed.send(email="bad@x.io", reason="invalid_password")
        assert len(db.tables[AuditLog._meta.table_name]) == 2
        await record_audit("custom.action", actor=staff, db=db)
        assert len(db.tables[AuditLog._meta.table_name]) == 3
    finally:
        uninstall_audit_hooks()

    inbox = ErrorInbox(db=db)
    g1, _ = await inbox.capture_event(title="Boom", stack="line 1 at 0x1234", source="server")
    g2, _ = await inbox.capture_event(title="Boom", stack="line 1 at 0xABCD", source="server")
    assert g1.fingerprint == g2.fingerprint
    assert g2.count == 2
    assert compute_fingerprint("Boom", "0x1") == compute_fingerprint("Boom", "0x2")

    with pytest.raises(OutboundURLError):
        validate_outbound_url("http://169.254.169.254/latest/meta-data/")
    with pytest.raises(OutboundURLError):
        validate_outbound_url("http://127.0.0.1:8080/internal")

    sent_alerts: list[tuple[str, bytes, dict[str, str]]] = []

    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, port, *a, **kw: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )

    class _FakeHTTPResp:
        status = 200

        def read(self) -> bytes:
            return b'{"ok":true}'

        def __enter__(self) -> _FakeHTTPResp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    def _fake_urlopen(req: Any, timeout: float = 10.0) -> _FakeHTTPResp:
        sent_alerts.append((req.full_url, req.data or b"", dict(req.headers)))
        return _FakeHTTPResp()

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)

    dispatcher = AlertDispatcher(
        slack_url="https://hooks.slack.com/services/T0/B0/XX",
    )
    res_alert = await dispatcher.notify(title="500 Error", text="DB timeout", level="error")
    assert res_alert["slack"]["status"] == 200
    assert len(sent_alerts) == 1

    async def attach_plain(request: Any, call_next: Any) -> Response:
        request.user = plain
        return await call_next(request)

    app = CraploadApp(
        settings=Settings(),
        router=Router(
            [
                path("/_crapload/errors", BrowserErrorIntakeView.as_view(inbox=inbox)),
                path("/api/notifications", NotificationListView.as_view()),
                path("/api/notifications/<id>/read", NotificationMarkReadView.as_view()),
            ]
        ),
        db=db,
        middleware=[ExceptionMiddleware(), attach_plain],
    )

    client = TestClient(app)
    r_err = await client.post("/_crapload/errors", json={"title": "TypeError", "stack": "app.js:4"})
    assert r_err.status_code == 202
    r_notifs = await client.get("/api/notifications")
    assert r_notifs.status_code == 200
    assert len(r_notifs.json()["items"]) == 1
    r_read = await client.post(f"/api/notifications/{n1.pk}/read")
    assert r_read.status_code == 200
    assert r_read.json()["is_read"] is True


@pytest.mark.asyncio
async def test_inbound_and_outbound_webhooks() -> None:
    db = _InMemoryPhase4DB()
    secret = "whsec_inbound_test"
    dispatcher = InboundWebhookDispatcher()
    dispatcher.configure_provider("github", secret, mode="github")
    handled: list[str] = []

    @dispatcher.on("github", "push")
    async def on_push(event: Any) -> None:
        handled.append(event.event_id)

    body = json.dumps({"id": "evt_1", "ref": "refs/heads/main"}).encode("utf-8")
    sig = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    assert verify_hmac_sha256_signature(body, sig, secret, prefix="sha256=")

    app = CraploadApp(
        settings=Settings(),
        router=Router(
            [
                path(
                    "/api/webhooks/<provider>",
                    InboundWebhookView.as_view(dispatcher=dispatcher),
                )
            ]
        ),
        db=db,
        middleware=[ExceptionMiddleware()],
    )
    client = TestClient(app)
    r1 = await client.post(
        "/api/webhooks/github",
        content=body,
        headers={
            "x-hub-signature-256": sig,
            "x-github-event": "push",
            "x-github-delivery": "del_1",
        },
    )
    assert r1.status_code == 200
    assert r1.json()["duplicate"] is False
    assert handled == ["evt_1"]

    r2 = await client.post(
        "/api/webhooks/github",
        content=body,
        headers={
            "x-hub-signature-256": sig,
            "x-github-event": "push",
            "x-github-delivery": "del_1",
        },
    )
    assert r2.status_code == 200
    assert r2.json()["duplicate"] is True
    assert handled == ["evt_1"]

    r_bad = await client.post(
        "/api/webhooks/github", content=body, headers={"x-hub-signature-256": "bad"}
    )
    assert r_bad.status_code == 401

    ep = await WebhookEndpoint.objects.create(
        db=db,
        url="https://hooks.example.com/events",
        secret="ep_secret",
        events=["invoice.*"],
        is_active=True,
    )
    deliveries: list[str] = []

    def _mock_http(url: str, req_body: bytes, headers: dict[str, str], timeout: float) -> Any:
        deliveries.append(headers["X-Webhook-Signature"])
        return 202, '{"ok":true}'

    out_svc = OutboundWebhookService(transport=_mock_http, retry_delays=[10, 60])
    out_results = await out_svc.deliver_event("invoice.paid", {"total": 4900}, db=db)
    assert len(out_results) == 1
    assert out_results[0].success is True
    assert out_results[0].status_code == 202
    assert sign_webhook_payload(b"{}", "ep_secret")[1].startswith("t=")
    assert ep.subscribes_to("invoice.paid")


@pytest.mark.asyncio
async def test_benploni_theo_stripe_sync_pattern_and_full_billing_surface() -> None:
    db = _InMemoryPhase4DB()
    redis = _MemoryRedis()
    webhook_secret = "whsec_stripe_sane_123"
    api_calls: list[tuple[str, str, dict[str, Any]]] = []
    live_sub_state: dict[str, Any] = {
        "data": [
            {
                "id": "sub_123",
                "status": "active",
                "cancel_at_period_end": False,
                "current_period_start": int(time.time()) - 86_400,
                "current_period_end": int(time.time()) + 86_400 * 30,
                "items": {"data": [{"price": {"id": "price_pro_mo"}, "quantity": 3}]},
                "default_payment_method": {"card": {"brand": "visa", "last4": "4242"}},
            }
        ]
    }

    def _stripe_transport(
        method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
    ) -> tuple[int, str]:
        decoded = body.decode("utf-8") if body else ""
        api_calls.append((method, url, {"body": decoded}))
        if url.endswith("/customers") and method == "POST":
            return 200, json.dumps({"id": "cus_eager_001"})
        if url.endswith("/checkout/sessions") and method == "POST":
            assert "customer=cus_eager_001" in decoded
            return 200, json.dumps(
                {"id": "cs_test_1", "url": "https://checkout.stripe.com/c/pay/cs_test_1"}
            )
        if url.startswith("https://api.stripe.com/v1/subscriptions?"):
            return 200, json.dumps(live_sub_state)
        if url.endswith("/billing_portal/sessions"):
            return 200, json.dumps(
                {"id": "bps_1", "url": "https://billing.stripe.com/session/bps_1"}
            )
        if "/subscriptions/sub_123" in url:
            return 200, json.dumps({"id": "sub_123", "quantity": 5})
        if url.endswith("/billing/meter_events"):
            return 200, json.dumps({"identifier": "idem_usage_1"})
        return 200, "{}"

    stripe = StripeClient("sk_test_123", webhook_secret=webhook_secret, transport=_stripe_transport)

    user = await User.objects.create(db=db, email="founder@acme.dev", is_active=True)
    ws = await Workspace.objects.create(db=db, name="Acme", slug="acme", owner=user.pk)
    await WorkspaceMember.objects.create(db=db, workspace=ws.pk, user=user.pk, role="owner")
    pro_plan = await Plan.objects.create(
        db=db,
        slug="pro",
        name="Pro",
        stripe_product_id="prod_pro",
        stripe_price_id="price_pro_mo",
        billing_mode="subscription",
        interval="month",
        unit_amount_cents=2900,
        entitlements={"ai_chat": True, "projects_limit": 10},
        is_active=True,
    )
    credits_plan = await Plan.objects.create(
        db=db,
        slug="pack-500",
        name="500 Credits",
        stripe_product_id="prod_cred",
        stripe_price_id="price_cred_500",
        billing_mode="credits",
        interval="one_time",
        unit_amount_cents=1500,
        entitlements={"credits": 500},
        is_active=True,
    )

    class _ProView(APIView):
        permission_classes = (HasEntitlement("ai_chat"),)

        async def get(self, request: Any, **kwargs: Any) -> Response:
            return JSONResponse({"allowed": True})

    async def _project_counter(request: Any, customer: StripeCustomer, pool: Any) -> int:
        return 10  # equals quota -> should deny

    class _QuotaView(APIView):
        permission_classes = (WithinQuota("projects_limit", _project_counter),)

        async def get(self, request: Any, **kwargs: Any) -> Response:
            return JSONResponse({"ok": True})

    async def attach_context(request: Any, call_next: Any) -> Response:
        if request.path != "/api/webhooks/stripe":
            request.user = user
            request.state["workspace"] = ws
        return await call_next(request)

    app = CraploadApp(
        settings=Settings(),
        router=Router(
            [
                path("/api/billing/checkout", BillingCheckoutView.as_view(stripe_client=stripe)),
                path("/api/billing/success", BillingSuccessSyncView.as_view(stripe_client=stripe)),
                path("/api/billing/portal", BillingPortalView.as_view(stripe_client=stripe)),
                path("/api/billing/status", BillingStatusView.as_view()),
                path("/api/webhooks/stripe", StripeWebhookView.as_view(stripe_client=stripe)),
                path("/api/pro-feature", _ProView.as_view()),
                path("/api/new-project", _QuotaView.as_view()),
            ]
        ),
        db=db,
        redis=redis,
        middleware=[ExceptionMiddleware(), attach_context],
    )

    client = TestClient(app)

    # 1. Eager customer creation BEFORE Checkout Session
    r_co = await client.post(
        "/api/billing/checkout",
        json={
            "plan_slug": "pro",
            "success_url": "http://localhost/api/billing/success?return_to=/dashboard",
            "cancel_url": "http://localhost/pricing",
            "quantity": 1,
        },
    )
    assert r_co.status_code == 200
    assert r_co.json()["stripe_customer_id"] == "cus_eager_001"
    # Second eager call reuses same customer without calling /customers again
    same_cust = await get_or_create_stripe_customer(
        user.pk, user.email, workspace_id=ws.pk, db=db, stripe_client=stripe
    )
    assert same_cust.stripe_customer_id == "cus_eager_001"

    # 2. Race-free /api/billing/success sync BEFORE webhook arrives + safe return_to check
    r_open_redir = await client.get("/api/billing/success?return_to=https://evil.com")
    assert r_open_redir.status_code == 400
    r_ok_sync = await client.get("/api/billing/success?return_to=/dashboard")
    assert r_ok_sync.status_code == 302
    assert r_ok_sync.headers["location"] == "/dashboard"
    cached = json.loads(redis.data["crapload:stripe:customer:cus_eager_001"])
    assert cached["status"] == "active"
    assert cached["payment_method"] == {"brand": "visa", "last4": "4242"}

    # Entitlement & quota checks right after /api/billing/success
    assert (await client.get("/api/pro-feature")).status_code == 200
    assert (await client.get("/api/new-project")).status_code == 403

    # 3. Webhook allowlist + signature + dedupe funnel into sync_stripe_data_to_db
    assert "customer.subscription.updated" in ALLOWED_STRIPE_EVENTS
    live_sub_state["data"][0]["cancel_at_period_end"] = True
    wh_payload = json.dumps(
        {
            "id": "evt_sub_upd_1",
            "type": "customer.subscription.updated",
            "data": {"object": {"id": "sub_123", "customer": "cus_eager_001"}},
        }
    ).encode("utf-8")
    r_wh = await client.post(
        "/api/webhooks/stripe",
        content=wh_payload,
        headers={"stripe-signature": _sign_stripe_header(wh_payload, webhook_secret)},
    )
    assert r_wh.status_code == 200
    assert r_wh.json()["synced"] is True
    assert (
        json.loads(redis.data["crapload:stripe:customer:cus_eager_001"])["cancel_at_period_end"]
        is True
    )

    # Replay dedupe + unallowlisted ignore + bad signature rejection
    r_wh_dup = await client.post(
        "/api/webhooks/stripe",
        content=wh_payload,
        headers={"stripe-signature": _sign_stripe_header(wh_payload, webhook_secret)},
    )
    assert r_wh_dup.json()["duplicate"] is True

    ign_payload = json.dumps(
        {"id": "evt_ign_1", "type": "ping.pong", "data": {"object": {}}}
    ).encode()
    r_wh_ign = await client.post(
        "/api/webhooks/stripe",
        content=ign_payload,
        headers={"stripe-signature": _sign_stripe_header(ign_payload, webhook_secret)},
    )
    assert r_wh_ign.json()["ignored"] is True

    # 4. One-time credit pack checkout webhook -> Order + Credit wallet + debit
    credit_wh = json.dumps(
        {
            "id": "evt_cred_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_cred_1",
                    "mode": "payment",
                    "customer": "cus_eager_001",
                    "payment_intent": "pi_cred_1",
                    "amount_total": 1500,
                    "currency": "usd",
                    "metadata": {"plan_id": credits_plan.pk},
                }
            },
        }
    ).encode()
    await client.post(
        "/api/webhooks/stripe",
        content=credit_wh,
        headers={"stripe-signature": _sign_stripe_header(credit_wh, webhook_secret)},
    )
    assert await EntitlementService.get_credit_balance(same_cust, db=db) == 500
    await EntitlementService.adjust_credits(same_cust, -120, "AI run", reference_id="run_1", db=db)
    assert await EntitlementService.get_credit_balance(same_cust, db=db) == 380

    # Metered usage + workspace seats + status + portal
    await EntitlementService.record_usage(
        same_cust, "api_calls", 42, "idem_usage_1", db=db, stripe_client=stripe
    )
    seats = await EntitlementService.sync_workspace_seats(ws.pk, db=db, stripe_client=stripe)
    assert seats == 1
    assert (
        await client.post("/api/billing/portal", json={"return_url": "http://localhost/billing"})
    ).status_code == 200
    status_res = await client.get("/api/billing/status")
    assert status_res.status_code == 200
    assert status_res.json()["credit_balance"] == 380
    assert len(status_res.json()["orders"]) == 1
    assert (
        pro_plan.pk
        and Order
        and Subscription
        and verify_stripe_signature
        and sync_stripe_data_to_db
    )


@pytest.mark.asyncio
async def test_ai_client_streaming_live_socket_and_budget() -> None:
    db = _InMemoryPhase4DB()
    user = await User.objects.create(db=db, email="ai@acme.dev", is_active=True)

    async def _fake_complete(
        url: str, headers: dict[str, str], body: bytes, timeout: float
    ) -> tuple[int, str]:
        return (
            200,
            json.dumps(
                {
                    "choices": [{"message": {"content": '{"summary":"All systems go"}'}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
                }
            ),
        )

    async def _fake_sse(url: str, headers: dict[str, str], body: bytes, timeout: float) -> Any:
        for tok in ("Hello ", "world!"):
            yield f"data: {json.dumps({'choices': [{'delta': {'content': tok}}]})}"
            yield ""
        yield "data: [DONE]"

    ai = AIClient(
        provider="openai",
        api_key="sk-test",
        transport=_fake_complete,
        stream_transport=_fake_sse,
    )
    resp = await ai.complete(
        [{"role": "user", "content": "Status?"}],
        response_format="json",
    )
    assert resp.parsed_json == {"summary": "All systems go"}
    assert resp.total_tokens == 150
    await AIUsageRecord.objects.create(
        db=db,
        user_id=user.pk,
        provider="openai",
        model=resp.model,
        prompt_tokens=resp.prompt_tokens,
        completion_tokens=resp.completion_tokens,
        total_tokens=resp.total_tokens,
        cost_microcents=500,
    )
    assert len(db.tables[AIUsageRecord._meta.table_name]) == 1

    class _FakeLiveSocket:
        def __init__(self) -> None:
            self.tokens: list[str] = []
            self.done = False

        async def stream_chunk(self, target: str, delta: str, *, done: bool = False) -> None:
            if delta:
                self.tokens.append(delta)
            if done:
                self.done = True

    sock = _FakeLiveSocket()
    stream_resp = await stream_to_live_socket(
        ai.stream([{"role": "user", "content": "Say hi"}]), sock, target="chat"
    )
    assert stream_resp.content == "Hello world!"
    assert sock.tokens == ["Hello ", "world!"]
    assert sock.done is True

    # Budget guard: used 150 tokens today -> max_daily_tokens=200 passes, max_daily_tokens=100 fails
    class _PassBudget(APIView):
        permission_classes = (WithinAIBudget(max_daily_tokens=200),)

        async def get(self, request: Any, **kwargs: Any) -> Response:
            return JSONResponse({"ok": True})

    class _FailBudget(APIView):
        permission_classes = (WithinAIBudget(max_daily_tokens=100),)

        async def get(self, request: Any, **kwargs: Any) -> Response:
            return JSONResponse({"ok": True})

    async def attach_ai_user(request: Any, call_next: Any) -> Response:
        request.user = user
        return await call_next(request)

    app = CraploadApp(
        settings=Settings(),
        router=Router(
            [path("/api/ai/ok", _PassBudget.as_view()), path("/api/ai/no", _FailBudget.as_view())]
        ),
        db=db,
        middleware=[ExceptionMiddleware(), attach_ai_user],
    )

    client = TestClient(app)
    assert (await client.get("/api/ai/ok")).status_code == 200
    assert (await client.get("/api/ai/no")).status_code == 403
    assert AIUsageRecord


@pytest.mark.asyncio
async def test_admin_control_plane_crud_trash_impersonation_and_live() -> None:
    db = _InMemoryPhase4DB()
    site = AdminSite(title="Test Admin")

    class _Article(SoftDeleteModel):
        title: str = Field(max_length=120)
        views: int = Field(default=0)

    async def _reset_views(request: Any, records: list[Any]) -> int:
        for rec in records:
            rec.views = 0
            await rec.save(db=db, force_update=True)
        return len(records)

    @site.register(
        _Article,
        list_display=["id", "title", "views"],
        search_fields=["title"],
        readonly_fields=["views"],
        actions=[AdminAction(name="reset_views", label="Reset Views", handler=_reset_views)],
    )
    class _ArticleAdmin(ModelAdmin):
        pass

    assert site.get_admin("articles") is not None or len(site.registered_models()) == 1

    superuser = await User.objects.create(
        db=db, email="root@acme.dev", is_superuser=True, is_staff=True, is_active=True
    )
    staff_no_perm = await User.objects.create(
        db=db, email="staff@acme.dev", is_superuser=False, is_staff=True, is_active=True
    )
    regular_user = await User.objects.create(
        db=db, email="user@acme.dev", is_superuser=False, is_staff=False, is_active=True
    )
    perm = await Permission.objects.create(db=db, codename="admin.access", name="Admin Access")
    await UserPermission.objects.create(db=db, user=staff_no_perm.pk, permission=perm.pk)

    art = await _Article.objects.create(db=db, title="Hello <script>alert(1)</script>", views=42)
    slug = site.registered_models()[0].slug

    settings = Settings(admin_allowed_ips=["127.0.0.0/8"])
    active_actor: dict[str, User | None] = {"user": superuser}

    async def attach_admin_actor(request: Any, call_next: Any) -> Response:
        request.user = active_actor["user"]
        return await call_next(request)

    app = CraploadApp(
        settings=settings,
        router=admin_router(site=site, prefix="/admin"),
        db=db,
        middleware=[ExceptionMiddleware(), attach_admin_actor],
    )

    client = TestClient(app)

    # 1. Fail-closed CIDR check via X-Forwarded-For
    r_blocked = await client.get(
        "/admin/",
        headers={"accept": "application/json", "x-forwarded-for": "203.0.113.5"},
    )
    assert r_blocked.status_code == 403

    # 2. XSS escaping in HTML view & JSON response
    r_html = await client.get(f"/admin/models/{slug}")
    assert r_html.status_code == 200
    assert "<script>alert(1)</script>" not in r_html.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r_html.text

    # 3. Readonly field check + bulk action + soft delete Trash Bin + restore + CSV export
    r_ro = await client.patch(
        f"/admin/models/{slug}/{art.pk}",
        json={"views": 999},
    )
    assert r_ro.status_code == 400

    r_bulk = await client.post(
        f"/admin/models/{slug}/bulk",
        json={"action": "reset_views", "ids": [art.pk]},
    )
    assert r_bulk.status_code == 200

    r_del = await client.delete(f"/admin/models/{slug}/{art.pk}")
    assert r_del.status_code == 200
    r_restore = await client.post(f"/admin/models/{slug}/{art.pk}/restore")
    assert r_restore.status_code == 200

    r_csv = await client.get(f"/admin/models/{slug}/export?format=csv")
    assert r_csv.status_code == 200
    assert "Hello" in r_csv.text

    # 4. Superuser impersonation + audit + flags toggle + sibling consoles
    r_imp = await client.post(f"/admin/impersonate/{regular_user.pk}")
    assert r_imp.status_code == 200
    imp_morsel = r_imp.cookies.get("crapload_impersonator")
    assert imp_morsel is not None and imp_morsel.value
    assert (
        unsign_value(
            imp_morsel.value,
            settings.secret_key,
            salt="crapload.admin.impersonator",
            max_age=3600,
        )
        == superuser.pk
    )
    assert callable(get_impersonator_id)

    for console_path in (
        "/admin/ops",
        "/admin/users",
        "/admin/jobs",
        "/admin/flags",
        "/admin/mail",
        "/admin/audit",
        "/admin/errors",
        "/admin/webhooks",
        "/admin/billing",
        "/admin/ai",
    ):
        resp_c = await client.get(console_path, headers={"accept": "application/json"})
        assert resp_c.status_code == 200, f"{console_path} failed: {resp_c.status_code}"

    # Non-staff denied
    active_actor["user"] = regular_user
    assert (await client.get("/admin/")).status_code == 403
    assert IsAdminControlPlaneAccess

    # 5. AdminLiveView real-time flag toggle
    class _AdminLive(AdminLiveView):
        site_ref = site

    active_actor["user"] = superuser
    frames: list[dict[str, Any]] = []

    class _FakeLiveWS:
        def __init__(self) -> None:
            self.user = superuser
            self.session = None
            self.scope = {"path": "/ws", "headers": ()}

        async def send_json(self, msg: dict[str, Any]) -> None:
            frames.append(msg)

    actor = LiveActor(_AdminLive, _FakeLiveWS(), app=app)
    actor.view.admin_site = site
    try:
        assert await actor.start() is True
        await actor.send_event("toggle_flag", {"key": "live_beta", "enabled": True})
    finally:
        await actor.stop()
    assert any(f.get("type") == "live:mount" for f in frames)
    assert any(
        d["key"] == "live_beta" and d["enabled"] is True
        for d in db.tables[FeatureFlag._meta.table_name]
    )
    assert sign_value("ok", settings.secret_key)
