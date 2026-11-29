"""Pure-stdlib typed request/response Schema validation and model serialization."""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import re
import types
import typing
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, Self

from crapload.http.exceptions import ValidationFailedError

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_MISSING = object()


class EmailStr(str):
    """Validated email address string type for ``Schema`` annotations."""


def _is_optional(annotation: Any) -> tuple[bool, Any]:
    origin = typing.get_origin(annotation)
    if origin is typing.Annotated:
        args = typing.get_args(annotation)
        return _is_optional(args[0]) if args else (False, Any)

    if origin is typing.Union or isinstance(annotation, types.UnionType):
        args = typing.get_args(annotation)
        non_none = [a for a in args if a is not type(None)]
        allows_none = len(non_none) < len(args)
        if len(non_none) == 1:
            inner_opt, inner_type = _is_optional(non_none[0])
            return (allows_none or inner_opt), inner_type
        return allows_none, annotation

    return False, annotation


def _coerce_value(value: Any, annotation: Any, field_name: str) -> Any:
    allows_none, target = _is_optional(annotation)
    if value is None:
        if allows_none:
            return None
        raise ValueError("Field cannot be null")

    if target is Any or target is object:
        return value

    origin = typing.get_origin(target)
    args = typing.get_args(target)

    if origin is typing.Literal:
        if value not in args:
            allowed = ", ".join(repr(a) for a in args)
            raise ValueError(f"Expected one of: {allowed}")
        return value

    if origin is typing.Union or isinstance(target, types.UnionType):
        for candidate in args:
            if candidate is type(None):
                continue
            try:
                return _coerce_value(value, candidate, field_name)
            except (ValueError, ValidationFailedError):
                continue
        raise ValueError("Value does not match any allowed type")

    if origin in (list, Sequence):
        if not isinstance(value, list):
            raise ValueError("Expected a list")
        if args:
            elem_type = args[0]
            out: list[Any] = []
            for idx, item in enumerate(value):
                try:
                    out.append(_coerce_value(item, elem_type, f"{field_name}[{idx}]"))
                except ValueError as exc:
                    raise ValueError(f"Item {idx}: {exc}") from exc
            return out
        return list(value)

    if origin in (dict, Mapping):
        if not isinstance(value, dict):
            raise ValueError("Expected an object")
        if len(args) == 2:
            k_type, v_type = args
            return {
                _coerce_value(k, k_type, field_name): _coerce_value(v, v_type, field_name)
                for k, v in value.items()
            }
        return dict(value)

    if isinstance(target, type):
        if issubclass(target, Schema):
            if isinstance(value, target):
                return value
            if not isinstance(value, Mapping):
                raise ValueError("Expected an object")
            return target.validate(dict(value))

        if target is EmailStr:
            if not isinstance(value, str):
                raise ValueError("Expected an email string")
            cleaned = value.strip()
            if not _EMAIL_RE.match(cleaned):
                raise ValueError("Invalid email address")
            return EmailStr(cleaned)

        if target is bool:
            if isinstance(value, bool):
                return value
            if isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in {"true", "1", "yes", "on"}:
                    return True
                if lowered in {"false", "0", "no", "off"}:
                    return False
            raise ValueError("Expected a boolean")

        if target is int:
            if isinstance(value, bool):
                raise ValueError("Expected an integer, got boolean")
            if isinstance(value, int):
                return value
            if isinstance(value, str):
                try:
                    return int(value.strip())
                except ValueError as exc:
                    raise ValueError("Expected an integer") from exc
            raise ValueError("Expected an integer")

        if target is float:
            if isinstance(value, bool):
                raise ValueError("Expected a float, got boolean")
            if isinstance(value, (int, float)):
                return float(value)
            if isinstance(value, str):
                try:
                    return float(value.strip())
                except ValueError as exc:
                    raise ValueError("Expected a number") from exc
            raise ValueError("Expected a number")

        if target is str:
            if not isinstance(value, str):
                raise ValueError("Expected a string")
            return value

        if target is datetime.datetime:
            if isinstance(value, datetime.datetime):
                return value
            if isinstance(value, str):
                try:
                    return datetime.datetime.fromisoformat(value)
                except ValueError as exc:
                    raise ValueError("Expected an ISO-8601 datetime string") from exc
            raise ValueError("Expected a datetime")

        if target is datetime.date:
            if isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
                return value
            if isinstance(value, str):
                try:
                    return datetime.date.fromisoformat(value)
                except ValueError as exc:
                    raise ValueError("Expected an ISO-8601 date string") from exc
            raise ValueError("Expected a date")

        if target is list:
            if not isinstance(value, list):
                raise ValueError("Expected a list")
            return list(value)

        if target is dict:
            if not isinstance(value, dict):
                raise ValueError("Expected an object")
            return dict(value)

    return value


def _get_schema_fields(cls: type[Schema]) -> dict[str, tuple[Any, Any]]:
    """Return ``{field_name: (annotation, default_or__MISSING)}`` for a Schema class."""
    try:
        hints = typing.get_type_hints(cls, include_extras=True)
    except Exception:
        hints = dict(getattr(cls, "__annotations__", {}))

    dc_fields: dict[str, dataclasses.Field[Any]] = {}
    if dataclasses.is_dataclass(cls):
        dc_fields = {f.name: f for f in dataclasses.fields(cls)}

    fields: dict[str, tuple[Any, Any]] = {}
    for name, ann in hints.items():
        if name.startswith("_"):
            continue
        if typing.get_origin(ann) is ClassVar:
            continue

        default: Any = _MISSING
        if name in dc_fields:
            df = dc_fields[name]
            if df.default is not dataclasses.MISSING:
                default = df.default
            elif df.default_factory is not dataclasses.MISSING:
                default = df.default_factory()
        elif hasattr(cls, name):
            attr_val = getattr(cls, name)
            if not callable(attr_val):
                default = attr_val
        else:
            allows_none, _ = _is_optional(ann)
            if allows_none:
                default = None

        fields[name] = (ann, default)

    return fields


class Schema:
    """Declarative validation schema working with plain annotations or ``@dataclass``."""

    def __init__(self, **kwargs: Any) -> None:
        schema_fields = _get_schema_fields(type(self))
        provided: set[str] = set()
        for name, (_ann, default) in schema_fields.items():
            if name in kwargs:
                setattr(self, name, kwargs[name])
                provided.add(name)
            elif default is not _MISSING:
                setattr(self, name, default)
            else:
                setattr(self, name, None)
        unknown = set(kwargs) - set(schema_fields)
        if unknown:
            bad = ", ".join(sorted(unknown))
            raise TypeError(f"{type(self).__name__}() got unexpected keyword arguments: {bad}")
        object.__setattr__(self, "_provided_fields", provided)

    @classmethod
    def validate(cls, data: Mapping[str, Any], *, partial: bool = False) -> Self:
        """Validate ``data`` against field annotations, raising ``ValidationFailedError``."""
        if not isinstance(data, Mapping):
            raise ValidationFailedError(
                "Validation failed",
                details={"fields": {"_body": ["Expected a JSON object"]}},
            )

        schema_fields = _get_schema_fields(cls)
        field_errors: dict[str, list[str]] = {}
        init_kwargs: dict[str, Any] = {}
        provided: set[str] = set()

        for name, (ann, default) in schema_fields.items():
            if name not in data:
                if partial:
                    if default is not _MISSING:
                        init_kwargs[name] = default
                    elif dataclasses.is_dataclass(cls):
                        # Dataclass __init__ may require positional args; fill None for partial.
                        init_kwargs[name] = None
                    continue
                if default is _MISSING:
                    field_errors.setdefault(name, []).append("This field is required")
                else:
                    init_kwargs[name] = default
                continue

            provided.add(name)
            raw_val = data[name]
            try:
                coerced = _coerce_value(raw_val, ann, name)
            except ValidationFailedError as exc:
                nested = exc.details.get("fields", {}) if isinstance(exc.details, dict) else {}
                for sub_key, msgs in nested.items():
                    field_errors.setdefault(f"{name}.{sub_key}", []).extend(msgs)
                continue
            except ValueError as exc:
                field_errors.setdefault(name, []).append(str(exc))
                continue

            validator = getattr(cls, f"validate_{name}", None)
            if callable(validator):
                try:
                    coerced = validator(coerced)
                except ValueError as exc:
                    field_errors.setdefault(name, []).append(str(exc))
                    continue

            init_kwargs[name] = coerced

        if field_errors:
            raise ValidationFailedError(
                "Validation failed",
                details={"fields": field_errors},
            )

        instance = cls(**init_kwargs)
        with contextlib.suppress(AttributeError):
            object.__setattr__(instance, "_provided_fields", provided)
        return instance

    def to_dict(self, *, exclude_unset: bool = False) -> dict[str, Any]:
        """Serialize schema fields to a plain dictionary."""
        schema_fields = _get_schema_fields(type(self))
        provided: set[str] | None = getattr(self, "_provided_fields", None)
        out: dict[str, Any] = {}
        for name in schema_fields:
            if exclude_unset and provided is not None and name not in provided:
                continue
            val = getattr(self, name, None)
            if isinstance(val, Schema):
                val = val.to_dict(exclude_unset=exclude_unset)
            elif isinstance(val, list):
                val = [
                    item.to_dict(exclude_unset=exclude_unset) if isinstance(item, Schema) else item
                    for item in val
                ]
            out[name] = val
        return out


def serialize_model(
    instance: Any,
    *,
    fields: Sequence[str] | None = None,
    exclude: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Serialize an ORM ``Model``, ``Schema``, or dict with optional field filtering."""
    if isinstance(instance, Schema):
        raw = instance.to_dict()
    elif hasattr(instance, "_meta") and hasattr(instance, "to_dict"):
        raw = {}
        for fname, field in instance._meta.fields.items():
            val = instance._data.get(field.column_name)
            raw[fname] = val
    elif isinstance(instance, Mapping):
        raw = dict(instance)
    else:
        raw = {
            k: v
            for k, v in vars(instance).items()
            if not k.startswith("_") and not callable(v)
        }

    if fields is not None:
        field_set = set(fields)
        raw = {k: v for k, v in raw.items() if k in field_set}
    if exclude is not None:
        exclude_set = set(exclude)
        raw = {k: v for k, v in raw.items() if k not in exclude_set}
    return raw


__all__ = ["EmailStr", "Schema", "serialize_model"]
