"""PostgreSQL DDL dialect helpers (pure standard library)."""

from __future__ import annotations

import datetime
import decimal
import re
import types
import typing
import uuid
from typing import Any

_SAFE_IDENT_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_"]*$')


def quote_ident(name: str) -> str:
    """Validate and quote a SQL identifier using double quotes.

    Rejects empty strings, control/null characters, whitespace, semicolons, and
    comment sequences, and escapes any embedded double quotes.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("SQL identifier must be a non-empty string")
    if "\x00" in name or not _SAFE_IDENT_RE.match(name):
        raise ValueError(f"Unsafe SQL identifier: {name!r}")
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def _unwrap_type(py_type: Any) -> Any:
    """Unwrap Optional/Union/Annotated/generic aliases to a concrete base type."""
    if py_type is None or py_type is type(None):
        return None

    origin = typing.get_origin(py_type)
    if origin is typing.Annotated:
        args = typing.get_args(py_type)
        return _unwrap_type(args[0]) if args else None

    if origin is typing.Union or isinstance(py_type, types.UnionType):
        non_none = [arg for arg in typing.get_args(py_type) if arg is not type(None)]
        if len(non_none) == 1:
            return _unwrap_type(non_none[0])
        return None

    if origin is not None:
        return origin

    return py_type


def python_type_to_pg(
    py_type: Any,
    *,
    max_length: int | None = None,
    db_type: str | None = None,
) -> str:
    """Map a Python type annotation (or explicit db_type) to a PostgreSQL column type."""
    if db_type is not None and db_type.strip():
        return db_type.strip()

    resolved = _unwrap_type(py_type)
    if resolved is None:
        return f"VARCHAR({max_length})" if max_length is not None else "TEXT"

    if isinstance(resolved, type):
        # bool is a subclass of int; datetime is a subclass of date.
        if issubclass(resolved, bool):
            return "BOOLEAN"
        if issubclass(resolved, int):
            return "BIGINT"
        if issubclass(resolved, float):
            return "DOUBLE PRECISION"
        if issubclass(resolved, str):
            return f"VARCHAR({max_length})" if max_length is not None else "TEXT"
        if issubclass(resolved, decimal.Decimal):
            return "NUMERIC(18, 6)"
        if issubclass(resolved, datetime.datetime):
            return "TIMESTAMPTZ"
        if issubclass(resolved, datetime.date):
            return "DATE"
        if issubclass(resolved, datetime.time):
            return "TIME"
        if issubclass(resolved, (dict, list)):
            return "JSONB"
        if issubclass(resolved, (bytes, bytearray, memoryview)):
            return "BYTEA"
        if issubclass(resolved, uuid.UUID):
            return "UUID"

    return f"VARCHAR({max_length})" if max_length is not None else "TEXT"


__all__ = ["python_type_to_pg", "quote_ident"]
