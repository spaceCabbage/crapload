"""Schema AST dataclasses, model introspection, and JSON snapshot persistence."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from crapload.orm.fields import Field, ForeignKey, SearchVectorField, VectorField
from crapload.orm.models import ModelRegistry

if TYPE_CHECKING:
    from crapload.orm.models import Model


def _scalar_default_sql(f: Field) -> str | None:
    if f.default_factory is not None:
        return None
    val = f.default
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, str):
        escaped = val.replace("'", "''")
        return f"'{escaped}'"
    return None


@dataclass(slots=True)
class ColumnSpec:
    """Relational column specification."""

    name: str
    pg_type: str
    nullable: bool = False
    primary_key: bool = False
    unique: bool = False
    default: str | None = None
    renamed_from: str | None = field(default=None, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "pg_type": self.pg_type,
            "nullable": self.nullable,
            "primary_key": self.primary_key,
            "unique": self.unique,
            "default": self.default,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ColumnSpec:
        return cls(
            name=data["name"],
            pg_type=data["pg_type"],
            nullable=bool(data.get("nullable", False)),
            primary_key=bool(data.get("primary_key", False)),
            unique=bool(data.get("unique", False)),
            default=data.get("default"),
        )


@dataclass(slots=True)
class IndexSpec:
    """Database index specification."""

    name: str
    columns: list[str]
    unique: bool = False
    method: str = "btree"
    opclass: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "columns": list(self.columns),
            "unique": self.unique,
            "method": self.method,
        }
        if self.opclass is not None:
            data["opclass"] = self.opclass
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> IndexSpec:
        return cls(
            name=data["name"],
            columns=list(data["columns"]),
            unique=bool(data.get("unique", False)),
            method=str(data.get("method", "btree")),
            opclass=data.get("opclass"),
        )


@dataclass(slots=True)
class ForeignKeySpec:
    """Foreign key constraint specification."""

    name: str
    column: str
    ref_table: str
    ref_column: str
    on_delete: str = "CASCADE"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "column": self.column,
            "ref_table": self.ref_table,
            "ref_column": self.ref_column,
            "on_delete": self.on_delete,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ForeignKeySpec:
        return cls(
            name=data["name"],
            column=data["column"],
            ref_table=data["ref_table"],
            ref_column=data["ref_column"],
            on_delete=str(data.get("on_delete", "CASCADE")),
        )


@dataclass(slots=True)
class TableSpec:
    """Database table specification."""

    name: str
    columns: list[ColumnSpec] = field(default_factory=list)
    indexes: list[IndexSpec] = field(default_factory=list)
    foreign_keys: list[ForeignKeySpec] = field(default_factory=list)

    def column_map(self) -> dict[str, ColumnSpec]:
        return {col.name: col for col in self.columns}

    def index_map(self) -> dict[str, IndexSpec]:
        return {idx.name: idx for idx in self.indexes}

    def fk_map(self) -> dict[str, ForeignKeySpec]:
        return {fk.name: fk for fk in self.foreign_keys}

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "columns": [c.to_dict() for c in self.columns],
            "indexes": [i.to_dict() for i in self.indexes],
            "foreign_keys": [f.to_dict() for f in self.foreign_keys],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TableSpec:
        return cls(
            name=data["name"],
            columns=[ColumnSpec.from_dict(c) for c in data.get("columns", [])],
            indexes=[IndexSpec.from_dict(i) for i in data.get("indexes", [])],
            foreign_keys=[ForeignKeySpec.from_dict(f) for f in data.get("foreign_keys", [])],
        )


@dataclass(slots=True)
class SchemaState:
    """Complete schema snapshot across all tables."""

    tables: dict[str, TableSpec] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "tables": {name: tbl.to_dict() for name, tbl in sorted(self.tables.items())},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SchemaState:
        raw_tables = data.get("tables", {})
        tables = {name: TableSpec.from_dict(spec) for name, spec in raw_tables.items()}
        return cls(tables=tables)


def _resolve_column_name(model: type[Model], field_or_col: str) -> str:
    if field_or_col in model._meta.fields:
        return model._meta.fields[field_or_col].column_name
    return field_or_col


def introspect_models(models: Sequence[type[Model]] | None = None) -> SchemaState:
    """Build a SchemaState AST from concrete ORM Model classes."""
    target_models = list(models) if models is not None else ModelRegistry.all()
    tables: dict[str, TableSpec] = {}

    for model in target_models:
        if model._meta.abstract:
            continue
        table_name = model._meta.table_name
        columns: list[ColumnSpec] = []
        indexes: list[IndexSpec] = []
        foreign_keys: list[ForeignKeySpec] = []
        seen_idx_names: set[str] = set()

        for model_field in model._meta.fields.values():
            pg_type = model_field.pg_type()
            columns.append(
                ColumnSpec(
                    name=model_field.column_name,
                    pg_type=pg_type,
                    nullable=model_field.nullable,
                    primary_key=model_field.primary_key,
                    unique=model_field.unique,
                    default=_scalar_default_sql(model_field),
                    renamed_from=model_field.renamed_from,
                )
            )

            if isinstance(model_field, ForeignKey):
                target = model_field.resolve_target()
                ref_pk = target._meta.pk_name
                if ref_pk and ref_pk in target._meta.fields:
                    ref_col = target._meta.fields[ref_pk].column_name
                else:
                    ref_col = "id"
                ref_table = target._meta.table_name
                fk_name = f"fk_{table_name}_{model_field.column_name}_{ref_table}"
                foreign_keys.append(
                    ForeignKeySpec(
                        name=fk_name,
                        column=model_field.column_name,
                        ref_table=ref_table,
                        ref_column=ref_col,
                        on_delete=model_field.on_delete,
                    )
                )

            if model_field.index and not model_field.primary_key and not model_field.unique:
                opclass: str | None = None
                if isinstance(model_field, SearchVectorField) or pg_type.upper() == "TSVECTOR":
                    method = "gin"
                elif isinstance(model_field, VectorField):
                    method = model_field.index_method
                    if method.lower() == "hnsw":
                        opclass = model_field.opclass
                else:
                    method = model_field.index_method
                idx_name = f"idx_{table_name}_{model_field.column_name}"
                if idx_name not in seen_idx_names:
                    seen_idx_names.add(idx_name)
                    indexes.append(
                        IndexSpec(
                            name=idx_name,
                            columns=[model_field.column_name],
                            unique=False,
                            method=method,
                            opclass=opclass,
                        )
                    )

        for raw_idx in model._meta.indexes:
            if isinstance(raw_idx, IndexSpec):
                spec = IndexSpec(
                    name=raw_idx.name,
                    columns=[_resolve_column_name(model, c) for c in raw_idx.columns],
                    unique=raw_idx.unique,
                    method=raw_idx.method,
                    opclass=raw_idx.opclass,
                )
            elif isinstance(raw_idx, dict):
                cols = [_resolve_column_name(model, c) for c in raw_idx["columns"]]
                idx_name = raw_idx.get("name") or f"idx_{table_name}_{'_'.join(cols)}"
                spec = IndexSpec(
                    name=idx_name,
                    columns=cols,
                    unique=bool(raw_idx.get("unique", False)),
                    method=str(raw_idx.get("method", "btree")),
                    opclass=raw_idx.get("opclass"),
                )
            elif isinstance(raw_idx, (tuple, list)):
                cols = [_resolve_column_name(model, str(c)) for c in raw_idx]
                idx_name = f"idx_{table_name}_{'_'.join(cols)}"
                spec = IndexSpec(name=idx_name, columns=cols)
            elif isinstance(raw_idx, str):
                col = _resolve_column_name(model, raw_idx)
                spec = IndexSpec(name=f"idx_{table_name}_{col}", columns=[col])
            else:
                raise TypeError(f"Unsupported Meta.indexes entry: {raw_idx!r}")

            if spec.name not in seen_idx_names:
                seen_idx_names.add(spec.name)
                indexes.append(spec)

        tables[table_name] = TableSpec(
            name=table_name,
            columns=columns,
            indexes=indexes,
            foreign_keys=foreign_keys,
        )

    # Implicit join tables for ManyToMany fields without an explicit `through` model.
    for model in target_models:
        if model._meta.abstract:
            continue
        src_table = model._meta.table_name
        src_pk = model._meta.pk_name or "id"
        src_pk_field = model._meta.fields.get(src_pk)
        src_pk_col = src_pk_field.column_name if src_pk_field else "id"
        src_pk_type = src_pk_field.pg_type() if src_pk_field else "VARCHAR(26)"

        for m2m in model._meta.many_to_many.values():
            if m2m.through is not None:
                continue
            target = m2m.resolve_target()
            tgt_table = target._meta.table_name
            tgt_pk = target._meta.pk_name or "id"
            tgt_pk_field = target._meta.fields.get(tgt_pk)
            tgt_pk_col = tgt_pk_field.column_name if tgt_pk_field else "id"
            tgt_pk_type = tgt_pk_field.pg_type() if tgt_pk_field else "VARCHAR(26)"

            join_table = f"{src_table}_{m2m.name}"
            if join_table in tables:
                continue
            left_col = f"{src_table}_id"
            right_col = f"{tgt_table}_id" if tgt_table != src_table else f"target_{tgt_table}_id"
            tables[join_table] = TableSpec(
                name=join_table,
                columns=[
                    ColumnSpec(name=left_col, pg_type=src_pk_type, nullable=False),
                    ColumnSpec(name=right_col, pg_type=tgt_pk_type, nullable=False),
                ],
                indexes=[
                    IndexSpec(
                        name=f"idx_{join_table}_pair",
                        columns=[left_col, right_col],
                        unique=True,
                    )
                ],
                foreign_keys=[
                    ForeignKeySpec(
                        name=f"fk_{join_table}_{left_col}_{src_table}",
                        column=left_col,
                        ref_table=src_table,
                        ref_column=src_pk_col,
                        on_delete="CASCADE",
                    ),
                    ForeignKeySpec(
                        name=f"fk_{join_table}_{right_col}_{tgt_table}",
                        column=right_col,
                        ref_table=tgt_table,
                        ref_column=tgt_pk_col,
                        on_delete="CASCADE",
                    ),
                ],
            )

    return SchemaState(tables=tables)


def load_snapshot(path: str | Path) -> SchemaState:
    """Load a SchemaState from a JSON snapshot file (empty state if missing)."""
    file_path = Path(path)
    if not file_path.exists():
        return SchemaState()
    raw = json.loads(file_path.read_text(encoding="utf-8"))
    return SchemaState.from_dict(raw)


def save_snapshot(state: SchemaState, path: str | Path) -> None:
    """Persist a SchemaState to a JSON snapshot file."""
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(json.dumps(state.to_dict(), indent=2) + "\n", encoding="utf-8")


__all__ = [
    "ColumnSpec",
    "ForeignKeySpec",
    "IndexSpec",
    "SchemaState",
    "TableSpec",
    "introspect_models",
    "load_snapshot",
    "save_snapshot",
]
