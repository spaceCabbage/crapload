"""SQL query profiler, N+1 query detector, and test assertion helper."""

from __future__ import annotations

import re
import traceback
from collections import defaultdict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any

_SINGLE_QUOTED_RE = re.compile(r"'(?:''|[^'])*'")
_NUMERIC_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_IN_LIST_RE = re.compile(r"\bIN\s*\((?:\s*(?:%s|\?)\s*,?)+\s*\)", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")


def normalize_sql(sql: str) -> str:
    """Normalize SQL statement text so looped N+1 queries group together cleanly."""
    cleaned = _SINGLE_QUOTED_RE.sub("%s", sql)
    cleaned = _NUMERIC_RE.sub("?", cleaned)
    cleaned = _IN_LIST_RE.sub("IN (...)", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned


@dataclass(slots=True, frozen=True)
class QueryRecord:
    """Single recorded SQL query execution."""

    sql: str
    normalized_sql: str
    duration_ms: float
    caller: str = ""


@dataclass(slots=True)
class QueryProfiler:
    """Per-request or assertion-scoped SQL query accumulator."""

    queries: list[QueryRecord] = field(default_factory=list)

    def add(self, sql: str, duration_ms: float, caller: str = "") -> None:
        self.queries.append(
            QueryRecord(
                sql=sql,
                normalized_sql=normalize_sql(sql),
                duration_ms=round(float(duration_ms), 3),
                caller=caller,
            )
        )

    @property
    def count(self) -> int:
        return len(self.queries)

    @property
    def total_ms(self) -> float:
        return round(sum(q.duration_ms for q in self.queries), 3)

    def n1_warnings(self, threshold: int = 3) -> list[dict[str, Any]]:
        """Detect repeated normalized SQL queries exceeding ``threshold``."""
        return detect_n1(self.queries, threshold=threshold)


def detect_n1(queries: Sequence[QueryRecord], threshold: int = 3) -> list[dict[str, Any]]:
    """Return N+1 warnings for normalized SQL patterns executed ``>= threshold`` times."""
    grouped: dict[str, list[QueryRecord]] = defaultdict(list)
    for rec in queries:
        grouped[rec.normalized_sql].append(rec)

    warnings: list[dict[str, Any]] = []
    for norm_sql, items in grouped.items():
        if len(items) >= threshold:
            warnings.append(
                {
                    "normalized_sql": norm_sql,
                    "count": len(items),
                    "total_ms": round(sum(i.duration_ms for i in items), 3),
                    "example_sql": items[0].sql,
                    "caller": items[0].caller,
                }
            )
    warnings.sort(key=lambda w: int(w["count"]), reverse=True)
    return warnings


_ACTIVE_PROFILER: ContextVar[QueryProfiler | None] = ContextVar(
    "crapload_query_profiler", default=None
)


def current_profiler() -> QueryProfiler | None:
    """Return the active ``QueryProfiler`` in the current async task context, if any."""
    return _ACTIVE_PROFILER.get()


def start_request_profiler() -> tuple[QueryProfiler, Token[QueryProfiler | None]]:
    """Activate a fresh ``QueryProfiler`` in the current ContextVar scope."""
    profiler = QueryProfiler()
    token = _ACTIVE_PROFILER.set(profiler)
    return profiler, token


def stop_request_profiler(token: Token[QueryProfiler | None]) -> None:
    """Restore previous ``QueryProfiler`` ContextVar state."""
    _ACTIVE_PROFILER.reset(token)


def _capture_caller() -> str:
    for frame in reversed(traceback.extract_stack()[:-2]):
        fname = frame.filename.replace("\\", "/")
        if "/crapload/db/" not in fname and "/contextlib.py" not in fname:
            return f"{fname}:{frame.lineno}"
    return ""


def record_query(sql: str, duration_ms: float) -> None:
    """Record a SQL execution when a profiler is active (no-op otherwise)."""
    profiler = _ACTIVE_PROFILER.get()
    if profiler is None:
        return
    profiler.add(sql, duration_ms, caller=_capture_caller())


@contextmanager
def assert_max_queries(
    max_count: int,
    *,
    fail_on_n1: bool = False,
    n1_threshold: int = 3,
) -> Iterator[QueryProfiler]:
    """Pytest/CI context manager enforcing maximum query count and optional N+1 absence."""
    profiler, token = start_request_profiler()
    try:
        yield profiler
    finally:
        stop_request_profiler(token)

    if profiler.count > max_count:
        lines = [f"Expected at most {max_count} SQL queries, executed {profiler.count}:"]
        for idx, q in enumerate(profiler.queries, start=1):
            lines.append(f"  {idx}. ({q.duration_ms:.2f}ms) {q.sql}")
        raise AssertionError("\n".join(lines))

    if fail_on_n1:
        warnings = profiler.n1_warnings(threshold=n1_threshold)
        if warnings:
            details = "; ".join(f"{w['count']}x {w['normalized_sql']}" for w in warnings)
            raise AssertionError(f"Detected N+1 query pattern(s): {details}")


__all__ = [
    "QueryProfiler",
    "QueryRecord",
    "assert_max_queries",
    "current_profiler",
    "detect_n1",
    "normalize_sql",
    "record_query",
    "start_request_profiler",
    "stop_request_profiler",
]
