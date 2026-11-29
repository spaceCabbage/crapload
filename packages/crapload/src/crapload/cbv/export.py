"""Streaming CSV / JSONL export and schema-validated bulk import mixin for CBVs."""

from __future__ import annotations

import csv
import datetime
import io
import json
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Sequence
from typing import Any

from crapload.cbv.schema import Schema, _get_schema_fields, _is_optional, serialize_model
from crapload.http.exceptions import BadRequestError, ValidationFailedError
from crapload.http.response import StreamingResponse, _json_default


def _format_csv_cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=_json_default, ensure_ascii=False)
    return value


async def _iter_items(items: Iterable[Any] | AsyncIterable[Any]) -> AsyncIterator[Any]:
    if hasattr(items, "__aiter__"):
        async for item in items:
            yield item
    else:
        for item in items:
            yield item


def _coerce_csv_row(
    row: dict[Any, Any],
    schema_fields: dict[str, tuple[Any, Any]],
) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, val in row.items():
        if key is None:
            continue
        k = str(key)
        if val == "" and k in schema_fields:
            ann, _default = schema_fields[k]
            allows_none, target = _is_optional(ann)
            if allows_none and target is not str:
                cleaned[k] = None
                continue
        cleaned[k] = val
    return cleaned


class BulkExportImportMixin:
    """Mixin adding streaming CSV/JSONL export and validated bulk import to CBVs."""

    def _serialize_export_item(self, item: Any, fields: Sequence[str] | None) -> dict[str, Any]:
        if fields is None:
            serializer = getattr(self, "serialize", None)
            if callable(serializer):
                return serializer(item)
        return serialize_model(item, fields=fields)

    def _resolve_export_fields(self, fields: Sequence[str] | None) -> list[str] | None:
        if fields is not None:
            return list(fields)
        output_schema = getattr(self, "output_schema", None)
        if isinstance(output_schema, type) and issubclass(output_schema, Schema):
            return list(_get_schema_fields(output_schema))
        return None

    def export_csv(
        self,
        items: Iterable[Any] | AsyncIterable[Any],
        fields: Sequence[str] | None = None,
        *,
        filename: str = "export.csv",
    ) -> StreamingResponse:
        """Stream ``items`` as ``text/csv`` chunks using ``csv.DictWriter``."""
        initial_fields = self._resolve_export_fields(fields)

        async def _stream_csv() -> AsyncIterator[bytes]:
            resolved_fields = list(initial_fields) if initial_fields is not None else None
            buf = io.StringIO()
            writer: csv.DictWriter[str] | None = None

            if resolved_fields is not None:
                writer = csv.DictWriter(buf, fieldnames=resolved_fields, extrasaction="ignore")
                writer.writeheader()
                header_bytes = buf.getvalue().encode("utf-8")
                buf.seek(0)
                buf.truncate(0)
                if header_bytes:
                    yield header_bytes

            async for item in _iter_items(items):
                row = self._serialize_export_item(item, resolved_fields)
                if writer is None:
                    resolved_fields = list(row.keys())
                    writer = csv.DictWriter(buf, fieldnames=resolved_fields, extrasaction="ignore")
                    writer.writeheader()
                assert resolved_fields is not None
                formatted = {k: _format_csv_cell(row.get(k)) for k in resolved_fields}
                writer.writerow(formatted)
                chunk = buf.getvalue().encode("utf-8")
                buf.seek(0)
                buf.truncate(0)
                if chunk:
                    yield chunk

        return StreamingResponse(
            _stream_csv(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    def export_jsonl(
        self,
        items: Iterable[Any] | AsyncIterable[Any],
        fields: Sequence[str] | None = None,
        *,
        filename: str = "export.jsonl",
    ) -> StreamingResponse:
        """Stream ``items`` as ``application/x-ndjson`` (JSON Lines) chunks."""
        resolved_fields = self._resolve_export_fields(fields)

        async def _stream_jsonl() -> AsyncIterator[bytes]:
            async for item in _iter_items(items):
                row = self._serialize_export_item(item, resolved_fields)
                line = json.dumps(row, default=_json_default, ensure_ascii=False) + "\n"
                yield line.encode("utf-8")

        return StreamingResponse(
            _stream_jsonl(),
            media_type="application/x-ndjson",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @classmethod
    def parse_import_payload(
        cls,
        content: bytes | str,
        fmt: str = "jsonl",
        schema: type[Schema] | None = None,
    ) -> tuple[list[Any], list[dict[str, Any]]]:
        """Parse and validate CSV or JSONL import payloads against ``schema``."""
        target_schema = schema or getattr(cls, "input_schema", None)
        if target_schema is None or not (
            isinstance(target_schema, type) and issubclass(target_schema, Schema)
        ):
            raise ValueError("A Schema subclass must be provided to parse_import_payload()")

        if isinstance(content, (bytes, bytearray, memoryview)):
            try:
                text = bytes(content).decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise BadRequestError("Import payload must be valid UTF-8") from exc
        else:
            text = content.lstrip("\ufeff")

        normalized_fmt = fmt.strip().lower()
        valid_items: list[Any] = []
        row_errors: list[dict[str, Any]] = []

        if normalized_fmt in {"jsonl", "ndjson"}:
            for row_num, raw_line in enumerate(text.splitlines(), start=1):
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    parsed = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    msg = f"Invalid JSON: {exc.msg}"
                    row_errors.append(
                        {"row": row_num, "error": msg, "errors": {"_row": [msg]}}
                    )
                    continue

                if not isinstance(parsed, dict):
                    msg = "Expected a JSON object"
                    row_errors.append(
                        {"row": row_num, "error": msg, "errors": {"_row": [msg]}}
                    )
                    continue

                try:
                    valid_items.append(target_schema.validate(parsed))
                except ValidationFailedError as exc:
                    fields = exc.details.get("fields", {}) if isinstance(exc.details, dict) else {}
                    row_errors.append(
                        {"row": row_num, "error": exc.detail, "errors": fields}
                    )
            return valid_items, row_errors

        if normalized_fmt == "csv":
            schema_fields = _get_schema_fields(target_schema)
            reader = csv.DictReader(io.StringIO(text))
            if reader.fieldnames is None:
                return valid_items, row_errors

            for row_num, raw_row in enumerate(reader, start=1):
                if None in raw_row:
                    msg = "Unexpected extra CSV columns"
                    row_errors.append(
                        {"row": row_num, "error": msg, "errors": {"_row": [msg]}}
                    )
                    continue
                cleaned = _coerce_csv_row(raw_row, schema_fields)
                try:
                    valid_items.append(target_schema.validate(cleaned))
                except ValidationFailedError as exc:
                    fields = exc.details.get("fields", {}) if isinstance(exc.details, dict) else {}
                    row_errors.append(
                        {"row": row_num, "error": exc.detail, "errors": fields}
                    )
            return valid_items, row_errors

        raise ValueError(f"Unsupported import format: {fmt!r}")


__all__ = ["BulkExportImportMixin"]
