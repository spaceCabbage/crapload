"""Migration generation, transactional execution, rollback, and status tracking."""

from __future__ import annotations

import importlib.util
import re
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

from crapload.migrate.diff import diff_schemas
from crapload.migrate.schema import introspect_models, load_snapshot, save_snapshot

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.orm.models import Model

_MIGRATION_FILE_RE = re.compile(r"^(\d{4})_([A-Za-z0-9_]+)\.py$")
_SLUG_RE = re.compile(r"[^a-z0-9_]+")


def _slugify(name: str) -> str:
    slug = _SLUG_RE.sub("_", name.strip().lower()).strip("_")
    return slug or "auto"


def _discover_migrations(migrations_dir: Path) -> list[tuple[int, str, Path]]:
    if not migrations_dir.exists():
        return []
    found: list[tuple[int, str, Path]] = []
    for entry in migrations_dir.iterdir():
        if not entry.is_file():
            continue
        match = _MIGRATION_FILE_RE.match(entry.name)
        if match:
            num = int(match.group(1))
            found.append((num, entry.stem, entry))
    found.sort(key=lambda item: (item[0], item[1]))
    return found


def _load_migration_module(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"crapload_mig_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load migration module from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _escape_triple_quoted(sql: str) -> str:
    return sql.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')


def makemigrations(
    models: Sequence[type[Model]] | None,
    migrations_dir: str | Path,
    name: str | None = None,
    snapshot_path: str | Path | None = None,
) -> Path | None:
    """Diff current models against the saved snapshot and write a reversible migration."""
    mig_dir = Path(migrations_dir)
    mig_dir.mkdir(parents=True, exist_ok=True)
    snap_file = Path(snapshot_path) if snapshot_path is not None else mig_dir / "snapshot.json"

    old_state = load_snapshot(snap_file)
    new_state = introspect_models(models)
    ops = diff_schemas(old_state, new_state)
    if not ops:
        return None

    existing = _discover_migrations(mig_dir)
    next_num = (existing[-1][0] + 1) if existing else 1
    slug = _slugify(name) if name else ("initial" if next_num == 1 else "auto")
    mig_id = f"{next_num:04d}_{slug}"
    mig_path = mig_dir / f"{mig_id}.py"

    up_sql = "\n\n".join(op.to_sql() for op in ops)
    down_sql = "\n\n".join(op.reverse_sql() for op in reversed(ops))

    content = (
        f'"""Migration {mig_id}."""\n\n'
        f'MIGRATION_ID = "{mig_id}"\n\n'
        f'UP_SQL = """\n{_escape_triple_quoted(up_sql)}\n"""\n\n'
        f'DOWN_SQL = """\n{_escape_triple_quoted(down_sql)}\n"""\n'
    )
    mig_path.write_text(content, encoding="utf-8")
    save_snapshot(new_state, snap_file)
    return mig_path


async def ensure_migrations_table(db: DatabasePool) -> None:
    """Create the `_crapload_migrations` tracking table if it does not exist."""
    await db.execute(
        'CREATE TABLE IF NOT EXISTS "_crapload_migrations" (\n'
        '  "id" VARCHAR(255) PRIMARY KEY,\n'
        '  "applied_at" TIMESTAMPTZ NOT NULL DEFAULT NOW()\n'
        ");"
    )


async def applied_migrations(db: DatabasePool) -> list[str]:
    """Return ordered list of applied migration IDs."""
    await ensure_migrations_table(db)
    rows = await db.fetchall('SELECT "id" FROM "_crapload_migrations" ORDER BY "id" ASC')
    return [str(row["id"]) for row in rows]


async def migrate(db: DatabasePool, migrations_dir: str | Path) -> list[str]:
    """Apply all unapplied migrations transactionally and return their IDs."""
    mig_dir = Path(migrations_dir)
    applied = set(await applied_migrations(db))
    discovered = _discover_migrations(mig_dir)
    newly_applied: list[str] = []

    for _, mig_id, path in discovered:
        if mig_id in applied:
            continue
        module = _load_migration_module(path)
        up_sql = str(getattr(module, "UP_SQL", "")).strip()
        async with db.transaction():
            if up_sql:
                await db.execute(up_sql)
            await db.execute(
                'INSERT INTO "_crapload_migrations" ("id") VALUES (%s)',
                [mig_id],
            )
        newly_applied.append(mig_id)

    return newly_applied


async def rollback(
    db: DatabasePool,
    migrations_dir: str | Path,
    steps: int = 1,
) -> list[str]:
    """Roll back the last `steps` applied migrations transactionally."""
    if steps < 0:
        raise ValueError("steps must be >= 0")
    if steps == 0:
        return []

    mig_dir = Path(migrations_dir)
    applied = await applied_migrations(db)
    by_id = {mig_id: path for _, mig_id, path in _discover_migrations(mig_dir)}
    targets = list(reversed(applied))[:steps]
    rolled_back: list[str] = []

    for mig_id in targets:
        path = by_id.get(mig_id)
        if path is None:
            raise FileNotFoundError(
                f"Cannot roll back migration {mig_id!r}: file not found in {mig_dir}"
            )
        module = _load_migration_module(path)
        down_sql = str(getattr(module, "DOWN_SQL", "")).strip()
        async with db.transaction():
            if down_sql:
                await db.execute(down_sql)
            await db.execute(
                'DELETE FROM "_crapload_migrations" WHERE "id" = %s',
                [mig_id],
            )
        rolled_back.append(mig_id)

    return rolled_back


async def migration_status(
    db: DatabasePool,
    migrations_dir: str | Path,
) -> list[dict[str, Any]]:
    """Return status entries for all discovered and applied migrations."""
    mig_dir = Path(migrations_dir)
    applied_list = await applied_migrations(db)
    applied_set = set(applied_list)
    discovered = _discover_migrations(mig_dir)
    discovered_ids = {mig_id for _, mig_id, _ in discovered}

    status: list[dict[str, Any]] = [
        {
            "id": mig_id,
            "applied": mig_id in applied_set,
            "path": str(path),
        }
        for _, mig_id, path in discovered
    ]
    for mig_id in applied_list:
        if mig_id not in discovered_ids:
            status.append({"id": mig_id, "applied": True, "path": None})
    return status


__all__ = [
    "applied_migrations",
    "ensure_migrations_table",
    "makemigrations",
    "migrate",
    "migration_status",
    "rollback",
]
