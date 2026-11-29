"""Declarative PostgreSQL schema & data migration operations with state replay."""

from __future__ import annotations

import copy
import inspect
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from crapload.db.dialect import quote_ident
from crapload.migrate.schema import (
    ColumnSpec,
    ForeignKeySpec,
    IndexSpec,
    SchemaState,
    TableSpec,
)

_SAFE_SQL_TOKEN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class IrreversibleMigrationError(RuntimeError):
    """Raised when attempting to roll back an irreversible migration operation."""


def split_sql_statements(sql: str) -> list[str]:
    """Split a semicolon-delimited SQL script while preserving quoted literals."""
    statements: list[str] = []
    current: list[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(sql)

    while i < n:
        ch = sql[i]
        if ch == "'" and not in_double:
            current.append(ch)
            if in_single and i + 1 < n and sql[i + 1] == "'":
                current.append(sql[i + 1])
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
            current.append(ch)
        elif ch == ";" and not in_single and not in_double:
            stmt = "".join(current).strip()
            if stmt:
                statements.append(stmt)
            current = []
        else:
            current.append(ch)
        i += 1

    tail = "".join(current).strip()
    if tail:
        statements.append(tail)
    return statements


def _exec_sql_block(sql: str) -> list[str]:
    stmts = []
    for stmt in split_sql_statements(sql):
        stripped = stmt.strip()
        # Skip pure comment-only statements
        non_comment = [
            ln.strip()
            for ln in stripped.splitlines()
            if ln.strip() and not ln.strip().startswith("--")
        ]
        if non_comment:
            stmts.append(stripped)
    return stmts


async def _execute_sql_statements(db: Any, sql: str) -> None:
    for stmt in _exec_sql_block(sql):
        await db.execute(stmt)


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


def _clone_table(tbl: TableSpec) -> TableSpec:
    return TableSpec(
        name=tbl.name,
        columns=[copy.copy(c) for c in tbl.columns],
        indexes=[
            IndexSpec(
                name=i.name,
                columns=list(i.columns),
                unique=i.unique,
                method=i.method,
                opclass=i.opclass,
            )
            for i in tbl.indexes
        ],
        foreign_keys=[copy.copy(f) for f in tbl.foreign_keys],
    )


@runtime_checkable
class MigrationOperation(Protocol):
    """Protocol implemented by all declarative schema and data operations."""

    reversible: bool
    atomic: bool

    def state_forwards(self, state: SchemaState) -> None: ...

    def to_sql(self) -> str: ...

    def reverse_sql(self) -> str | None: ...

    async def apply_forwards(self, db: Any, state: SchemaState) -> None: ...

    async def apply_backwards(self, db: Any, state: SchemaState) -> None: ...


class _BaseSQLOperation:
    reversible: bool = True
    atomic: bool = True

    def state_forwards(self, state: SchemaState) -> None:
        return None

    def to_sql(self) -> str:
        return ""

    def reverse_sql(self) -> str | None:
        return ""

    async def apply_forwards(self, db: Any, state: SchemaState) -> None:
        sql = self.to_sql()
        if sql:
            await _execute_sql_statements(db, sql)
        self.state_forwards(state)

    async def apply_backwards(self, db: Any, state: SchemaState) -> None:
        rev = self.reverse_sql()
        if rev is None or not self.reversible:
            raise IrreversibleMigrationError(f"{type(self).__name__} is irreversible")
        if rev:
            await _execute_sql_statements(db, rev)


@dataclass(slots=True)
class CreateTable(_BaseSQLOperation):
    """Create a PostgreSQL table."""

    table: TableSpec

    def state_forwards(self, state: SchemaState) -> None:
        state.tables[self.table.name] = _clone_table(self.table)

    def to_sql(self) -> str:
        lines = [f"  {_column_ddl(col)}" for col in self.table.columns]
        for fk in self.table.foreign_keys:
            lines.append(f"  {_fk_constraint_ddl(fk)}")
        body = ",\n".join(lines)
        return f"CREATE TABLE IF NOT EXISTS {quote_ident(self.table.name)} (\n{body}\n);"

    def reverse_sql(self) -> str:
        return f"DROP TABLE IF EXISTS {quote_ident(self.table.name)} CASCADE;"


@dataclass(slots=True)
class DropTable(_BaseSQLOperation):
    """Drop a PostgreSQL table."""

    table: TableSpec | str

    def _table_name(self) -> str:
        return self.table.name if isinstance(self.table, TableSpec) else str(self.table)

    def state_forwards(self, state: SchemaState) -> None:
        state.tables.pop(self._table_name(), None)

    def to_sql(self) -> str:
        return f"DROP TABLE IF EXISTS {quote_ident(self._table_name())} CASCADE;"

    def reverse_sql(self) -> str | None:
        if not isinstance(self.table, TableSpec):
            return None
        stmts = [CreateTable(self.table).to_sql()]
        for idx in self.table.indexes:
            stmts.append(AddIndex(self.table.name, idx).to_sql())
        return "\n".join(stmts)


@dataclass(slots=True)
class RenameTable(_BaseSQLOperation):
    """Rename an existing PostgreSQL table."""

    old_name: str
    new_name: str

    def state_forwards(self, state: SchemaState) -> None:
        tbl = state.tables.pop(self.old_name, None)
        if tbl is not None:
            tbl.name = self.new_name
            state.tables[self.new_name] = tbl

    def to_sql(self) -> str:
        return f"ALTER TABLE {quote_ident(self.old_name)} RENAME TO {quote_ident(self.new_name)};"

    def reverse_sql(self) -> str:
        return f"ALTER TABLE {quote_ident(self.new_name)} RENAME TO {quote_ident(self.old_name)};"


@dataclass(slots=True)
class AddColumn(_BaseSQLOperation):
    """Add a column to an existing table."""

    table_name: str
    column: ColumnSpec

    def state_forwards(self, state: SchemaState) -> None:
        tbl = state.tables.get(self.table_name)
        if tbl is not None and not any(c.name == self.column.name for c in tbl.columns):
            tbl.columns.append(copy.copy(self.column))

    def to_sql(self) -> str:
        return f"ALTER TABLE {quote_ident(self.table_name)} ADD COLUMN {_column_ddl(self.column)};"

    def reverse_sql(self) -> str:
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"DROP COLUMN IF EXISTS {quote_ident(self.column.name)};"
        )


@dataclass(slots=True)
class DropColumn(_BaseSQLOperation):
    """Drop a column from an existing table."""

    table_name: str
    column: ColumnSpec | str

    def _col_name(self) -> str:
        return self.column.name if isinstance(self.column, ColumnSpec) else str(self.column)

    def state_forwards(self, state: SchemaState) -> None:
        tbl = state.tables.get(self.table_name)
        if tbl is not None:
            col_name = self._col_name()
            tbl.columns = [c for c in tbl.columns if c.name != col_name]

    def to_sql(self) -> str:
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"DROP COLUMN IF EXISTS {quote_ident(self._col_name())};"
        )

    def reverse_sql(self) -> str | None:
        if not isinstance(self.column, ColumnSpec):
            return None
        return AddColumn(self.table_name, self.column).to_sql()


@dataclass(slots=True)
class AlterColumn(_BaseSQLOperation):
    """Alter a column's type, nullability, default, or uniqueness."""

    table_name: str
    old_column: ColumnSpec
    new_column: ColumnSpec

    def state_forwards(self, state: SchemaState) -> None:
        tbl = state.tables.get(self.table_name)
        if tbl is not None:
            for idx, col in enumerate(tbl.columns):
                if col.name == self.new_column.name or col.name == self.old_column.name:
                    tbl.columns[idx] = copy.copy(self.new_column)
                    break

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
                stmts.append(f"ALTER TABLE {tbl} ADD CONSTRAINT {constraint} UNIQUE ({col});")
            else:
                stmts.append(f"ALTER TABLE {tbl} DROP CONSTRAINT IF EXISTS {constraint};")

        return "\n".join(stmts)

    def reverse_sql(self) -> str:
        return AlterColumn(self.table_name, self.new_column, self.old_column).to_sql()


@dataclass(slots=True)
class RenameColumn(_BaseSQLOperation):
    """Rename a column on an existing table."""

    table_name: str
    old_name: str
    new_name: str

    def state_forwards(self, state: SchemaState) -> None:
        tbl = state.tables.get(self.table_name)
        if tbl is None:
            return
        for col in tbl.columns:
            if col.name == self.old_name:
                col.name = self.new_name
        for idx in tbl.indexes:
            idx.columns = [self.new_name if c == self.old_name else c for c in idx.columns]
        for fk in tbl.foreign_keys:
            if fk.column == self.old_name:
                fk.column = self.new_name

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
class AddIndex(_BaseSQLOperation):
    """Create a B-tree, GIN/GiST, or pgvector HNSW index (optionally CONCURRENTLY)."""

    table_name: str
    index: IndexSpec
    concurrently: bool = False

    @property
    def atomic(self) -> bool:  # type: ignore[override]
        return not self.concurrently

    def state_forwards(self, state: SchemaState) -> None:
        tbl = state.tables.get(self.table_name)
        if tbl is not None and not any(i.name == self.index.name for i in tbl.indexes):
            tbl.indexes.append(
                IndexSpec(
                    name=self.index.name,
                    columns=list(self.index.columns),
                    unique=self.index.unique,
                    method=self.index.method,
                    opclass=self.index.opclass,
                )
            )

    def to_sql(self) -> str:
        unique_kw = "UNIQUE " if self.index.unique else ""
        conc_kw = "CONCURRENTLY " if self.concurrently else ""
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
            f"CREATE {unique_kw}INDEX {conc_kw}IF NOT EXISTS {quote_ident(self.index.name)} "
            f"ON {quote_ident(self.table_name)}{using_clause} ({cols});"
        )

    def reverse_sql(self) -> str:
        conc_kw = "CONCURRENTLY " if self.concurrently else ""
        return f"DROP INDEX {conc_kw}IF EXISTS {quote_ident(self.index.name)};"


@dataclass(slots=True)
class DropIndex(_BaseSQLOperation):
    """Drop an index (optionally CONCURRENTLY)."""

    table_name: str
    index: IndexSpec
    concurrently: bool = False

    @property
    def atomic(self) -> bool:  # type: ignore[override]
        return not self.concurrently

    def state_forwards(self, state: SchemaState) -> None:
        tbl = state.tables.get(self.table_name)
        if tbl is not None:
            tbl.indexes = [i for i in tbl.indexes if i.name != self.index.name]

    def to_sql(self) -> str:
        conc_kw = "CONCURRENTLY " if self.concurrently else ""
        return f"DROP INDEX {conc_kw}IF EXISTS {quote_ident(self.index.name)};"

    def reverse_sql(self) -> str:
        return AddIndex(self.table_name, self.index, concurrently=self.concurrently).to_sql()


@dataclass(slots=True)
class AddForeignKey(_BaseSQLOperation):
    """Add a foreign key constraint to a table."""

    table_name: str
    fk: ForeignKeySpec

    def state_forwards(self, state: SchemaState) -> None:
        tbl = state.tables.get(self.table_name)
        if tbl is not None and not any(f.name == self.fk.name for f in tbl.foreign_keys):
            tbl.foreign_keys.append(copy.copy(self.fk))

    def to_sql(self) -> str:
        return f"ALTER TABLE {quote_ident(self.table_name)} ADD {_fk_constraint_ddl(self.fk)};"

    def reverse_sql(self) -> str:
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"DROP CONSTRAINT IF EXISTS {quote_ident(self.fk.name)};"
        )


@dataclass(slots=True)
class DropForeignKey(_BaseSQLOperation):
    """Drop a foreign key constraint from a table."""

    table_name: str
    fk: ForeignKeySpec

    def state_forwards(self, state: SchemaState) -> None:
        tbl = state.tables.get(self.table_name)
        if tbl is not None:
            tbl.foreign_keys = [f for f in tbl.foreign_keys if f.name != self.fk.name]

    def to_sql(self) -> str:
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"DROP CONSTRAINT IF EXISTS {quote_ident(self.fk.name)};"
        )

    def reverse_sql(self) -> str:
        return AddForeignKey(self.table_name, self.fk).to_sql()


@dataclass(slots=True)
class CheckConstraint:
    """Declarative PostgreSQL CHECK constraint specification."""

    name: str
    check_sql: str

    def to_ddl(self) -> str:
        return f"CONSTRAINT {quote_ident(self.name)} CHECK ({self.check_sql})"


@dataclass(slots=True)
class UniqueConstraint:
    """Declarative PostgreSQL UNIQUE or partial UNIQUE constraint specification."""

    name: str
    columns: list[str]
    condition: str | None = None

    def to_ddl(self, table_name: str) -> str:
        cols = ", ".join(quote_ident(c) for c in self.columns)
        if self.condition:
            return (
                f"CREATE UNIQUE INDEX IF NOT EXISTS {quote_ident(self.name)} "
                f"ON {quote_ident(table_name)} ({cols}) WHERE {self.condition};"
            )
        return (
            f"ALTER TABLE {quote_ident(table_name)} "
            f"ADD CONSTRAINT {quote_ident(self.name)} UNIQUE ({cols});"
        )


@dataclass(slots=True)
class AddConstraint(_BaseSQLOperation):
    """Add a CHECK or UNIQUE constraint to a table."""

    table_name: str
    constraint: CheckConstraint | UniqueConstraint

    def to_sql(self) -> str:
        if isinstance(self.constraint, CheckConstraint):
            return f"ALTER TABLE {quote_ident(self.table_name)} ADD {self.constraint.to_ddl()};"
        return self.constraint.to_ddl(self.table_name)

    def reverse_sql(self) -> str:
        if isinstance(self.constraint, UniqueConstraint) and self.constraint.condition:
            return f"DROP INDEX IF EXISTS {quote_ident(self.constraint.name)};"
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"DROP CONSTRAINT IF EXISTS {quote_ident(self.constraint.name)};"
        )


@dataclass(slots=True)
class DropConstraint(_BaseSQLOperation):
    """Drop a named CHECK or UNIQUE constraint from a table."""

    table_name: str
    constraint: CheckConstraint | UniqueConstraint | str

    def _name(self) -> str:
        return self.constraint if isinstance(self.constraint, str) else self.constraint.name

    def to_sql(self) -> str:
        if isinstance(self.constraint, UniqueConstraint) and self.constraint.condition:
            return f"DROP INDEX IF EXISTS {quote_ident(self.constraint.name)};"
        return (
            f"ALTER TABLE {quote_ident(self.table_name)} "
            f"DROP CONSTRAINT IF EXISTS {quote_ident(self._name())};"
        )

    def reverse_sql(self) -> str | None:
        if isinstance(self.constraint, (CheckConstraint, UniqueConstraint)):
            return AddConstraint(self.table_name, self.constraint).to_sql()
        return None


@dataclass(slots=True)
class RunPython:
    """Execute arbitrary Python data backfill logic with optional reverse callable."""

    code: Callable[..., Any]
    reverse_code: Callable[..., Any] | None = None
    atomic: bool = True

    @property
    def reversible(self) -> bool:
        return self.reverse_code is not None

    def state_forwards(self, state: SchemaState) -> None:
        return None

    def to_sql(self) -> str:
        name = getattr(self.code, "__name__", repr(self.code))
        return f"-- RunPython: {name}"

    def reverse_sql(self) -> str | None:
        if self.reverse_code is None:
            return None
        name = getattr(self.reverse_code, "__name__", repr(self.reverse_code))
        return f"-- RunPython reverse: {name}"

    async def _invoke(self, fn: Callable[..., Any], db: Any, state: SchemaState) -> None:
        try:
            sig = inspect.signature(fn)
            positional = [
                p
                for p in sig.parameters.values()
                if p.kind
                in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ]
            has_varargs = any(
                p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values()
            )
            if has_varargs or len(positional) >= 2:
                res = fn(db, state)
            elif len(positional) == 1:
                res = fn(db)
            else:
                res = fn()
        except (TypeError, ValueError):
            res = fn(db, state)
        if inspect.isawaitable(res):
            await res

    async def apply_forwards(self, db: Any, state: SchemaState) -> None:
        await self._invoke(self.code, db, state)

    async def apply_backwards(self, db: Any, state: SchemaState) -> None:
        if self.reverse_code is None:
            raise IrreversibleMigrationError("RunPython operation has no reverse_code")
        await self._invoke(self.reverse_code, db, state)


@dataclass(slots=True)
class RunSQL:
    """Execute raw PostgreSQL DDL/DML with optional state operations and reverse SQL."""

    sql: str | Sequence[str]
    reverse_sql_cmd: str | Sequence[str] | None = None
    state_operations: Sequence[Any] = field(default_factory=tuple)
    atomic: bool = True

    def __init__(
        self,
        sql: str | Sequence[str],
        reverse_sql: str | Sequence[str] | None = None,
        *,
        state_operations: Sequence[Any] = (),
        atomic: bool = True,
    ) -> None:
        self.sql = sql
        self.reverse_sql_cmd = reverse_sql
        self.state_operations = list(state_operations)
        self.atomic = atomic

    @property
    def reversible(self) -> bool:
        return self.reverse_sql_cmd is not None

    def state_forwards(self, state: SchemaState) -> None:
        for op in self.state_operations:
            op.state_forwards(state)

    def _join(self, raw: str | Sequence[str]) -> str:
        if isinstance(raw, str):
            return raw.strip()
        return "\n".join(str(part).strip() for part in raw if str(part).strip())

    def to_sql(self) -> str:
        return self._join(self.sql)

    def reverse_sql(self) -> str | None:
        if self.reverse_sql_cmd is None:
            return None
        return self._join(self.reverse_sql_cmd)

    async def apply_forwards(self, db: Any, state: SchemaState) -> None:
        sql = self.to_sql()
        if sql:
            await _execute_sql_statements(db, sql)
        self.state_forwards(state)

    async def apply_backwards(self, db: Any, state: SchemaState) -> None:
        rev = self.reverse_sql()
        if rev is None:
            raise IrreversibleMigrationError("RunSQL operation has no reverse_sql")
        if rev:
            await _execute_sql_statements(db, rev)


@dataclass(slots=True)
class SeparateDatabaseAndState:
    """Apply different operations to the physical database vs. the virtual SchemaState."""

    database_operations: Sequence[Any] = field(default_factory=tuple)
    state_operations: Sequence[Any] = field(default_factory=tuple)
    atomic: bool = True

    def __init__(
        self,
        database_operations: Sequence[Any] = (),
        state_operations: Sequence[Any] = (),
        *,
        atomic: bool = True,
    ) -> None:
        self.database_operations = list(database_operations)
        self.state_operations = list(state_operations)
        self.atomic = atomic

    @property
    def reversible(self) -> bool:
        return all(getattr(op, "reversible", True) for op in self.database_operations)

    def state_forwards(self, state: SchemaState) -> None:
        for op in self.state_operations:
            op.state_forwards(state)

    def to_sql(self) -> str:
        return "\n".join(op.to_sql() for op in self.database_operations if op.to_sql())

    def reverse_sql(self) -> str | None:
        parts: list[str] = []
        for op in reversed(self.database_operations):
            rev = op.reverse_sql()
            if rev is None:
                return None
            if rev:
                parts.append(rev)
        return "\n".join(parts)

    async def apply_forwards(self, db: Any, state: SchemaState) -> None:
        dummy_state = SchemaState()
        for op in self.database_operations:
            await op.apply_forwards(db, dummy_state)
        self.state_forwards(state)

    async def apply_backwards(self, db: Any, state: SchemaState) -> None:
        dummy_state = SchemaState()
        for op in reversed(self.database_operations):
            await op.apply_backwards(db, dummy_state)


Operation = (
    CreateTable
    | DropTable
    | RenameTable
    | AddColumn
    | DropColumn
    | AlterColumn
    | RenameColumn
    | AddIndex
    | DropIndex
    | AddForeignKey
    | DropForeignKey
    | AddConstraint
    | DropConstraint
    | RunPython
    | RunSQL
    | SeparateDatabaseAndState
)


def _ser_col(col: ColumnSpec) -> str:
    return (
        f"ColumnSpec(name={col.name!r}, pg_type={col.pg_type!r}, "
        f"nullable={col.nullable!r}, primary_key={col.primary_key!r}, "
        f"unique={col.unique!r}, default={col.default!r})"
    )


def _ser_idx(idx: IndexSpec) -> str:
    return (
        f"IndexSpec(name={idx.name!r}, columns={idx.columns!r}, "
        f"unique={idx.unique!r}, method={idx.method!r}, opclass={idx.opclass!r})"
    )


def _ser_fk(fk: ForeignKeySpec) -> str:
    return (
        f"ForeignKeySpec(name={fk.name!r}, column={fk.column!r}, "
        f"ref_table={fk.ref_table!r}, ref_column={fk.ref_column!r}, "
        f"on_delete={fk.on_delete!r})"
    )


def _ser_table(tbl: TableSpec) -> str:
    cols = ", ".join(_ser_col(c) for c in tbl.columns)
    idxs = ", ".join(_ser_idx(i) for i in tbl.indexes)
    fks = ", ".join(_ser_fk(f) for f in tbl.foreign_keys)
    return f"TableSpec(name={tbl.name!r}, columns=[{cols}], indexes=[{idxs}], foreign_keys=[{fks}])"


def serialize_operation(op: Any) -> str:
    """Render an operation dataclass into formatted Python code for ``OPERATIONS = [...]``."""
    if isinstance(op, CreateTable):
        return f"ops.CreateTable({_ser_table(op.table)})"
    if isinstance(op, DropTable):
        arg = _ser_table(op.table) if isinstance(op.table, TableSpec) else repr(op.table)
        return f"ops.DropTable({arg})"
    if isinstance(op, RenameTable):
        return f"ops.RenameTable({op.old_name!r}, {op.new_name!r})"
    if isinstance(op, AddColumn):
        return f"ops.AddColumn({op.table_name!r}, {_ser_col(op.column)})"
    if isinstance(op, DropColumn):
        arg = _ser_col(op.column) if isinstance(op.column, ColumnSpec) else repr(op.column)
        return f"ops.DropColumn({op.table_name!r}, {arg})"
    if isinstance(op, AlterColumn):
        return (
            f"ops.AlterColumn({op.table_name!r}, "
            f"{_ser_col(op.old_column)}, {_ser_col(op.new_column)})"
        )
    if isinstance(op, RenameColumn):
        return f"ops.RenameColumn({op.table_name!r}, {op.old_name!r}, {op.new_name!r})"
    if isinstance(op, AddIndex):
        extra = ", concurrently=True" if op.concurrently else ""
        return f"ops.AddIndex({op.table_name!r}, {_ser_idx(op.index)}{extra})"
    if isinstance(op, DropIndex):
        extra = ", concurrently=True" if op.concurrently else ""
        return f"ops.DropIndex({op.table_name!r}, {_ser_idx(op.index)}{extra})"
    if isinstance(op, AddForeignKey):
        return f"ops.AddForeignKey({op.table_name!r}, {_ser_fk(op.fk)})"
    if isinstance(op, DropForeignKey):
        return f"ops.DropForeignKey({op.table_name!r}, {_ser_fk(op.fk)})"
    if isinstance(op, AddConstraint):
        return f"ops.AddConstraint({op.table_name!r}, {op.constraint!r})"
    if isinstance(op, DropConstraint):
        return f"ops.DropConstraint({op.table_name!r}, {op.constraint!r})"
    if isinstance(op, RunSQL):
        return f"ops.RunSQL({op.sql!r}, reverse_sql={op.reverse_sql_cmd!r}, atomic={op.atomic!r})"
    if isinstance(op, SeparateDatabaseAndState):
        db_ops = ", ".join(serialize_operation(item) for item in op.database_operations)
        st_ops = ", ".join(serialize_operation(item) for item in op.state_operations)
        return (
            f"ops.SeparateDatabaseAndState(database_operations=[{db_ops}], "
            f"state_operations=[{st_ops}])"
        )
    raise TypeError(f"Unsupported operation for code serialization: {op!r}")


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
    "IrreversibleMigrationError",
    "MigrationOperation",
    "Operation",
    "RenameColumn",
    "RenameTable",
    "RunPython",
    "RunSQL",
    "SeparateDatabaseAndState",
    "UniqueConstraint",
    "serialize_operation",
    "split_sql_statements",
]
