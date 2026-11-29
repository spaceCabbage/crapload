"""Unit tests for crapload.logging, crapload.signals, and crapload.modules."""

from __future__ import annotations

import gzip
import json
import logging
from pathlib import Path

import pytest

from crapload.config import Settings
from crapload.logging import (
    ColorConsoleFormatter,
    GzipRotatingFileHandler,
    JsonFormatter,
    get_logger,
    request_id_var,
    setup_logging,
    tail_logs,
)
from crapload.modules import Module, ModuleRegistry
from crapload.signals import Signal


@pytest.fixture
def reset_crapload_logger() -> None:
    yield
    root = logging.getLogger("crapload")
    for handler in list(root.handlers):
        handler.close()
        root.removeHandler(handler)


def test_formatters_and_request_id_var() -> None:
    record = logging.LogRecord(
        name="crapload.http",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="request handled",
        args=(),
        exc_info=None,
    )
    record.status = 200

    token = request_id_var.set("req-abc-123")
    try:
        console_line = ColorConsoleFormatter().format(record)
        assert "INFO" in console_line
        assert "crapload.http" in console_line
        assert "[req-abc-123]" in console_line
        assert "request handled" in console_line
        assert "status=200" in console_line

        json_raw = JsonFormatter().format(record)
        parsed = json.loads(json_raw)
        assert parsed["level"] == "INFO"
        assert parsed["logger"] == "crapload.http"
        assert parsed["request_id"] == "req-abc-123"
        assert parsed["message"] == "request handled"
        assert parsed["extra"] == {"status": 200}
    finally:
        request_id_var.reset(token)


def test_setup_logging_and_tail_logs(
    tmp_path: Path,
    reset_crapload_logger: None,
) -> None:
    settings = Settings(base_dir=tmp_path, debug=True, log_level="DEBUG")
    logger = setup_logging(settings)
    assert logger.name == "crapload"
    assert len(logger.handlers) == 2
    assert isinstance(logger.handlers[0].formatter, ColorConsoleFormatter)
    assert isinstance(logger.handlers[1], GzipRotatingFileHandler)

    sub = get_logger("auth")
    assert sub.name == "crapload.auth"

    token = request_id_var.set("req-xyz")
    try:
        sub.info("user signed in", extra={"user_id": "u1"})
        sub.error("token invalid", extra={"reason": "expired"})
        sub.warning("slow query", extra={"ms": 250})
    finally:
        request_id_var.reset(token)

    for handler in logger.handlers:
        handler.flush()

    log_file = settings.logs_dir / "app.jsonl"
    assert log_file.is_file()

    all_entries = tail_logs(log_file, lines=10)
    assert len(all_entries) == 3
    assert isinstance(all_entries[0], dict)
    assert all_entries[0]["request_id"] == "req-xyz"
    assert all_entries[0]["extra"] == {"user_id": "u1"}

    errors = tail_logs(log_file, lines=10, level="error")
    assert len(errors) == 1
    assert isinstance(errors[0], dict)
    assert errors[0]["message"] == "token invalid"
    assert errors[0]["extra"] == {"reason": "expired"}

    assert tail_logs(tmp_path / "nonexistent.jsonl") == []
    assert tail_logs(log_file, lines=0) == []


def test_gzip_rotating_file_handler_compresses_rollover(tmp_path: Path) -> None:
    log_path = tmp_path / "app.jsonl"
    handler = GzipRotatingFileHandler(log_path, maxBytes=120, backupCount=2)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("crapload.test_gzip_rotation")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)

    try:
        for i in range(10):
            logger.info("log entry number %d with enough padding text", i)
        handler.flush()
    finally:
        logger.removeHandler(handler)
        handler.close()

    gz_backup = tmp_path / "app.jsonl.1.gz"
    assert gz_backup.is_file()
    with gzip.open(gz_backup, "rt", encoding="utf-8") as fp:
        content = fp.read()
    assert "log entry number" in content
    first_line = content.splitlines()[0]
    assert json.loads(first_line)["level"] == "INFO"


async def test_signal_sync_async_disconnect_and_robust() -> None:
    sig: Signal[str] = Signal(name="test_event")
    events: list[str] = []

    def sync_receiver(sender: str | None, **kwargs: object) -> str:
        events.append(f"sync:{sender}:{kwargs.get('val')}")
        return "sync_ok"

    async def async_receiver(sender: str | None, **kwargs: object) -> str:
        events.append(f"async:{sender}:{kwargs.get('val')}")
        return "async_ok"

    sig.connect(sync_receiver)
    sig.connect(sync_receiver)  # duplicate connect is idempotent
    sig.connect(async_receiver)

    results = await sig.send("Order", val=42)
    assert events == ["sync:Order:42", "async:Order:42"]
    assert results == [(sync_receiver, "sync_ok"), (async_receiver, "async_ok")]

    assert sig.disconnect(sync_receiver) is True
    assert sig.disconnect(sync_receiver) is False

    events.clear()
    results_after_disconnect = await sig.send("Order", val=99)
    assert events == ["async:Order:99"]
    assert results_after_disconnect == [(async_receiver, "async_ok")]

    def failing_receiver(sender: str | None, **kwargs: object) -> None:
        raise RuntimeError("boom")

    sig.clear()
    sig.connect(failing_receiver)
    sig.connect(sync_receiver)

    with pytest.raises(RuntimeError, match="boom"):
        await sig.send("Order", val=1)

    events.clear()
    robust_results = await sig.send_robust("Order", val=7)
    assert len(robust_results) == 2
    assert robust_results[0][0] is failing_receiver
    assert isinstance(robust_results[0][1], RuntimeError)
    assert robust_results[1] == (sync_receiver, "sync_ok")
    assert events == ["sync:Order:7"]


def test_module_and_module_registry_filtering() -> None:
    class AuthUser:
        pass

    class AuditLog:
        pass

    class BillingInvoice:
        pass

    registry = ModuleRegistry()
    auth_mod = Module(name="auth", models=[AuthUser], routes=["/auth/login"])
    audit_mod = Module(name="audit", models=[AuditLog], routes=["/audit/logs"])
    billing_mod = Module(name="billing", models=[BillingInvoice], routes=["/billing/invoices"])

    registry.register(auth_mod)
    registry.register(audit_mod)
    registry.register(billing_mod)

    with pytest.raises(ValueError, match="non-empty"):
        registry.register(Module(name=""))

    settings = Settings(enabled_modules=["auth", "billing"])

    assert registry.get("auth") is auth_mod
    assert registry.get("missing") is None
    assert registry.is_enabled("auth", settings) is True
    assert registry.is_enabled("audit", settings) is False
    assert registry.is_enabled("unregistered", settings) is False

    assert registry.enabled_modules(settings) == [auth_mod, billing_mod]
    assert registry.all_models(settings) == [AuthUser, BillingInvoice]
    assert registry.all_routes(settings) == ["/auth/login", "/billing/invoices"]
