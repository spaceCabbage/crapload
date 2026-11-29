"""PostgreSQL DDL dialect helpers (pure standard library)."""

from __future__ import annotations

import datetime
import decimal
import json
import math
import re
import types
import typing
import uuid
from collections.abc import Sequence
from typing import Any

_SAFE_IDENT_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_"]*$')

VECTOR_DISTANCE_OPS: dict[str, str] = {
    "cosine": "<=>",
    "l2": "<->",
    "ip": "<#>",
}

VECTOR_INDEX_OPCLASSES: dict[str, str] = {
    "cosine": "vector_cosine_ops",
    "l2": "vector_l2_ops",
    "ip": "vector_ip_ops",
}


def format_vector(value: Sequence[float]) -> str:
    """Validate and serialize a float sequence as a pgvector JSON literal."""
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise TypeError(f"Expected a sequence of floats for vector, got {type(value).__name__}")
    if len(value) == 0:
        raise ValueError("Vector embedding cannot be empty")
    floats: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise TypeError(f"Vector elements must be numbers, got {type(item).__name__}")
        fval = float(item)
        if not math.isfinite(fval):
            raise ValueError("Vector elements must be finite numbers")
        floats.append(fval)
    return json.dumps(floats, allow_nan=False)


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


__all__ = [
    "VECTOR_DISTANCE_OPS",
    "VECTOR_INDEX_OPCLASSES",
    "format_vector",
    "python_type_to_pg",
    "quote_ident",
]
