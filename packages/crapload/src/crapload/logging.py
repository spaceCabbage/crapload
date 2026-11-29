"""Structured logging with request_id context, ANSI dev console, and gzip JSONL rotation."""

from __future__ import annotations

import contextvars
import gzip
import json
import logging
import logging.handlers
import os
import shutil
import sys
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from crapload.config import Settings

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")

_STANDARD_RECORD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys()
) | {"message", "asctime"}

_RESET = "\033[0m"
_DIM = "\033[2m"
_CYAN = "\033[36m"
_LEVEL_COLORS: dict[int, str] = {
    logging.DEBUG: "\033[34m",
    logging.INFO: "\033[32m",
    logging.WARNING: "\033[33m",
    logging.ERROR: "\033[31m",
    logging.CRITICAL: "\033[1;31m",
}


def _extract_extra(record: logging.LogRecord) -> dict[str, Any]:
    return {
        key: value
        for key, value in record.__dict__.items()
        if key not in _STANDARD_RECORD_ATTRS and not key.startswith("_")
    }


class ColorConsoleFormatter(logging.Formatter):
    """Human-readable ANSI-colored console formatter with request ID and extra fields."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, tz=UTC).strftime("%Y-%m-%d %H:%M:%S")
        level_color = _LEVEL_COLORS.get(record.levelno, "")
        level = f"{level_color}{record.levelname:<8}{_RESET}"
        req_id = request_id_var.get()
        extra = _extract_extra(record)
        extra_str = ""
        if extra:
            pairs = " ".join(f"{k}={v!r}" for k, v in extra.items())
            extra_str = f" {_DIM}{pairs}{_RESET}"

        line = (
            f"{_DIM}{timestamp}{_RESET} "
            f"{level} "
            f"{_CYAN}{record.name}{_RESET} "
            f"{_DIM}[{req_id}]{_RESET} "
            f"{record.getMessage()}"
            f"{extra_str}"
        )
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


class JsonFormatter(logging.Formatter):
    """Single-line JSON formatter suitable for ``app.jsonl`` and production stdout."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "request_id": request_id_var.get(),
            "message": record.getMessage(),
            "extra": _extract_extra(record),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, separators=(",", ":"))


class GzipRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """Rotating file handler that compresses rotated backups to ``.gz``."""

    def __init__(
        self,
        filename: str | Path,
        mode: str = "a",
        maxBytes: int = 0,
        backupCount: int = 0,
        encoding: str | None = "utf-8",
        delay: bool = False,
    ) -> None:
        super().__init__(
            filename=os.fspath(filename),
            mode=mode,
            maxBytes=maxBytes,
            backupCount=backupCount,
            encoding=encoding,
            delay=delay,
        )
        self.namer = lambda name: f"{name}.gz"
        self.rotator = self._gzip_rotator

    @staticmethod
    def _gzip_rotator(source: str, dest: str) -> None:
        with open(source, "rb") as src_fp, gzip.open(dest, "wb") as dst_fp:
            shutil.copyfileobj(src_fp, dst_fp)
        os.remove(source)


def setup_logging(settings: Settings) -> logging.Logger:
    """Configure the ``crapload`` root logger with stdout and gzip JSONL file handlers."""
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("crapload")
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    logger.setLevel(level)
    logger.propagate = False

    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(level)
    console_handler.setFormatter(ColorConsoleFormatter() if settings.debug else JsonFormatter())
    logger.addHandler(console_handler)

    file_handler = GzipRotatingFileHandler(
        settings.logs_dir / "app.jsonl",
        maxBytes=settings.log_max_bytes,
        backupCount=settings.log_backup_count,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(JsonFormatter())
    logger.addHandler(file_handler)

    return logger


def get_logger(name: str = "crapload") -> logging.Logger:
    """Return a logger under the ``crapload`` hierarchy."""
    if not name or name == "crapload":
        return logging.getLogger("crapload")
    if name.startswith("crapload."):
        return logging.getLogger(name)
    return logging.getLogger(f"crapload.{name}")


def tail_logs(
    log_path: Path | str,
    lines: int = 100,
    level: str | None = None,
    request_id: str | None = None,
) -> list[dict[str, Any] | str]:
    """Read the last ``lines`` log entries from ``log_path`` (file or dir), filtered by level/request_id."""
    path = Path(log_path)
    if path.is_dir():
        jsonl_files = sorted(path.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        path = (
            path / "app.jsonl"
            if (path / "app.jsonl").is_file()
            else (jsonl_files[0] if jsonl_files else path)
        )
    if lines <= 0 or not path.is_file():
        return []

    target_level = level.upper() if level else None
    target_req = request_id.strip() if request_id else None
    window: deque[dict[str, Any] | str] = deque(maxlen=lines)

    with path.open("r", encoding="utf-8", errors="replace") as fp:
        for raw_line in fp:
            stripped = raw_line.rstrip("\r\n")
            if not stripped:
                continue
            entry: dict[str, Any] | str
            if stripped.startswith("{"):
                try:
                    parsed = json.loads(stripped)
                    entry = parsed if isinstance(parsed, dict) else stripped
                except json.JSONDecodeError:
                    entry = stripped
            else:
                entry = stripped

            if target_level is not None:
                if isinstance(entry, dict):
                    if str(entry.get("level", "")).upper() != target_level:
                        continue
                elif target_level not in entry.upper():
                    continue

            if target_req is not None:
                if isinstance(entry, dict):
                    if str(entry.get("request_id", "")) != target_req:
                        continue
                elif target_req not in entry:
                    continue

            window.append(entry)

    return list(window)
