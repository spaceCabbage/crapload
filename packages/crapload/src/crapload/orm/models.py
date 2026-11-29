"""ORM Model base classes, metaclass, registry, and lifecycle hooks."""

from __future__ import annotations

import contextlib
import copy
import datetime
import decimal
import json
import re
import sys
import uuid
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, ClassVar, Self, cast

from crapload.db.dialect import quote_ident
from crapload.orm.fields import (
    Field,
    ForeignKey,
    ForeignKeyIdDescriptor,
    ManyToMany,
    ValidationError,
    utc_now,
)
from crapload.orm.queryset import DoesNotExist, QuerySet, get_default_db
from crapload.signals import post_delete, post_save, pre_delete, pre_save
from crapload.utils.ulid import generate_ulid

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool

_CAMEL_RE_1 = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_RE_2 = re.compile(r"([a-z0-9])([A-Z])")

_FALLBACK_EVAL_NS: dict[str, Any] = {
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "bytes": bytes,
    "dict": dict,
    "list": list,
    "datetime": datetime.datetime,
    "date": datetime.date,
    "time": datetime.time,
    "Decimal": decimal.Decimal,
    "UUID": uuid.UUID,
    "Any": Any,
}


def _camel_to_snake(name: str) -> str:
    s1 = _CAMEL_RE_1.sub(r"\1_\2", name)
    return _CAMEL_RE_2.sub(r"\1_\2", s1).lower()


def _resolve_annotation(annotation: Any, module_name: str) -> Any:
    if not isinstance(annotation, str):
        return annotation
    mod = sys.modules.get(module_name)
    ns = dict(_FALLBACK_EVAL_NS)
    if mod is not None:
        ns.update(vars(mod))
    try:
        return eval(annotation, ns)  # noqa: S307
    except Exception:
        return None


class ModelRegistry:
    """Global registry of concrete ORM Model classes."""

    _by_name: dict[str, type[Model]] = {}
    _by_qualname: dict[str, type[Model]] = {}

    @classmethod
    def register(cls, model: type[Model]) -> None:
        cls._by_name[model.__name__] = model
        cls._by_qualname[f"{model.__module__}.{model.__name__}"] = model

    @classmethod
    def get(cls, name: str) -> type[Model] | None:
        if name in cls._by_qualname:
            return cls._by_qualname[name]
        if name in cls._by_name:
            return cls._by_name[name]
        short = name.rsplit(".", 1)[-1]
        return cls._by_name.get(short)

    @classmethod
    def all(cls) -> list[type[Model]]:
        return list(dict.fromkeys(cls._by_qualname.values()))

    @classmethod
    def clear(cls) -> None:
        cls._by_name.clear()
        cls._by_qualname.clear()


class ModelOptions:
    """Metadata container attached to every Model class as `_meta`."""

    def __init__(
        self,
        *,
        model: type[Model],
        table_name: str,
        fields: dict[str, Field],
        many_to_many: dict[str, ManyToMany],
        pk_name: str | None,
        indexes: list[Any],
        abstract: bool,
    ) -> None:
        self.model = model
        self.table_name = table_name
        self.fields = fields
        self.many_to_many = many_to_many
        self.pk_name = pk_name
        self.indexes = indexes
        self.abstract = abstract


class _ManagerDescriptor:
    """Descriptor returning a fresh QuerySet bound to the Model class."""

    def __get__(self, instance: Model | None, owner: type[Model]) -> QuerySet[Any]:
        if instance is not None:
            raise AttributeError("Model.objects is not accessible via model instances")
        return QuerySet(owner)


class ModelMeta(type):
    """Metaclass collecting ORM fields, resolving annotations, and building `_meta`."""

    def __new__(
        mcs,
        name: str,
        bases: tuple[type[Any], ...],
        namespace: dict[str, Any],
    ) -> ModelMeta:
        meta_cls = namespace.get("Meta")
        abstract = bool(
            namespace.get("abstract", False)
            or (meta_cls is not None and getattr(meta_cls, "abstract", False))
        )

        # Prevent `abstract = True` on a parent class from leaking into subclasses.
        if "abstract" not in namespace and (meta_cls is None or not hasattr(meta_cls, "abstract")):
            abstract = False

        collected_fields: dict[str, Field] = {}
        collected_m2m: dict[str, ManyToMany] = {}

        # Inherit fields from Model bases (preserving order, copying Field instances).
        for base in reversed(bases):
            base_meta: ModelOptions | None = getattr(base, "_meta", None)
            if base_meta is None:
                continue
            for fname, bfield in base_meta.fields.items():
                cloned = copy.copy(bfield)
                cloned.validators = list(bfield.validators)
                collected_fields[fname] = cloned
            for mname, bm2m in base_meta.many_to_many.items():
                collected_m2m[mname] = copy.copy(bm2m)

        annotations = dict(namespace.get("__annotations__", {}))
        module_name = namespace.get("__module__", "")

        for attr_name, attr_val in list(namespace.items()):
            if isinstance(attr_val, Field):
                if attr_val.python_type is None and attr_name in annotations:
                    resolved = _resolve_annotation(annotations[attr_name], module_name)
                    if resolved is not None:
                        attr_val.python_type = resolved
                collected_fields[attr_name] = attr_val
            elif isinstance(attr_val, ManyToMany):
                collected_m2m[attr_name] = attr_val

        if "objects" not in namespace and not any(hasattr(b, "objects") for b in bases):
            namespace["objects"] = _ManagerDescriptor()

        cls = super().__new__(mcs, name, bases, namespace)
        model_cls = cast("type[Model]", cls)

        pk_name: str | None = None
        for fname, field in collected_fields.items():
            field.model = model_cls
            field.__set_name__(cls, fname)
            if isinstance(field, ForeignKey) and field.column_name not in namespace:
                setattr(cls, field.column_name, ForeignKeyIdDescriptor(field))
            if field.primary_key and pk_name is None:
                pk_name = fname

        table_name = (
            getattr(meta_cls, "table_name", None)
            if meta_cls is not None
            else None
        ) or _camel_to_snake(name)

        raw_indexes: Sequence[Any] = (
            getattr(meta_cls, "indexes", ()) if meta_cls is not None else ()
        )
        indexes = list(raw_indexes)

        for mname, m2m in collected_m2m.items():
            m2m.model = model_cls
            m2m.__set_name__(cls, mname)

        options = ModelOptions(
            model=model_cls,
            table_name=table_name,
            fields=collected_fields,
            many_to_many=collected_m2m,
            pk_name=pk_name,
            indexes=indexes,
            abstract=abstract,
        )
        cls._meta = options

        if not abstract:
            ModelRegistry.register(model_cls)

        return cls


class Model(metaclass=ModelMeta):
    """Base ORM model with explicit field declaration, validation, and async CRUD."""

    abstract = True
    _meta: ClassVar[ModelOptions]
    objects: QuerySet[Self]

    def __init__(self, **kwargs: Any) -> None:
        object.__setattr__(self, "_data", {})
        object.__setattr__(self, "_related_cache", {})
        object.__setattr__(self, "_saved", False)

        remaining = dict(kwargs)
        for fname, field in self._meta.fields.items():
            if fname in remaining:
                setattr(self, fname, remaining.pop(fname))
            elif field.column_name in remaining:
                self._data[field.column_name] = remaining.pop(field.column_name)
            elif field.auto_now_add or field.auto_now:
                self._data[field.column_name] = None
            else:
                self._data[field.column_name] = field.get_default()

        if remaining:
            unknown = ", ".join(sorted(remaining))
            raise TypeError(f"{self.__class__.__name__}() got unexpected keyword arguments: {unknown}")

    @classmethod
    def _from_row(cls, row: dict[str, Any]) -> Self:
        obj = cls.__new__(cls)
        object.__setattr__(obj, "_data", {})
        object.__setattr__(obj, "_related_cache", {})
        object.__setattr__(obj, "_saved", True)
        obj._apply_row(row)
        return obj

    def _apply_row(self, row: dict[str, Any]) -> None:
        for field in self._meta.fields.values():
            if field.column_name in row:
                val = row[field.column_name]
                if field.pg_type().upper() == "JSONB" and isinstance(val, str):
                    with contextlib.suppress(json.JSONDecodeError):
                        val = json.loads(val)
                self._data[field.column_name] = val

    @property
    def pk(self) -> Any:
        pk_name = self._meta.pk_name
        if not pk_name:
            return None
        pk_col = self._meta.fields[pk_name].column_name
        return self._data.get(pk_col)

    @pk.setter
    def pk(self, value: Any) -> None:
        pk_name = self._meta.pk_name
        if not pk_name:
            raise AttributeError(f"{self.__class__.__name__} has no primary key field")
        pk_col = self._meta.fields[pk_name].column_name
        self._data[pk_col] = value

    def validate(self) -> None:
        """Validate all model fields, raising ValidationError with a field error map."""
        errors: dict[str, list[str]] = {}
        for fname, field in self._meta.fields.items():
            value = self._data.get(field.column_name)
            try:
                field.validate_value(value, field_name=fname)
            except ValidationError as exc:
                if exc.errors:
                    for key, msgs in exc.errors.items():
                        errors.setdefault(key, []).extend(msgs)
                else:
                    errors.setdefault(fname, []).append(str(exc))
        if errors:
            raise ValidationError(errors)

    def to_dict(self) -> dict[str, Any]:
        """Serialize model column values to a plain dictionary."""
        return {
            field.column_name: self._data.get(field.column_name)
            for field in self._meta.fields.values()
        }

    async def before_save(self) -> None:
        """Lifecycle hook executed prior to validation and database write."""

    async def after_save(self) -> None:
        """Lifecycle hook executed after database write completes."""

    async def before_delete(self) -> None:
        """Lifecycle hook executed prior to database delete."""

    async def after_delete(self) -> None:
        """Lifecycle hook executed after database delete completes."""

    async def save(
        self,
        db: DatabasePool | None = None,
        *,
        force_insert: bool = False,
        force_update: bool = False,
    ) -> Self:
        """Persist the model instance via INSERT or UPDATE and emit lifecycle signals."""
        if force_insert and force_update:
            raise ValueError("Cannot specify both force_insert and force_update")

        pool = db or get_default_db()
        created = True if force_insert else (False if force_update else not self._saved)

        await self.before_save()
        await pre_save.send(self.__class__, instance=self, created=created)

        now = utc_now()
        for field in self._meta.fields.values():
            if field.auto_now_add and (created or self._data.get(field.column_name) is None):
                self._data[field.column_name] = now
            if field.auto_now:
                self._data[field.column_name] = now

        self.validate()

        tbl_ident = quote_ident(self._meta.table_name)
        fields = list(self._meta.fields.values())

        if created:
            col_idents = [quote_ident(f.column_name) for f in fields]
            placeholders: list[str] = []
            params: list[Any] = []
            for field in fields:
                val = self._data.get(field.column_name)
                if field.pg_type().upper() == "JSONB" and val is not None:
                    placeholders.append("%s::jsonb")
                    params.append(val if isinstance(val, str) else json.dumps(val))
                else:
                    placeholders.append("%s")
                    params.append(val)
            sql = (
                f"INSERT INTO {tbl_ident} ({', '.join(col_idents)}) "
                f"VALUES ({', '.join(placeholders)}) RETURNING *"
            )
            row = await pool.fetchone(sql, params)
        else:
            pk_name = self._meta.pk_name
            if not pk_name:
                raise ValueError(f"{self.__class__.__name__} requires a primary key for update")
            pk_field = self._meta.fields[pk_name]
            pk_val = self._data.get(pk_field.column_name)
            if pk_val is None:
                raise ValueError("Cannot update a model instance with pk=None")

            set_parts: list[str] = []
            params = []
            for field in fields:
                if field.primary_key:
                    continue
                val = self._data.get(field.column_name)
                col_ident = quote_ident(field.column_name)
                if field.pg_type().upper() == "JSONB" and val is not None:
                    set_parts.append(f"{col_ident} = %s::jsonb")
                    params.append(val if isinstance(val, str) else json.dumps(val))
                else:
                    set_parts.append(f"{col_ident} = %s")
                    params.append(val)

            if set_parts:
                params.append(pk_val)
                sql = (
                    f"UPDATE {tbl_ident} SET {', '.join(set_parts)} "
                    f"WHERE {quote_ident(pk_field.column_name)} = %s RETURNING *"
                )
                row = await pool.fetchone(sql, params)
            else:
                row = await pool.fetchone(
                    f"SELECT * FROM {tbl_ident} WHERE {quote_ident(pk_field.column_name)} = %s",
                    [pk_val],
                )

        if row is not None:
            self._apply_row(row)
        self._saved = True

        await self.after_save()
        await post_save.send(self.__class__, instance=self, created=created)
        return self

    async def delete(self, db: DatabasePool | None = None) -> None:
        """Delete this model instance from the database and emit delete signals."""
        pool = db or get_default_db()
        pk_name = self._meta.pk_name
        if not pk_name:
            raise ValueError(f"{self.__class__.__name__} requires a primary key for delete")
        pk_field = self._meta.fields[pk_name]
        pk_val = self._data.get(pk_field.column_name)
        if pk_val is None:
            raise ValueError("Cannot delete a model instance with pk=None")

        await self.before_delete()
        await pre_delete.send(self.__class__, instance=self)

        tbl_ident = quote_ident(self._meta.table_name)
        await pool.execute(
            f"DELETE FROM {tbl_ident} WHERE {quote_ident(pk_field.column_name)} = %s",
            [pk_val],
        )
        self._saved = False

        await self.after_delete()
        await post_delete.send(self.__class__, instance=self)

    async def refresh(self, db: DatabasePool | None = None) -> Self:
        """Reload this instance's columns from the database."""
        pool = db or get_default_db()
        pk_name = self._meta.pk_name
        if not pk_name:
            raise ValueError(f"{self.__class__.__name__} requires a primary key for refresh")
        pk_field = self._meta.fields[pk_name]
        pk_val = self._data.get(pk_field.column_name)
        tbl_ident = quote_ident(self._meta.table_name)
        row = await pool.fetchone(
            f"SELECT * FROM {tbl_ident} WHERE {quote_ident(pk_field.column_name)} = %s",
            [pk_val],
        )
        if row is None:
            raise DoesNotExist(f"{self.__class__.__name__} with pk={pk_val!r} does not exist")
        self._apply_row(row)
        self._related_cache.clear()
        self._saved = True
        return self

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Model) or type(self) is not type(other):
            return False
        if self.pk is None or other.pk is None:
            return self is other
        return self.pk == other.pk

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} pk={self.pk!r}>"


class BaseModel(Model):
    """Abstract base model with ULID primary key and UTC timestamps."""

    abstract = True

    id: str = Field(
        primary_key=True,
        max_length=26,
        default_factory=generate_ulid,
        editable=False,
        python_type=str,
    )
    created_at: datetime.datetime = Field(
        auto_now_add=True,
        python_type=datetime.datetime,
    )
    updated_at: datetime.datetime = Field(
        auto_now=True,
        python_type=datetime.datetime,
    )


__all__ = [
    "BaseModel",
    "Model",
    "ModelMeta",
    "ModelOptions",
    "ModelRegistry",
]
