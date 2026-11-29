"""DAG-aware transactional PostgreSQL migration generator, runner, and inspector."""

from __future__ import annotations

import importlib.util
import re
import sys
from collections.abc import Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from crapload.db.pool import DatabasePool
from crapload.migrate.diff import diff_schemas
from crapload.migrate.graph import MigrationConflictError, MigrationGraph, MigrationNode
from crapload.migrate.linter import detect_schema_drift, inspect_live_schema, lint_operations
from crapload.migrate.operations import (
    CreateTable,
    serialize_operation,
    split_sql_statements,
)
from crapload.migrate.schema import (
    SchemaState,
    introspect_models,
    load_snapshot,
    save_snapshot,
)
from crapload.orm.models import Model

_NUMBER_PREFIX_RE = re.compile(r"^(\d+)_")
_ADVISORY_LOCK_KEY = 748_192_041


def _slugify_name(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]+", "_", name.strip().lower()).strip("_")
    return cleaned or "migration"


def _split_sql_statements(sql: str) -> list[str]:
    return split_sql_statements(sql)


def _discover_migrations(migrations_dir: Path) -> list[tuple[int, str, Path]]:
    if not migrations_dir.exists():
        return []
    discovered: list[tuple[int, str, Path]] = []
    for path in sorted(migrations_dir.glob("*.py")):
        if path.name == "__init__.py" or path.name.startswith("."):
            continue
        match = _NUMBER_PREFIX_RE.match(path.stem)
        num = int(match.group(1)) if match else 0
        discovered.append((num, path.stem, path))
    discovered.sort(key=lambda item: (item[0], item[1]))
    return discovered


def _load_migration_module(path: Path) -> Any:
    mod_name = f"_crapload_migration_{re.sub(r'[^0-9A-Za-z_]', '_', path.stem)}_{abs(hash(path))}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load migration module from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def makemigrations(
    models: Sequence[type[Model]] | None,
    migrations_dir: str | Path,
    *,
    name: str | None = None,
    snapshot_path: str | Path | None = None,
    empty: bool = False,
    check: bool = False,
    merge: bool = False,
    emit_warnings: bool = True,
) -> Path | None:
    """Generate a numbered DAG migration file if model state differs from previous state."""
    mig_dir = Path(migrations_dir)
    mig_dir.mkdir(parents=True, exist_ok=True)
    snap_file = Path(snapshot_path) if snapshot_path is not None else mig_dir / "snapshot.json"

    graph = MigrationGraph.from_dir(mig_dir)
    if merge:
        return graph.create_merge_migration(mig_dir, name=name or "merge")

    if empty:
        leaves = graph.leaf_nodes()
        deps = [leaves[0].id] if leaves else []
        next_num = graph.next_number()
        slug = _slugify_name(name or "custom")
        mig_path = mig_dir / f"{next_num:04d}_{slug}.py"
        content = (
            f'"""Custom migration {next_num:04d}_{slug}."""\n\n'
            "from __future__ import annotations\n\n"
            "from crapload.migrate import (\n"
            "    ColumnSpec,\n"
            "    ForeignKeySpec,\n"
            "    IndexSpec,\n"
            "    TableSpec,\n"
            "    ops,\n"
            ")\n\n"
            f"DEPENDENCIES = {deps!r}\n"
            "ATOMIC = True\n\n"
            "OPERATIONS = []\n\n"
            'UP_SQL = """\n"""\n\n'
            'DOWN_SQL = """\n"""\n'
        )
        mig_path.write_text(content, encoding="utf-8")
        return mig_path

    graph.assert_single_head()
    has_op_nodes = any(node.operations or node.replaces for node in graph.nodes.values())
    if has_op_nodes:
        old_state = graph.build_project_state()
    elif snap_file.exists():
        old_state = load_snapshot(snap_file)
    else:
        old_state = SchemaState()

    new_state = introspect_models(models)
    ops_list = diff_schemas(old_state, new_state)
    if not ops_list:
        return None

    if check:
        raise MigrationConflictError("Pending schema changes detected without a migration file")

    if emit_warnings:
        for warn in lint_operations(ops_list):
            print(f"[migrate:{warn.code}] {warn.message}", file=sys.stderr)

    leaves = graph.leaf_nodes()
    deps = [leaves[0].id] if leaves else []
    next_num = graph.next_number()
    default_slug = "initial" if next_num == 1 else "auto"
    slug = _slugify_name(name or default_slug)
    mig_id = f"{next_num:04d}_{slug}"
    mig_path = mig_dir / f"{mig_id}.py"

    up_sql = "\n\n".join(op.to_sql() for op in ops_list if op.to_sql())
    down_parts = []
    for op in reversed(ops_list):
        rev = op.reverse_sql()
        if rev:
            down_parts.append(rev)
    down_sql = "\n\n".join(down_parts)

    esc_up = up_sql.replace('"""', r"\"\"\"")
    esc_down = down_sql.replace('"""', r"\"\"\"")

    is_atomic = all(getattr(op, "atomic", True) for op in ops_list)
    op_lines = [f"    {serialize_operation(op)}," for op in ops_list]
    ops_block = "OPERATIONS = [\n" + "\n".join(op_lines) + "\n]\n"

    content = (
        f'"""Auto-generated Crapload migration {mig_id}."""\n\n'
        "from __future__ import annotations\n\n"
        "from crapload.migrate import (\n"
        "    ColumnSpec,\n"
        "    ForeignKeySpec,\n"
        "    IndexSpec,\n"
        "    TableSpec,\n"
        "    ops,\n"
        ")\n\n"
        f"DEPENDENCIES = {deps!r}\n"
        f"ATOMIC = {is_atomic!r}\n\n"
        f"{ops_block}\n"
        f'UP_SQL = """\n{esc_up}\n"""\n\n'
        f'DOWN_SQL = """\n{esc_down}\n"""\n'
    )
    mig_path.write_text(content, encoding="utf-8")
    save_snapshot(new_state, snap_file)
    return mig_path


async def ensure_migrations_table(db: Any) -> None:
    """Create the ``_crapload_migrations`` bookkeeping table if absent."""
    await db.execute(
        'CREATE TABLE IF NOT EXISTS "_crapload_migrations" (\n'
        '  "id" VARCHAR(255) PRIMARY KEY,\n'
        "  \"app_label\" VARCHAR(120) NOT NULL DEFAULT 'default',\n"
        '  "applied_at" TIMESTAMPTZ NOT NULL DEFAULT NOW()\n'
        ");"
    )


async def applied_migrations(db: Any) -> list[str]:
    """Return applied migration IDs in deterministic ascending order."""
    await ensure_migrations_table(db)
    rows = await db.fetchall('SELECT "id" FROM "_crapload_migrations" ORDER BY "id" ASC;')
    return [str(row["id"]) for row in rows]


@asynccontextmanager
async def _advisory_lock(db: Any):
    if isinstance(db, DatabasePool):
        await db.execute("SELECT pg_advisory_lock(%s)", [_ADVISORY_LOCK_KEY])
        try:
            yield
        finally:
            await db.execute("SELECT pg_advisory_unlock(%s)", [_ADVISORY_LOCK_KEY])
    else:
        yield


async def _set_lock_timeout(db: Any, lock_timeout_ms: int) -> None:
    if isinstance(db, DatabasePool) and lock_timeout_ms > 0:
        await db.execute(f"SET LOCAL lock_timeout = '{int(lock_timeout_ms)}ms'")


async def _should_fake_initial(db: Any, node: MigrationNode) -> bool:
    tables = [op.table.name for op in node.operations if isinstance(op, CreateTable)]
    if not tables:
        return False
    for table_name in tables:
        row = await db.fetchone(
            "SELECT 1 AS ok FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = %s",
            [table_name],
        )
        if not row:
            return False
    return True


async def _apply_node_forwards(
    db: Any,
    node: MigrationNode,
    state: SchemaState,
    *,
    fake: bool,
    lock_timeout_ms: int,
) -> None:
    async def _run_body() -> None:
        if not fake:
            if node.operations:
                for op in node.operations:
                    await op.apply_forwards(db, state)
            elif node.up_sql.strip():
                for stmt in _split_sql_statements(node.up_sql):
                    await db.execute(stmt)
        await db.execute(
            'INSERT INTO "_crapload_migrations" ("id") VALUES (%s);',
            [node.id],
        )

    if node.is_atomic and not fake:
        async with db.transaction():
            await _set_lock_timeout(db, lock_timeout_ms)
            await _run_body()
    else:
        await _run_body()


async def _apply_node_backwards(
    db: Any,
    node: MigrationNode,
    state: SchemaState,
    *,
    fake: bool,
    lock_timeout_ms: int,
) -> None:
    async def _run_body() -> None:
        if not fake:
            if node.operations:
                for op in reversed(node.operations):
                    await op.apply_backwards(db, state)
            elif node.down_sql.strip():
                for stmt in _split_sql_statements(node.down_sql):
                    await db.execute(stmt)
        await db.execute(
            'DELETE FROM "_crapload_migrations" WHERE "id" = %s;',
            [node.id],
        )

    if node.is_atomic and not fake:
        async with db.transaction():
            await _set_lock_timeout(db, lock_timeout_ms)
            await _run_body()
    else:
        await _run_body()


async def migrate(
    db: Any,
    migrations_dir: str | Path,
    *,
    target: str | None = None,
    fake: bool = False,
    fake_initial: bool = False,
    plan: bool = False,
    lock_timeout_ms: int = 5000,
) -> list[str]:
    """Apply (or revert down to ``target``) pending migrations via the DAG."""
    mig_dir = Path(migrations_dir)
    graph = MigrationGraph.from_dir(mig_dir)
    await ensure_migrations_table(db)
    applied = await applied_migrations(db)
    applied_set = set(applied)

    if target is not None:
        if target == "zero":
            return await rollback(
                db, mig_dir, target="zero", fake=fake, plan=plan, lock_timeout_ms=lock_timeout_ms
            )
        resolved = graph.resolve_id(target)
        if resolved in applied_set:
            return await rollback(
                db, mig_dir, target=resolved, fake=fake, plan=plan, lock_timeout_ms=lock_timeout_ms
            )

    planned = graph.plan_forward(applied_set, target=target)
    if plan:
        return [node.id for node in planned]

    if not planned:
        return []

    executed: list[str] = []
    state = graph.build_project_state(applied=applied_set)
    async with _advisory_lock(db):
        for node in planned:
            fake_this = fake
            if not fake_this and fake_initial and node.id not in applied_set:
                fake_this = await _should_fake_initial(db, node)
            await _apply_node_forwards(
                db,
                node,
                state,
                fake=fake_this,
                lock_timeout_ms=lock_timeout_ms,
            )
            executed.append(node.id)
    return executed


async def rollback(
    db: Any,
    migrations_dir: str | Path,
    steps: int = 1,
    *,
    target: str | None = None,
    fake: bool = False,
    plan: bool = False,
    lock_timeout_ms: int = 5000,
) -> list[str]:
    """Roll back applied migrations by step count or down to a target migration."""
    mig_dir = Path(migrations_dir)
    graph = MigrationGraph.from_dir(mig_dir)
    await ensure_migrations_table(db)
    applied = await applied_migrations(db)
    planned = graph.plan_backward(applied, target=target, steps=steps)

    if plan:
        return [node.id for node in planned]
    if not planned:
        return []

    rolled_back: list[str] = []
    state = graph.build_project_state(applied=applied)
    async with _advisory_lock(db):
        for node in planned:
            await _apply_node_backwards(
                db,
                node,
                state,
                fake=fake,
                lock_timeout_ms=lock_timeout_ms,
            )
            rolled_back.append(node.id)
    return rolled_back


async def migration_status(db: Any, migrations_dir: str | Path) -> list[dict[str, Any]]:
    """Return ordered migration status records from the migration DAG."""
    mig_dir = Path(migrations_dir)
    graph = MigrationGraph.from_dir(mig_dir)
    applied = set(await applied_migrations(db))
    nodes = graph.ordered_nodes(applied)
    return [
        {
            "id": node.id,
            "applied": node.id in applied,
            "path": str(node.path),
            "dependencies": list(node.dependencies),
            "replaces": list(node.replaces),
            "atomic": node.is_atomic,
        }
        for node in nodes
    ]


async def showmigrations(db: Any, migrations_dir: str | Path) -> list[dict[str, Any]]:
    """Alias for ``migration_status`` matching Django's ``showmigrations`` naming."""
    return await migration_status(db, migrations_dir)


def sqlmigrate(
    migrations_dir: str | Path,
    migration_id: str,
    *,
    reverse: bool = False,
) -> str:
    """Render the forward or reverse SQL statements for a single migration without applying it."""
    graph = MigrationGraph.from_dir(migrations_dir)
    resolved = graph.resolve_id(migration_id)
    node = graph.nodes[resolved]
    if node.operations:
        if reverse:
            parts = []
            for op in reversed(node.operations):
                rev = op.reverse_sql()
                if rev:
                    parts.append(rev)
            return "\n\n".join(parts)
        return "\n\n".join(op.to_sql() for op in node.operations if op.to_sql())
    return node.down_sql.strip() if reverse else node.up_sql.strip()


async def check_schema_drift(
    db: Any,
    migrations_dir: str | Path,
    *,
    schema: str = "public",
) -> list[Any]:
    """Compare expected DAG ProjectState against live PostgreSQL catalog and return drift ops."""
    graph = MigrationGraph.from_dir(migrations_dir)
    expected = graph.build_project_state()
    actual = await inspect_live_schema(db, schema=schema)
    # Ignore tables only in live DB if expected is empty unless tables exist
    return detect_schema_drift(expected, actual)


__all__ = [
    "MigrationConflictError",
    "MigrationGraph",
    "_discover_migrations",
    "_load_migration_module",
    "_split_sql_statements",
    "applied_migrations",
    "check_schema_drift",
    "ensure_migrations_table",
    "makemigrations",
    "migrate",
    "migration_status",
    "rollback",
    "showmigrations",
    "sqlmigrate",
]
