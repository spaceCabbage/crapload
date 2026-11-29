"""Schema AST differ and reversible PostgreSQL DDL operations."""

from __future__ import annotations

import re
from dataclasses import dataclass

from crapload.db.dialect import quote_ident
from crapload.migrate.schema import (
    ColumnSpec,
    ForeignKeySpec,
    IndexSpec,
    SchemaState,
    TableSpec,
)

_SAFE_SQL_TOKEN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _column_ddl(col: ColumnSpec) -> str:
    parts = [quote_ident(col.name), col.pg_type]
    if col.primary_key:
        parts.append("PRIMARY KEY")
    else:
        if not col.nullable:
            parts.append("NOT NULL")
        if col.unique:
            parts.append("UNIQUE")
    if col.default is not None:
        parts.append(f"DEFAULT {col.default}")
    return " ".join(parts)


def _fk_constraint_ddl(fk: ForeignKeySpec) -> str:
    return (
        f"CONSTRAINT {quote_ident(fk.name)} "
        f"FOREIGN KEY ({quote_ident(fk.column)}) "
        f"REFERENCES {quote_ident(fk.ref_table)} ({quote_ident(fk.ref_column)}) "
        f"ON DELETE {fk.on_delete}"
    )


@dataclass(slots=True)
class CreateTable:
    """Create a PostgreSQL table."""

    table: TableSpec

    def to_sql(self) -> str:
        lines = [f"  {_column_ddl(col)}" for col in self.table.columns]
        for fk in self.table.foreign_keys:
            lines.append(f"  {_fk_constraint_ddl(fk)}")
        body = ",\n".join(lines)
        return f"CREATE TABLE IF NOT EXISTS {quote_ident(self.table.name)} (\n{body}\n);"

    def reverse_sql(self) -> str:
        return f"DROP TABLE IF EXISTS {quote_ident(self.table.name)} CASCADE;"


@dataclass(slots=True)
class DropTable:
    """Drop a PostgreSQL table."""

    table: TableSpec

    def to_sql(self) -> str:
        return f"DROP TABLE IF EXISTS {quote_ident(self.table.name)} CASCADE;"

    def reverse_sql(self) -> str:
        stmts = [CreateTable(self.table).to_sql()]
        for idx in self.table.indexes:
            stmts.append(AddIndex(self.table.name, idx).to_sql())
        return "\n".join(stmts)


@dataclass(slots=True)
class AddColumn:
    """Add a column to an existing table."""

    table_name: str
    column: ColumnSpec

    def to_sql(self) -> str:
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"ADD COLUMN {_column_ddl(self.column)};"
        )

    def reverse_sql(self) -> str:
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"DROP COLUMN IF EXISTS {quote_ident(self.column.name)};"
        )


@dataclass(slots=True)
class DropColumn:
    """Drop a column from an existing table."""

    table_name: str
    column: ColumnSpec

    def to_sql(self) -> str:
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"DROP COLUMN IF EXISTS {quote_ident(self.column.name)};"
        )

    def reverse_sql(self) -> str:
        return AddColumn(self.table_name, self.column).to_sql()


@dataclass(slots=True)
class AlterColumn:
    """Alter a column's type, nullability, default, or uniqueness."""

    table_name: str
    old_column: ColumnSpec
    new_column: ColumnSpec

    def to_sql(self) -> str:
        tbl = quote_ident(self.table_name)
        col = quote_ident(self.new_column.name)
        stmts: list[str] = []

        if self.old_column.pg_type != self.new_column.pg_type:
            stmts.append(f"ALTER TABLE {tbl} ALTER COLUMN {col} TYPE {self.new_column.pg_type};")

        if self.old_column.nullable != self.new_column.nullable:
            action = "DROP NOT NULL" if self.new_column.nullable else "SET NOT NULL"
            stmts.append(f"ALTER TABLE {tbl} ALTER COLUMN {col} {action};")

        if self.old_column.default != self.new_column.default:
            if self.new_column.default is None:
                stmts.append(f"ALTER TABLE {tbl} ALTER COLUMN {col} DROP DEFAULT;")
            else:
                stmts.append(
                    f"ALTER TABLE {tbl} ALTER COLUMN {col} SET DEFAULT {self.new_column.default};"
                )

        if self.old_column.unique != self.new_column.unique:
            constraint = quote_ident(f"uq_{self.table_name}_{self.new_column.name}")
            if self.new_column.unique:
                stmts.append(
                    f"ALTER TABLE {tbl} ADD CONSTRAINT {constraint} UNIQUE ({col});"
                )
            else:
                stmts.append(
                    f"ALTER TABLE {tbl} DROP CONSTRAINT IF EXISTS {constraint};"
                )

        return "\n".join(stmts)

    def reverse_sql(self) -> str:
        return AlterColumn(self.table_name, self.new_column, self.old_column).to_sql()


@dataclass(slots=True)
class RenameColumn:
    """Rename a column on an existing table."""

    table_name: str
    old_name: str
    new_name: str

    def to_sql(self) -> str:
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"RENAME COLUMN {quote_ident(self.old_name)} TO {quote_ident(self.new_name)};"
        )

    def reverse_sql(self) -> str:
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"RENAME COLUMN {quote_ident(self.new_name)} TO {quote_ident(self.old_name)};"
        )


@dataclass(slots=True)
class AddIndex:
    """Create a B-tree, GIN/GiST, or pgvector HNSW index on a table."""

    table_name: str
    index: IndexSpec

    def to_sql(self) -> str:
        unique_kw = "UNIQUE " if self.index.unique else ""
        opclass = self.index.opclass
        if opclass is not None:
            if not _SAFE_SQL_TOKEN_RE.match(opclass):
                raise ValueError(f"Unsafe index operator class: {opclass!r}")
            cols = ", ".join(f"{quote_ident(c)} {opclass}" for c in self.index.columns)
        else:
            cols = ", ".join(quote_ident(c) for c in self.index.columns)
        method = self.index.method.lower()
        if not _SAFE_SQL_TOKEN_RE.match(method):
            raise ValueError(f"Unsafe index method: {self.index.method!r}")
        using_clause = f" USING {method}" if method != "btree" else ""
        return (
            f"CREATE {unique_kw}INDEX IF NOT EXISTS {quote_ident(self.index.name)} "
            f"ON {quote_ident(self.table_name)}{using_clause} ({cols});"
        )

    def reverse_sql(self) -> str:
        return f"DROP INDEX IF EXISTS {quote_ident(self.index.name)};"


@dataclass(slots=True)
class DropIndex:
    """Drop an index."""

    table_name: str
    index: IndexSpec

    def to_sql(self) -> str:
        return f"DROP INDEX IF EXISTS {quote_ident(self.index.name)};"

    def reverse_sql(self) -> str:
        return AddIndex(self.table_name, self.index).to_sql()


@dataclass(slots=True)
class AddForeignKey:
    """Add a foreign key constraint to a table."""

    table_name: str
    fk: ForeignKeySpec

    def to_sql(self) -> str:
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"ADD {_fk_constraint_ddl(self.fk)};"
        )

    def reverse_sql(self) -> str:
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"DROP CONSTRAINT IF EXISTS {quote_ident(self.fk.name)};"
        )


@dataclass(slots=True)
class DropForeignKey:
    """Drop a foreign key constraint from a table."""

    table_name: str
    fk: ForeignKeySpec

    def to_sql(self) -> str:
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"DROP CONSTRAINT IF EXISTS {quote_ident(self.fk.name)};"
        )

    def reverse_sql(self) -> str:
        return AddForeignKey(self.table_name, self.fk).to_sql()


type Operation = (
    CreateTable
    | DropTable
    | AddColumn
    | DropColumn
    | AlterColumn
    | RenameColumn
    | AddIndex
    | DropIndex
    | AddForeignKey
    | DropForeignKey
)


def _column_changed(old_col: ColumnSpec, new_col: ColumnSpec) -> bool:
    return (
        old_col.pg_type != new_col.pg_type
        or old_col.nullable != new_col.nullable
        or old_col.unique != new_col.unique
        or old_col.default != new_col.default
    )


def _order_new_tables(new_tables: list[TableSpec], existing_tables: set[str]) -> list[TableSpec]:
    """Order newly added tables topologically by FK dependencies."""
    remaining = {t.name: t for t in new_tables}
    ordered: list[TableSpec] = []
    available = set(existing_tables)

    while remaining:
        progressed = False
        for name in sorted(list(remaining.keys())):
            tbl = remaining[name]
            deps = {
                fk.ref_table
                for fk in tbl.foreign_keys
                if fk.ref_table != name and fk.ref_table in remaining
            }
            if deps.issubset(available):
                ordered.append(tbl)
                available.add(name)
                del remaining[name]
                progressed = True
        if not progressed:
            # Break cycle deterministically.
            name = sorted(remaining.keys())[0]
            ordered.append(remaining.pop(name))
            available.add(name)

    return ordered


def diff_schemas(old: SchemaState, new: SchemaState) -> list[Operation]:
    """Compute ordered reversible schema migration operations from old -> new."""
    ops: list[Operation] = []

    old_names = set(old.tables.keys())
    new_names = set(new.tables.keys())

    # 1. Dropped tables
    for table_name in sorted(old_names - new_names):
        ops.append(DropTable(old.tables[table_name]))

    # 2. Modified tables
    for table_name in sorted(old_names & new_names):
        old_tbl = old.tables[table_name]
        new_tbl = new.tables[table_name]

        old_fks = old_tbl.fk_map()
        new_fks = new_tbl.fk_map()
        for fk_name in sorted(set(old_fks) - set(new_fks)):
            ops.append(DropForeignKey(table_name, old_fks[fk_name]))

        old_idxs = old_tbl.index_map()
        new_idxs = new_tbl.index_map()
        for idx_name in sorted(set(old_idxs) - set(new_idxs)):
            ops.append(DropIndex(table_name, old_idxs[idx_name]))

        old_cols = old_tbl.column_map()
        new_cols = new_tbl.column_map()

        dropped_names = [c.name for c in old_tbl.columns if c.name not in new_cols]
        added_names = [c.name for c in new_tbl.columns if c.name not in old_cols]

        renamed_old: set[str] = set()
        renamed_new: set[str] = set()

        # Explicit renamed_from hints
        for col_name in added_names:
            new_col = new_cols[col_name]
            if new_col.renamed_from and new_col.renamed_from in dropped_names:
                old_col = old_cols[new_col.renamed_from]
                ops.append(RenameColumn(table_name, old_col.name, new_col.name))
                renamed_old.add(old_col.name)
                renamed_new.add(new_col.name)
                rebound_old = ColumnSpec(
                    name=new_col.name,
                    pg_type=old_col.pg_type,
                    nullable=old_col.nullable,
                    primary_key=old_col.primary_key,
                    unique=old_col.unique,
                    default=old_col.default,
                )
                if _column_changed(rebound_old, new_col):
                    ops.append(AlterColumn(table_name, rebound_old, new_col))

        rem_dropped = [old_cols[n] for n in dropped_names if n not in renamed_old]
        rem_added = [new_cols[n] for n in added_names if n not in renamed_new]

        # Heuristic rename when exactly 1 column is dropped and 1 is added with matching type/nullability
        if len(rem_dropped) == 1 and len(rem_added) == 1:
            old_c = rem_dropped[0]
            new_c = rem_added[0]
            if (
                old_c.pg_type == new_c.pg_type
                and old_c.nullable == new_c.nullable
                and old_c.primary_key == new_c.primary_key
            ):
                ops.append(RenameColumn(table_name, old_c.name, new_c.name))
                rebound_old = ColumnSpec(
                    name=new_c.name,
                    pg_type=old_c.pg_type,
                    nullable=old_c.nullable,
                    primary_key=old_c.primary_key,
                    unique=old_c.unique,
                    default=old_c.default,
                )
                if _column_changed(rebound_old, new_c):
                    ops.append(AlterColumn(table_name, rebound_old, new_c))
                rem_dropped = []
                rem_added = []

        for old_c in rem_dropped:
            ops.append(DropColumn(table_name, old_c))

        for new_c in rem_added:
            ops.append(AddColumn(table_name, new_c))

        for col in new_tbl.columns:
            if col.name in old_cols:
                old_c = old_cols[col.name]
                if _column_changed(old_c, col):
                    ops.append(AlterColumn(table_name, old_c, col))

        for fk_name in sorted(set(new_fks) - set(old_fks)):
            ops.append(AddForeignKey(table_name, new_fks[fk_name]))
        for fk_name in sorted(set(old_fks) & set(new_fks)):
            if old_fks[fk_name] != new_fks[fk_name]:
                ops.append(DropForeignKey(table_name, old_fks[fk_name]))
                ops.append(AddForeignKey(table_name, new_fks[fk_name]))

        for idx_name in sorted(set(new_idxs) - set(old_idxs)):
            ops.append(AddIndex(table_name, new_idxs[idx_name]))
        for idx_name in sorted(set(old_idxs) & set(new_idxs)):
            if old_idxs[idx_name] != new_idxs[idx_name]:
                ops.append(DropIndex(table_name, old_idxs[idx_name]))
                ops.append(AddIndex(table_name, new_idxs[idx_name]))

    # 3. Added tables (topologically ordered by FK dependencies)
    added_tables = [new.tables[name] for name in sorted(new_names - old_names)]
    ordered_added = _order_new_tables(added_tables, old_names & new_names)
    created_so_far = set(old_names & new_names)
    deferred_fks: list[AddForeignKey] = []

    for tbl in ordered_added:
        inline_fks: list[ForeignKeySpec] = []
        for fk in tbl.foreign_keys:
            if fk.ref_table in created_so_far or fk.ref_table == tbl.name:
                inline_fks.append(fk)
            else:
                deferred_fks.append(AddForeignKey(tbl.name, fk))

        tbl_copy = TableSpec(
            name=tbl.name,
            columns=list(tbl.columns),
            indexes=list(tbl.indexes),
            foreign_keys=inline_fks,
        )
        ops.append(CreateTable(tbl_copy))
        created_so_far.add(tbl.name)
        for idx in tbl.indexes:
            ops.append(AddIndex(tbl.name, idx))

    ops.extend(deferred_fks)

    return ops


__all__ = [
    "AddColumn",
    "AddForeignKey",
    "AddIndex",
    "AlterColumn",
    "CreateTable",
    "DropColumn",
    "DropForeignKey",
    "DropIndex",
    "DropTable",
    "Operation",
    "RenameColumn",
    "diff_schemas",
]
