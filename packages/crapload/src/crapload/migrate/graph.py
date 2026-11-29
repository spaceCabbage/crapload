"""Django-style migration DAG resolution, conflict detection, ProjectState replay, and squash."""

from __future__ import annotations

import copy
import importlib.util
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from crapload.migrate.operations import (
    AddColumn,
    AddIndex,
    CreateTable,
    DropColumn,
    DropIndex,
    DropTable,
    serialize_operation,
)
from crapload.migrate.schema import SchemaState, TableSpec

_NUMBER_PREFIX_RE = re.compile(r"^(\d+)_")


class MigrationConflictError(RuntimeError):
    """Raised when multiple unmerged branch heads or circular dependencies exist."""


@dataclass(slots=True)
class MigrationNode:
    """Loaded migration file node inside the migration DAG."""

    id: str
    path: Path
    dependencies: list[str] = field(default_factory=list)
    replaces: list[str] = field(default_factory=list)
    atomic: bool = True
    operations: list[Any] = field(default_factory=list)
    up_sql: str = ""
    down_sql: str = ""
    has_explicit_deps: bool = False
    module: Any = None

    @property
    def is_atomic(self) -> bool:
        if not self.atomic:
            return False
        return all(getattr(op, "atomic", True) for op in self.operations)

    @property
    def number(self) -> int:
        m = _NUMBER_PREFIX_RE.match(self.id)
        return int(m.group(1)) if m else 0


def _load_node(path: Path) -> MigrationNode:
    mig_id = path.stem
    mod_name = f"_crapload_mig_{re.sub(r'[^0-9A-Za-z_]', '_', mig_id)}_{abs(hash(path))}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load migration file: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    has_explicit_deps = hasattr(module, "DEPENDENCIES")
    raw_deps = getattr(module, "DEPENDENCIES", ())
    deps = [str(d) for d in raw_deps] if raw_deps else []

    raw_replaces = getattr(module, "REPLACES", ())
    replaces = [str(r) for r in raw_replaces] if raw_replaces else []

    raw_ops = getattr(module, "OPERATIONS", ())
    operations = list(raw_ops) if raw_ops else []

    atomic = bool(getattr(module, "ATOMIC", True))
    up_sql = str(getattr(module, "UP_SQL", "") or "")
    down_sql = str(getattr(module, "DOWN_SQL", "") or "")

    return MigrationNode(
        id=mig_id,
        path=path,
        dependencies=deps,
        replaces=replaces,
        atomic=atomic,
        operations=operations,
        up_sql=up_sql,
        down_sql=down_sql,
        has_explicit_deps=has_explicit_deps,
        module=module,
    )


def _optimize_operations(operations: Sequence[Any]) -> list[Any]:
    """Fold redundant sequential operations (Add+Drop cancel, AddColumn->CreateTable)."""
    result: list[Any] = []
    for raw_op in operations:
        op = copy.deepcopy(raw_op)

        if isinstance(op, AddColumn) and result:
            folded = False
            for idx in range(len(result) - 1, -1, -1):
                prev = result[idx]
                if isinstance(prev, CreateTable) and prev.table.name == op.table_name:
                    if not any(c.name == op.column.name for c in prev.table.columns):
                        prev.table.columns.append(op.column)
                    folded = True
                    break
                if isinstance(prev, DropTable) and (
                    (isinstance(prev.table, TableSpec) and prev.table.name == op.table_name)
                    or prev.table == op.table_name
                ):
                    break
            if folded:
                continue

        if isinstance(op, DropColumn):
            col_name = op._col_name()
            cancelled = False
            for idx in range(len(result) - 1, -1, -1):
                prev = result[idx]
                if (
                    isinstance(prev, AddColumn)
                    and prev.table_name == op.table_name
                    and prev.column.name == col_name
                ):
                    del result[idx]
                    cancelled = True
                    break
                if isinstance(prev, CreateTable) and prev.table.name == op.table_name:
                    prev.table.columns = [c for c in prev.table.columns if c.name != col_name]
                    cancelled = True
                    break
            if cancelled:
                continue

        if isinstance(op, DropIndex):
            cancelled = False
            for idx in range(len(result) - 1, -1, -1):
                prev = result[idx]
                if (
                    isinstance(prev, AddIndex)
                    and prev.table_name == op.table_name
                    and prev.index.name == op.index.name
                ):
                    del result[idx]
                    cancelled = True
                    break
            if cancelled:
                continue

        if isinstance(op, DropTable):
            tname = op._table_name()
            create_idx: int | None = None
            for idx in range(len(result) - 1, -1, -1):
                if isinstance(result[idx], CreateTable) and result[idx].table.name == tname:
                    create_idx = idx
                    break
            if create_idx is not None:
                result = [
                    r
                    for r_idx, r in enumerate(result)
                    if r_idx < create_idx
                    or getattr(r, "table_name", getattr(getattr(r, "table", None), "name", None))
                    != tname
                ]
                continue

        result.append(op)
    return result


class MigrationGraph:
    """Directed acyclic graph of migration files supporting branching, merges, and squashes."""

    def __init__(self, nodes: Iterable[MigrationNode] = ()) -> None:
        self.nodes: dict[str, MigrationNode] = {}
        ordered_raw = sorted(nodes, key=lambda n: n.id)
        prev_id: str | None = None
        for node in ordered_raw:
            if not node.has_explicit_deps and prev_id is not None:
                node.dependencies = [prev_id]
            self.nodes[node.id] = node
            prev_id = node.id

    @classmethod
    def from_dir(cls, migrations_dir: str | Path) -> MigrationGraph:
        root = Path(migrations_dir)
        if not root.exists():
            return cls([])
        paths = sorted(
            p for p in root.glob("*.py") if p.name != "__init__.py" and not p.name.startswith(".")
        )
        return cls(_load_node(p) for p in paths)

    def _active_graph(
        self, applied: Iterable[str] = ()
    ) -> tuple[dict[str, MigrationNode], dict[str, set[str]]]:
        """Resolve REPLACES into active nodes and dependency adjacency map."""
        applied_set = set(applied)
        superseded: dict[str, str] = {}
        active: dict[str, MigrationNode] = dict(self.nodes)

        # Evaluate squashed REPLACES migrations
        for node_id, node in list(self.nodes.items()):
            if not node.replaces:
                continue
            replaced_ids = [r for r in node.replaces if r in self.nodes]
            if not replaced_ids:
                # Replaced files already deleted from disk -> keep squash node active
                continue
            replaced_applied = [r for r in replaced_ids if r in applied_set]
            if not replaced_applied and node_id not in applied_set:
                # Fresh install / clean state: use the squashed migration
                for rep_id in replaced_ids:
                    superseded[rep_id] = node_id
                    active.pop(rep_id, None)
            else:
                # Partial or already-applied old migrations: run remaining replaced migrations, skip squash
                active.pop(node_id, None)

        deps_map: dict[str, set[str]] = {}
        for node_id, node in active.items():
            resolved_deps: set[str] = set()
            for dep in node.dependencies:
                mapped = superseded.get(dep, dep)
                if mapped != node_id:
                    if mapped not in active and dep not in self.nodes:
                        raise MigrationConflictError(
                            f"Migration {node_id!r} depends on missing migration {dep!r}"
                        )
                    if mapped in active:
                        resolved_deps.add(mapped)
            deps_map[node_id] = resolved_deps

        return active, deps_map

    def resolve_id(self, target: str) -> str:
        """Resolve an exact migration ID or unique prefix to a full migration ID."""
        if target in self.nodes:
            return target
        matches = [nid for nid in sorted(self.nodes) if nid.startswith(target)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise MigrationConflictError(f"Ambiguous migration prefix {target!r}: {matches}")
        raise LookupError(f"Migration {target!r} not found")

    def ordered_nodes(self, applied: Iterable[str] = ()) -> list[MigrationNode]:
        """Return all active nodes in deterministic topological execution order."""
        active, deps_map = self._active_graph(applied)
        children: dict[str, list[str]] = {nid: [] for nid in active}
        indegree: dict[str, int] = {nid: len(deps_map[nid]) for nid in active}

        for nid, deps in deps_map.items():
            for dep in deps:
                children[dep].append(nid)

        ready = sorted(nid for nid, deg in indegree.items() if deg == 0)
        ordered: list[MigrationNode] = []

        while ready:
            current = ready.pop(0)
            ordered.append(active[current])
            for child in sorted(children[current]):
                indegree[child] -= 1
                if indegree[child] == 0:
                    ready.append(child)
                    ready.sort()

        if len(ordered) != len(active):
            cycle_nodes = sorted(set(active) - {n.id for n in ordered})
            raise MigrationConflictError(
                f"Circular migration dependency detected among: {', '.join(cycle_nodes)}"
            )
        return ordered

    def leaf_nodes(self, applied: Iterable[str] = ()) -> list[MigrationNode]:
        """Return active leaf head nodes (nodes with no dependents)."""
        active, deps_map = self._active_graph(applied)
        referenced: set[str] = set()
        for deps in deps_map.values():
            referenced.update(deps)
        return [active[nid] for nid in sorted(active) if nid not in referenced]

    def assert_single_head(self, applied: Iterable[str] = ()) -> None:
        """Raise MigrationConflictError if unmerged divergent heads exist."""
        leaves = self.leaf_nodes(applied)
        if len(leaves) > 1:
            names = ", ".join(node.id for node in leaves)
            raise MigrationConflictError(
                f"Conflicting migrations detected; multiple leaf nodes in migration graph: "
                f"{names}. Run `makemigrations --merge` to merge them."
            )

    def _ancestors(self, target_id: str, deps_map: dict[str, set[str]]) -> set[str]:
        needed: set[str] = {target_id}
        stack = [target_id]
        while stack:
            cur = stack.pop()
            for dep in deps_map.get(cur, ()):
                if dep not in needed:
                    needed.add(dep)
                    stack.append(dep)
        return needed

    def _descendants(self, target_id: str, deps_map: dict[str, set[str]]) -> set[str]:
        children: dict[str, list[str]] = {}
        for nid, deps in deps_map.items():
            for dep in deps:
                children.setdefault(dep, []).append(nid)
        desc: set[str] = set()
        stack = [target_id]
        while stack:
            cur = stack.pop()
            for ch in children.get(cur, ()):
                if ch not in desc:
                    desc.add(ch)
                    stack.append(ch)
        return desc

    def plan_forward(
        self,
        applied: Iterable[str],
        *,
        target: str | None = None,
    ) -> list[MigrationNode]:
        """Compute ordered pending migrations to apply forwards (optionally up to target)."""
        applied_set = set(applied)
        if target is None:
            self.assert_single_head(applied_set)
            ordered = self.ordered_nodes(applied_set)
            return [node for node in ordered if node.id not in applied_set]

        target_id = self.resolve_id(target)
        active, deps_map = self._active_graph(applied_set)
        if target_id not in active:
            return []
        needed = self._ancestors(target_id, deps_map)
        ordered = self.ordered_nodes(applied_set)
        return [n for n in ordered if n.id in needed and n.id not in applied_set]

    def plan_backward(
        self,
        applied: Iterable[str],
        *,
        target: str | None = None,
        steps: int | None = None,
    ) -> list[MigrationNode]:
        """Compute migrations to unapply in reverse topological order."""
        applied_set = set(applied)
        ordered = self.ordered_nodes(applied_set)
        applied_ordered = [n for n in ordered if n.id in applied_set]

        if target == "zero":
            return list(reversed(applied_ordered))

        if target is not None:
            target_id = self.resolve_id(target)
            _, deps_map = self._active_graph(applied_set)
            to_undo = self._descendants(target_id, deps_map)
            return [n for n in reversed(applied_ordered) if n.id in to_undo]

        count = max(1, int(steps or 1))
        return list(reversed(applied_ordered))[:count]

    def build_project_state(
        self,
        *,
        up_to: str | None = None,
        applied: Iterable[str] = (),
    ) -> SchemaState:
        """Replay OPERATIONS.state_forwards across the graph to reconstruct SchemaState."""
        state = SchemaState()
        ordered = self.ordered_nodes(applied)
        stop_set: set[str] | None = None
        if up_to is not None:
            target_id = self.resolve_id(up_to)
            _, deps_map = self._active_graph(applied)
            stop_set = self._ancestors(target_id, deps_map)

        for node in ordered:
            if stop_set is not None and node.id not in stop_set:
                continue
            for op in node.operations:
                op.state_forwards(state)
        return state

    def next_number(self) -> int:
        if not self.nodes:
            return 1
        return max(node.number for node in self.nodes.values()) + 1

    def create_merge_migration(
        self,
        migrations_dir: str | Path,
        *,
        name: str = "merge",
    ) -> Path:
        """Create a merge migration joining multiple leaf heads."""
        leaves = self.leaf_nodes()
        if len(leaves) < 2:
            raise MigrationConflictError("No conflicting leaf heads to merge")

        slug = re.sub(r"[^a-z0-9_]+", "_", name.strip().lower()).strip("_") or "merge"
        num = self.next_number()
        filename = f"{num:04d}_{slug}.py"
        out_path = Path(migrations_dir) / filename
        deps_repr = repr([leaf.id for leaf in leaves])

        content = (
            '"""Auto-generated merge migration."""\n\n'
            "from __future__ import annotations\n\n"
            "from crapload.migrate import ops\n\n"
            f"DEPENDENCIES = {deps_repr}\n\n"
            "ATOMIC = True\n\n"
            "OPERATIONS = []\n\n"
            'UP_SQL = """\n"""\n\n'
            'DOWN_SQL = """\n"""\n'
        )
        out_path.write_text(content, encoding="utf-8")
        return out_path

    def squash_migrations(
        self,
        migrations_dir: str | Path,
        start_id: str,
        end_id: str,
        *,
        name: str | None = None,
    ) -> Path:
        """Squash a contiguous range of migrations into a single optimized REPLACES file."""
        s_id = self.resolve_id(start_id)
        e_id = self.resolve_id(end_id)
        ordered = self.ordered_nodes()
        ids = [n.id for n in ordered]
        s_idx = ids.index(s_id)
        e_idx = ids.index(e_id)
        if s_idx > e_idx:
            raise MigrationConflictError(f"{s_id!r} does not precede {e_id!r}")

        slice_nodes = ordered[s_idx : e_idx + 1]
        slice_ids = {n.id for n in slice_nodes}

        ext_deps: list[str] = []
        raw_ops: list[Any] = []
        for node in slice_nodes:
            for dep in node.dependencies:
                if dep not in slice_ids and dep not in ext_deps:
                    ext_deps.append(dep)
            raw_ops.extend(node.operations)

        optimized = _optimize_operations(raw_ops)
        slug = (
            re.sub(r"[^a-z0-9_]+", "_", (name or f"squashed_{e_id}").strip().lower()).strip("_")
            or "squashed"
        )
        num = self.next_number()
        filename = f"{num:04d}_{slug}.py"
        out_path = Path(migrations_dir) / filename

        replaces = [n.id for n in slice_nodes]
        op_lines = [f"    {serialize_operation(op)}," for op in optimized]
        ops_block = (
            "OPERATIONS = [\n" + "\n".join(op_lines) + "\n]\n" if op_lines else "OPERATIONS = []\n"
        )

        up_parts = [op.to_sql() for op in optimized if op.to_sql()]
        down_parts: list[str] = []
        for op in reversed(optimized):
            rev = op.reverse_sql()
            if rev:
                down_parts.append(rev)

        up_sql = "\n\n".join(up_parts).replace('"""', r"\"\"\"")
        down_sql = "\n\n".join(down_parts).replace('"""', r"\"\"\"")

        content = (
            f'"""Squashed migration replacing {", ".join(replaces)}."""\n\n'
            "from __future__ import annotations\n\n"
            "from crapload.migrate import (\n"
            "    ColumnSpec,\n"
            "    ForeignKeySpec,\n"
            "    IndexSpec,\n"
            "    TableSpec,\n"
            "    ops,\n"
            ")\n\n"
            f"DEPENDENCIES = {ext_deps!r}\n"
            f"REPLACES = {replaces!r}\n"
            "ATOMIC = True\n\n"
            f"{ops_block}\n"
            f'UP_SQL = """\n{up_sql}\n"""\n\n'
            f'DOWN_SQL = """\n{down_sql}\n"""\n'
        )
        out_path.write_text(content, encoding="utf-8")
        return out_path


__all__ = [
    "MigrationConflictError",
    "MigrationGraph",
    "MigrationNode",
]
