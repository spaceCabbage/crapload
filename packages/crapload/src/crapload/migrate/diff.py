"""Deterministic schema diffing between two SchemaState snapshots."""

from __future__ import annotations

from crapload.migrate.operations import (
    AddColumn,
    AddConstraint,
    AddForeignKey,
    AddIndex,
    AlterColumn,
    CheckConstraint,
    CreateTable,
    DropColumn,
    DropConstraint,
    DropForeignKey,
    DropIndex,
    DropTable,
    Operation,
    RenameColumn,
    RenameTable,
    RunPython,
    RunSQL,
    SeparateDatabaseAndState,
    UniqueConstraint,
)
from crapload.migrate.schema import (
    ColumnSpec,
    ForeignKeySpec,
    SchemaState,
    TableSpec,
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
    "AddConstraint",
    "AddForeignKey",
    "AddIndex",
    "AlterColumn",
    "CheckConstraint",
    "CreateTable",
    "DropColumn",
    "DropConstraint",
    "DropForeignKey",
    "DropIndex",
    "DropTable",
    "Operation",
    "RenameColumn",
    "RenameTable",
    "RunPython",
    "RunSQL",
    "SeparateDatabaseAndState",
    "UniqueConstraint",
    "diff_schemas",
]
