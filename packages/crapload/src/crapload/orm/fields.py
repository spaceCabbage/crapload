"""ORM field definitions and validation primitives."""

from __future__ import annotations

import contextlib
import copy
import datetime
import json
import math
import re
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from crapload.db.dialect import VECTOR_INDEX_OPCLASSES, format_vector, python_type_to_pg

if TYPE_CHECKING:
    from crapload.orm.models import Model

_UNSET = object()
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_VALID_ON_DELETE = frozenset({"CASCADE", "SET NULL", "RESTRICT", "NO ACTION", "SET DEFAULT"})


class ValidationError(Exception):
    """Raised when model or field validation fails."""

    def __init__(
        self,
        message: str | dict[str, list[str]],
        *,
        errors: dict[str, list[str]] | None = None,
    ) -> None:
        if isinstance(message, dict):
            self.errors: dict[str, list[str]] = message
            summary = "; ".join(f"{k}: {', '.join(v)}" for k, v in message.items())
            super().__init__(summary or "Validation failed")
        else:
            self.errors = errors or {}
            super().__init__(message)


class Field:
    """Declarative ORM column descriptor compatible with Python type annotations."""

    def __init__(
        self,
        *,
        primary_key: bool = False,
        max_length: int | None = None,
        unique: bool = False,
        index: bool = False,
        index_method: str = "btree",
        nullable: bool = False,
        default: Any = _UNSET,
        default_factory: Callable[[], Any] | None = None,
        auto_now_add: bool = False,
        auto_now: bool = False,
        choices: Sequence[tuple[Any, str] | Any] | None = None,
        validators: Sequence[Callable[[Any], None]] | None = None,
        db_column: str | None = None,
        db_type: str | None = None,
        editable: bool = True,
        help_text: str = "",
        renamed_from: str | None = None,
        python_type: Any = None,
    ) -> None:
        if default is not _UNSET and default_factory is not None:
            raise ValueError("Cannot specify both 'default' and 'default_factory'")
        if callable(default) and default_factory is None:
            default_factory = default
            default = _UNSET

        self.primary_key = primary_key
        self.max_length = max_length
        self.unique = unique
        self.index = index
        self.index_method = index_method
        self.nullable = nullable
        self.default = default
        self.default_factory = default_factory
        self.auto_now_add = auto_now_add
        self.auto_now = auto_now
        self.choices = list(choices) if choices is not None else None
        self.validators = list(validators) if validators is not None else []
        self.db_column = db_column
        self.db_type = db_type
        self.editable = editable
        self.help_text = help_text
        self.renamed_from = renamed_from
        self.python_type = python_type

        self.name: str = ""
        self.column_name: str = db_column or ""
        self.model: type[Model] | None = None

    def __set_name__(self, owner: type[Any], name: str) -> None:
        self.name = name
        if not self.column_name:
            self.column_name = self.db_column or name

    def __get__(self, instance: Any, owner: Any = None) -> Any:
        if instance is None:
            return self
        return instance._data.get(self.column_name)

    def __set__(self, instance: Any, value: Any) -> None:
        instance._data[self.column_name] = value

    def get_default(self) -> Any:
        """Compute the initial value for a new model instance."""
        if self.default_factory is not None:
            return self.default_factory()
        if self.default is not _UNSET:
            if isinstance(self.default, (dict, list, set)):
                return copy.deepcopy(self.default)
            return self.default
        return None

    def has_default(self) -> bool:
        return self.default_factory is not None or self.default is not _UNSET

    def pg_type(self) -> str:
        """Return the PostgreSQL column DDL type for this field."""
        return python_type_to_pg(
            self.python_type,
            max_length=self.max_length,
            db_type=self.db_type,
        )

    def to_db(self, value: Any) -> Any:
        """Transform a Python value prior to parameterized SQL persistence."""
        return value

    def sql_param(self, value: Any) -> tuple[str, Any]:
        """Return ``(placeholder_sql, param_value)`` for parameterized SQL writes/filters."""
        value = self.to_db(value)
        if value is None:
            return "%s", None
        pg = self.pg_type().upper()
        if pg == "JSONB":
            return "%s::jsonb", value if isinstance(value, str) else json.dumps(value)
        if pg.startswith("VECTOR"):
            return "%s::vector", value if isinstance(value, str) else format_vector(value)
        return "%s", value

    def from_db(self, value: Any) -> Any:
        """Decode a raw database column value into its Python representation."""
        if isinstance(value, str):
            pg = self.pg_type().upper()
            if pg == "JSONB":
                with contextlib.suppress(json.JSONDecodeError):
                    return json.loads(value)
            elif pg.startswith("VECTOR"):
                with contextlib.suppress(json.JSONDecodeError, TypeError, ValueError):
                    parsed = json.loads(value)
                    if isinstance(parsed, list):
                        return [float(x) for x in parsed]
        return value

    def _valid_choice_values(self) -> set[Any]:
        if not self.choices:
            return set()
        values: set[Any] = set()
        for item in self.choices:
            if isinstance(item, tuple) and len(item) >= 1:
                values.add(item[0])
            else:
                values.add(item)
        return values

    def validate_value(self, value: Any, field_name: str | None = None) -> None:
        """Validate a field value, raising ValidationError if invalid."""
        label = field_name or self.name or self.column_name
        if value is None:
            if not self.nullable and not self.auto_now_add and not self.auto_now:
                raise ValidationError(
                    {label: [f"{label} cannot be null"]},
                )
            return

        if self.max_length is not None and isinstance(value, str) and len(value) > self.max_length:
            raise ValidationError(
                {label: [f"{label} exceeds max_length of {self.max_length}"]},
            )

        if self.choices is not None:
            valid = self._valid_choice_values()
            if value not in valid:
                raise ValidationError(
                    {label: [f"{value!r} is not a valid choice for {label}"]},
                )

        for validator in self.validators:
            try:
                validator(value)
            except ValidationError:
                raise
            except ValueError as exc:
                raise ValidationError({label: [str(exc)]}) from exc


class ForeignKey(Field):
    """Many-to-one foreign key column referencing another Model."""

    def __init__(
        self,
        to: type[Model] | str,
        *,
        on_delete: str = "CASCADE",
        related_name: str | None = None,
        nullable: bool = False,
        index: bool = True,
        unique: bool = False,
        db_column: str | None = None,
        default: Any = _UNSET,
        default_factory: Callable[[], Any] | None = None,
        editable: bool = True,
        help_text: str = "",
        renamed_from: str | None = None,
    ) -> None:
        normalized_delete = on_delete.upper()
        if normalized_delete not in _VALID_ON_DELETE:
            raise ValueError(f"Invalid on_delete action: {on_delete!r}")

        super().__init__(
            nullable=nullable,
            index=index,
            unique=unique,
            db_column=db_column,
            default=default,
            default_factory=default_factory,
            editable=editable,
            help_text=help_text,
            renamed_from=renamed_from,
        )
        self.to = to
        self.on_delete = normalized_delete
        self.related_name = related_name

    def __set_name__(self, owner: type[Any], name: str) -> None:
        self.name = name
        self.column_name = self.db_column or f"{name}_id"

    def __get__(self, instance: Any, owner: Any = None) -> Any:
        if instance is None:
            return self
        return instance._related_cache.get(self.name)

    def __set__(self, instance: Any, value: Any) -> None:
        if value is None:
            instance._data[self.column_name] = None
            instance._related_cache.pop(self.name, None)
        elif hasattr(value, "_meta"):
            instance._data[self.column_name] = value.pk
            instance._related_cache[self.name] = value
        else:
            instance._data[self.column_name] = value
            instance._related_cache.pop(self.name, None)

    def resolve_target(self) -> type[Model]:
        """Resolve the referenced Model class (supporting forward string names)."""
        if not isinstance(self.to, str):
            return self.to
        from crapload.orm.models import ModelRegistry

        target = ModelRegistry.get(self.to)
        if target is None:
            raise LookupError(f"Related model {self.to!r} is not registered")
        return target

    def pg_type(self) -> str:
        """Infer PostgreSQL type from the target model's primary key field."""
        if self.db_type:
            return self.db_type
        try:
            target = self.resolve_target()
        except LookupError:
            return "VARCHAR(26)"
        pk_name = target._meta.pk_name
        if pk_name and pk_name in target._meta.fields:
            return target._meta.fields[pk_name].pg_type()
        return "VARCHAR(26)"


class ForeignKeyIdDescriptor:
    """Descriptor providing raw `<fk>_id` attribute access on a Model instance."""

    def __init__(self, field: ForeignKey) -> None:
        self.field = field

    def __get__(self, instance: Any, owner: Any = None) -> Any:
        if instance is None:
            return self.field
        return instance._data.get(self.field.column_name)

    def __set__(self, instance: Any, value: Any) -> None:
        instance._data[self.field.column_name] = value
        instance._related_cache.pop(self.field.name, None)


class ManyToMany:
    """Declarative many-to-many relationship descriptor."""

    def __init__(
        self,
        to: type[Model] | str,
        *,
        through: type[Model] | str | None = None,
        related_name: str | None = None,
    ) -> None:
        self.to = to
        self.through = through
        self.related_name = related_name
        self.name: str = ""
        self.model: type[Model] | None = None

    def __set_name__(self, owner: type[Any], name: str) -> None:
        self.name = name

    def resolve_target(self) -> type[Model]:
        if not isinstance(self.to, str):
            return self.to
        from crapload.orm.models import ModelRegistry

        target = ModelRegistry.get(self.to)
        if target is None:
            raise LookupError(f"Related model {self.to!r} is not registered")
        return target

    def resolve_through(self) -> type[Model] | None:
        if self.through is None or not isinstance(self.through, str):
            return self.through
        from crapload.orm.models import ModelRegistry

        target = ModelRegistry.get(self.through)
        if target is None:
            raise LookupError(f"Through model {self.through!r} is not registered")
        return target


class JSONField(Field):
    """JSONB column field defaulting to dict when non-nullable."""

    def __init__(
        self,
        *,
        default: Any = _UNSET,
        default_factory: Callable[[], Any] | None = None,
        nullable: bool = False,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("db_type", "JSONB")
        kwargs.setdefault("python_type", dict)
        if default is _UNSET and default_factory is None and not nullable:
            default_factory = dict
        super().__init__(
            default=default,
            default_factory=default_factory,
            nullable=nullable,
            **kwargs,
        )


def _validate_email(value: Any) -> None:
    if not isinstance(value, str) or not _EMAIL_RE.match(value):
        raise ValidationError("Invalid email address")


class EmailField(Field):
    """Email string column (VARCHAR(254)) with format validation."""

    def __init__(self, *, max_length: int = 254, **kwargs: Any) -> None:
        validators = list(kwargs.pop("validators", []) or [])
        validators.append(_validate_email)
        kwargs.setdefault("python_type", str)
        super().__init__(max_length=max_length, validators=validators, **kwargs)


class SearchVectorField(Field):
    """PostgreSQL TSVECTOR column with automatic GIN indexing."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("db_type", "TSVECTOR")
        kwargs.setdefault("nullable", True)
        kwargs.setdefault("index", True)
        kwargs.setdefault("index_method", "gin")
        kwargs.setdefault("editable", False)
        kwargs.setdefault("python_type", str)
        super().__init__(**kwargs)


class VectorField(Field):
    """PostgreSQL pgvector column (``VECTOR(N)``) with optional HNSW index."""

    def __init__(
        self,
        dimensions: int = 1536,
        *,
        hnsw: bool = True,
        distance: str = "cosine",
        **kwargs: Any,
    ) -> None:
        if isinstance(dimensions, bool) or not isinstance(dimensions, int) or dimensions <= 0:
            raise ValueError("VectorField dimensions must be a positive integer")
        norm_distance = distance.lower()
        opclass = VECTOR_INDEX_OPCLASSES.get(norm_distance)
        if opclass is None:
            raise ValueError(
                f"Unsupported vector distance metric {distance!r}; expected one of: cosine, l2, ip"
            )

        self.dimensions = dimensions
        self.hnsw = hnsw
        self.distance = norm_distance
        self.opclass = opclass

        kwargs.setdefault("db_type", f"VECTOR({dimensions})")
        kwargs.setdefault("python_type", list)
        if hnsw:
            kwargs.setdefault("index", True)
            kwargs.setdefault("index_method", "hnsw")
        super().__init__(**kwargs)

    def validate_value(self, value: Any, field_name: str | None = None) -> None:
        super().validate_value(value, field_name=field_name)
        if value is None:
            return
        label = field_name or self.name or self.column_name
        seq: Any = value
        if isinstance(value, str):
            try:
                seq = json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValidationError(
                    {label: [f"{label} must be a vector of {self.dimensions} floats"]}
                ) from exc
        if isinstance(seq, (str, bytes, bytearray)) or not isinstance(seq, (list, tuple)):
            raise ValidationError(
                {label: [f"{label} must be a sequence of {self.dimensions} floats"]}
            )
        if len(seq) != self.dimensions:
            raise ValidationError(
                {label: [f"{label} must have {self.dimensions} dimensions, got {len(seq)}"]}
            )
        for item in seq:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise ValidationError({label: [f"{label} elements must be numbers"]})
            if not math.isfinite(float(item)):
                raise ValidationError({label: [f"{label} elements must be finite numbers"]})


_ACTIVE_FIELD_ENCRYPTION_KEY: str = ""
_ENV_KEY_FALLBACK: str = "crapload-insecure-dev-key-change-me"


def set_field_encryption_key(secret: str | None) -> None:
    """Configure process-active encryption key for ``EncryptedField`` instances."""
    global _ACTIVE_FIELD_ENCRYPTION_KEY
    _ACTIVE_FIELD_ENCRYPTION_KEY = (secret or "").strip()


def get_field_encryption_key(env_var: str = "FIELD_ENCRYPTION_KEY") -> str:
    """Resolve active encryption key from runtime config, env vars, or ``SECRET_KEY``."""
    import os

    from crapload.utils.crypto import SignatureError  # noqa: F401

    if _ACTIVE_FIELD_ENCRYPTION_KEY:
        return _ACTIVE_FIELD_ENCRYPTION_KEY
    for candidate in (env_var, "FIELD_ENCRYPTION_KEY", "SECRET_KEY"):
        val = os.environ.get(candidate, "").strip()
        if val:
            return val
    return _ENV_KEY_FALLBACK


class EncryptedField(Field):
    """Text field transparently encrypted at rest using Encrypt-then-MAC AEAD."""

    def __init__(self, *, key_env: str = "FIELD_ENCRYPTION_KEY", **kwargs: Any) -> None:
        self.key_env = key_env
        kwargs.setdefault("db_type", "TEXT")
        kwargs.setdefault("python_type", str)
        super().__init__(**kwargs)

    def _resolve_key(self) -> str:
        return get_field_encryption_key(self.key_env)

    def to_db(self, value: Any) -> Any:
        if value is None:
            return None
        text = str(value)
        if text == "" or text.startswith(("enc$v1$", "enc$v2$")):
            return text
        from crapload.utils.crypto import encrypt_value

        return encrypt_value(text, self._resolve_key(), salt=f"field:{self.column_name}")

    def from_db(self, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str) and value.startswith(("enc$v1$", "enc$v2$")):
            import os

            from crapload.utils.crypto import decrypt_value

            fallbacks = [
                os.environ.get("SECRET_KEY", "").strip(),
                _ENV_KEY_FALLBACK,
            ]
            return decrypt_value(
                value,
                self._resolve_key(),
                salt=f"field:{self.column_name}",
                fallback_secrets=fallbacks,
            )
        return value


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


__all__ = [
    "EmailField",
    "EncryptedField",
    "Field",
    "ForeignKey",
    "ForeignKeyIdDescriptor",
    "JSONField",
    "ManyToMany",
    "SearchVectorField",
    "ValidationError",
    "VectorField",
    "get_field_encryption_key",
    "set_field_encryption_key",
    "utc_now",
]
