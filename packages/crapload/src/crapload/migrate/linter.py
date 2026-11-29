"""Zero-downtime migration lock/destructive linter and live PostgreSQL drift detection."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from crapload.migrate.diff import diff_schemas
from crapload.migrate.operations import (
    AddColumn,
    AddForeignKey,
    AddIndex,
    AlterColumn,
    DropColumn,
    DropIndex,
    DropTable,
    Operation,
)
from crapload.migrate.schema import (
    ColumnSpec,
    ForeignKeySpec,
    IndexSpec,
    SchemaState,
    TableSpec,
)


@dataclass(slots=True, frozen=True)
class MigrationWarning:
    """Static safety warning produced by ``lint_operations``."""

    code: str
    severity: str
    operation: str
    message: str
    suggestion: str


def lint_operations(operations: Sequence[Any]) -> list[MigrationWarning]:
    """Inspect migration operations for lock hazards and destructive schema changes."""
    warnings: list[MigrationWarning] = []

    for op in operations:
        op_name = type(op).__name__
        if isinstance(op, AddColumn):
            if not op.column.nullable and op.column.default is None:
                warnings.append(
                    MigrationWarning(
                        code="NOT_NULL_NO_DEFAULT",
                        severity="warning",
                        operation=op_name,
                        message=(
                            f"Adding NOT NULL column '{op.table_name}.{op.column.name}' "
                            "without a DEFAULT fails on non-empty tables."
                        ),
                        suggestion="Provide a column default or add as nullable=True first, backfill, then SET NOT NULL.",
                    )
                )
        elif isinstance(op, AddIndex) and not op.concurrently:
            warnings.append(
                MigrationWarning(
                    code="NON_CONCURRENT_INDEX",
                    severity="warning",
                    operation=op_name,
                    message=(
                        f"Creating index '{op.index.name}' on '{op.table_name}' without "
                        "concurrently=True acquires a SHARE lock blocking writes."
                    ),
                    suggestion="Use AddIndex(..., concurrently=True) with ATOMIC = False for zero-downtime.",
                )
            )
        elif isinstance(op, DropIndex) and not op.concurrently:
            warnings.append(
                MigrationWarning(
                    code="NON_CONCURRENT_INDEX",
                    severity="warning",
                    operation=op_name,
                    message=(
                        f"Dropping index '{op.index.name}' without concurrently=True acquires ACCESS EXCLUSIVE."
                    ),
                    suggestion="Use DropIndex(..., concurrently=True) with ATOMIC = False.",
                )
            )
        elif isinstance(op, (DropTable, DropColumn)):
            target = (
                op._table_name()
                if isinstance(op, DropTable)
                else f"{op.table_name}.{op._col_name()}"
            )
            warnings.append(
                MigrationWarning(
                    code="DESTRUCTIVE_DROP",
                    severity="warning",
                    operation=op_name,
                    message=f"Destructive operation {op_name} on '{target}' permanently deletes data.",
                    suggestion="Ensure unused references are removed from running code before dropping.",
                )
            )
        elif isinstance(op, AlterColumn):
            if op.old_column.pg_type != op.new_column.pg_type:
                warnings.append(
                    MigrationWarning(
                        code="TYPE_CHANGE_REWRITE",
                        severity="warning",
                        operation=op_name,
                        message=(
                            f"Changing type of '{op.table_name}.{op.new_column.name}' from "
                            f"{op.old_column.pg_type} to {op.new_column.pg_type} triggers a table rewrite."
                        ),
                        suggestion="Use expand/contract columns with RunPython backfill for zero-downtime.",
                    )
                )
        elif isinstance(op, AddForeignKey):
            warnings.append(
                MigrationWarning(
                    code="FK_LOCK",
                    severity="info",
                    operation=op_name,
                    message=(
                        f"Adding foreign key '{op.fk.name}' on '{op.table_name}' acquires "
                        "SHARE ROW EXCLUSIVE lock across both tables."
                    ),
                    suggestion="Consider NOT VALID + VALIDATE CONSTRAINT for very large tables.",
                )
            )

    return warnings


async def inspect_live_schema(db: Any, *, schema: str = "public") -> SchemaState:
    """Introspect live PostgreSQL ``information_schema`` and ``pg_catalog`` into a ``SchemaState``."""
    col_rows = await db.fetchall(
        """
        SELECT
            c.table_name,
            c.column_name,
            c.udt_name,
            c.data_type,
            c.character_maximum_length,
            c.is_nullable,
            c.column_default,
            EXISTS (
                SELECT 1
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name
                 AND tc.table_schema = kcu.table_schema
                WHERE tc.table_schema = c.table_schema
                  AND tc.table_name = c.table_name
                  AND kcu.column_name = c.column_name
                  AND tc.constraint_type = 'PRIMARY KEY'
            ) AS is_pk
        FROM information_schema.columns c
        WHERE c.table_schema = %s
          AND c.table_name <> '_crapload_migrations'
        ORDER BY c.table_name, c.ordinal_position
        """,
        [schema],
    )

    tables: dict[str, TableSpec] = {}
    for row in col_rows or []:
        tname = str(row["table_name"])
        tbl = tables.setdefault(tname, TableSpec(name=tname))
        dtype = str(row.get("data_type") or "").upper()
        char_len = row.get("character_maximum_length")
        if dtype == "CHARACTER VARYING" and char_len:
            pg_type = f"VARCHAR({char_len})"
        elif dtype == "TIMESTAMP WITH TIME ZONE":
            pg_type = "TIMESTAMPTZ"
        else:
            pg_type = dtype or str(row.get("udt_name", "TEXT")).upper()

        tbl.columns.append(
            ColumnSpec(
                name=str(row["column_name"]),
                pg_type=pg_type,
                nullable=str(row.get("is_nullable", "YES")).upper() == "YES",
                primary_key=bool(row.get("is_pk", False)),
                unique=False,
                default=str(row["column_default"])
                if row.get("column_default") is not None
                else None,
            )
        )

    idx_rows = await db.fetchall(
        """
        SELECT tablename AS table_name, indexname AS index_name, indexdef
        FROM pg_indexes
        WHERE schemaname = %s
          AND tablename <> '_crapload_migrations'
        ORDER BY tablename, indexname
        """,
        [schema],
    )
    for row in idx_rows or []:
        tname = str(row["table_name"])
        if tname not in tables:
            continue
        iname = str(row["index_name"])
        idef = str(row.get("indexdef", ""))
        unique = "CREATE UNIQUE INDEX" in idef.upper()
        cols: list[str] = []
        if "(" in idef and ")" in idef:
            inner = idef[idef.rfind("(") + 1 : idef.rfind(")")]
            cols = [c.strip().strip('"') for c in inner.split(",") if c.strip()]
        if cols:
            tables[tname].indexes.append(IndexSpec(name=iname, columns=cols, unique=unique))

    fk_rows = await db.fetchall(
        """
        SELECT
            tc.table_name,
            tc.constraint_name,
            kcu.column_name,
            ccu.table_name AS ref_table,
            ccu.column_name AS ref_column
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON tc.constraint_name = kcu.constraint_name
         AND tc.table_schema = kcu.table_schema
        JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name = ccu.constraint_name
         AND tc.table_schema = ccu.table_schema
        WHERE tc.table_schema = %s
          AND tc.constraint_type = 'FOREIGN KEY'
        ORDER BY tc.table_name, tc.constraint_name
        """,
        [schema],
    )
    for row in fk_rows or []:
        tname = str(row["table_name"])
        if tname not in tables:
            continue
        tables[tname].foreign_keys.append(
            ForeignKeySpec(
                name=str(row["constraint_name"]),
                column=str(row["column_name"]),
                ref_table=str(row["ref_table"]),
                ref_column=str(row["ref_column"]),
            )
        )

    return SchemaState(tables=tables)


def detect_schema_drift(expected: SchemaState, actual: SchemaState) -> list[Operation]:
    """Compute operations required to reconcile ``actual`` live DB schema to ``expected``."""
    return diff_schemas(actual, expected)


__all__ = [
    "MigrationWarning",
    "detect_schema_drift",
    "inspect_live_schema",
    "lint_operations",
]
